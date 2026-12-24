"""Headless automation: narrative -> director -> breakdown -> gates.

The paid media stages are opt-in.  Narrative restructuring is automatic: the AI
chooses the screen order; if it detects a mixed present/flashback beat it keeps
the original order rather than silently cutting a beat in half.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from . import animatic as animatic_layer
from .bible import CharacterBibleService
from .config import Config
from .narrative import NarrativeService
from .pipeline import EpisodeService
from .quality import DeliveryService, QualityGateService
from .registry import Registry
from .store import Library
from .style_bible import StyleBibleService

TEXT_STAGES = ["narrative", "director", "breakdown", "quality"]
PAID_STAGES = ["prepare_cast", "keyframes", "video", "compose"]


class AutomationService:
    def __init__(
        self,
        config: Config,
        episodes: EpisodeService,
        narrative: NarrativeService,
        quality: QualityGateService,
        delivery: DeliveryService,
    ) -> None:
        self.config = config
        self.episodes = episodes
        self.narrative = narrative
        self.quality = quality
        self.delivery = delivery

    def run(
        self,
        episode_id: str,
        *,
        stages: list[str] | None = None,
        allow_paid: bool = False,
        max_paid_actions: int = 0,
        delivery: bool = False,
    ) -> dict[str, Any]:
        stages = [str(stage) for stage in (stages or TEXT_STAGES)]
        unknown = [stage for stage in stages if stage not in TEXT_STAGES + PAID_STAGES + ["delivery"]]
        if unknown:
            raise ValueError(f"未知阶段：{', '.join(unknown)}")
        paid = [stage for stage in stages if stage in PAID_STAGES]
        if paid and not allow_paid:
            raise ValueError(f"阶段 {', '.join(paid)} 会产生图片/视频费用；需要 allowPaid=true")
        gated_paid = [stage for stage in paid if stage in {"keyframes", "video"}]
        if gated_paid:
            animatic_layer.require_confirmed(
                self.config,
                self.episodes.get(episode_id),
                library=self.episodes.library,
                action=f"自动化阶段 {', '.join(gated_paid)}",
            )
        before = self.episodes.costs.summary(episode_id).get("totals", {})
        before_total = sum(int(value) for value in before.values())
        report: dict[str, Any] = {"episodeId": episode_id, "stages": [], "errors": []}

        def record(stage: str, data: Any = None) -> None:
            report["stages"].append({"stage": stage, "ok": True, "data": data})

        if "narrative" in stages:
            result = self.narrative.auto_apply(episode_id)
            record("narrative", {"plan": result.get("plan"), "applied": True})
        if "director" in stages:
            episode = self.episodes.get(episode_id)
            for beat in episode.get("beats") or []:
                if not beat.get("director"):
                    self.episodes.direct_beat(episode_id, int(beat.get("index") or 0))
            record("director")
        if "breakdown" in stages:
            episode = self.episodes.get(episode_id)
            for beat in episode.get("beats") or []:
                if not beat.get("sceneIds"):
                    self.episodes.breakdown_beat(episode_id, int(beat.get("index") or 0))
            record("breakdown")
        if "prepare_cast" in stages:
            episode = self.episodes.get(episode_id)
            for index, member in enumerate(episode.get("cast") or []):
                if member.get("status") != "ready" or not member.get("referenceImageId"):
                    self.episodes.prepare_cast_member(episode_id, index)
            record("prepare_cast")
        if "keyframes" in stages:
            episode = self.episodes.get(episode_id)
            for scene in episode.get("scenes") or []:
                if not scene.get("keyframeImageIds"):
                    self.episodes.generate_keyframes(episode_id, scene_ids=[str(scene.get("id"))], count=2)
            record("keyframes")
        if "video" in stages:
            self.episodes.generate_scenes(episode_id)
            record("video", {"note": "任务已排队；自动化不等待远程视频完成"})
        if "compose" in stages:
            self.episodes.compose(episode_id)
            record("compose")
        if "quality" in stages or delivery:
            audit = self.quality.audit(episode_id, mode="delivery" if delivery else "preflight")
            report["quality"] = audit
            if not audit["ready"]:
                report["errors"].append("quality gate failed")
            record("quality", {"ready": audit["ready"], "errors": audit["errors"], "warnings": audit["warnings"]})
        if delivery:
            if report.get("quality", {}).get("ready"):
                report["delivery"] = self.delivery.build(episode_id)
                record("delivery", report["delivery"])
            else:
                report["errors"].append("delivery skipped: quality gate failed")
        after = self.episodes.costs.summary(episode_id).get("totals", {})
        after_total = sum(int(value) for value in after.values())
        report["paidActions"] = max(0, after_total - before_total)
        if max_paid_actions and report["paidActions"] > max_paid_actions:
            report["errors"].append(
                f"paid action limit exceeded: {report['paidActions']} > {max_paid_actions}"
            )
        report["ok"] = not report["errors"]
        return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="工坊自动流水线：叙事重构 → 导演 → 拆镜 → 门禁")
    parser.add_argument("--vault", required=True)
    parser.add_argument("--episode", required=True)
    parser.add_argument("--stages", default=",".join(TEXT_STAGES))
    parser.add_argument("--allow-paid", action="store_true")
    parser.add_argument("--max-paid-actions", type=int, default=0)
    parser.add_argument("--delivery", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    config = Config(args.vault)
    library = Library(config)
    bibles = CharacterBibleService(config, library)
    style = StyleBibleService(config)
    episodes = EpisodeService(config, library, bibles=bibles, style_bible=style)
    narrative = NarrativeService(config, episodes)
    registry = Registry(config)
    quality = QualityGateService(config, library, episodes, registry, style)
    delivery = DeliveryService(config, quality, episodes)
    service = AutomationService(config, episodes, narrative, quality, delivery)
    stages = [stage.strip() for stage in args.stages.split(",") if stage.strip()]
    try:
        result = service.run(
            args.episode,
            stages=stages,
            allow_paid=args.allow_paid,
            max_paid_actions=args.max_paid_actions,
            delivery=args.delivery,
        )
    except Exception as exc:
        result = {"ok": False, "error": str(exc)}
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"{args.episode}: ok={result.get('ok')} paidActions={result.get('paidActions', 0)}")
        for stage in result.get("stages", []):
            print(f"- {stage.get('stage')}: {'ok' if stage.get('ok') else 'failed'}")
        for error in result.get("errors", []):
            print(f"! {error}")
    return 0 if result.get("ok") else 2


if __name__ == "__main__":
    sys.exit(main())

"""按评分重跑单镜：打分 → 只重跑不合格的那一镜 → 再打分。

    python tools/retry_shots.py ep0002                      # 只看：该重跑谁、多少钱
    python tools/retry_shots.py ep0002 --yes                # 真的重跑（只跑不合格的镜头）
    python tools/retry_shots.py ep0002 --include-warn       # warn 也重跑
    python tools/retry_shots.py ep0002 --max-retries 2 --timeout 900

默认是 dry-run：不写盘、不生成、不花钱。只有带 --yes 才会真的调生成接口。
跨画风的镜头会被跳过（重跑无效，先统一画风）。
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from darkroom.bible import CharacterBibleService  # noqa: E402
from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import EpisodeService, VIDEO_PRICE_PER_SECOND_YUAN  # noqa: E402
from darkroom.retry import plan_retries  # noqa: E402
from darkroom.scoring import ShotScorer  # noqa: E402
from darkroom.store import Library  # noqa: E402
from darkroom.style_bible import StyleBibleService  # noqa: E402


def _parse(argv: list[str]) -> tuple[dict[str, object], list[str]]:
    flags = {"--yes", "--include-warn", "--write"}
    opts: dict[str, object] = {}
    positional: list[str] = []
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg in flags:
            opts[arg] = True
            index += 1
        elif arg.startswith("--"):
            opts[arg] = argv[index + 1] if index + 1 < len(argv) else ""
            index += 2
        else:
            positional.append(arg)
            index += 1
    return opts, positional


def _vault() -> Path:
    value = os.environ.get("PROMPT_DARKROOM_VAULT")
    if value:
        return Path(value)
    return Path(os.environ.get("LOCALAPPDATA", "")) / "PromptDarkroom" / "vault"


def _print_plan(plan: dict) -> None:
    targets = plan["targets"]
    print(f"该重跑：{len(targets)} 镜，合计 {plan['totalSeconds']}s，预估 ¥{plan['estimatedCostYuan']}")
    if targets:
        print(f"{'shot':<6}{'beat':<6}{'id':<7}{'sec':<5}{'cost':<7}notes")
        for item in targets:
            identity = "-" if item["identity"] is None else f"{item['identity']:.0f}"
            print(
                "{:<6}{:<6}{:<7}{:<5}{:<7}{}".format(
                    item["sceneId"],
                    str(item.get("beatIndex") or ""),
                    identity,
                    str(item["seconds"]),
                    f"¥{item['costYuan']}",
                    "；".join(item["notes"])[:60],
                )
            )
    skipped = plan["skipped"]
    if skipped:
        print("")
        print("跳过：")
        for item in skipped:
            print(f"  {item['sceneId']}: {item['reason']}")


def main() -> int:
    opts, positional = _parse([arg for arg in sys.argv[1:] if arg.strip()])
    episode_id = positional[0] if positional else "ep0002"
    scene_ids = positional[1:] or None
    include_warn = bool(opts.get("--include-warn"))
    max_retries = int(opts.get("--max-retries") or 1)
    timeout = int(opts.get("--timeout") or 600)
    apply = bool(opts.get("--yes"))

    config = Config(vault_dir=_vault())
    library = Library(config)
    service = EpisodeService(
        config,
        library,
        bibles=CharacterBibleService(config, library),
        style_bible=StyleBibleService(config),
    )
    scorer = ShotScorer(config)

    try:
        report = scorer.score_episode(episode_id, scene_ids)
    except MemoryError as exc:
        print(f"[内存不足] {exc}")
        return 3
    except RuntimeError as exc:
        print(f"[环境未就绪] {exc}")
        return 3

    # 自定阈值：用来验证重跑闭环，或对某个项目收紧标准。
    threshold = float(opts.get("--threshold") or 0)
    if threshold:
        for row in report["rows"]:
            identity = (row.get("identity") or {}).get("avg")
            if identity is not None and identity < threshold:
                row["verdict"] = "fail"
        print(f"[自定阈值] identity < {threshold:g} 视为 fail")

    plan = plan_retries(
        report["rows"],
        include_warn=include_warn,
        max_retries=max_retries,
        price_per_second=VIDEO_PRICE_PER_SECOND_YUAN,
    )
    _print_plan(plan)

    if opts.get("--write"):
        service_scores = {"episode": episode_id, "rows": report["rows"], "summary": report["summary"]}
        out = Path(config.vault_dir) / "scores" / f"{episode_id}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(service_scores, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n评分已写入 {out}")

    if not plan["targets"]:
        print("\n没有需要重跑的镜头。")
        return 0
    if not apply:
        print("\n这是 dry-run：没有生成、没有花钱。要真的重跑，加 --yes。")
        return 0

    # 真的重跑：只对这几镜调用生成，不动整拍。
    episode = service._load(episode_id)  # 工具内部使用，和 CLI 同仓
    for item in plan["targets"]:
        scene = next((s for s in episode.get("scenes") or [] if s.get("id") == item["sceneId"]), None)
        if scene is None:
            continue
        scene["qualityRetries"] = int(scene.get("qualityRetries") or 0) + 1
        scene["qualityRetryOf"] = item["verdict"]
    service._save(episode)

    print("")
    for item in plan["targets"]:
        print(f"重跑 {item['sceneId']} …")
        try:
            service.generate_scenes(episode_id, [item["sceneId"]], force=True)
        except Exception as exc:  # 单镜失败不影响其他镜
            print(f"  {item['sceneId']} 提交失败：{type(exc).__name__}: {str(exc)[:160]}")

    deadline = time.time() + max(60, timeout)
    while time.time() < deadline:
        data = service.poll_scenes(episode_id)
        scenes = [s for s in (data.get("scenes") or []) if s.get("id") in {t["sceneId"] for t in plan["targets"]}]
        if scenes and all(s.get("status") in {"succeeded", "failed", "draft"} for s in scenes):
            break
        time.sleep(5)

    print("\n重跑后重新打分：")
    after = scorer.score_episode(episode_id, [t["sceneId"] for t in plan["targets"]])
    for row in after["rows"]:
        identity = (row.get("identity") or {}).get("avg")
        print(
            "  {:<6} identity={:<6} verdict={}".format(
                str(row.get("sceneId")),
                "-" if identity is None else f"{identity:.0f}",
                row.get("verdict") or "",
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

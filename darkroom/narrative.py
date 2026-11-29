"""Narrative timeline planning: writing order vs screen order.

This is an adaptation layer, not a scene generator.  It reads the beat summaries
(never the source prose), classifies present / flashback / mixed beats, and
proposes a screen order.  The proposal is always previewed before applying.

Hard rules:
- every beat appears exactly once;
- beats inside a flashback group keep their internal order;
- dialogue and reveals are not rewritten;
- applying reorders beats and existing scenes, but does not regenerate video.
"""

from __future__ import annotations

import json
import re
from typing import Any

from .config import Config
from .utils import now_iso

STRATEGIES = {
    "auto": "AI 推荐",
    "keep": "保持原文顺序",
    "cold_open": "回忆前置 / 冷开场",
    "group_flashback": "回忆集中成组",
    "intercut": "现在与回忆交错",
    "heuristic": "仅规则分析（不调模型）",
}

FLASHBACK_MARKERS = [
    "闪回", "回忆", "想起", "记得", "几分钟前", "几小时前", "那天", "当年",
    "曾经", "小时候", "过去", "入室", "踢开家门", "填写报名表", "报名表",
]
PRESENT_MARKERS = ["现在", "此刻", "回到", "机舱", "飞行器", "当前", "眼下"]

NARRATIVE_SYSTEM_PROMPT = """NARRATIVE_V1
你是漫剧的叙事编辑，不是小说复述器。你的任务不是改剧情，而是决定“原文写作顺序”是否适合“屏幕观看顺序”。

目标：
1. 短剧前 5–10 秒要有钩子，但不能靠打乱因果制造困惑。
2. 回忆/闪回可以前置、集中、交错或保留原文交错；选择必须服务信息揭示和情绪，而不是炫技。
3. 不改变任何台词、人物关系、事件结果和原文信息量。
4. 一个节拍不能拆成两半；回忆组内部顺序不能打乱。
5. 如果节拍内部同时包含现在和回忆，标记 mixed，并建议先拆节拍，不要强行移动整个 mixed 节拍。
6. 观众必须能分清“现在/回忆”：建议给两套视觉处理（色温、饱和度、画幅、颗粒、转场），但不要只靠字幕。

策略：
- keep：原文顺序最适合。
- cold_open：把最能建立悬念/反差的回忆段前置，再回现在。
- group_flashback：现在主线保留，回忆集中成一段，放在信息揭示最有效的位置。
- intercut：现在与回忆交替，制造对照；只在两组信息互相解释时使用。
- split_beat：节拍本身 mixed，先拆再排。

只输出 JSON：
{
  "recommendation": "keep|cold_open|group_flashback|intercut|split_beat",
  "reason": "一句话说明为什么",
  "presentSpine": [节拍 index],
  "flashbacks": [
    {"id": "fb1", "label": "入室抢人", "beats": [2, 3], "anchorAfter": 1}
  ],
  "order": [节拍 index，每个恰好一次],
  "beatNotes": [
    {"index": 1, "mode": "present|flashback|mixed|voiceover", "label": "现在/回忆-入室", "canMove": true, "reveal": "这一段让观众知道什么"}
  ],
  "treatments": {
    "present": "现在线的视觉处理",
    "flashback": "回忆线的视觉处理，要和现在明显区分"
  },
  "warnings": ["需要人工注意的点"]
}
"""


def _beat_text(beat: dict[str, Any]) -> str:
    portions = [beat.get("title"), beat.get("summary"), beat.get("intent"), beat.get("setting")]
    for item in beat.get("dialogue") or []:
        if isinstance(item, dict):
            portions.append(item.get("line"))
    return " ".join(str(value or "") for value in portions)


def classify_beat(beat: dict[str, Any]) -> dict[str, Any]:
    text = _beat_text(beat)
    flash_hits = [word for word in FLASHBACK_MARKERS if word in text]
    present_hits = [word for word in PRESENT_MARKERS if word in text]
    if flash_hits and present_hits:
        mode = "mixed"
    elif flash_hits:
        mode = "flashback"
    elif present_hits:
        mode = "present"
    else:
        mode = "present"
    label = "现在"
    if mode == "flashback":
        label = "回忆"
    elif mode == "mixed":
        label = "现在/回忆混合"
    return {
        "mode": mode,
        "label": label,
        "flashbackHits": flash_hits[:5],
        "presentHits": present_hits[:5],
    }


def heuristic_plan(beats: list[dict[str, Any]]) -> dict[str, Any]:
    notes: dict[int, dict[str, Any]] = {}
    for beat in beats:
        index = int(beat.get("index") or 0)
        cls = classify_beat(beat)
        notes[index] = {
            "index": index,
            "mode": cls["mode"],
            "label": cls["label"],
            "canMove": cls["mode"] != "mixed",
            "reveal": "",
        }
    flash_groups: list[dict[str, Any]] = []
    current: list[int] = []
    for beat in beats:
        index = int(beat.get("index") or 0)
        if notes[index]["mode"] == "flashback":
            current.append(index)
        elif current:
            flash_groups.append({"id": f"fb{len(flash_groups) + 1}", "label": "回忆段", "beats": current})
            current = []
    if current:
        flash_groups.append({"id": f"fb{len(flash_groups) + 1}", "label": "回忆段", "beats": current})
    recommendation = "split_beat" if any(item["mode"] == "mixed" for item in notes.values()) else "keep"
    return {
        "strategy": "heuristic",
        "recommendation": recommendation,
        "reason": "规则分析：先标记现在/回忆/混合；混合节拍建议先拆，再决定顺序。",
        "presentSpine": [index for index, note in notes.items() if note["mode"] == "present"],
        "flashbacks": flash_groups,
        "order": [int(beat.get("index") or 0) for beat in beats],
        "beatNotes": list(notes.values()),
        "treatments": {
            "present": "中性色温、清晰锐度、稳定构图",
            "flashback": "低饱和/暖褐或冷蓝偏移、轻颗粒、柔焦，可用略窄画幅或边缘暗角区分",
        },
        "warnings": ["这是规则分析，没有调用 AI；正式使用建议让 AI 结合台词和信息揭示再排一次。"],
        "source": "heuristic",
    }


class NarrativeService:
    def __init__(self, config: Config, episodes: Any) -> None:
        self.config = config
        self.episodes = episodes

    def _load(self, episode_id: str) -> dict[str, Any]:
        return self.episodes._load(episode_id)

    def _briefs(self, episode: dict[str, Any]) -> list[dict[str, Any]]:
        briefs = []
        for beat in episode.get("beats") or []:
            if not isinstance(beat, dict):
                continue
            briefs.append(
                {
                    "index": int(beat.get("index") or 0),
                    "title": beat.get("title"),
                    "summary": beat.get("summary"),
                    "intent": beat.get("intent"),
                    "setting": beat.get("setting"),
                    "productionMode": beat.get("productionMode"),
                    "dialogue": beat.get("dialogue") or [],
                }
            )
        return briefs

    def plan(self, episode_id: str, strategy: str = "auto") -> dict[str, Any]:
        episode = self._load(episode_id)
        beats = episode.get("beats") or []
        if not beats:
            raise ValueError("还没有节拍")
        strategy = strategy if strategy in STRATEGIES else "auto"
        fallback = heuristic_plan(beats)
        if strategy == "heuristic":
            fallback["strategy"] = strategy
            return fallback
        try:
            settings = self.config.load_settings()
            client, text_model, provider = self.episodes._text_llm(settings)
            instruction = (
                f"策略偏好：{STRATEGIES.get(strategy, strategy)}\n"
                f"当前节拍（按原文写作顺序）：{json.dumps(self._briefs(episode), ensure_ascii=False)}\n"
                "请判断屏幕顺序，严格只输出 JSON。不要改台词，不要改事件结果。"
            )
            raw = client.chat_json(
                [
                    {"role": "system", "content": NARRATIVE_SYSTEM_PROMPT},
                    {"role": "user", "content": instruction},
                ],
                model=text_model,
                temperature=0.25,
                max_tokens=8000,
            )
            plan = self._normalize_plan(raw, beats, strategy)
            plan["source"] = "ai"
            plan["model"] = text_model
            plan["provider"] = provider
        except Exception as exc:
            fallback["strategy"] = strategy
            fallback["warnings"].append(f"AI 叙事分析失败，已退回规则分析：{str(exc)[:160]}")
            plan = fallback
        return plan

    def _normalize_plan(self, raw: dict[str, Any], beats: list[dict[str, Any]], strategy: str) -> dict[str, Any]:
        indexes = [int(beat.get("index") or 0) for beat in beats]
        valid = set(indexes)
        order = [index for index in (raw.get("order") or []) if int(index) in valid]
        # Every beat must appear exactly once; otherwise fall back to the
        # original order rather than silently dropping a beat.
        if len(order) != len(valid) or set(order) != valid:
            order = list(indexes)
        notes = {}
        for item in raw.get("beatNotes") or []:
            if not isinstance(item, dict):
                continue
            index = int(item.get("index") or 0)
            if index in valid:
                notes[index] = {
                    "index": index,
                    "mode": str(item.get("mode") or "present"),
                    "label": str(item.get("label") or ""),
                    "canMove": bool(item.get("canMove", True)),
                    "reveal": str(item.get("reveal") or "")[:200],
                }
        for index in indexes:
            notes.setdefault(
                index,
                {"index": index, "mode": "present", "label": "现在", "canMove": True, "reveal": ""},
            )
        recommendation = str(raw.get("recommendation") or "keep")
        if recommendation not in {"keep", "cold_open", "group_flashback", "intercut", "split_beat"}:
            recommendation = "keep"
        if strategy == "keep":
            order = list(indexes)
            recommendation = "keep"
        plan = {
            "strategy": strategy,
            "recommendation": recommendation,
            "reason": str(raw.get("reason") or "")[:400],
            "presentSpine": [int(value) for value in (raw.get("presentSpine") or []) if int(value) in valid],
            "flashbacks": [],
            "order": order,
            "beatNotes": [notes[index] for index in sorted(notes)],
            "treatments": {
                "present": str((raw.get("treatments") or {}).get("present") or "中性色温、清晰锐度"),
                "flashback": str(
                    (raw.get("treatments") or {}).get("flashback")
                    or "低饱和、柔焦、轻颗粒，与现在线明确区分"
                ),
            },
            "warnings": [str(item) for item in (raw.get("warnings") or []) if str(item).strip()][:8],
        }
        for group in raw.get("flashbacks") or []:
            if not isinstance(group, dict):
                continue
            group_beats = [int(value) for value in (group.get("beats") or []) if int(value) in valid]
            if group_beats:
                plan["flashbacks"].append(
                    {
                        "id": str(group.get("id") or f"fb{len(plan['flashbacks']) + 1}"),
                        "label": str(group.get("label") or "回忆段"),
                        "beats": group_beats,
                        "anchorAfter": group.get("anchorAfter"),
                    }
                )
        # Enforce "every beat once" again after strategy handling.
        if set(plan["order"]) != valid:
            plan["order"] = list(indexes)
        return plan

    def apply(self, episode_id: str, strategy: str = "auto", order: list[int] | None = None) -> dict[str, Any]:
        plan = self.plan(episode_id, strategy=strategy)
        return self.apply_plan(episode_id, plan, order=order)

    def apply_plan(
        self,
        episode_id: str,
        plan: dict[str, Any],
        *,
        order: list[int] | None = None,
        auto: bool = False,
    ) -> dict[str, Any]:
        episode = self._load(episode_id)
        beats = [beat for beat in (episode.get("beats") or []) if isinstance(beat, dict)]
        if not beats:
            raise ValueError("还没有节拍")
        desired = order if isinstance(order, list) and order else plan["order"]
        valid = {int(beat.get("index") or 0) for beat in beats}
        desired = [int(value) for value in desired if int(value) in valid]
        if len(desired) != len(valid) or set(desired) != valid:
            raise ValueError("叙事顺序必须覆盖且只覆盖全部节拍")
        by_index = {int(beat.get("index") or 0): beat for beat in beats}
        ordered = [by_index[index] for index in desired]
        notes = {int(item["index"]): item for item in plan.get("beatNotes") or []}
        for position, beat in enumerate(ordered, start=1):
            old_index = int(beat.get("index") or 0)
            note = notes.get(old_index) or {}
            beat["index"] = position
            beat["narrative"] = {
                "mode": note.get("mode") or "present",
                "label": note.get("label") or "",
                "reveal": note.get("reveal") or "",
                "treatment": plan["treatments"].get(note.get("mode") or "present") or "",
            }
        # Reorder existing scenes with their beats without regenerating files.
        scenes = [scene for scene in (episode.get("scenes") or []) if isinstance(scene, dict)]
        # Build from beatId, which is stable across index changes.
        scene_by_beat_id: dict[str, list[dict[str, Any]]] = {}
        for scene in scenes:
            scene_by_beat_id.setdefault(str(scene.get("beatId") or ""), []).append(scene)
        reordered_scenes: list[dict[str, Any]] = []
        for beat in ordered:
            for scene in scene_by_beat_id.get(str(beat.get("id") or ""), []):
                reordered_scenes.append(scene)
                scene["beatIndex"] = int(beat.get("index") or 0)
        known = {id(scene) for scene in reordered_scenes}
        reordered_scenes.extend(scene for scene in scenes if id(scene) not in known)
        for position, scene in enumerate(reordered_scenes, start=1):
            scene["index"] = position
        episode["beats"] = ordered
        episode["scenes"] = reordered_scenes
        episode["narrativePlan"] = {
            **plan,
            "appliedAt": now_iso(),
            "appliedOrder": desired,
            "autoApplied": bool(auto),
        }
        plan["autoApplied"] = bool(auto)
        plan["appliedOrder"] = desired
        episode["updated"] = now_iso()
        self.episodes._save(episode)
        return {"episode": self.episodes._public(episode), "plan": plan}

    def auto_apply(self, episode_id: str) -> dict[str, Any]:
        """AI decides the screen order; no human confirmation.

        Mixed beats are intentionally kept in place: splitting a beat is a
        content edit, not a reorder, and automatic reordering must not corrupt
        cause/effect.  The decision is still recorded in narrativePlan.
        """
        plan = self.plan(episode_id, strategy="auto")
        if plan.get("recommendation") == "split_beat":
            plan["autoDecision"] = "keep_mixed_beat"
            plan["warnings"] = list(plan.get("warnings") or []) + [
                "检测到 mixed 节拍：自动模式不擅自拆内容，保留原顺序；需要时再手动拆这一拍。"
            ]
            episode = self._load(episode_id)
            original = [int(beat.get("index") or 0) for beat in (episode.get("beats") or [])]
            return self.apply_plan(episode_id, plan, order=original, auto=True)
        plan["autoDecision"] = plan.get("recommendation") or "keep"
        return self.apply_plan(episode_id, plan, order=plan["order"], auto=True)

"""语义 beat（提示词包 S1）与停顿归属（S2）。

事件 beat 是**预算/叙事层**（analyze 拆的连续句段，管 targetDuration 与拆集）；
语义 beat 是**表演/镜头层**，挂在 ``beat["semanticBeats"]`` 下：

- 一个语义 beat = 一次意图变化；一句台词可拆 1–4 个；
- 空台词（纯反应）也单列，``reaction=true``；
- 每个语义 beat 带 ``pause``（秒，0 / 0.2 / 0.4 / 0.6），停顿必须由某个镜头承担；
- ``duration`` 是由台词长度 + 停顿估算的**剪辑时长**（0.4s 起），
  下游拆镜时写进 scene.semanticSeconds，作为剪辑目标参考。

导演（S2）在 coverage 里写：
- ``covers``：覆盖的语义 beat 编号；
- ``bearer``：承担（说话 / 停顿 / 反应 / 补刀 / 定格）；
- ``headPlan``：头部方案（锁死 / 一次位移 / 只对嘴+剪辑）。
如果这一拍有停顿但导演没指定承担镜头，``ensure_pause_bearer`` 会兜底把
反应镜（没有就最后一镜）标成 ``bearer="停顿"``。
"""

from __future__ import annotations

import math
import re
from typing import Any

from .utils import split_list

CHARS_PER_SECOND = 4.5
MIN_SECONDS = 0.4
MAX_SECONDS = 8.0
MAX_PAUSE = 2.5

BEARERS = ("说话", "停顿", "反应", "补刀", "定格")
_BEARER_ALIASES = {
    "speak": "说话",
    "dialogue": "说话",
    "pause": "停顿",
    "reaction": "反应",
    "finisher": "补刀",
    "freeze": "定格",
}

HEAD_PLANS = ("锁死", "一次位移", "只对嘴+剪辑")
_HEAD_PLAN_ALIASES = {
    "lock": "锁死",
    "locked": "锁死",
    "move_once": "一次位移",
    "move": "一次位移",
    "cut": "只对嘴+剪辑",
    "lip_cut": "只对嘴+剪辑",
    "只对嘴": "只对嘴+剪辑",
}


def _text(value: Any, limit: int = 400) -> str:
    if isinstance(value, (list, tuple, set)):
        value = "、".join(str(item).strip() for item in value if str(item).strip())
    return str(value or "").strip()[:limit]


def _number(value: Any) -> float | None:
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    raw = str(value or "").strip()
    if not raw:
        return None
    match = re.search(r"-?\d+(?:\.\d+)?", raw)
    if not match:
        return None
    return float(match.group(0))


def estimate_duration(line: str, pause: float, reaction: bool = False) -> float:
    """语义 beat 的剪辑时长估算：台词按 4.5 字/秒 + 停顿；纯反应 0.4s 起。"""
    if line:
        base = max(MIN_SECONDS, len(line) / CHARS_PER_SECOND)
    else:
        base = 0.6 if reaction else MIN_SECONDS
    total = base + max(0.0, pause)
    return round(max(MIN_SECONDS, min(MAX_SECONDS, total)), 2)


def normalize_semantic_beats(raw: Any) -> list[dict[str, Any]]:
    """校验并规范化语义 beat 列表；空/非列表返回 []。"""
    if not isinstance(raw, list):
        return []
    entries: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        line = _text(
            item.get("line") if item.get("line") is not None else item.get("台词", item.get("text")),
            300,
        )
        speaker = _text(item.get("speaker") if item.get("speaker") is not None else item.get("说话人"), 40)
        intent = _text(item.get("intent") if item.get("intent") is not None else item.get("意图"), 80)
        turn = _text(
            item.get("turn")
            if item.get("turn") is not None
            else item.get("turnChange", item.get("局面变化")),
            200,
        )
        raw_reaction = item.get("reaction")
        if raw_reaction is None:
            raw_reaction = item.get("纯反应", False)
        if not (line or speaker or intent or turn or raw_reaction):
            continue
        reaction = bool(raw_reaction) or not line
        pause_value = _number(item.get("pause") if item.get("pause") is not None else item.get("停顿"))
        pause = round(max(0.0, min(MAX_PAUSE, pause_value or 0.0)), 2)
        explicit = _number(item.get("duration") if item.get("duration") is not None else item.get("时长"))
        if explicit and explicit >= MIN_SECONDS:
            duration = round(min(MAX_SECONDS, explicit), 2)
        else:
            duration = estimate_duration(line, pause, reaction)
        entries.append(
            {
                "index": len(entries) + 1,
                "line": line,
                "speaker": speaker,
                "intent": intent,
                "pause": pause,
                "turn": turn,
                "reaction": reaction,
                "duration": duration,
            }
        )
    return entries


def beats_of(beat: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(beat, dict):
        return []
    return normalize_semantic_beats(beat.get("semanticBeats"))


def total_seconds(beat: dict[str, Any] | None) -> float:
    entries = beats_of(beat)
    return round(sum(entry["duration"] for entry in entries), 2) if entries else 0.0


def pause_seconds(beat: dict[str, Any] | None) -> float:
    entries = beats_of(beat)
    return round(sum(entry["pause"] for entry in entries), 2) if entries else 0.0


def normalize_bearer(value: Any) -> str:
    raw = _text(value, 20)
    if raw in BEARERS:
        return raw
    lowered = raw.lower()
    if lowered in _BEARER_ALIASES:
        return _BEARER_ALIASES[lowered]
    for name in BEARERS:
        if name in raw:
            return name
    return ""


def normalize_head_plan(value: Any) -> str:
    raw = _text(value, 20)
    if raw in HEAD_PLANS:
        return raw
    lowered = raw.lower()
    if lowered in _HEAD_PLAN_ALIASES:
        return _HEAD_PLAN_ALIASES[lowered]
    for name in HEAD_PLANS:
        if name in raw:
            return name
    return ""


def normalize_covers(raw: Any, beat: dict[str, Any] | None = None) -> list[int]:
    """镜头覆盖的语义 beat 编号；给了 beat 就只保留该拍存在的语义 beat。"""
    if raw is None:
        return []
    if isinstance(raw, (int, float, str)):
        raw = split_list(raw)
    if not isinstance(raw, (list, tuple, set)):
        return []
    valid = {entry["index"] for entry in beats_of(beat)} if beat is not None else None
    result: list[int] = []
    for item in raw:
        try:
            index = int(item)
        except (TypeError, ValueError):
            continue
        if index < 1:
            continue
        if valid is not None and index not in valid:
            continue
        if index not in result:
            result.append(index)
    result.sort()
    return result


def coverage_seconds(beat: dict[str, Any] | None, covers: list[int]) -> float:
    entries = {entry["index"]: entry for entry in beats_of(beat)}
    total = sum(float(entries[index]["duration"]) for index in covers if index in entries)
    return round(total, 2)


def ensure_pause_bearer(director: dict[str, Any] | None, beat: dict[str, Any] | None) -> None:
    """保证「停顿必须有镜头承担」：模型没指定就把反应镜/最后一镜兜底标成停顿。"""
    if not isinstance(director, dict):
        return
    coverage = director.get("coverage") if isinstance(director.get("coverage"), list) else []
    pauses = pause_seconds(beat)
    if not coverage or pauses <= 0:
        director.pop("pauseBearer", None)
        return
    found = None
    source = "plan"
    for index, item in enumerate(coverage):
        if isinstance(item, dict) and item.get("bearer") == "停顿":
            found = index
            break
    if found is None:
        found = next(
            (
                index
                for index, item in enumerate(coverage)
                if isinstance(item, dict) and item.get("function") == "reaction"
            ),
            len(coverage) - 1,
        )
        coverage[found]["bearer"] = "停顿"
        source = "auto"
    director["pauseBearer"] = {"shot": found + 1, "seconds": pauses, "source": source}


def pause_bearer_line(director: dict[str, Any] | None) -> str:
    if not isinstance(director, dict):
        return ""
    bearer = director.get("pauseBearer")
    if not isinstance(bearer, dict) or not bearer.get("shot"):
        return ""
    return (
        f"停顿承担：第 {int(bearer['shot'])} 镜承担本场停顿 {float(bearer.get('seconds') or 0):.1f}s"
        "（必须由这一镜的时长/静止演出来，不能让模型凭空演停顿）。"
    )


def prompt_block(beat: dict[str, Any] | None) -> str:
    """语义 beat 表 → 提示词块；没有语义 beat 返回空串。"""
    entries = beats_of(beat)
    if not entries:
        return ""
    lines = ["语义 beat 表（一次意图变化一个 beat；停顿必须由某个镜头承担，不能让模型演）："]
    for entry in entries:
        line = f"「{entry['line']}」" if entry["line"] else "无（纯反应）"
        turn = f"｜局面变化：{entry['turn']}" if entry["turn"] else ""
        lines.append(
            f"#{entry['index']} 台词：{line}｜说话人：{entry['speaker'] or '—'}"
            f"｜意图：{entry['intent'] or '—'}｜停顿：{entry['pause']:.1f}s"
            f"｜剪辑时长：{entry['duration']:.2f}s{turn}"
        )
    total = round(sum(entry["duration"] for entry in entries), 2)
    pauses = round(sum(entry["pause"] for entry in entries), 2)
    lines.append(
        f"共 {len(entries)} 个语义 beat，剪辑时长合计 {total:.2f}s，停顿合计 {pauses:.2f}s。"
    )
    return "\n".join(lines)


def director_instruction(beat: dict[str, Any] | None) -> str:
    """direct_beat 的语义 beat 约束行；没有语义 beat 返回空串。"""
    if not beats_of(beat):
        return ""
    return (
        "本拍有语义 beat 表：coverage 每一项都要写 covers（覆盖的语义 beat 编号数组）、"
        "bearer（只能填 说话/停顿/反应/补刀/定格）、headPlan（只能填 锁死/一次位移/只对嘴+剪辑）；"
        "有停顿的 beat 必须指定一个 bearer=停顿 的镜头承担。"
    )


def breakdown_instruction(beat: dict[str, Any] | None, director: dict[str, Any] | None = None) -> str:
    """breakdown_beat 的语义 beat 约束行；没有语义 beat 返回空串。"""
    if not beats_of(beat):
        return ""
    parts = [
        "本拍有语义 beat 表：每镜写 covers（覆盖的语义 beat 编号数组）与 bearer（说话/停顿/反应/补刀/定格），"
        "句数超过镜头承载时就近合并，不能丢 beat；镜头时长优先参考语义 beat 的剪辑时长。"
    ]
    bearer_line = pause_bearer_line(director)
    if bearer_line:
        parts.append(bearer_line)
    return "\n".join(parts)


def scene_fields(beat: dict[str, Any] | None, covers: Any) -> dict[str, Any]:
    """拆镜落盘时写进 scene 的语义 beat 字段。"""
    normalized = normalize_covers(covers, beat)
    if not normalized:
        return {}
    seconds = coverage_seconds(beat, normalized)
    fields: dict[str, Any] = {"semanticBeatIndexes": normalized}
    if seconds > 0:
        fields["semanticSeconds"] = seconds
    return fields

# -*- coding: utf-8 -*-
"""镜头时长：从内容推出来，不是拍脑袋给整数。

一个镜头的秒数由四件事决定，取**最大的那个**：

1. **台词**：这一镜要说的话按语速要多长时间（见 `speech.py`）；
2. **运镜**：起幅景别 → 落幅景别跨了几级、怎么动。航拍俯冲穿棚落到中近景，
   镜头自己就要 4 秒左右；固定机位 0.4 秒；
3. **动作**：这一镜里有几个动作段（抬手、压面包、弹币、转身…），每多一段 +1 秒左右；
4. **特写/读图**：特写、大特写、眼睛/泪痣/铜章、面板、报纸头条——
   看清单个细节要 2–3 秒，读一行字要更久。

为什么要这么算：视频模型单镜**最少 4 秒**。给一个只有"环境很好看"的镜头 4 秒，
等于白扔 4 秒节奏；正确做法是把环境压进首镜的**起幅**（航拍全景 → 擦镜 → 落幅到人物），
让这 4 秒同时承担运镜、转场和信息。这条规则写在 `shot_floor()` 里：
运镜本身就能把镜头"挣"到 4 秒以上，环境不需要单独占一个镜头。
"""

from __future__ import annotations

import math
import re
from typing import Any

SCENE_MIN = 4
SCENE_MAX = 15
# 剪辑窗口再短也要有一帧以上的长度；比它短的窗口按无效处理。
MIN_USE_SECONDS = 0.2

# 景别由远到近：数字越大越近
SHOT_DEPTH = {
    "大远景": 0,
    "远景": 1,
    "全景": 2,
    "中全景": 3,
    "中景": 4,
    "中近景": 5,
    "近景": 6,
    "特写": 7,
    "大特写": 8,
}

# 长词优先：「大远景」不能被当成「远景」，「中近景」不能被当成「近景」
_DEPTH_TOKENS = sorted(SHOT_DEPTH, key=len, reverse=True)

_MOVE_HINTS_BIG = ("航拍", "俯冲", "下降", "上升", "升降", "穿过", "穿透", "擦过", "掠过", "钻过", "俯瞰下压")
_MOVE_HINTS_SMALL = ("推", "拉", "移", "摇", "跟", "升", "降", "滑轨", "摇臂")


def depth_of(text: Any) -> int | None:
    """景别 → 远近档位（0 最远，8 最近）；认不出返回 None。"""
    raw = str(text or "")
    for token in _DEPTH_TOKENS:
        if token in raw:
            return SHOT_DEPTH[token]
    return None


def framing_pair(text: Any) -> tuple[int | None, int | None]:
    """把「大远景转中近景」拆成 (起幅, 落幅)；单景别返回同一个值。"""
    raw = str(text or "").strip()
    if not raw:
        return None, None
    parts = [part for part in re.split(r"(?:转|→|至|到)", raw) if part.strip()]
    if len(parts) >= 2:
        return depth_of(parts[0]), depth_of(parts[-1])
    single = depth_of(raw)
    return single, single


def move_seconds(shot: dict[str, Any] | None) -> float:
    """运镜本身要几秒：景别跨度 + 运动激烈程度。"""
    if not isinstance(shot, dict):
        return 0.4
    start, end = framing_pair(shot.get("shotSize"))
    if start is None or end is None:
        delta = 0
    else:
        delta = abs(end - start)
    base = {0: 0.4, 1: 1.2, 2: 2.0, 3: 2.6, 4: 3.2}.get(min(delta, 4), 3.2)
    text = f"{shot.get('camera') or ''} {shot.get('action') or ''}"
    if any(hint in text for hint in _MOVE_HINTS_BIG):
        base += 1.2
    elif any(hint in text for hint in _MOVE_HINTS_SMALL):
        base += 0.4
    return round(min(SCENE_MAX, base), 2)


def needs_last_frame(shot: dict[str, Any] | None) -> bool:
    """起幅和落幅差得远（大跨度运镜/航拍）时，单靠首帧生成不稳，需要尾帧兜住。"""
    if not isinstance(shot, dict):
        return False
    start, end = framing_pair(shot.get("shotSize"))
    if start is None or end is None:
        return False
    return abs(end - start) >= 3 or move_seconds(shot) >= 3.5


def action_seconds(shot: dict[str, Any] | None) -> float:
    """动作链要几秒：一个动作段 2 秒，每多一段 +1.2 秒（上限 8）。"""
    if not isinstance(shot, dict):
        return 0.0
    body = str(shot.get("action") or "").strip()
    if not body:
        return 0.0
    segments = [part for part in re.split(r"[；;。]", body) if part.strip()]
    count = max(1, min(5, len(segments)))
    return round(min(8.0, 2.0 + 1.2 * (count - 1)), 2)


def insert_seconds(shot: dict[str, Any] | None) -> float:
    """特写/读图要几秒：特写本身、要看的细节、要读的字。"""
    if not isinstance(shot, dict):
        return 0.0
    seconds = 0.0
    _, end = framing_pair(shot.get("shotSize"))
    function = str(shot.get("function") or "")
    has_line = bool(shot.get("dialogue"))
    if end is not None and end >= 6 and (function in {"insert", "reaction"} or not has_line):
        seconds = max(seconds, 2.5)
    if function == "insert":
        seconds = max(seconds, 2.0)
    readable = "".join(str(value) for value in (shot.get("readableText") or []))
    if readable:
        # 读字：起步 1.5 秒 + 每个字符 0.2 秒（封顶 4.5 秒）
        seconds = max(seconds, min(4.5, 1.5 + 0.2 * len(readable)))
    return round(seconds, 2)


def shot_floor(shot: dict[str, Any] | None, speech_seconds: float | None = None) -> dict[str, Any]:
    """这一镜至少需要几秒，以及为什么。

    返回 ``{"speech","move","action","insert","floor","reason","needsLastFrame"}``。
    ``speech_seconds`` 可以直接传进来（调用方已经从台词量过的话更准）。
    """
    from . import speech as speech_layer

    shot = shot if isinstance(shot, dict) else {}
    speech_value = speech_layer.shot_seconds(shot, pad=0.0) if speech_seconds is None else float(speech_seconds)
    move = move_seconds(shot)
    action = action_seconds(shot)
    insert = insert_seconds(shot)
    # 已经用语音先行量过真实时长的镜头，以实测为准（它比估算更硬）
    audio_value = 0.0
    try:
        audio_value = float(shot.get("audioSeconds") or 0)
    except (TypeError, ValueError):
        audio_value = 0.0
    candidates = {
        "speech": speech_value + 0.6 if speech_value else 0.0,
        "audio": audio_value + 0.6 if audio_value else 0.0,
        "move": move + 1.0 if move else 0.0,
        "action": action + 1.0 if action else 0.0,
        "insert": insert + 0.8 if insert else 0.0,
    }
    floor = max(SCENE_MIN, *candidates.values())
    floor = min(SCENE_MAX, int(round(floor)) if abs(floor - round(floor)) < 0.2 else int(floor) + 1)
    driver = max(candidates, key=lambda key: candidates[key])
    reasons = {
        "speech": f"台词 {speech_value:.1f}s",
        "audio": f"实测语音 {audio_value:.1f}s",
        "move": f"运镜 {move:.1f}s",
        "action": f"动作 {action:.1f}s",
        "insert": f"特写/读图 {insert:.1f}s",
    }
    return {
        "speech": round(speech_value, 2),
        "move": move,
        "action": action,
        "insert": insert,
        "floor": floor,
        "driver": driver,
        "reason": reasons[driver],
        "needsLastFrame": needs_last_frame(shot),
    }


def describe(floor_data: dict[str, Any]) -> str:
    """给人看的一行：这镜为什么是 N 秒。"""
    if not isinstance(floor_data, dict) or not floor_data:
        return ""
    return (
        f"{floor_data.get('floor')}s = max(台词 {floor_data.get('speech')}s / "
        f"运镜 {floor_data.get('move')}s / 动作 {floor_data.get('action')}s / "
        f"特写 {floor_data.get('insert')}s)"
    )


def normalize_use_window(
    raw: Any, clip_seconds: float | None = None
) -> dict[str, float] | None:
    """把 ``scene.useWindow`` 规整成 ``{"start", "end"}``；无效返回 None。

    生成时长与剪辑时长是两件事：视频模型最少给 4 秒（Seedance 4–15s），
    但节奏需要 0.4–2.5 秒的镜头。``useWindow`` 记录这一段**在成片里实际播哪一截**，
    合成时按它裁剪，配音/字幕按它推进；没有它时保持旧行为（整段都播）。

    接受 ``{"start": 0.5, "end": 1.9}`` 或 ``[0.5, 1.9]``；给 ``clip_seconds`` 时
    自动夹到素材长度内。NaN/Inf、反向窗口、短于 ``MIN_USE_SECONDS`` 都算无效。
    """
    if isinstance(raw, dict):
        start_raw, end_raw = raw.get("start"), raw.get("end")
    elif isinstance(raw, (list, tuple)) and len(raw) >= 2:
        start_raw, end_raw = raw[0], raw[1]
    else:
        return None
    try:
        start, end = float(start_raw), float(end_raw)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(start) and math.isfinite(end)):
        return None
    total = None
    if clip_seconds is not None:
        try:
            value = float(clip_seconds)
        except (TypeError, ValueError):
            value = 0.0
        if math.isfinite(value) and value > 0:
            total = value
    if total is not None:
        start = max(0.0, min(start, total))
        end = min(end, total)
    else:
        start = max(0.0, start)
    if end - start < MIN_USE_SECONDS:
        return None
    return {"start": round(start, 3), "end": round(end, 3)}


def use_window_seconds(scene: Any, clip_seconds: float | None = None) -> float | None:
    """这一镜按 useWindow 实际播几秒；没有有效窗口返回 None（=整段）。"""
    raw = scene.get("useWindow") if isinstance(scene, dict) else scene
    window = normalize_use_window(raw, clip_seconds)
    if window is None:
        return None
    return round(window["end"] - window["start"], 3)


def describe_use_window(window: Any) -> str:
    """给人看的一行，例如 ``1.4s（0.50→1.90）``。"""
    if not isinstance(window, dict):
        return ""
    try:
        start, end = float(window.get("start")), float(window.get("end"))
    except (TypeError, ValueError):
        return ""
    return f"{end - start:.2f}s（{start:.2f}→{end:.2f}）"

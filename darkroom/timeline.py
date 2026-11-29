"""字幕时间轴：把「按源片段写的字幕」映射到自动裁切后的成片时间。

问题：`edit` 阶段现在按运动曲线自动裁，每段实际用了多少秒事先不知道；
手写的 `{start, end}` 是最终成片时间，窗口一变字幕就漂。

做法：字幕可以写在**源片段时间**里，裁切方案定下来之后再换算：

```json
"subtitles": [
  {"seg": "SEG3", "at": "onset", "text": "星瑕？"},
  {"seg": "SEG2", "at": 0.4, "to": 1.2, "text": "都给我站好"}
]
```

- `at` / `to` 是源片段里的秒数（和 `use` 同一把尺），也可以用 `"onset"` 锚到动作起点；
- 没写 `to` 时按字数估时长（0.22 秒/字，夹在 0.9–4 秒）；
- 落在裁切窗口外的字幕会被丢弃，并写进 `dropped`，不静默消失；
- 旧格式（只有绝对 `start/end`）按新旧总时长比例整体缩放，保留兼容。
"""

from __future__ import annotations

from typing import Any

# 中文口播约 4–5 字/秒；取 0.22 秒/字并在两端夹住。
SECONDS_PER_CHAR = 0.22
MIN_CUE = 0.9
MAX_CUE = 4.0
# 总时长变化小于这个值就不缩放，避免 0.1 秒的取整抖动把字幕推走。
RESCALE_EPSILON = 0.25


def estimate_cue(text: str, start: float, limit: float) -> float:
    """按字数估一个结束时间，不超过 ``limit``。"""
    duration = max(MIN_CUE, min(MAX_CUE, len(str(text or "")) * SECONDS_PER_CHAR))
    return min(limit, start + duration)


def plan_subtitles(
    subtitles: list[dict[str, Any]] | None,
    segments: list[dict[str, Any]],
    *,
    legacy_total: float | None = None,
) -> dict[str, Any]:
    """把字幕映射到裁切后的时间轴。

    ``segments`` 按成片顺序给出：``{id, use: [start, end], onset?}``。
    """
    offsets: dict[str, dict[str, Any]] = {}
    cursor = 0.0
    for segment in segments:
        use = segment.get("use") or [0.0, 0.0]
        try:
            start, end = float(use[0]), float(use[1])
        except (TypeError, ValueError, IndexError):
            start, end = 0.0, 0.0
        length = max(0.0, end - start)
        offsets[str(segment.get("id"))] = {
            "offset": cursor,
            "use": (start, end),
            "length": length,
            "onset": segment.get("onset"),
        }
        cursor += length
    total = cursor

    cues: list[dict[str, Any]] = []
    dropped: list[str] = []
    notes: list[str] = []
    legacy: list[dict[str, Any]] = []

    for index, sub in enumerate(subtitles or []):
        if not isinstance(sub, dict):
            continue
        text = str(sub.get("text") or "").strip()
        seg_id = str(sub.get("seg") or "").strip()
        if not seg_id:
            legacy.append(sub)
            continue
        info = offsets.get(seg_id)
        if info is None:
            dropped.append(f"第 {index + 1} 条：片段 {seg_id} 不在裁切计划里")
            continue
        use_start, use_end = info["use"]
        anchor = sub.get("at", "onset")
        if str(anchor).strip().lower() == "onset":
            at = info.get("onset")
            if at is None:
                at = use_start
                notes.append(f"第 {index + 1} 条：{seg_id} 没量到 onset，落在窗口起点")
        else:
            try:
                at = float(anchor)
            except (TypeError, ValueError):
                dropped.append(f"第 {index + 1} 条：at={anchor!r} 不是数字也不是 onset")
                continue
        at = float(at)
        if at < use_start - 0.01 or at > use_end + 0.01:
            dropped.append(
                f"第 {index + 1} 条：源时间 {at:.2f}s 不在 {seg_id} 的窗口 "
                f"{use_start:.2f}–{use_end:.2f}s 内"
            )
            continue
        start = info["offset"] + max(0.0, at - use_start)
        limit = info["offset"] + info["length"]
        if sub.get("to") is not None:
            try:
                to = float(sub["to"])
            except (TypeError, ValueError):
                to = at
            end = min(limit, info["offset"] + max(0.0, to - use_start))
        else:
            end = estimate_cue(text, start, limit)
        if end <= start:
            end = min(limit, start + MIN_CUE)
        if end <= start:
            dropped.append(f"第 {index + 1} 条：窗口太短，放不下")
            continue
        cues.append(
            {
                "start": round(start, 2),
                "end": round(end, 2),
                "text": text,
                "seg": seg_id,
            }
        )

    scale = 1.0
    if legacy and total > 0:
        old_total = float(legacy_total or 0.0)
        if old_total > 0 and abs(total - old_total) > RESCALE_EPSILON:
            scale = total / old_total
            notes.append(
                f"{len(legacy)} 条旧格式字幕按总时长 {old_total:.2f}s → {total:.2f}s 缩放（×{scale:.3f}）"
            )
        for sub in legacy:
            try:
                start = float(sub.get("start") or 0.0) * scale
                end = float(sub.get("end") or 0.0) * scale
            except (TypeError, ValueError):
                dropped.append("旧格式字幕的时间不是数字")
                continue
            text = str(sub.get("text") or "").strip()
            if end <= start:
                end = start + MIN_CUE
            cues.append(
                {
                    "start": round(max(0.0, start), 2),
                    "end": round(min(max(0.0, end), total) if total else end, 2),
                    "text": text,
                    "seg": "",
                }
            )

    cues.sort(key=lambda cue: (cue["start"], cue["end"]))
    return {
        "cues": cues,
        "dropped": dropped,
        "notes": notes,
        "total": round(total, 2),
        "legacyScale": round(scale, 3),
    }


def scale_cues(cues: list[dict[str, Any]], factor: float) -> list[dict[str, Any]]:
    """拼接后实际时长和计划有零点几秒出入时，整条时间轴等比缩一下。"""
    if factor <= 0 or abs(factor - 1.0) < 0.005:
        return cues
    scaled = []
    for cue in cues:
        start = float(cue.get("start") or 0.0) * factor
        end = float(cue.get("end") or 0.0) * factor
        scaled.append({**cue, "start": round(start, 2), "end": round(end, 2)})
    return scaled

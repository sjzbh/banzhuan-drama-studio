# -*- coding: utf-8 -*-
"""中文台词时长：按语速给镜头定时长。

为什么需要这一层
----------------
拆镜头的第一版是「给一拍一个预算，再把预算分给几个镜头」。预算来自节拍规划，
而节拍规划是模型拍的整数字（20s、15s），跟台词本身没关系——于是 30 个字的
反驳被塞进 4 秒镜头，模型只好改写或砍掉台词（实测就是这么丢的）。

这一层把关系倒过来：**先量台词，再定镜头**。

标定
----
中文自然口播约 4.2–5.0 字/秒（含标点停顿的均值）。短剧里：

- 连珠回击/叫卖/顶嘴：5.3–5.8；
- 压低、气声、低语、慢慢说：3.4–4.0；
- 其余按 4.6。

所以 ``line_seconds("要就要，不要我走人。", "漫不经心")`` ≈ 3.2s，
而 ``line_seconds(30 字的反驳, "语速偏快")`` ≈ 6.5s——这一条就不该进 4 秒镜头。

数字只做**下限**用：镜头再短也不能短到听不完台词；至于要不要给更长（留呼吸、
留动作），由调用方再加 pad。
"""

from __future__ import annotations

import re
from typing import Any, Iterable

# 字/秒
# 标定基准是"人正常说话"：日常对白约 4.8–5.0，当街争执/顶嘴/叫卖能到 6.0。
# 之前的 4.6/5.5 偏慢，实测念出来像广播剧。
CPS_SLOW = 3.9          # 慢慢说、一字一顿
CPS_SLOW_SLIGHT = 4.4   # 稍慢、略慢
CPS_NORMAL = 4.9
CPS_FAST_SLIGHT = 5.5   # 略快、稍快
CPS_FAST = 6.0          # 偏快、连珠、叫卖、当街顶嘴

# 标点停顿（秒）
PAUSE_WEIGHTS = {
    "。": 0.35,
    "！": 0.35,
    "？": 0.35,
    "，": 0.20,
    "、": 0.20,
    "；": 0.25,
    "：": 0.25,
    "…": 0.18,
    "—": 0.20,
}
# 开口前的换气/起势
LEAD_IN = 0.2

_FAST_HINTS = (
    "偏快", "语速快", "加快", "快嘴", "利落", "连珠", "急促", "急急", "抢白", "叫卖",
    "吆喝", "高声", "抬高音量", "放开", "清亮", "往上顶", "一句接一句",
)
_FAST_SLIGHT_HINTS = ("略快", "稍快", "快半拍")
_SLOW_HINTS = (
    "偏慢", "慢慢", "缓慢", "一字一顿", "停顿", "平缓", "喃喃", "收着", "尾音往下", "拉长",
)
_SLOW_SLIGHT_HINTS = ("稍慢", "略慢", "慢半拍")

# 「语速0.94×」「1.1倍」这种显式倍数最准，优先用
_RATE_RE = re.compile(r"(?:语速|速度|语速是)?\s*(\d+(?:\.\d+)?)\s*(?:[×xX*]|倍)")

# 只用来量「说出来的字」：标点、空白、引号都不占发音时间
_NOT_SPOKEN = re.compile(r"[\s，。！？；：、…—―·「」『』“”\"'‘’（）()\[\]【】—\-]")
_PUNCT = re.compile(r"[。！？，、；：…—]")


def cps_for(delivery: Any) -> float:
    """按 delivery 描述挑语速。

    优先级：显式倍数（「语速0.94×」）> 快/慢线索 > 常态。
    两边都有线索时按常态，别乱猜。
    """
    text = str(delivery or "")
    match = _RATE_RE.search(text)
    if match:
        try:
            factor = float(match.group(1))
        except ValueError:
            factor = 1.0
        # 「0.94x」「1.05倍」是相对常态的倍率；离谱值当没写
        if 0.6 <= factor <= 1.6:
            return round(min(CPS_FAST, max(CPS_SLOW, CPS_NORMAL * factor)), 2)
    fast = any(hint in text for hint in _FAST_HINTS)
    fast_slight = any(hint in text for hint in _FAST_SLIGHT_HINTS)
    slow = any(hint in text for hint in _SLOW_HINTS)
    slow_slight = any(hint in text for hint in _SLOW_SLIGHT_HINTS)
    if fast and not slow:
        return CPS_FAST
    if slow and not fast:
        return CPS_SLOW
    if (fast or fast_slight) and (slow or slow_slight):
        return CPS_NORMAL
    if fast_slight:
        return CPS_FAST_SLIGHT
    if slow_slight:
        return CPS_SLOW_SLIGHT
    return CPS_NORMAL


def spoken_chars(line: Any) -> int:
    return len(_NOT_SPOKEN.sub("", str(line or "")))


_FAST_PACE_HINTS = ("争执", "顶嘴", "吵", "连珠", "一句顶一句", "抬高", "叫卖", "吆喝", "高声", "催", "急")


def pause_scale_for(delivery: Any) -> float:
    """语速快的时候，标点停顿也要缩：吵架不会每句都拖半拍。"""
    text = str(delivery or "")
    if any(hint in text for hint in _FAST_PACE_HINTS):
        return 0.55
    cps = cps_for(delivery)
    if cps >= CPS_FAST_SLIGHT:
        return 0.7
    if cps <= CPS_SLOW_SLIGHT:
        return 1.15
    return 1.0


SEGMENT_GAP = 0.12  # 分句之间的自然气口


def _segment_cps(delivery: Any, rate: Any) -> float:
    base = cps_for(delivery)
    try:
        factor = float(rate)
    except (TypeError, ValueError):
        factor = 1.0
    factor = max(0.6, min(1.6, factor))
    return max(CPS_SLOW, min(7.5, base * factor))


def _segment_seconds(text: str, cps: float, pause_scale: float, lead: float) -> float:
    chars = spoken_chars(text)
    if not chars:
        return 0.0
    seconds = chars / max(0.5, cps)
    for mark in _PUNCT.findall(text):
        seconds += PAUSE_WEIGHTS.get(mark, 0.2) * pause_scale
    return seconds + lead


def line_seconds(line: Any, delivery: Any = "", segments: Any = None) -> float:
    """一句台词至少需要多少秒（不含前后留白）。

    有 ``segments``（``[{"text": "两个？", "rate": 1.0}, ...]``）时**按分句分别计时**：
    真人说话不是匀速的——追问慢半拍、吐槽突然加速，整句给一个倍率是平铺的。
    """
    scale = pause_scale_for(delivery)
    segs = [item for item in (segments or []) if isinstance(item, dict) and str(item.get("text") or "").strip()]
    if segs:
        total = 0.0
        for index, seg in enumerate(segs):
            text = str(seg.get("text") or "").strip()
            cps = _segment_cps(delivery, seg.get("rate"))
            total += _segment_seconds(text, cps, scale, LEAD_IN if index == 0 else 0.0)
            if index:
                total += SEGMENT_GAP
        return round(total, 2)
    text = str(line or "").strip()
    if not text:
        return 0.0
    return round(_segment_seconds(text, cps_for(delivery), scale, LEAD_IN), 2)


def segment_durations(line: Any, delivery: Any = "", segments: Any = None) -> list[dict[str, Any]]:
    """每一段需要多少秒（含段间气口），给配音面板和定稿总表用。"""
    segs = [
        item for item in (segments or [])
        if isinstance(item, dict) and str(item.get("text") or "").strip()
    ]
    if not segs:
        text = str(line or "").strip()
        if not text:
            return []
        return [{
            "text": text,
            "rate": 1.0,
            "cps": round(cps_for(delivery), 2),
            "seconds": line_seconds(text, delivery),
        }]
    scale = pause_scale_for(delivery)
    rows: list[dict[str, Any]] = []
    for index, seg in enumerate(segs):
        text = str(seg.get("text") or "").strip()
        try:
            rate = float(seg.get("rate") or 1.0)
        except (TypeError, ValueError):
            rate = 1.0
        cps = _segment_cps(delivery, rate)
        seconds = _segment_seconds(text, cps, scale, LEAD_IN if index == 0 else 0.0)
        if index:
            seconds += SEGMENT_GAP
        rows.append({"text": text, "rate": round(rate, 3), "cps": round(cps, 2), "seconds": round(seconds, 3)})
    return rows


def lines_seconds(lines: Iterable[Any], pad: float = 0.0) -> float:
    """一组台词（同一镜头里连着说）需要多少秒。"""
    total = 0.0
    count = 0
    for item in lines or []:
        if isinstance(item, dict):
            total += line_seconds(
                item.get("line"), item.get("delivery"), item.get("segments")
            )
            count += 1
        elif isinstance(item, str):
            total += line_seconds(item)
            count += 1
    if count > 1:
        # 两条台词之间至少要换气
        total += 0.25 * (count - 1)
    return round(total + pad, 2)


def shot_seconds(item: dict[str, Any] | None, pad: float = 0.5) -> float:
    """一个镜头至少需要多少秒：台词时长 + 表演留白。"""
    if not isinstance(item, dict):
        return 0.0
    return lines_seconds(item.get("dialogue") or [], pad=pad)


def beat_speech_seconds(beat: dict[str, Any]) -> float:
    """一拍里所有要开口的台词总共多少秒（用于反过来定这一拍的预算）。"""
    return lines_seconds(beat.get("dialogue") or [])


def summary(lines: Iterable[Any]) -> dict[str, Any]:
    """给 UI / 日志看的核对表：每句需要几秒、按什么语速。"""
    rows = []
    for item in lines or []:
        if not isinstance(item, dict):
            continue
        text = str(item.get("line") or "")
        delivery = item.get("delivery") or ""
        rows.append(
            {
                "speaker": item.get("speaker") or "",
                "line": text,
                "chars": spoken_chars(text),
                "cps": cps_for(delivery),
                "seconds": line_seconds(text, delivery),
            }
        )
    return {"lines": rows, "total": round(sum(row["seconds"] for row in rows), 2)}

def segment_note(item: dict[str, Any]) -> str:
    """把分句倍率写成人能读的提示词：``「两个？」1.00×；「价格…」1.25×``。"""
    if not isinstance(item, dict):
        return ""
    segs = [seg for seg in (item.get("segments") or []) if isinstance(seg, dict) and str(seg.get("text") or "").strip()]
    if not segs:
        return ""
    parts = []
    for seg in segs:
        text = str(seg.get("text") or "").strip()
        try:
            rate = float(seg.get("rate") or 1.0)
        except (TypeError, ValueError):
            rate = 1.0
        label = "慢半拍" if rate <= 1.02 else ("加快" if rate >= 1.18 else "略快")
        parts.append(f"「{text[:24]}」{rate:.2f}×（{label}）")
    return "语速按分句走：" + "；".join(parts) + "。不是整句匀速，分句之间自然换气，句尾不拖。"
def normalize_segments(line: Any, segments: Any) -> list[dict[str, Any]]:
    """校验模型给的分句：必须能拼回原句，否则整句丢弃。

    切分只能"从原文里切"，不能改字——配音/字幕都以 line 为准，
    分句只用来定节奏。拼不回来说明模型改了字，宁可不分段。
    """
    original = str(line or "")
    cleaned: list[dict[str, Any]] = []
    for item in segments or []:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "")
        if not text.strip():
            continue
        try:
            rate = float(item.get("rate") or 1.0)
        except (TypeError, ValueError):
            rate = 1.0
        cleaned.append({"text": text, "rate": round(max(0.85, min(1.4, rate)), 3)})
    if len(cleaned) < 2:
        return []
    if "".join(segment["text"] for segment in cleaned) != original:
        return []
    # 整体别拖慢：平均倍率低于 1.0 的分段方案不接受（会被语音拖成慢镜头）
    average = sum(segment["rate"] for segment in cleaned) / len(cleaned)
    if average < 0.98:
        return []
    return cleaned
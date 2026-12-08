"""景别 / 特征 LOD：距离越远，允许丢的细节越多。

原则：
- 大全景/远景：只锁轮廓识别特征（发色/发型轮廓、帽子轮廓、服装主色/剪影、体型、显眼徽章）。
  泪痣、眼睛颜色、帽带、针脚等允许丢失，不要硬补，也不因此判错。
- 中景/中近景：锁轮廓 + 脸/眼睛/明显配饰/鞋；针脚、布料磨损可简化。
- 近景/特写：锁全部，包括泪痣、眼睛颜色、帽带、徽章高光、缝补针脚。

角色的 `featureTiers` 显式写三层；没写就按 face/hair/outfit/accessories/appearance 自动分。
"""

from __future__ import annotations

import re
from typing import Any

SCALE_LABELS = {
    "wide": "全景/远景",
    "medium": "中景/中近景",
    "close": "近景/特写",
}

# 顺序有讲究：先匹配长词，避免「中近景」被当成「近景」、「大全景」被当成「全景」。
_SCALE_TOKENS = (
    ("大特写", "close"),
    ("特写", "close"),
    ("中近景", "medium"),
    ("中景", "medium"),
    ("过肩", "medium"),
    ("近景", "close"),
    ("大全景", "wide"),
    ("远景", "wide"),
    ("全景", "wide"),
    ("建立镜头", "wide"),
)

_TIER_KEYS = ("anchor", "medium", "close")


def classify(value: Any) -> str:
    """从 shotSize/title/prompt 里判断景别；未知按 medium，不硬判 wide。"""
    text = str(value or "")
    for token, tier in _SCALE_TOKENS:
        if token in text:
            return tier
    return "medium"


def _clean(value: Any, limit: int = 5) -> list[str]:
    if isinstance(value, str):
        parts = re.split(r"[；;。，,]", value)
    elif isinstance(value, list):
        parts = [str(item) for item in value]
    else:
        return []
    out: list[str] = []
    for part in parts:
        text = str(part).strip("；;。 ，,")
        if text and text not in out:
            out.append(text[:48])
    return out[:limit]


def _from_fields(card: dict[str, Any]) -> dict[str, list[str]]:
    """没有 featureTiers 时，从现有字段粗分三层。"""
    hair = _clean(card.get("hair"))
    outfit = _clean(card.get("outfit") or card.get("outfitTop"))
    accessories = _clean(card.get("accessories"))
    body = _clean(card.get("body"))
    face = _clean(card.get("face"))
    shoes = _clean(card.get("shoes"))
    bottom = _clean(card.get("outfitBottom"))
    appearance = _clean(card.get("appearance"))
    anchor = (hair + outfit + accessories + body)[:5]
    medium = (face + shoes + bottom)[:5]
    close = (appearance + outfit + accessories)[:6]
    # 三层去掉重复；优先级 anchor > medium > close
    seen: set[str] = set()
    tiers: dict[str, list[str]] = {}
    for key, items in (("anchor", anchor), ("medium", medium), ("close", close)):
        keep = []
        for item in items:
            if item not in seen:
                keep.append(item)
                seen.add(item)
        tiers[key] = keep
    return tiers


def tiers_for(card: Any) -> dict[str, list[str]]:
    if not isinstance(card, dict):
        return {"anchor": [], "medium": [], "close": []}
    explicit = card.get("featureTiers")
    if isinstance(explicit, dict):
        data = {key: _clean(explicit.get(key)) for key in _TIER_KEYS}
        if any(data.values()):
            return data
    return _from_fields(card)


def lod_for(card: Any, scale: str) -> dict[str, Any]:
    card = card if isinstance(card, dict) else {}
    tier = scale if scale in SCALE_LABELS else classify(scale)
    tiers = tiers_for(card)
    if tier == "wide":
        must = tiers["anchor"]
        optional = tiers["medium"] + tiers["close"]
    elif tier == "close":
        must = tiers["anchor"] + tiers["medium"] + tiers["close"]
        optional = []
    else:
        must = tiers["anchor"] + tiers["medium"]
        optional = tiers["close"]
    name = str(card.get("name") or "角色").strip() or "角色"
    label = SCALE_LABELS[tier]
    if tier == "wide":
        line = f"景别：{label}。{name}只锁轮廓识别特征；"
        if optional:
            more = "等" if len(optional) > 6 else ""
            line += f"允许丢失：{'、'.join(optional[:6])}{more}；不要硬补，也不要因此判错。"
    elif tier == "medium":
        line = f"景别：{label}。{name}保留轮廓与脸部特征；"
        if optional:
            more = "等" if len(optional) > 6 else ""
            line += f"允许简化：{'、'.join(optional[:6])}{more}。"
    else:
        line = f"景别：{label}。{name}的以上细节必须保留，不要省略。"
    return {
        "scale": tier,
        "label": label,
        "name": name,
        "must": must,
        "optional": optional,
        "text": "；".join(must),
        "line": line,
    }


def prompt_line(card: Any, scale: str) -> str:
    return str(lod_for(card, scale).get("line") or "")


def generic_line(name: str, scale: str) -> str:
    """没有特征分层的配角：至少给一条景别规则，不硬套全景细节。"""
    tier = scale if scale in SCALE_LABELS else classify(scale)
    label = SCALE_LABELS[tier]
    who = str(name or "角色").strip() or "角色"
    if tier == "wide":
        return f"景别：{label}。{who}只锁轮廓识别特征；小细节允许丢失，不要硬补，也不要因此判错。"
    if tier == "close":
        return f"景别：{label}。{who}的细节必须保留，不要省略。"
    return f"景别：{label}。{who}保留轮廓与脸部特征；小细节可简化。"


def character_text(card: Any, scale: str) -> str:
    return str(lod_for(card, scale).get("text") or "")


def checklist(card: Any, scale: str) -> dict[str, list[str]]:
    data = lod_for(card, scale)
    return {"must": list(data["must"]), "optional": list(data["optional"])}

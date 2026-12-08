"""世界文化识别：从原文推断“这个世界的文化基线”，并给场景/招牌提示词加锁。

为什么不是问作者：
- 世界文化应该由原文证据推断：音译名、政体、技术、组织、货币、建筑、服饰、食物、魔法体系。
- 叙述语言是中文，不代表世界是中式；这是最常见的误判。
- 识别结果落成一张卡，场景/招牌/道具提示词自动带锁；作者真要改，改卡即可。

卡的结构（也用于 analysis 的 worldCulture 字段）：
{
  "culture": "western_fantasy_industrial",
  "label": "西幻·魔导工业革命",
  "confidence": 0.92,
  "evidence": ["..."],
  "script": "latin_or_constructed",
  "architecture": "...",
  "signagePolicy": "画面内招牌用拉丁/构造文字或图形；中文只进字幕/台词",
  "forbidden": ["画面内中文长句", "现代黑体", "霓虹字"]
}
"""

from __future__ import annotations

from typing import Any

CULTURE_LABELS = {
    "western_fantasy_industrial": "西幻·魔导工业",
    "eastern_xianxia": "东方仙侠",
    "chinese_historical": "中式古装",
    "modern_urban": "现代都市",
    "cyberpunk": "赛博朋克",
    "mixed": "混合文化",
}

SCRIPT_LABELS = {
    "latin_or_constructed": "拉丁字母或构造文字",
    "latin": "拉丁字母",
    "constructed": "构造文字",
    "chinese": "中文",
    "mixed": "混合文字",
    "none": "无文字/纯图形",
}


def _clean_list(value: Any, limit: int = 8) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    return [str(item).strip()[:120] for item in value if str(item).strip()][:limit]


def _clean_landmarks(value: Any) -> list[dict[str, str]]:
    if not isinstance(value, list):
        return []
    items: list[dict[str, str]] = []
    for item in value:
        if isinstance(item, str):
            name, lock = item.strip()[:60], ""
        elif isinstance(item, dict):
            name = str(item.get("name") or "").strip()[:60]
            lock = str(item.get("lock") or item.get("description") or "").strip()[:300]
        else:
            continue
        if name or lock:
            items.append({"name": name, "lock": lock})
    return items[:6]


def normalize(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict) or not raw:
        return {}
    signage = raw.get("signage") if isinstance(raw.get("signage"), dict) else {}
    culture = str(raw.get("culture") or "").strip()
    label = str(raw.get("label") or CULTURE_LABELS.get(culture) or culture).strip()
    try:
        confidence = float(raw.get("confidence") or 0)
    except (TypeError, ValueError):
        confidence = 0.0
    return {
        "culture": culture,
        "label": label[:60],
        "confidence": max(0.0, min(1.0, confidence)),
        "evidence": _clean_list(raw.get("evidence")),
        "script": str(raw.get("script") or "").strip(),
        "architecture": str(raw.get("architecture") or "").strip()[:300],
        "signagePolicy": str(
            raw.get("signagePolicy") or signage.get("policy") or ""
        ).strip()[:300],
        "forbidden": _clean_list(raw.get("forbidden")),
        "landmarks": _clean_landmarks(raw.get("landmarks")),
        "notes": str(raw.get("notes") or "").strip()[:300],
    }


def lock_line(card: Any, *, limit: int = 160) -> str:
    """给场景/招牌提示词用的短锁；没有卡就返回空字符串。"""
    data = normalize(card)
    if not data:
        return ""
    parts = [f"世界文化：{data['label'] or data['culture']}"]
    script = SCRIPT_LABELS.get(data["script"], data["script"])
    policy = data["signagePolicy"]
    if script:
        if policy and "中文" in policy and ("字幕" in policy or "台词" in policy):
            parts.append(f"画面内用{script}或图形；中文只进字幕/台词")
        else:
            parts.append(f"画面内文字：{script}")
    if policy and not any("中文只进" in part for part in parts):
        parts.append(policy[:90])
    if data["forbidden"]:
        parts.append("不要：" + "、".join(data["forbidden"][:3]))
    text = "；".join(part.strip("；;。 ") for part in parts if part.strip())
    return text[:limit]


def landmark_lock_line(card: Any, *, limit: int = 280) -> str:
    """地标锁：锁住同一座塔/同一片园区的形状，防止每张场景图重新发明。"""
    data = normalize(card)
    parts = [
        f"{item['name']}：{item['lock']}"
        for item in data.get("landmarks", [])
        if item.get("lock")
    ]
    if not parts:
        return ""
    return ("地标锁：" + "；".join(parts))[:limit]


def evidence_text(card: Any, limit: int = 5) -> str:
    data = normalize(card)
    return "；".join(data["evidence"][:limit])


DETECT_SYSTEM = """你是改编流水线的「世界文化识别器」。只从小说原文推断世界文化基线，不反问作者、不替作者做审美选择。
注意：叙述语言是中文，不代表世界文化是中式。判断依据优先看：音译人名/地名、政体/组织、技术、货币、建筑、服饰、食物、魔法体系。
只输出 JSON，不要 Markdown 代码块，不要解释。"""

DETECT_USER = """判断下面这部小说的世界文化基线，并给出招牌/实景文字策略。输出 JSON：
{
  "culture": "western_fantasy_industrial | eastern_xianxia | chinese_historical | modern_urban | cyberpunk | mixed",
  "label": "一句话中文标签",
  "confidence": 0.0,
  "evidence": ["原文依据 1", "原文依据 2"],
  "script": "latin_or_constructed | chinese | mixed | none",
  "architecture": "一句话建筑基线",
  "signagePolicy": "画面内招牌/文字策略；中文只进哪里",
  "forbidden": ["画面内中文长句", "现代黑体", "霓虹字"],
  "notes": "给后续场景/招牌/道具提示词的简短锁"
}

【小说原文】
{text}
"""


def detect(text: str, config: Any, *, model: str = "deepseek-chat") -> dict[str, Any]:
    """分析层没返回 worldCulture 时的自动兜底；只调文本模型。"""
    from .providers import DeepSeekClient

    source = str(text or "").strip()
    if not source:
        return {}
    client = DeepSeekClient(config)
    raw = client.chat_json(
        [
            {"role": "system", "content": DETECT_SYSTEM},
            {"role": "user", "content": DETECT_USER.replace("{text}", source)},
        ],
        model=model,
        temperature=0.1,
        max_tokens=4000,
    )
    return normalize(raw)

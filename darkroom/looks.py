"""Concise, image-first character look fields.

The character card is a consistency anchor, not prose.  Image models follow a
short description of *visible* traits much more reliably than a paragraph of
plot, mood and metaphor.  The four fields below are the only things that should
reach a character-sheet prompt:

    face   脸型/五官/肤色/年龄感
    hair   发色/长度/发型
    body   身高/体型/体态
    outfit 常态固定服装与配饰

Everything else (personality, backstory, relationship, current situation) is
for the shot language and the human reader, never for the portrait prompt.
"""

from __future__ import annotations

import re
from typing import Any

from .styles import strip_style_words


def _clean(value: Any) -> str:
    return strip_style_words(str(value or "")).strip().strip("，,。；; ")


# A face field must only describe the head.  These markers are deliberately
# narrow: "脸颊清瘦" stays on the face, while "身形清瘦" moves to the body.
_BODY_MARKERS = (
    "身高", "体重", "体型", "体态", "身材", "三围", "肩宽", "肩膀", "肩背",
    "胸围", "罩杯", "胸部", "腰围", "腰身", "腰肢", "胯", "臀", "腿长",
    "大腿", "小腿", "手臂", "胳膊", "手指", "脚", "足", "比例",
    "高挑", "矮小", "魁梧", "壮硕", "单薄", "清瘦", "纤瘦", "纤细",
    "丰满", "微胖", "偏瘦", "偏胖", "匀称", "瘦", "胖",
    "cm", "厘米", "公斤", "kg",
)
_FACE_MARKERS = (
    "脸", "面", "眉", "眼", "鼻", "唇", "嘴", "皮肤", "肤色", "五官",
    "下巴", "下颌", "颧骨", "额头", "耳朵", "耳垂", "瞳", "牙",
)
# These are identity/age clauses, not a body description.  "少年体型" must
# stay on the face side of the prompt so the age guard still sees it.
_IDENTITY_MARKERS = (
    "少年", "少女", "儿童", "青年", "中年", "老年", "成年", "男性", "女性",
    "男孩", "女孩", "萝莉", "正太",
)


def _split_clauses(text: Any) -> list[str]:
    return [
        phrase.strip()
        for phrase in re.split(r"[，,；;。]", str(text or ""))
        if phrase.strip()
    ]


def normalize_face_body(face: Any, body: Any = "") -> tuple[str, str]:
    """Keep torso/height clauses out of the face field.

    LLM decomposition and old free-text cards both tend to append "身高 178、
    身材瘦" to the face description.  That sentence then sits before the first
    period in a character prompt, so the image model reads it as a facial
    feature.  Move clauses that contain a body marker (and no head/identity
    marker) into the body field, preserving order and avoiding duplicates.
    """
    face_parts: list[str] = []
    body_parts: list[str] = []
    for phrase in _split_clauses(face):
        is_body = any(marker in phrase for marker in _BODY_MARKERS)
        is_face = any(marker in phrase for marker in _FACE_MARKERS)
        is_identity = any(marker in phrase for marker in _IDENTITY_MARKERS)
        (body_parts if is_body and not is_face and not is_identity else face_parts).append(phrase)
    for phrase in _split_clauses(body):
        if phrase not in body_parts and phrase not in face_parts:
            body_parts.append(phrase)
    return "，".join(face_parts), "，".join(body_parts)


def look_parts(source: Any) -> dict[str, str]:
    """Read the modular look fields from a Character or a plain dict."""
    if isinstance(source, dict):
        get = source.get
    else:
        get = lambda key, default="": getattr(source, key, default)  # noqa: E731
    return {
        "face": _clean(get("face", "")),
        "hair": _clean(get("hair", "")),
        "body": _clean(get("body", "")),
        "outfit": _clean(get("outfit", "")),
        "outfit_top": _clean(get("outfit_top", "")),
        "outfit_bottom": _clean(get("outfit_bottom", "")),
        "socks": _clean(get("socks", "")),
        "shoes": _clean(get("shoes", "")),
        "accessories": _clean(get("accessories", "")),
    }


def compose_outfit(
    outfit: Any = "",
    outfit_top: Any = "",
    outfit_bottom: Any = "",
    socks: Any = "",
    shoes: Any = "",
    accessories: Any = "",
) -> str:
    """Join the wardrobe sub-parts; fall back to a legacy whole-outfit string."""
    parts = [
        _clean(outfit_top),
        _clean(outfit_bottom),
        _clean(socks),
        _clean(shoes),
        _clean(accessories),
    ]
    composed = "，".join(part for part in parts if part)
    return composed or _clean(outfit)


def compose_look(
    face: Any = "",
    hair: Any = "",
    body: Any = "",
    outfit: Any = "",
    outfit_top: Any = "",
    outfit_bottom: Any = "",
    socks: Any = "",
    shoes: Any = "",
    accessories: Any = "",
) -> str:
    """Compose the exact order that worked: hair, outfit, face. body.

    Example: ``黑色短发，浅色短袖衬衫、深色休闲长裤、旧帆布鞋，清秀。身高178cm``
    """
    face = _clean(face)
    hair = _clean(hair)
    body = _clean(body)
    face, body = normalize_face_body(face, body)
    outfit_text = compose_outfit(
        outfit, outfit_top, outfit_bottom, socks, shoes, accessories
    )
    # A card with only an outfit is incomplete; do not turn the wardrobe into
    # the whole appearance for legacy cards.
    if not (face or hair or body):
        return ""
    head = "，".join(part for part in (hair, outfit_text, face) if part)
    if body:
        return f"{head}。{body}" if head else body
    return head


_NON_VISUAL_MARKERS = (
    "不显眼",
    "扔进人群",
    "丢进人群",
    "普通",
    "被绑后",
    "被绑架后",
    "衣着略显凌乱",
    "略显凌乱",
    "刚高中毕业",
    "从小一起长大",
    "吐槽",
    "内心戏",
    "表面怂",
    "遇到危机",
)


def _legacy_visual(text: str) -> str:
    """Drop situation/evaluation clauses from an old prose appearance."""
    kept: list[str] = []
    for phrase in re.split(r"[，,；;。]", str(text or "")):
        phrase = phrase.strip()
        if not phrase:
            continue
        # "清秀但丢进人群不显眼" keeps "清秀", drops the evaluation tail.
        chunks = re.split(r"(?:但是|但|不过|只是|而且|并且)", phrase)
        visual = "".join(
            chunk.strip()
            for chunk in chunks
            if chunk.strip() and not any(marker in chunk for marker in _NON_VISUAL_MARKERS)
        ).strip()
        if visual:
            kept.append(visual)
    return "，".join(kept)


def look_text(source: Any) -> str:
    """Short image-facing description, with legacy ``appearance`` fallback."""
    parts = look_parts(source)
    composed = compose_look(**parts)
    if composed:
        return composed
    if isinstance(source, dict):
        legacy = str(source.get("appearance") or "")
        outfit = str(source.get("outfit") or "")
    else:
        legacy = str(getattr(source, "appearance", "") or "")
        outfit = str(getattr(source, "outfit", "") or "")
    legacy = _legacy_visual(_clean(legacy))
    outfit = _legacy_visual(_clean(outfit))
    if outfit and outfit not in legacy:
        legacy = f"{legacy}，{outfit}" if legacy else outfit
    return legacy


def face_hair_body_text(source: Any) -> str:
    """Identity part of the look, without wardrobe.

    Used by wardrobe variants: the old outfit must not be locked into the new
    look.  Legacy cards fall back to their prose appearance (also without the
    current outfit).
    """
    parts = look_parts(source)
    core = compose_look(parts["face"], parts["hair"], parts["body"], "")
    if core:
        return core
    if isinstance(source, dict):
        legacy = str(source.get("appearance") or "")
    else:
        legacy = str(getattr(source, "appearance", "") or "")
    return _legacy_visual(_clean(legacy))

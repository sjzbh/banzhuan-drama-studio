"""Scene wardrobe: turn a story situation into visible, image-ready looks.

Most web-novel chapters never say what anyone wears.  The character card still
needs a wardrobe for image generation, and a shot often needs a *specific* look:
just out of the bath, half asleep, caught in the rain, at a wedding, after a
fight.  This module designs that look from the situation, in the same short,
concrete, image-facing language the rest of the pipeline uses.

Every scene carries 2–3 wardrobe options per gender/age branch (three pajama
sets, three daily outfits, three ways out of the bath), so the same situation
can be dressed differently for different characters.

It is deliberately rule-based and offline:

* designing a look is free and instant (no provider call, no key);
* the scene table is data (``wardrobe_data.py``), editable without touching
  this logic;
* the result is a *draft* for the wardrobe-variant form, never written into
  the base outfit of the character card (identity must stay stable).

Visible-trait discipline follows ``looks.py``: only what the camera can see —
garment, hair, hair accessory, and a one-line physical state.  No mood, no
backstory, no plot commentary.
"""

from __future__ import annotations

import re
from typing import Any

from .wardrobe_data import SCENE_BY_KEY, SCENES

ERAS: list[dict[str, str]] = [
    {"key": "auto", "label": "跟随角色"},
    {"key": "modern", "label": "现代"},
    {"key": "classical", "label": "古风"},
    {"key": "republic", "label": "民国"},
    {"key": "scifi", "label": "未来科幻"},
]
ERA_LABELS = {item["key"]: item["label"] for item in ERAS}
_ERA_SHORT = {"modern": "", "classical": "古风", "republic": "民国", "scifi": "未来"}

_GENDER_FEMALE = (
    "女",
    "少女",
    "女生",
    "女孩",
    "女性",
    "女人",
    "妈妈",
    "母亲",
    "姐姐",
    "妹妹",
    "姑娘",
    "女子",
    "女侠",
    "公主",
    "皇后",
    "妃",
    "娘娘",
    "丫鬟",
    "婢",
    "孤女",
    "寡妇",
    "婆婆",
    "奶奶",
    "姑娘家",
    "女主",
    "师娘",
    "小姐",
)
_GENDER_MALE = (
    "男",
    "少年",
    "男生",
    "男孩",
    "男性",
    "男人",
    "爸爸",
    "父亲",
    "哥哥",
    "弟弟",
    "公子",
    "少爷",
    "皇帝",
    "王爷",
    "太子",
    "殿下",
    "将军",
    "剑客",
    "书生",
    "男主",
    "师父",
    "老爷",
    "老丈",
    "爷爷",
    "大叔",
    "少年郎",
)
_CHILD_HINTS = ("儿童", "孩童", "小孩", "幼童", "小童", "童子", "稚儿", "娃娃")
_LONG_HAIR_HINTS = ("长发", "及腰", "披肩", "长辫", "马尾", "垂到", "垂至", "盘发", "发髻", "发簪", "半扎")
_SHORT_HAIR_HINTS = ("短发", "寸头", "板寸", "齐耳", "剃", "利落短发", "小撮")

_CLASSICAL_HINTS = (
    "古",
    "江湖",
    "门派",
    "宗门",
    "仙",
    "剑",
    "刀",
    "朝",
    "朝代",
    "皇后",
    "王爷",
    "太子",
    "殿下",
    "丫鬟",
    "书生",
    "剑客",
    "汉服",
    "长袍",
    "中衣",
    "袄裙",
    "马面裙",
    "将军",
    "宫女",
    "太监",
    "科举",
    "客栈",
    "老爷",
    "娘子",
    "公子",
    "县衙",
    "武林",
    "镖局",
    "宫",
    "侯",
)
_REPUBLIC_HINTS = ("民国", "上海滩", "旗袍", "洋装", "租界", "留洋", "洋服", "中山装", "老上海", "学生装")
_SCIFI_HINTS = ("星舰", "机甲", "赛博", "未来", "太空", "全息", "义体", "星港", "星际", "舱")

_ERA_TIP = {
    "modern": "",
    "classical": "可以把现代单品换成同义古装：衬衫→交领上襦、长裤→长裙或劲装、运动鞋→布靴。",
    "republic": "可以把现代单品换成同义民国装：衬衫→旗袍或洋装、外套→呢子大衣、皮鞋→系带皮鞋。",
    "scifi": "可以把现代单品换成未来材质：哑光合成面料、磁扣、机能束带。",
}


# ---------------------------------------------------------------------------
# detection helpers
# ---------------------------------------------------------------------------


def _text_of(card: Any) -> str:
    """All free text that can carry era / gender / age hints."""
    if isinstance(card, dict):
        get = card.get
    else:
        get = lambda key, default="": getattr(card, key, default)  # noqa: E731
    fields = (
        "name",
        "one_liner",
        "appearance",
        "face",
        "hair",
        "body",
        "outfit",
        "outfit_top",
        "outfit_bottom",
        "accessories",
        "personality",
        "background",
        "notes",
    )
    parts = [str(get(field, "") or "") for field in fields]
    people = get("people", None) or []
    tags = get("tags", None) or []
    parts.extend(str(item) for item in people)
    parts.extend(str(item) for item in tags)
    return " ".join(part for part in parts if part)


def _hits(text: str, hints: tuple[str, ...]) -> int:
    return sum(1 for hint in hints if hint and hint in text)


def detect_era(card: Any) -> str:
    """Best-effort era of the card; ``modern`` is the default."""
    text = _text_of(card)
    scores = {
        "classical": _hits(text, _CLASSICAL_HINTS),
        "republic": _hits(text, _REPUBLIC_HINTS),
        "scifi": _hits(text, _SCIFI_HINTS),
    }
    best = max(scores, key=lambda key: scores[key])
    if scores[best] <= 0:
        return "modern"
    if best == "classical" and scores["classical"] < 2 and _hits(text, ("现代", "手机", "车", "学校", "公司")):
        return "modern"
    return best


def detect_gender(card: Any) -> str:
    """``female`` / ``male`` / ``neutral`` — from words the card already has."""
    text = _text_of(card)
    female = _hits(text, _GENDER_FEMALE)
    male = _hits(text, _GENDER_MALE)
    if female and not male:
        return "female"
    if male and not female:
        return "male"
    if female == male and female == 0:
        return "neutral"
    # Both sides matched: a female-specific word usually wins on cards that
    # say "少女" while a male word is incidental ("她哥哥").
    return "female" if female >= male else "male"


def is_child(card: Any) -> bool:
    text = _text_of(card)
    if _hits(text, _CHILD_HINTS):
        return True
    return bool(re.search(r"(?:[6-9]|1[0-2])\s*岁", text))


def hair_length(card: Any) -> str:
    """``long`` / ``short`` / ``unknown`` from the base hair field only."""
    if isinstance(card, dict):
        text = str(card.get("hair") or "")
    else:
        text = str(getattr(card, "hair", "") or "")
    if not text:
        return "unknown"
    if _hits(text, _SHORT_HAIR_HINTS):
        return "short"
    if _hits(text, _LONG_HAIR_HINTS):
        return "long"
    return "unknown"


def match_scene(scene_key: str = "", scene_text: str = "") -> tuple[dict[str, Any] | None, str]:
    """Resolve a scene from a key or from free text.

    Returns ``(scene, matched_by)``; ``matched_by`` is a short human sentence
    for the UI.  Longest trigger wins so "洗完澡" beats "洗".
    """
    key = str(scene_key or "").strip()
    if key and key in SCENE_BY_KEY:
        return SCENE_BY_KEY[key], "指定场景"
    text = str(scene_text or "").strip()
    if not text:
        return None, ""
    best_scene: dict[str, Any] | None = None
    best_trigger = ""
    for scene in SCENES:
        for trigger in scene["triggers"]:
            if trigger and trigger in text and len(trigger) > len(best_trigger):
                best_scene = scene
                best_trigger = trigger
    if best_scene:
        return best_scene, f"关键词「{best_trigger}」"
    return None, ""


def _pick_era_parts(scene: dict[str, Any], era: str) -> tuple[dict[str, Any], str]:
    """Pick the era block that exists; fall back to modern with a note."""
    if era in ("modern", "classical", "republic", "scifi"):
        block = scene.get(era) or {}
        if block:
            return block, era
    return scene.get("modern") or {}, "modern"


def _pick_gender_parts(block: dict[str, Any], gender: str) -> tuple[list[dict[str, str]], str]:
    """Pick the option list for a gender branch."""
    if gender in block and block[gender]:
        return list(block[gender]), gender
    if block.get("neutral"):
        return list(block["neutral"]), "neutral"
    # An unlabelled card: the scene has no neutral part, so fall back to the
    # male wording (trousers / shirt structure reads fine on most characters)
    # and say so in the note instead of silently gendering the draft.
    if block.get("male"):
        return list(block["male"]), "male"
    if block.get("female"):
        return list(block["female"]), "female"
    return [], "neutral"


def _pick_hair(part: dict[str, str], length: str) -> str:
    if length == "short":
        return str(part.get("hairShort") or part.get("hair") or "")
    if length == "long":
        return str(part.get("hairLong") or part.get("hair") or "")
    return str(part.get("hair") or "")


def _clean(text: Any) -> str:
    value = str(text or "").strip().strip("，,。；; ")
    return value


def _look_name(scene: dict[str, Any], era: str) -> str:
    short = str(scene.get("label") or "").split(" · ")[0]
    prefix = _ERA_SHORT.get(era, "")
    return f"{prefix}{short}" if prefix else short


def scene_catalog() -> dict[str, Any]:
    """Scene list + era options for the UI."""
    return {
        "scenes": [
            {
                "key": item["key"],
                "label": item["label"],
                "group": item["group"],
                "triggers": list(item["triggers"]),
                "eras": [
                    era
                    for era in ("modern", "classical", "republic", "scifi")
                    if item.get(era)
                ],
                "optionCount": max(
                    (len(parts) for era_block in item.values() if isinstance(era_block, dict) for parts in era_block.values() if isinstance(parts, list)),
                    default=0,
                ),
            }
            for item in SCENES
        ],
        "eras": ERAS,
    }


def design_look(
    card: Any,
    scene_key: str = "",
    scene_text: str = "",
    era: str = "",
    option: int = 0,
) -> dict[str, Any]:
    """Design one scene look for a character card (or a plain dict).

    ``option`` selects among the scene's 2–3 looks; out-of-range values fall
    back to the first.  The return value is a form draft: ``lookName`` /
    ``outfit`` / ``hair`` / ``accessories`` feed the wardrobe-variant form,
    ``options`` is the whole list so the UI can switch without another call,
    ``state`` is a one-line physical note for the shot, ``note`` explains the
    choice.
    """
    requested_era = str(era or "").strip()
    if requested_era and requested_era not in ERA_LABELS:
        raise ValueError("未知时代，用 modern / classical / republic / scifi 之一")
    era_key = detect_era(card) if requested_era in ("", "auto") else requested_era
    gender = detect_gender(card)
    child = is_child(card)
    length = hair_length(card)

    scene, matched_by = match_scene(scene_key, scene_text)
    notes: list[str] = []
    if not scene:
        scene = SCENE_BY_KEY["base"]
        if str(scene_text or "").strip():
            notes.append(f"没认出「{scene_text.strip()[:24]}」是哪个场景，先按日常装给一版")
        matched_by = "未匹配 · 回退日常"

    block, used_era = _pick_era_parts(scene, era_key)
    if used_era != era_key:
        tip = _ERA_TIP.get(era_key, "")
        notes.append(f"这个场景还没有{ERA_LABELS.get(era_key, era_key)}版，先按现代装给" + (f"；{tip}" if tip else ""))

    part_list: list[dict[str, str]] = []
    used_gender = ""
    if child and block.get("child"):
        part_list, used_gender = list(block["child"]), "child"
    if not part_list:
        part_list, used_gender = _pick_gender_parts(block, gender)
    if not part_list:
        base_block, _ = _pick_era_parts(SCENE_BY_KEY["base"], era_key)
        part_list, used_gender = _pick_gender_parts(base_block, gender)
        notes.append("这个场景对当前角色类型没有专门设定，回退到日常装")
    elif not child and gender == "neutral":
        if used_gender == "neutral":
            notes.append("人物卡没有写明性别，先用中性写法；可以换成更贴角色的版本")
        else:
            notes.append("人物卡没有写明性别，先按偏中性的男装给；可以换成更贴角色的版本")

    if scene.get("note"):
        notes.append(str(scene["note"]))
    if child:
        notes.append("角色是儿童：浴巾、泳装等场景只写包裹和衣着，不写身体细节")
        if used_gender != "child":
            notes.append("这个场景没有专门的儿童部件，按同款成装给，注意尺码与构图")

    options: list[dict[str, Any]] = []
    for index, part in enumerate(part_list[:6]):
        outfit = _clean(part.get("outfit"))
        hair = _clean(_pick_hair(part, length))
        accessories = _clean(part.get("accessories"))
        state = _clean(part.get("state"))
        options.append(
            {
                "index": index,
                "label": str(part.get("label") or f"造型 {index + 1}"),
                "outfit": outfit,
                "hair": hair,
                "accessories": accessories,
                "state": state,
                "promptLine": "；".join(item for item in (outfit, hair, accessories) if item),
            }
        )
    if not options:
        options = [{"index": 0, "label": "空", "outfit": "", "hair": "", "accessories": "", "state": "", "promptLine": ""}]
    try:
        chosen_index = int(option)
    except (TypeError, ValueError):
        chosen_index = 0
    chosen = options[chosen_index] if 0 <= chosen_index < len(options) else options[0]

    clean_notes = list(
        dict.fromkeys(note.strip().rstrip("；;。") for note in notes if note.strip())
    )

    design = {
        "sceneKey": scene["key"],
        "sceneLabel": scene["label"],
        "sceneGroup": scene["group"],
        "matchedBy": matched_by,
        "era": used_era,
        "requestedEra": era_key,
        "eraLabel": ERA_LABELS.get(used_era, used_era),
        "requestedEraLabel": ERA_LABELS.get(era_key, era_key),
        "gender": gender,
        "genderLabel": {"female": "女", "male": "男", "neutral": "未标注"}.get(gender, "未标注"),
        "usedGender": used_gender,
        "hairLabel": {"long": "长发", "short": "短发", "unknown": "未标注"}.get(length, "未标注"),
        "child": child,
        "hairLength": length,
        "lookName": _look_name(scene, used_era),
        "optionIndex": chosen["index"],
        "optionLabel": chosen["label"],
        "optionCount": len(options),
        "options": options,
        "outfit": chosen["outfit"],
        "hair": chosen["hair"],
        "accessories": chosen["accessories"],
        "state": chosen["state"],
        "promptLine": chosen["promptLine"],
        "notes": clean_notes,
        "note": "；".join(clean_notes),
    }
    return design

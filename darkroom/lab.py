"""Parameter lab for face / hair / outfit studies.

The lab is deliberately text-first: every slider maps to a short, inspectable
prompt fragment, so a generated character card can be reproduced from the
saved parameter values.  It does not invent a new identity; it clones the
base card's story fields and replaces only the visible look.
"""

from __future__ import annotations

import json
from typing import Any

from .looks import compose_look, normalize_face_body
from .store import Character
from .styles import strip_style_words


def _levels(*pairs: tuple[int, str, str]) -> list[dict[str, Any]]:
    return [{"value": value, "label": label, "prompt": prompt} for value, label, prompt in pairs]


PARAMETER_GROUPS: list[dict[str, Any]] = [
    {
        "key": "identity",
        "label": "身份 / IDENTITY",
        "params": [
            {
                "key": "ageStage",
                "label": "年龄阶段",
                "levels": _levels(
                    (0, "跟随卡片", ""),
                    (1, "儿童", "儿童体型与面部比例，8–12 岁"),
                    (2, "少年", "少年体型，13–17 岁"),
                    (3, "青年", "青年，18–25 岁"),
                    (4, "中年", "中年，35–50 岁，面部有成熟纹路"),
                    (5, "老年", "老年，60 岁以上，皱纹、皮肤松弛、白发"),
                ),
            },
            {
                "key": "gender",
                "label": "性别",
                "levels": _levels(
                    (0, "跟随卡片", ""),
                    (1, "男", "男性，男性面部与身体结构"),
                    (2, "女", "女性，女性面部与身体结构"),
                ),
            },
        ],
    },
    {
        "key": "face",
        "label": "脸模 / FACE",
        "params": [
            {
                "key": "expression",
                "label": "表情",
                "levels": _levels(
                    (1, "平静", "表情平静，嘴角自然不笑"),
                    (2, "浅笑", "嘴角微微上扬，浅笑"),
                    (3, "冷淡", "表情冷淡，嘴唇放松"),
                    (4, "惊讶", "轻微惊讶，眼睛睁大"),
                ),
            },
            {
                "key": "faceAngle",
                "label": "脸朝向",
                "levels": _levels(
                    (1, "正面", "正面，头部正对镜头"),
                    (2, "四分之三", "四分之三侧脸"),
                    (3, "微侧", "头部微侧，眼睛看镜头"),
                ),
            },
            {
                "key": "faceWidth",
                "label": "脸宽",
                "levels": _levels(
                    (1, "窄", "脸型偏窄"),
                    (2, "标准", "标准脸宽"),
                    (3, "宽", "脸型偏宽"),
                ),
            },
            {
                "key": "faceLength",
                "label": "脸长",
                "levels": _levels(
                    (1, "短", "脸长偏短"),
                    (2, "标准", "标准脸长"),
                    (3, "长", "长脸，面部比例偏长"),
                ),
            },
            {
                "key": "jaw",
                "label": "下颌",
                "levels": _levels(
                    (1, "尖", "下颌收窄，下巴偏尖"),
                    (2, "柔和", "下颌线柔和"),
                    (3, "方", "下颌略方，轮廓清晰"),
                ),
            },
            {
                "key": "cheek",
                "label": "脸颊",
                "levels": _levels(
                    (1, "清瘦", "脸颊清瘦，面部脂肪少"),
                    (2, "自然", "脸颊自然"),
                    (3, "微圆", "脸颊微圆，软组织饱满"),
                ),
            },
            {
                "key": "browThickness",
                "label": "眉毛粗细",
                "levels": _levels(
                    (1, "细", "眉毛纤细"),
                    (2, "自然", "眉毛自然粗细"),
                    (3, "粗", "眉毛略粗"),
                ),
            },
            {
                "key": "browShape",
                "label": "眉形",
                "levels": _levels(
                    (1, "平直", "眉形平直"),
                    (2, "微挑", "眉尾微挑"),
                    (3, "弯", "弯眉，弧度柔和"),
                ),
            },
            {
                "key": "eyeSize",
                "label": "眼睛大小",
                "levels": _levels(
                    (1, "小", "眼睛偏小"),
                    (2, "标准", "眼睛大小标准"),
                    (3, "大", "眼睛偏大，眼裂仍偏长"),
                ),
            },
            {
                "key": "eyeShape",
                "label": "眼型",
                "levels": _levels(
                    (1, "杏眼", "杏眼，眼尾微长"),
                    (2, "圆眼", "圆眼，虹膜露出多"),
                    (3, "丹凤眼", "丹凤眼，眼尾上挑"),
                ),
            },
            {
                "key": "eyeColor",
                "label": "瞳色",
                "levels": _levels(
                    (1, "深棕", "深棕色虹膜"),
                    (2, "黑", "黑色虹膜"),
                    (3, "琥珀", "琥珀色虹膜"),
                    (4, "灰蓝", "灰蓝色虹膜"),
                ),
            },
            {
                "key": "noseBridge",
                "label": "鼻梁",
                "levels": _levels(
                    (1, "低", "鼻梁偏低"),
                    (2, "中", "鼻梁高度适中"),
                    (3, "高", "鼻梁高挺"),
                ),
            },
            {
                "key": "noseTip",
                "label": "鼻头",
                "levels": _levels(
                    (1, "小巧", "鼻头小巧"),
                    (2, "圆润", "鼻头圆润"),
                    (3, "微尖", "鼻头微尖"),
                ),
            },
            {
                "key": "lipFullness",
                "label": "唇形",
                "levels": _levels(
                    (1, "薄", "薄唇"),
                    (2, "标准", "唇形适中"),
                    (3, "饱满", "唇形饱满"),
                ),
            },
            {
                "key": "lipColor",
                "label": "唇色",
                "levels": _levels(
                    (1, "裸粉", "裸粉色唇"),
                    (2, "豆沙", "豆沙色唇"),
                    (3, "红", "红色唇"),
                ),
            },
            {
                "key": "skinTone",
                "label": "肤色",
                "levels": _levels(
                    (1, "冷白", "冷白皮"),
                    (2, "自然白", "自然白皮"),
                    (3, "暖白", "暖白皮"),
                ),
            },
            {
                "key": "blush",
                "label": "腮红",
                "levels": _levels(
                    (1, "无", "几乎无腮红"),
                    (2, "淡", "淡腮红"),
                    (3, "明显", "明显腮红"),
                ),
            },
        ],
    },
    {
        "key": "hair",
        "label": "发型 / HAIR",
        "params": [
            {
                "key": "hairColor",
                "label": "发色",
                "levels": _levels(
                    (1, "黑", "黑色头发"),
                    (2, "深棕", "深棕色头发"),
                    (3, "栗色", "栗色头发"),
                    (4, "浅棕", "浅棕色头发"),
                    (5, "银", "银白色头发"),
                    (6, "红", "红色头发"),
                    (7, "粉", "粉色头发"),
                ),
            },
            {
                "key": "hairLength",
                "label": "发长",
                "levels": _levels(
                    (1, "短发", "短发"),
                    (2, "齐肩", "齐肩发"),
                    (3, "长发", "长发及背"),
                    (4, "及腰", "长发及腰"),
                ),
            },
            {
                "key": "bangs",
                "label": "刘海",
                "levels": _levels(
                    (1, "无", "无刘海，露出额头"),
                    (2, "齐", "齐刘海"),
                    (3, "空气", "空气刘海"),
                    (4, "中分", "中分刘海"),
                    (5, "侧分", "侧分刘海"),
                ),
            },
            {
                "key": "hairStyle",
                "label": "发型",
                "levels": _levels(
                    (1, "披发", "自然披发"),
                    (2, "双丸子", "低双丸子头"),
                    (3, "双马尾", "双马尾"),
                    (4, "高马尾", "高马尾"),
                    (5, "半扎", "半扎发"),
                    (6, "编发", "侧编发"),
                ),
            },
            {
                "key": "hairTexture",
                "label": "发质",
                "levels": _levels(
                    (1, "直", "直发，发丝顺滑"),
                    (2, "微卷", "微卷发，发尾自然内扣"),
                    (3, "卷", "卷发，发丝有弹性"),
                ),
            },
            {
                "key": "hairAccessory",
                "label": "发饰",
                "levels": _levels(
                    (1, "无", "无发饰"),
                    (2, "粉缎带", "粉色缎带发饰"),
                    (3, "银夹", "银色发夹"),
                    (4, "黑蝴蝶结", "黑色蝴蝶结"),
                    (5, "珍珠", "珍珠发饰"),
                ),
            },
        ],
    },
    {
        "key": "outfit",
        "label": "服饰 / OUTFIT",
        "params": [
            {
                "key": "outfitPreset",
                "label": "服装预设",
                "levels": [
                    {
                        "value": 1,
                        "label": "原剧织雪",
                        "prompt": "粉色针织开衫，内搭白色衬衫，粉色蝴蝶结，左胸学院校徽，灰色双肩包带",
                    },
                    {
                        "value": 2,
                        "label": "原著校服",
                        "prompt": "藏青西装外套，白色衬衫，藏青格纹领结，左胸学院校徽，深色百褶裙",
                    },
                    {
                        "value": 3,
                        "label": "日常便服",
                        "prompt": "米白针织开衫，浅蓝衬衫，深色直筒长裤，旧帆布鞋",
                    },
                    {
                        "value": 4,
                        "label": "黑色礼服",
                        "prompt": "黑色高领针织衫，黑色长风衣，银色细链，黑色长靴",
                    },
                ],
            },
        ],
    },
    {
        "key": "render",
        "label": "渲染 / RENDER",
        "params": [
            {
                "key": "background",
                "label": "背景",
                # 1 = 跟随画风。人物定妆的构图/背景由 CHARACTER_SHEET_TAIL 统一给，
                # 这一档再写一句「纯白色无缝背景」，就会和尾句的「干净中性灰背景」打对台——
                # 2026-12-03 之前默认档正是这么写的，于是每张参数卡的提示词里有两个背景。
                "levels": _levels(
                    (1, "跟随画风", ""),
                    (2, "浅灰", "浅灰色无缝背景"),
                    (3, "浅米", "浅米色无缝背景"),
                ),
            },
            {
                "key": "light",
                "label": "光线",
                "levels": _levels(
                    (1, "跟随画风", ""),
                    (2, "侧逆光", "柔和侧逆光，轮廓光"),
                    (3, "窗光", "自然窗光，柔和阴影"),
                ),
            },
            {
                "key": "skinDetail",
                "label": "皮肤质感",
                # 基础皮肤由画风段负责（semi 是「肤质细腻如瓷、无毛孔」）；
                # 这里默认不再写「轻微纹理」，否则正向要瓷肌、这行又要纹理。
                "levels": _levels(
                    (1, "跟随画风", ""),
                    (2, "写实", "皮肤有真实纹理与轻微毛孔"),
                    (3, "柔焦", "皮肤柔焦，商业修图感"),
                ),
            },
            {
                "key": "eyeHighlight",
                "label": "眼神光",
                "levels": _levels(
                    (1, "跟随画风", ""),
                    (2, "强", "眼睛有明亮双高光，虹膜通透"),
                ),
            },
        ],
    },
]

PARAMETERS: dict[str, dict[str, Any]] = {
    param["key"]: param
    for group in PARAMETER_GROUPS
    for param in group["params"]
}
DEFAULTS: dict[str, int] = {
    key: 2 for key in PARAMETERS
}
DEFAULTS.update({"ageStage": 0, "gender": 0})
DEFAULTS.update({"expression": 1, "faceAngle": 1})
DEFAULTS.update({"hairColor": 2, "hairLength": 3, "bangs": 3, "hairStyle": 1, "hairTexture": 1, "hairAccessory": 1})
DEFAULTS.update({"outfitPreset": 2, "background": 1, "light": 1, "skinDetail": 1, "eyeHighlight": 1})

PRESETS: dict[str, dict[str, Any]] = {
    "原剧织雪": {
        "ageStage": 0,
        "gender": 0,
        "expression": 1,
        "faceAngle": 1,
        "faceWidth": 2,
        "faceLength": 2,
        "jaw": 1,
        "cheek": 3,
        "browThickness": 1,
        "browShape": 1,
        "eyeSize": 3,
        "eyeShape": 2,
        "eyeColor": 1,
        "noseBridge": 2,
        "noseTip": 1,
        "lipFullness": 2,
        "lipColor": 1,
        "skinTone": 1,
        "blush": 2,
        "hairColor": 2,
        "hairLength": 4,
        "bangs": 3,
        "hairStyle": 2,
        "hairTexture": 2,
        "hairAccessory": 2,
        "outfitPreset": 1,
        "background": 1,
        "light": 1,
        "skinDetail": 1,
        "eyeHighlight": 2,
    },
    "原著织雪": {
        "ageStage": 0,
        "gender": 0,
        "expression": 1,
        "faceAngle": 1,
        "faceWidth": 2,
        "faceLength": 2,
        "jaw": 1,
        "cheek": 2,
        "browThickness": 1,
        "browShape": 1,
        "eyeSize": 3,
        "eyeShape": 1,
        "eyeColor": 2,
        "noseBridge": 2,
        "noseTip": 1,
        "lipFullness": 2,
        "lipColor": 1,
        "skinTone": 1,
        "blush": 2,
        "hairColor": 1,
        "hairLength": 3,
        "bangs": 3,
        "hairStyle": 1,
        "hairTexture": 1,
        "hairAccessory": 1,
        "outfitPreset": 2,
        "background": 1,
        "light": 1,
        "skinDetail": 1,
        "eyeHighlight": 1,
    },
    "青年男性": {
        "ageStage": 3,
        "gender": 1,
        "expression": 1,
        "faceAngle": 1,
        "faceWidth": 2,
        "faceLength": 2,
        "jaw": 2,
        "cheek": 2,
        "browThickness": 3,
        "browShape": 1,
        "eyeSize": 2,
        "eyeShape": 1,
        "eyeColor": 2,
        "noseBridge": 3,
        "noseTip": 2,
        "lipFullness": 1,
        "lipColor": 1,
        "skinTone": 2,
        "blush": 1,
        "hairColor": 1,
        "hairLength": 1,
        "bangs": 3,
        "hairStyle": 1,
        "hairTexture": 1,
        "hairAccessory": 1,
        "outfitPreset": 3,
        "background": 1,
        "light": 1,
        "skinDetail": 1,
        "eyeHighlight": 1,
    },
    "少年男主": {
        "ageStage": 2,
        "gender": 1,
        "expression": 1,
        "faceAngle": 1,
        "faceWidth": 2,
        "faceLength": 2,
        "jaw": 2,
        "cheek": 2,
        "browThickness": 2,
        "browShape": 1,
        "eyeSize": 2,
        "eyeShape": 1,
        "eyeColor": 2,
        "noseBridge": 2,
        "noseTip": 2,
        "lipFullness": 1,
        "lipColor": 1,
        "skinTone": 2,
        "blush": 1,
        "hairColor": 1,
        "hairLength": 1,
        "bangs": 3,
        "hairStyle": 1,
        "hairTexture": 1,
        "hairAccessory": 1,
        "outfitPreset": 3,
        "background": 1,
        "light": 1,
        "skinDetail": 1,
        "eyeHighlight": 1,
    },
    "老年男性": {
        "ageStage": 5,
        "gender": 1,
        "expression": 1,
        "faceAngle": 1,
        "faceWidth": 2,
        "faceLength": 2,
        "jaw": 3,
        "cheek": 1,
        "browThickness": 3,
        "browShape": 1,
        "eyeSize": 2,
        "eyeShape": 1,
        "eyeColor": 2,
        "noseBridge": 3,
        "noseTip": 2,
        "lipFullness": 1,
        "lipColor": 1,
        "skinTone": 2,
        "blush": 1,
        "hairColor": 5,
        "hairLength": 1,
        "bangs": 1,
        "hairStyle": 1,
        "hairTexture": 1,
        "hairAccessory": 1,
        "outfitPreset": 4,
        "background": 1,
        "light": 1,
        "skinDetail": 2,
        "eyeHighlight": 1,
    },
    "少女": {
        "ageStage": 2,
        "gender": 2,
        "expression": 1,
        "faceAngle": 1,
        "faceWidth": 2,
        "faceLength": 2,
        "jaw": 1,
        "cheek": 3,
        "browThickness": 1,
        "browShape": 1,
        "eyeSize": 3,
        "eyeShape": 2,
        "eyeColor": 1,
        "noseBridge": 2,
        "noseTip": 1,
        "lipFullness": 2,
        "lipColor": 1,
        "skinTone": 1,
        "blush": 2,
        "hairColor": 2,
        "hairLength": 4,
        "bangs": 3,
        "hairStyle": 2,
        "hairTexture": 2,
        "hairAccessory": 2,
        "outfitPreset": 1,
        "background": 1,
        "light": 1,
        "skinDetail": 1,
        "eyeHighlight": 2,
    },
}


def normalize_params(values: Any) -> dict[str, int]:
    clean = dict(DEFAULTS)
    if not isinstance(values, dict):
        return clean
    for key, value in values.items():
        if key not in PARAMETERS:
            continue
        try:
            number = int(value)
        except (TypeError, ValueError):
            continue
        allowed = {level["value"] for level in PARAMETERS[key]["levels"]}
        if number in allowed:
            clean[key] = number
    return clean


def parameter_prompt(values: dict[str, int]) -> str:
    parts: list[str] = []
    for group in PARAMETER_GROUPS:
        for param in group["params"]:
            value = values.get(param["key"], DEFAULTS[param["key"]])
            level = next((item for item in param["levels"] if item["value"] == value), None)
            # 「跟随画风」档的 prompt 是空串：它表示这一项不写进提示词。
            if level and str(level["prompt"]).strip():
                parts.append(str(level["prompt"]))
    return "；".join(parts)


def compose_fields(base: Character, values: dict[str, int], name: str) -> dict[str, Any]:
    """Build card fields from the base card + parameter fragments.

    The base card's face text is the *source description* (what the author or
    an earlier decomposition wrote), not a prompt fragment.  It is kept in
    ``appearance`` for human verification but deliberately not concatenated
    with the parameter fragments: sending both made the image model read the
    old paragraph as a second, conflicting face.  Body clauses accidentally
    left in the base face are still moved to ``body``.
    """
    base_face, base_body = normalize_face_body(base.face, base.body)
    base_source = str(base.appearance or "").strip()
    if not base_source:
        base_source = compose_look(
            base_face,
            base.hair,
            base_body,
            base.outfit,
            base.outfit_top,
            base.outfit_bottom,
            base.socks,
            base.shoes,
            base.accessories,
        )
    outfit_level = next(
        (
            item
            for item in PARAMETERS["outfitPreset"]["levels"]
            if item["value"] == values.get("outfitPreset", DEFAULTS["outfitPreset"])
        ),
        {"prompt": base.outfit or ""},
    )
    people = list(base.people or [])
    tags = list(base.tags or [])
    identity_parts: list[str] = []
    age_level = next(
        (item for item in PARAMETERS["ageStage"]["levels"] if item["value"] == values.get("ageStage", 0)),
        None,
    )
    gender_level = next(
        (item for item in PARAMETERS["gender"]["levels"] if item["value"] == values.get("gender", 0)),
        None,
    )
    if age_level and age_level["value"]:
        identity_parts.append(str(age_level["prompt"]))
        people = [str(age_level["label"])]
        tags.append(f"年龄:{age_level['label']}")
    if gender_level and gender_level["value"]:
        identity_parts.append(str(gender_level["prompt"]))
        tags = [
            tag for tag in tags
            if tag not in {"男主", "女主", "男配", "女配", "少年", "少女"}
            and not tag.startswith("LAB性别:")
        ]
        tags.append("男性" if gender_level["value"] == 1 else "女性")
        tags.append("LAB性别:男" if gender_level["value"] == 1 else "LAB性别:女")
    face_parts = list(identity_parts)
    hair_parts: list[str] = []
    for key in ("hairColor", "hairLength", "bangs", "hairStyle", "hairTexture"):
        param = PARAMETERS[key]
        level = next((item for item in param["levels"] if item["value"] == values.get(key, DEFAULTS[key])), None)
        if level:
            hair_parts.append(str(level["prompt"]))
    accessory = next(
        (
            item
            for item in PARAMETERS["hairAccessory"]["levels"]
            if item["value"] == values.get("hairAccessory", DEFAULTS["hairAccessory"])
        ),
        None,
    )
    if accessory and accessory["value"] != 1:
        hair_parts.append(str(accessory["prompt"]))
    for key in (
        "expression", "faceAngle", "faceWidth", "faceLength", "jaw", "cheek", "browThickness", "browShape",
        "eyeSize", "eyeShape", "eyeColor", "noseBridge", "noseTip", "lipFullness",
        "lipColor", "skinTone", "blush",
    ):
        param = PARAMETERS[key]
        level = next((item for item in param["levels"] if item["value"] == values.get(key, DEFAULTS[key])), None)
        if level:
            face_parts.append(str(level["prompt"]))
    hair = "，".join(hair_parts)
    face = "，".join(face_parts)
    face, body = normalize_face_body(face, strip_style_words(base_body or ""))
    outfit = str(outfit_level.get("prompt") or "")
    top = outfit
    bottom = ""
    shoes = ""
    accessories = ""
    render_parts: list[str] = []
    for key in ("background", "light", "skinDetail", "eyeHighlight"):
        param = PARAMETERS[key]
        level = next((item for item in param["levels"] if item["value"] == values.get(key, DEFAULTS[key])), None)
        if level and str(level["prompt"]).strip():
            render_parts.append(str(level["prompt"]))
    appearance = base_source
    tags = list(dict.fromkeys(tags + ["参数实验", "LAB", f"源自:{base.name or '模板'}"]))
    notes = "LAB参数: " + json.dumps(values, ensure_ascii=False, sort_keys=True)
    negative_parts: list[str] = []
    if gender_level and gender_level["value"] == 1:
        # 「圆脸」已经写在年龄护栏里（不要儿童脸、娃娃脸、圆脸…），
        # 「长睫毛」是部位词，会和画风/人物卡抢同一格——两样都不再重复写。
        negative_parts.append("女性化，女性身体，胸部，女性妆容")
    if age_level and age_level["value"] == 1:
        negative_parts.append("成年化，成熟化")
    if age_level and age_level["value"] == 5:
        negative_parts.append("年轻化，儿童化，光滑无皱纹")
    return {
        "name": name,
        "people": people,
        "tags": tags,
        "oneLiner": base.one_liner,
        "personality": base.personality,
        "background": base.background,
        "notes": notes,
        "styleKey": base.style_key or "",
        "face": face,
        "hair": hair,
        "body": body,
        "outfit": outfit,
        "outfitTop": top,
        "outfitBottom": bottom,
        "socks": "",
        "shoes": shoes,
        "accessories": accessories,
        "appearance": appearance,
        "assets": base.assets,
        "render": "；".join(render_parts),
        "negative": "；".join(negative_parts),
    }


def prompt_suffix(fields: dict[str, Any]) -> str:
    parts: list[str] = []
    render = str(fields.get("render") or "").strip()
    if render:
        parts.append(f"渲染参数：{render}。")
    negative = str(fields.get("negative") or "").strip()
    if negative:
        parts.append(f"反向补充（画面不要出现）：{negative}。")
    return "".join(parts)


def default_name(base: Character, values: dict[str, int]) -> str:
    parts = []
    for key in ("browThickness", "faceWidth", "hairColor", "hairStyle"):
        param = PARAMETERS[key]
        level = next((item for item in param["levels"] if item["value"] == values.get(key)), None)
        if level:
            parts.append(str(level["label"]))
    suffix = "-".join(parts)
    return f"{base.name}·参数{suffix}"[:60]

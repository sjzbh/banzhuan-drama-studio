"""镜头契约（Shot Contract）与连续性账本。

把“这一镜到底怎么拍”从一段散文提示词里拆成结构化字段：景别、机位、
焦段、运镜、轴线/屏幕方向、光线时段、场景锚点、角色服装与道具状态、
动作起止、对白情绪。契约写入 ``scene["contract"]``，拆镜时由程序从
LLM 输出推导/规整；没有契约的旧项目也能按原字段无损推导（source=inferred）。

连续性账本按镜头顺序汇总每镜的角色服装、道具、方位、时段与场景锚点，
跨镜检查：
- 同一场/同一衔接链里角色服装突变；
- 道具凭空消失或换手却没有递/接/放的动作；
- 同一角色左右方位翻转（跳轴）；
- 同一空间里时段突然白天↔黑夜、场景锚点全换、同拍跳场景。

所有检查都是纯本地规则，不调模型、不花钱；模块只读 episode，不修改镜头。
"""

from __future__ import annotations

import copy
import math
import re
from pathlib import Path
from typing import Any

from .staging import (
    SHOT_SIZES,
    derive as staging_derive,
    shot_of,
    staging_from_scene,
    validate_scene as validate_scene_staging,
)
from .utils import now_iso

SCHEMA_VERSION = 1

CAMERA_ANGLES = (
    "eye_level",
    "high_angle",
    "low_angle",
    "over_shoulder",
    "pov",
    "side",
    "back",
    "top_down",
)
CAMERA_ANGLE_LABELS = {
    "eye_level": "平视",
    "high_angle": "俯拍",
    "low_angle": "仰拍",
    "over_shoulder": "过肩",
    "pov": "主观视角",
    "side": "侧拍",
    "back": "背面",
    "top_down": "顶拍",
}
_ANGLE_ALIASES = {
    "eye_level": "eye_level",
    "eye-level": "eye_level",
    "平视": "eye_level",
    "平拍": "eye_level",
    "high_angle": "high_angle",
    "high": "high_angle",
    "俯拍": "high_angle",
    "俯视": "high_angle",
    "低机位": "low_angle",
    "low_angle": "low_angle",
    "low": "low_angle",
    "仰拍": "low_angle",
    "仰视": "low_angle",
    "over_shoulder": "over_shoulder",
    "over-the-shoulder": "over_shoulder",
    "过肩": "over_shoulder",
    "越肩": "over_shoulder",
    "pov": "pov",
    "主观": "pov",
    "第一人称": "pov",
    "side": "side",
    "profile": "side",
    "侧拍": "side",
    "侧面": "side",
    "back": "back",
    "背面": "back",
    "背影": "back",
    "top_down": "top_down",
    "top": "top_down",
    "顶拍": "top_down",
    "垂直俯拍": "top_down",
}

CAMERA_MOVES = (
    "fixed",
    "push_in",
    "pull_out",
    "pan_left",
    "pan_right",
    "tilt_up",
    "tilt_down",
    "track",
    "handheld",
)
CAMERA_MOVE_LABELS = {
    "fixed": "固定机位",
    "push_in": "推近",
    "pull_out": "拉远",
    "pan_left": "左摇/左移",
    "pan_right": "右摇/右移",
    "tilt_up": "上摇",
    "tilt_down": "下摇",
    "track": "跟拍/横移",
    "handheld": "手持",
}
_MOVE_ALIASES = {
    "none": "fixed",
    "static": "fixed",
    "locked": "fixed",
    "固定": "fixed",
    "固定机位": "fixed",
    "push_in": "push_in",
    "push-in": "push_in",
    "zoom_in": "push_in",
    "dolly_in": "push_in",
    "推近": "push_in",
    "推进": "push_in",
    "pull_out": "pull_out",
    "pull-out": "pull_out",
    "zoom_out": "pull_out",
    "dolly_out": "pull_out",
    "拉远": "pull_out",
    "拉开": "pull_out",
    "pan_left": "pan_left",
    "左摇": "pan_left",
    "左移": "pan_left",
    "pan_right": "pan_right",
    "右摇": "pan_right",
    "右移": "pan_right",
    "tilt_up": "tilt_up",
    "上摇": "tilt_up",
    "tilt_down": "tilt_down",
    "下摇": "tilt_down",
    "track": "track",
    "dolly": "track",
    "跟拍": "track",
    "横移": "track",
    "推轨": "track",
    "handheld": "handheld",
    "手持": "handheld",
}

SCREEN_DIRECTIONS = (
    "left_to_right",
    "right_to_left",
    "toward_camera",
    "away_from_camera",
    "static",
    "unknown",
)
SCREEN_DIRECTION_LABELS = {
    "left_to_right": "由左向右",
    "right_to_left": "由右向左",
    "toward_camera": "朝向镜头",
    "away_from_camera": "背向镜头/远去",
    "static": "静止",
    "unknown": "未指定",
}
SCREEN_SIDES = ("left", "right", "center", "unknown")
SCREEN_SIDE_LABELS = {"left": "画面左侧", "right": "画面右侧", "center": "画面中", "unknown": "未指定"}
FACING = ("left", "right", "toward", "away", "three_quarter", "unknown")
FACING_LABELS = {
    "left": "朝左",
    "right": "朝右",
    "toward": "朝向镜头",
    "away": "背对镜头",
    "three_quarter": "侧身/四分之三",
    "unknown": "未指定",
}

LIGHT_TIMES = ("dawn", "morning", "noon", "afternoon", "dusk", "night", "unknown")
LIGHT_TIME_LABELS = {
    "dawn": "黎明",
    "morning": "上午",
    "noon": "正午",
    "afternoon": "午后",
    "dusk": "黄昏",
    "night": "夜晚",
    "unknown": "未指定",
}
LIGHT_DIRECTIONS = ("front", "side", "back", "top", "bottom", "left", "right", "unknown")
LIGHT_DIRECTION_LABELS = {
    "front": "正面光",
    "side": "侧光",
    "back": "逆光/背光",
    "top": "顶光",
    "bottom": "底光",
    "left": "左侧光",
    "right": "右侧光",
    "unknown": "未指定",
}
_TIME_ALIASES = {
    "dawn": "dawn",
    "黎明": "dawn",
    "破晓": "dawn",
    "morning": "morning",
    "上午": "morning",
    "清晨": "morning",
    "noon": "noon",
    "正午": "noon",
    "中午": "noon",
    "afternoon": "afternoon",
    "下午": "afternoon",
    "午后": "afternoon",
    "dusk": "dusk",
    "黄昏": "dusk",
    "傍晚": "dusk",
    "night": "night",
    "夜": "night",
    "夜晚": "night",
    "晚上": "night",
    "深夜": "night",
    "unknown": "unknown",
    "未知": "unknown",
}

PROP_STATES = ("held", "on_table", "worn", "carried", "present", "missing", "unknown")
PROP_STATE_LABELS = {
    "held": "手持",
    "on_table": "放置",
    "worn": "穿戴",
    "carried": "携带",
    "present": "在场",
    "missing": "不在场",
    "unknown": "未指定",
}

# 景别 → 常用等效焦距范围（mm），只用于校验/推导，不追求镜头光学精确值。
SHOT_FOCAL_RANGES: dict[str, tuple[int, int]] = {
    "大远景": (14, 35),
    "远景": (18, 40),
    "全景": (20, 45),
    "中全景": (24, 50),
    "中景": (28, 58),
    "中近景": (35, 70),
    "近景": (40, 85),
    "特写": (50, 135),
}
_FOCAL_DEFAULT = {
    "大远景": 20,
    "远景": 24,
    "全景": 28,
    "中全景": 32,
    "中景": 35,
    "中近景": 50,
    "近景": 50,
    "特写": 85,
}

_FIELD_KEYS = (
    "shotSize",
    "cameraAngle",
    "focalLengthMm",
    "cameraMove",
    "axis",
    "lighting",
    "location",
    "cast",
    "props",
    "action",
    "dialogue",
    "durationSec",
)

_ANCHOR_WORDS = (
    "山门",
    "石碑",
    "木门",
    "玻璃门",
    "玻璃窗",
    "大门",
    "门",
    "玻璃",
    "窗",
    "柜台",
    "收银台",
    "吧台",
    "货架",
    "面包柜",
    "餐桌",
    "书桌",
    "办公桌",
    "长桌",
    "圆桌",
    "讲台",
    "桌",
    "椅",
    "床",
    "沙发",
    "楼梯",
    "走廊",
    "柱子",
    "神像",
    "招牌",
    "路灯",
    "街口",
    "车厢",
    "驾驶座",
    "篝火",
    "围墙",
    "栅栏",
    "牢门",
)

_LIGHT_SOURCE_WORDS = (
    "暖灯",
    "霓虹",
    "烛光",
    "烛火",
    "油灯",
    "台灯",
    "火光",
    "阳光",
    "晨光",
    "夕阳",
    "月光",
    "路灯",
    "灯笼",
    "冷光",
    "闪光灯",
    "天光",
    "灯火",
)

_TIME_PATTERNS: tuple[tuple[str, str], ...] = (
    ("dawn", r"黎明|破晓|拂晓|晨曦|天刚亮|晨光初"),
    ("morning", r"清晨|早晨|早上|上午|朝阳"),
    ("noon", r"正午|中午|烈日当空|日正当中"),
    ("afternoon", r"午后|下午|午后阳光"),
    ("dusk", r"黄昏|傍晚|夕阳|日落|暮色|落日|残阳"),
    ("night", r"夜晚|深夜|雨夜|月夜|黑夜|夜色|晚上|夜里|凌晨|灯火|月光|星空"),
)

_MOVE_PATTERNS: tuple[tuple[str, str], ...] = (
    ("push_in", r"推近|推进|推镜|缓慢推|前推|推入|zoom\s*in|push\s*in|dolly\s*in"),
    ("pull_out", r"拉远|拉开|后拉|拉镜|拉出|zoom\s*out|pull\s*out|dolly\s*out"),
    ("pan_left", r"左摇|向左|左移|向左横移|pan\s*left"),
    ("pan_right", r"右摇|向右|右移|向右横移|pan\s*right"),
    ("tilt_up", r"上摇|升起|上升|仰摇|升镜|tilt\s*up|crane\s*up"),
    ("tilt_down", r"下摇|下降|俯摇|下压|降镜|俯冲|tilt\s*down|crane\s*down"),
    ("handheld", r"手持|晃动|呼吸感|handheld"),
    ("track", r"跟拍|跟随|跟踪|横移|平移|推轨|移镜|环绕|绕行|tracking|orbit"),
    ("fixed", r"固定机位|固定镜头|静止|定格|static|locked"),
)

_TRANSFER_CUES = re.compile(r"递|接|给|夺|还|放|拿|收|扔|丢|消失|藏")
_WARDROBE_CUES = re.compile(r"换上|换装|换了一身|披上|脱下|脱掉|穿上外套|套上|裹上|围上|摘下|戴好|摘掉|改变装束")
_TIME_JUMP_CUES = re.compile(r"次日|翌日|入夜|天亮|数日后|转场|闪回|回忆|梦|多年后|片刻后")
_AXIS_CROSS_CUES = re.compile(r"反打|越轴|换轴|绕到|环绕|横移|摇过")
_FRAME_DRIFT_THRESHOLD = 0.62


def _text(value: Any, limit: int = 300) -> str:
    if isinstance(value, (list, tuple, set)):
        value = "、".join(str(item).strip() for item in value if str(item).strip())
    return str(value or "").strip()[:limit]


def _first(raw: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in raw and raw.get(key) not in (None, ""):
            return raw.get(key)
    return None


def _clean_list(value: Any, limit: int = 12) -> list[str]:
    if isinstance(value, (list, tuple, set)):
        items = value
    elif isinstance(value, str):
        items = re.split(r"[,，、;；/]+", value)
    else:
        items = []
    result: list[str] = []
    for item in items:
        text = _text(item, 120)
        if text and text not in result:
            result.append(text)
        if len(result) >= limit:
            break
    return result


def _scene_text(scene: dict[str, Any]) -> str:
    return " ".join(
        str(scene.get(key) or "")
        for key in ("setting", "prompt", "videoPrompt", "camera", "action", "performance", "title")
    )


def _cast_names(scene: dict[str, Any]) -> list[str]:
    names: list[str] = []
    for name in scene.get("characters") or []:
        text = _text(name, 60)
        if text and text not in names:
            names.append(text)
    for ref in scene.get("castRefs") or []:
        if not isinstance(ref, dict):
            continue
        text = _text(ref.get("name"), 60)
        if text and text not in names:
            names.append(text)
    return names


def normalize_shot_size(value: Any) -> str:
    text = _text(value, 60)
    if not text:
        return ""
    found = shot_of(text)
    return found if found in SHOT_SIZES else ""


def strict_shot_size(value: Any) -> str:
    """契约字段/枚举校验用：只接受规范景别（允许括号注释与“镜头”后缀），
    不做子串匹配，避免「空中景」被认成「中景」。"""
    text = re.sub(r"\s+", "", _text(value, 60))
    if not text:
        return ""
    if text in SHOT_SIZES:
        return text
    base = re.split(r"[（(]", text, maxsplit=1)[0].strip()
    for suffix in ("镜头", "景别"):
        if base.endswith(suffix):
            base = base[: -len(suffix)].strip()
            break
    if base in SHOT_SIZES:
        return base
    aliases = {
        "extreme_wide": "大远景",
        "extreme_wide_shot": "大远景",
        "wide": "远景",
        "wide_shot": "远景",
        "long_shot": "远景",
        "full": "全景",
        "full_shot": "全景",
        "medium_full": "中全景",
        "medium_full_shot": "中全景",
        "medium": "中景",
        "medium_shot": "中景",
        "medium_close": "中近景",
        "medium_close_shot": "中近景",
        "close": "近景",
        "close_shot": "近景",
        "close_up": "近景",
        "extreme_close_up": "特写",
        "extreme_close": "特写",
    }
    return aliases.get(base.lower(), "")


def normalize_angle(value: Any) -> str:
    raw = _text(value, 40).lower()
    if raw in _ANGLE_ALIASES:
        return _ANGLE_ALIASES[raw]
    for key, canonical in _ANGLE_ALIASES.items():
        if key.isascii():
            continue
        if key in raw:
            return canonical
    if raw in CAMERA_ANGLES:
        return raw
    if raw in ("frontal", "front", "three_quarter"):
        return "eye_level"
    return ""


def normalize_move(value: Any) -> str:
    raw = _text(value, 40).lower()
    if raw in _MOVE_ALIASES:
        return _MOVE_ALIASES[raw]
    if raw in CAMERA_MOVES:
        return raw
    inferred = infer_camera_move(raw)
    return inferred if inferred != "fixed" or raw in ("fixed", "固定") else ""


def normalize_time(value: Any) -> str:
    raw = _text(value, 40).lower()
    if raw in _TIME_ALIASES:
        return _TIME_ALIASES[raw]
    if raw in LIGHT_TIMES:
        return raw
    for canonical in ("dawn", "morning", "noon", "afternoon", "dusk", "night"):
        if canonical in raw:
            return canonical
    return ""


def normalize_direction(value: Any) -> str:
    raw = _text(value, 30).lower()
    if raw in LIGHT_DIRECTIONS:
        return raw
    aliases = {
        "左侧": "left",
        "左": "left",
        "右侧": "right",
        "右": "right",
        "正面": "front",
        "侧光": "side",
        "侧面": "side",
        "逆光": "back",
        "背光": "back",
        "顶光": "top",
        "底光": "bottom",
    }
    return aliases.get(raw, "")


def normalize_screen_direction(value: Any) -> str:
    raw = _text(value, 40).lower()
    aliases = {
        "left_to_right": "left_to_right",
        "l2r": "left_to_right",
        "左到右": "left_to_right",
        "由左向右": "left_to_right",
        "right_to_left": "right_to_left",
        "r2l": "right_to_left",
        "右到左": "right_to_left",
        "由右向左": "right_to_left",
        "toward_camera": "toward_camera",
        "向镜头": "toward_camera",
        "朝镜头": "toward_camera",
        "away_from_camera": "away_from_camera",
        "背向镜头": "away_from_camera",
        "远去": "away_from_camera",
        "static": "static",
        "静止": "static",
        "unknown": "unknown",
    }
    if raw in aliases:
        return aliases[raw]
    if raw in SCREEN_DIRECTIONS:
        return raw
    return ""


def infer_camera_move(text: Any) -> str:
    body = str(text or "").strip().lower()
    if not body:
        return "fixed"
    for move, pattern in _MOVE_PATTERNS:
        if re.search(pattern, body):
            return move
    return "fixed"


def _infer_angle(scene: dict[str, Any], staging: dict[str, Any], text: str) -> str:
    raw_angle = _text((scene.get("staging") or {}).get("angle"), 40).lower() if isinstance(scene.get("staging"), dict) else ""
    if raw_angle == "over_shoulder":
        return "over_shoulder"
    if raw_angle == "profile":
        return "side"
    body = text.lower()
    if re.search(r"过肩|越肩|over.?shoulder", body):
        return "over_shoulder"
    if re.search(r"主观视角|第一人称|pov|角色视角", body):
        return "pov"
    if re.search(r"顶拍|垂直俯拍|正上方俯拍|上帝视角", body):
        return "top_down"
    if re.search(r"俯拍|俯视|高机位|高位俯|航拍|无人机", body):
        return "high_angle"
    if re.search(r"仰拍|仰视|低机位|低位仰", body):
        return "low_angle"
    if re.search(r"背面|背影|机位在.{0,6}身后|从背后拍", body):
        return "back"
    if re.search(r"侧拍|侧面机位|侧向|侧前方|侧后方|profile", body):
        return "side"
    return "eye_level"


def _infer_focal(shot_size: str, staging: dict[str, Any]) -> int:
    if shot_size in _FOCAL_DEFAULT:
        return _FOCAL_DEFAULT[shot_size]
    try:
        distance = float(staging.get("distance") or 0)
    except (TypeError, ValueError):
        distance = 0.0
    if distance >= 6:
        return 20
    if distance >= 3.5:
        return 28
    if distance >= 1.8:
        return 35
    if distance >= 1.0:
        return 50
    return 85


def _infer_time(text: str) -> str:
    for key, pattern in _TIME_PATTERNS:
        if re.search(pattern, text):
            return key
    return "unknown"


def _infer_light_sources(text: str) -> list[str]:
    found: list[tuple[int, str]] = []
    for word in _LIGHT_SOURCE_WORDS:
        position = text.find(word)
        if position >= 0:
            found.append((position, word))
    found.sort()
    result: list[str] = []
    for _, word in found:
        if word not in result:
            result.append(word)
        if len(result) >= 3:
            break
    return result


def _infer_light_direction(text: str) -> str:
    if re.search(r"逆光|背光|侧逆光", text):
        return "back"
    if re.search(r"顶光|头顶光", text):
        return "top"
    if re.search(r"底光|脚光", text):
        return "bottom"
    if re.search(r"左侧光|左光|从左边.{0,4}照", text):
        return "left"
    if re.search(r"右侧光|右光|从右边.{0,4}照", text):
        return "right"
    if re.search(r"侧光|侧面光|斜侧光", text):
        return "side"
    if re.search(r"顺光|正面光", text):
        return "front"
    return "unknown"


def _infer_anchors(text: str) -> list[str]:
    found: list[tuple[int, str]] = []
    for word in _ANCHOR_WORDS:
        position = text.find(word)
        if position >= 0:
            found.append((position, word))
    found.sort(key=lambda pair: (pair[0], -len(pair[1])))
    result: list[str] = []
    for _, word in found:
        if any(word in chosen or chosen in word for chosen in result):
            continue
        result.append(word)
        if len(result) >= 8:
            break
    return result


def _infer_screen_direction(text: str) -> str:
    if re.search(r"从左到右|左\s*(?:→|->|-)\s*右|由左向右|走向画面右|向右走", text):
        return "left_to_right"
    if re.search(r"从右到左|右\s*(?:→|->|-)\s*左|由右向左|走向画面左|向左走", text):
        return "right_to_left"
    if re.search(r"走向镜头|朝镜头走|迎面走|向镜头走|逼近镜头", text):
        return "toward_camera"
    if re.search(r"背对镜头|背向镜头|远去|走进深处|走向深处", text):
        return "away_from_camera"
    if re.search(r"静止|定格|原地", text):
        return "static"
    return "unknown"


def _side_for_name(text: str, name: str) -> str:
    if not name or name not in text:
        return "center"
    escaped = re.escape(name)
    patterns = (
        rf"{escaped}[^。；;，,]{{0,8}}?(?:画面)?(左|右)",
        rf"(?:画面)?(左|右)[^。；;，,]{{0,4}}?{escaped}",
    )
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            return "left" if match.group(1) == "左" else "right"
    return "center"


def _facing_for_name(text: str, name: str, names: list[str]) -> str:
    if name and name in text:
        escaped = re.escape(name)
        local_match = re.search(rf"{escaped}[^。；;，,]{{0,12}}?(看向|朝|面向|转向|背对)(左|右|镜头|画面外)", text)
        if local_match:
            token = local_match.group(2)
            if token == "左":
                return "left"
            if token == "右":
                return "right"
            if token == "镜头":
                return "toward"
            return "unknown"
    if re.search(r"看向镜头|面对镜头|正对镜头|直视镜头", text):
        return "toward"
    if re.search(r"背对镜头|背向镜头|背过身", text):
        return "away"
    if len(names) >= 2:
        return "three_quarter"
    return "unknown"


_PROP_HOLD_ACTION = r"接过|拿着|握着|抱着|提着|端着|攥着|举起|捏着|递|交给|塞给|抛给"


def _infer_prop_state(text: str, prop_name: str, names: tuple[str, ...] | list[str] = ()) -> tuple[str, str]:
    if not prop_name or prop_name not in text:
        return "present", ""
    position = text.find(prop_name)
    window_before = text[max(0, position - 18):position]
    window_after = text[position:position + 16]
    state = "present"
    if re.search(r"手里|拿着|握着|抱着|提着|端着|攥着|接过|举起|捏着", window_before + window_after):
        state = "held"
    elif re.search(r"戴着|穿着|披着", window_before + window_after):
        state = "worn"
    elif re.search(r"放在|摆在|搁在|桌上|地面|地上", window_before + window_after):
        state = "on_table"
    holder = ""
    # 持有者只从已绑定角色里找，避免把旁白人物/副词算进来。
    for name in names:
        before_idx = window_before.rfind(name)
        if before_idx >= 0 and re.search(_PROP_HOLD_ACTION, window_before[before_idx + len(name):]):
            holder = name
            break
        after_idx = window_after.find(name)
        if after_idx >= 0 and re.search(r"递|交给|塞给|抛给|给", window_after[:after_idx]):
            holder = name
            break
    return state, holder


def _infer_emotion(delivery: str, line: str = "") -> str:
    body = f"{delivery} {line}"
    rules = (
        ("急切", r"急|催|快|喊|喝|命令|厉声"),
        ("紧张", r"颤|哽|喘|急促|停顿|压低|气声"),
        ("克制", r"轻|低声|收着|忍|稳|缓缓|淡淡"),
        ("冷淡", r"冷|漠|平直|不带感情|面无表情"),
        ("轻松", r"笑|轻快|调侃|打趣|放松"),
        ("温和", r"柔|温|缓|安抚"),
        ("激动", r"高|怒|吼|激动|亢奋"),
    )
    for label, pattern in rules:
        if re.search(pattern, body):
            return label
    return "neutral"


def _infer_dialogue(scene: dict[str, Any]) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    for item in scene.get("dialogue") or []:
        if not isinstance(item, dict):
            continue
        speaker = _text(item.get("speaker"), 40)
        line = _text(item.get("line"), 220)
        delivery = _text(item.get("delivery"), 80)
        if not speaker and not line:
            continue
        result.append(
            {
                "speaker": speaker,
                "delivery": delivery,
                "emotion": _infer_emotion(delivery, line),
            }
        )
        if len(result) >= 8:
            break
    return result


def _infer_axis(scene: dict[str, Any], names: list[str], text: str) -> dict[str, Any]:
    first_side = _side_for_name(text, names[0]) if names else "center"
    screen_direction = _infer_screen_direction(text)
    eyeline = "screen_left" if first_side == "left" else ("screen_right" if first_side == "right" else "center")
    return {
        "line": names[:2],
        "screenDirection": screen_direction,
        "eyeline": eyeline,
    }


def _infer_cast(scene: dict[str, Any], names: list[str], text: str) -> list[dict[str, Any]]:
    refs = {
        _text(ref.get("name"), 60): ref
        for ref in (scene.get("castRefs") or [])
        if isinstance(ref, dict) and _text(ref.get("name"), 60)
    }
    entries: list[dict[str, Any]] = []
    for name in names:
        ref = refs.get(name) or {}
        look_id = _text(ref.get("lookId"), 80)
        wardrobe = f"固定造型 · {look_id}" if look_id else "固定服装"
        entries.append(
            {
                "name": name,
                "wardrobe": wardrobe,
                "lookId": look_id,
                "screenSide": _side_for_name(text, name),
                "facing": _facing_for_name(text, name, names),
                "props": [],
            }
        )
    return entries


def _infer_props(scene: dict[str, Any], episode: dict[str, Any], text: str, names: list[str]) -> list[dict[str, str]]:
    props: list[dict[str, str]] = []
    seen: set[str] = set()
    raw_props = scene.get("props")
    if isinstance(raw_props, list):
        for item in raw_props:
            if isinstance(item, dict):
                name = _text(_first(item, "name", "prop", "id"), 60)
                state = _text(item.get("state"), 20)
                holder = _text(_first(item, "holder", "by"), 40)
            else:
                name = _text(item, 60)
                state, holder = "", ""
            if not name or name in seen:
                continue
            if state not in PROP_STATES:
                state = _infer_prop_state(text, name, names)[0]
            if not holder:
                inferred_state, inferred_holder = _infer_prop_state(text, name, names)
                holder = inferred_holder
                if state in ("present", "unknown"):
                    state = inferred_state
            if holder and names and holder not in names:
                holder = ""
            props.append({"name": name, "state": state or "present", "holder": holder})
            seen.add(name)
    prop_ids = {str(value) for value in (scene.get("propAssetIds") or []) if str(value).strip()}
    if prop_ids:
        for item in episode.get("props") or []:
            if not isinstance(item, dict) or str(item.get("id") or "") not in prop_ids:
                continue
            name = _text(item.get("name"), 60)
            if not name or name in seen:
                continue
            state, holder = _infer_prop_state(text, name, names)
            if holder and names and holder not in names:
                holder = ""
            props.append({"name": name, "state": state, "holder": holder})
            seen.add(name)
    return props


def infer_contract(scene: dict[str, Any], episode: dict[str, Any] | None = None) -> dict[str, Any]:
    episode = episode or {}
    text = _scene_text(scene)
    staging = staging_from_scene(scene, episode)
    names = _cast_names(scene)
    shot_size = (
        strict_shot_size(scene.get("shotSize"))
        or strict_shot_size(staging.get("shotSize"))
        or normalize_shot_size(text)
        or "中景"
    )
    angle = _infer_angle(scene, staging, text)
    focal = _infer_focal(shot_size, staging)
    camera_text = " ".join(
        str(scene.get(key) or "") for key in ("camera", "prompt", "videoPrompt", "action")
    )
    move = infer_camera_move(camera_text)
    time_of_day = _infer_time(text)
    lighting = {
        "timeOfDay": time_of_day,
        "sources": _infer_light_sources(text),
        "direction": _infer_light_direction(text),
    }
    location_name = ""
    asset_refs = scene.get("assetRefs") if isinstance(scene.get("assetRefs"), dict) else {}
    if isinstance(asset_refs.get("scene"), dict):
        location_name = _text(asset_refs["scene"].get("name"), 80)
    scene_asset_id = _text(scene.get("sceneAssetId"), 80)
    if not location_name:
        for item in episode.get("locations") or []:
            if isinstance(item, dict) and str(item.get("id") or "") == scene_asset_id:
                location_name = _text(item.get("name"), 80)
                break
    if not location_name:
        location_name = _text(scene.get("setting"), 80)
    anchors = scene.get("sceneAnchors") if isinstance(scene.get("sceneAnchors"), list) else []
    anchors = _clean_list(anchors, 8) if anchors else _infer_anchors(text)
    location = {
        "sceneAssetId": scene_asset_id,
        "name": location_name,
        "anchors": anchors,
    }
    cast = _infer_cast(scene, names, text)
    props = _infer_props(scene, episode, text, names)
    action = {
        "entry": _text(scene.get("entryState"), 300),
        "exit": _text(scene.get("exitState"), 300),
        "main": _text(scene.get("action") or scene.get("title"), 400),
    }
    try:
        duration = float(scene.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    if not math.isfinite(duration) or duration < 0:
        duration = 0.0
    return {
        "schemaVersion": SCHEMA_VERSION,
        "source": "inferred",
        "inferredFields": list(_FIELD_KEYS),
        "shotSize": shot_size,
        "cameraAngle": angle,
        "focalLengthMm": focal,
        "cameraMove": move,
        "axis": _infer_axis(scene, names, text),
        "lighting": lighting,
        "location": location,
        "cast": cast,
        "props": props,
        "action": action,
        "dialogue": _infer_dialogue(scene),
        "durationSec": round(duration, 3),
    }


def normalize_contract(
    raw: Any,
    scene: dict[str, Any] | None = None,
    episode: dict[str, Any] | None = None,
    *,
    source: str = "explicit",
) -> dict[str, Any]:
    """把显式/模型给出的契约规整进推导结果；非法字段回落到推导值。"""
    scene = scene or {}
    episode = episode or {}
    result = infer_contract(scene, episode)
    if not isinstance(raw, dict) or not raw:
        if source != "inferred":
            result["source"] = source if source in {"explicit", "generated"} else "inferred"
        return result
    provided: set[str] = set()
    names = _cast_names(scene)

    if "shotSize" in raw:
        provided.add("shotSize")
        value = strict_shot_size(raw.get("shotSize"))
        if value:
            result["shotSize"] = value

    if "cameraAngle" in raw or "angle" in raw:
        provided.add("cameraAngle")
        value = normalize_angle(_first(raw, "cameraAngle", "angle"))
        if value:
            result["cameraAngle"] = value

    focal_provided = False
    focal_valid = False
    if "focalLengthMm" in raw or "focalLength" in raw or "focal" in raw:
        provided.add("focalLengthMm")
        focal_provided = True
        try:
            value = float(_first(raw, "focalLengthMm", "focalLength", "focal"))
        except (TypeError, ValueError):
            value = 0.0
        if math.isfinite(value) and 12 <= value <= 300:
            result["focalLengthMm"] = int(value) if abs(value - round(value)) < 1e-6 else round(value, 1)
            focal_valid = True
    if (
        not focal_valid
        and ("shotSize" in raw or focal_provided)
        and result["shotSize"] in _FOCAL_DEFAULT
    ):
        # 显式改了景别但没给焦段时，默认焦段跟着景别走，别留下旧景别的 35mm。
        result["focalLengthMm"] = _FOCAL_DEFAULT[result["shotSize"]]

    if "cameraMove" in raw or "camera" in raw:
        # 只有 raw 明确给 cameraMove 时才覆盖推断；camera 文本由 infer 已处理。
        if "cameraMove" in raw:
            provided.add("cameraMove")
            value = normalize_move(raw.get("cameraMove"))
            if value:
                result["cameraMove"] = value

    if "axis" in raw:
        provided.add("axis")
        raw_axis = raw.get("axis")
        if isinstance(raw_axis, str):
            value = normalize_screen_direction(raw_axis)
            if value:
                result["axis"]["screenDirection"] = value
        elif isinstance(raw_axis, dict):
            line = _clean_list(raw_axis.get("line") or raw_axis.get("characters"), 4)
            if line:
                result["axis"]["line"] = line
            direction = normalize_screen_direction(
                _first(raw_axis, "screenDirection", "direction")
            )
            if direction:
                result["axis"]["screenDirection"] = direction
            eyeline = _text(_first(raw_axis, "eyeline", "screenSide"), 30).lower()
            if eyeline in {"screen_left", "screen_right", "center", "left", "right"}:
                eyeline = {"left": "screen_left", "right": "screen_right"}.get(eyeline, eyeline)
                result["axis"]["eyeline"] = eyeline

    if "lighting" in raw:
        provided.add("lighting")
        raw_light = raw.get("lighting")
        if isinstance(raw_light, dict):
            time_of_day = normalize_time(
                _first(raw_light, "timeOfDay", "time", "period")
            )
            if time_of_day:
                result["lighting"]["timeOfDay"] = time_of_day
            sources = _clean_list(_first(raw_light, "sources", "source"), 3)
            if sources:
                result["lighting"]["sources"] = sources
            direction = normalize_direction(
                _first(raw_light, "direction", "lightDirection")
            )
            if direction:
                result["lighting"]["direction"] = direction

    if "location" in raw or "sceneAnchors" in raw:
        provided.add("location")
        raw_location = raw.get("location")
        if isinstance(raw_location, dict):
            asset_id = _text(_first(raw_location, "sceneAssetId", "assetId", "id"), 80)
            if asset_id:
                result["location"]["sceneAssetId"] = asset_id
            name = _text(_first(raw_location, "name", "location"), 80)
            if name:
                result["location"]["name"] = name
            anchors = _clean_list(
                _first(raw_location, "anchors", "sceneAnchors") or raw.get("sceneAnchors"), 8
            )
            if anchors:
                result["location"]["anchors"] = anchors
        elif isinstance(raw_location, list):
            anchors = _clean_list(raw_location, 8)
            if anchors:
                result["location"]["anchors"] = anchors
        elif "sceneAnchors" in raw:
            anchors = _clean_list(raw.get("sceneAnchors"), 8)
            if anchors:
                result["location"]["anchors"] = anchors

    if "cast" in raw and isinstance(raw.get("cast"), list):
        provided.add("cast")
        existing = {item["name"]: item for item in result["cast"]}
        entries: list[dict[str, Any]] = []
        for item in raw.get("cast") or []:
            if isinstance(item, str):
                item = {"name": item}
            if not isinstance(item, dict):
                continue
            name = _text(_first(item, "name", "character"), 60)
            if not name:
                continue
            base = copy.deepcopy(
                existing.get(name)
                or {
                    "name": name,
                    "wardrobe": "固定服装",
                    "lookId": "",
                    "screenSide": "center",
                    "facing": "three_quarter" if len(names) >= 2 else "unknown",
                    "props": [],
                }
            )
            wardrobe = _text(_first(item, "wardrobe", "costume", "outfit"), 120)
            if wardrobe:
                base["wardrobe"] = wardrobe
            look_id = _text(_first(item, "lookId", "look"), 80)
            if look_id:
                base["lookId"] = look_id
            side = _text(_first(item, "screenSide", "side"), 20).lower()
            if side in SCREEN_SIDES:
                base["screenSide"] = side
            facing = _text(item.get("facing"), 24).lower()
            if facing in FACING:
                base["facing"] = facing
            held = _clean_list(item.get("props"), 6)
            if held:
                base["props"] = held
            if not any(entry["name"] == name for entry in entries):
                entries.append(base)
        if entries:
            result["cast"] = entries

    if "props" in raw and isinstance(raw.get("props"), list):
        provided.add("props")
        entries = []
        seen: set[str] = set()
        for item in raw.get("props") or []:
            if isinstance(item, str):
                item = {"name": item}
            if not isinstance(item, dict):
                continue
            name = _text(_first(item, "name", "prop", "id"), 60)
            if not name or name in seen:
                continue
            state = _text(item.get("state"), 20).lower()
            if state not in PROP_STATES:
                state = _infer_prop_state(_scene_text(scene), name, names)[0]
            holder = _text(_first(item, "holder", "by"), 40)
            if holder and names and holder not in names:
                holder = ""
            entries.append({"name": name, "state": state, "holder": holder})
            seen.add(name)
        result["props"] = entries

    if "action" in raw:
        provided.add("action")
        raw_action = raw.get("action")
        if isinstance(raw_action, dict):
            for key, target in (("entry", "entry"), ("exit", "exit"), ("main", "main")):
                value = _text(raw_action.get(key), 400 if key == "main" else 300)
                if value:
                    result["action"][target] = value
        elif isinstance(raw_action, str):
            value = _text(raw_action, 400)
            if value:
                result["action"]["main"] = value

    if "dialogue" in raw and isinstance(raw.get("dialogue"), list):
        provided.add("dialogue")
        entries = []
        for item in raw.get("dialogue") or []:
            if not isinstance(item, dict):
                continue
            speaker = _text(item.get("speaker"), 40)
            delivery = _text(item.get("delivery"), 80)
            emotion = _text(item.get("emotion"), 40)
            if not speaker and not emotion and not delivery:
                continue
            entries.append(
                {
                    "speaker": speaker,
                    "delivery": delivery,
                    "emotion": emotion or _infer_emotion(delivery),
                }
            )
            if len(entries) >= 8:
                break
        if entries:
            result["dialogue"] = entries

    if "durationSec" in raw:
        provided.add("durationSec")
        try:
            value = float(raw.get("durationSec"))
        except (TypeError, ValueError):
            value = -1
        if math.isfinite(value) and value >= 0:
            result["durationSec"] = round(value, 3)

    result["source"] = source if source in {"explicit", "generated"} else "inferred"
    preserved = raw.get("inferredFields")
    if isinstance(preserved, list):
        preserved_set = {str(key) for key in preserved}
        result["inferredFields"] = [key for key in _FIELD_KEYS if key in preserved_set]
    else:
        result["inferredFields"] = [key for key in _FIELD_KEYS if key not in provided]
    return result


def build_contract(
    scene: dict[str, Any],
    episode: dict[str, Any] | None = None,
    shot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """拆镜落盘时调用：优先采用模型给的 contract，其余从镜头字段推导。"""
    raw: Any = None
    if isinstance(shot, dict):
        raw = shot.get("contract")
    if not isinstance(raw, dict) or not raw:
        raw = scene.get("contract")
    contract = normalize_contract(raw, scene, episode, source="generated")
    return contract


def contract_of(scene: dict[str, Any], episode: dict[str, Any] | None = None) -> dict[str, Any]:
    """读取镜头契约：有显式/模型契约就用它，否则从旧字段无损推导。"""
    raw = scene.get("contract") if isinstance(scene, dict) else None
    if isinstance(raw, dict) and raw:
        stored_source = raw.get("source") if raw.get("source") in {"explicit", "generated"} else "explicit"
        return normalize_contract(raw, scene, episode, source=stored_source)
    return infer_contract(scene or {}, episode or {})


def _issue(scene: dict[str, Any], level: str, code: str, message: str, kind: str = "contract") -> dict[str, str]:
    return {
        "level": level,
        "code": code,
        "message": message,
        "sceneId": str(scene.get("id") or ""),
        "kind": kind,
    }


def contract_raw_issues(scene: dict[str, Any], episode: dict[str, Any] | None = None) -> list[dict[str, str]]:
    """检查显式/模型契约本身的结构合法性；没有契约的旧镜头不报问题。"""
    raw = scene.get("contract") if isinstance(scene, dict) else None
    if raw is None:
        return []
    if not isinstance(raw, dict):
        return [_issue(scene, "error", "contract_not_object", "镜头契约必须是对象")]
    episode = episode or {}
    issues: list[dict[str, str]] = []
    names = _cast_names(scene)
    if "shotSize" in raw and not strict_shot_size(raw.get("shotSize")):
        issues.append(_issue(scene, "error", "contract_invalid_shot_size", f"契约景别无法识别：{_text(raw.get('shotSize'), 40) or '空'}"))
    if "cameraAngle" in raw or "angle" in raw:
        if not normalize_angle(_first(raw, "cameraAngle", "angle")):
            issues.append(_issue(scene, "error", "contract_invalid_camera_angle", f"契约机位角度无法识别：{_text(_first(raw, 'cameraAngle', 'angle'), 40)}"))
    if "focalLengthMm" in raw or "focalLength" in raw or "focal" in raw:
        try:
            focal = float(_first(raw, "focalLengthMm", "focalLength", "focal"))
        except (TypeError, ValueError):
            focal = 0.0
        if not math.isfinite(focal) or not 12 <= focal <= 300:
            issues.append(_issue(scene, "error", "contract_bad_focal_length", "契约焦段必须在 12–300mm 之间"))
        else:
            contract = contract_of(scene, episode)
            low, high = SHOT_FOCAL_RANGES.get(contract["shotSize"], (12, 300))
            if focal < low * 0.7 or focal > high * 1.5:
                issues.append(
                    _issue(
                        scene,
                        "warning",
                        "contract_lens_mismatch",
                        f"{contract['shotSize']}通常配 {low}–{high}mm，契约写 {focal:g}mm；确认是不是笔误。",
                    )
                )
    if "cameraMove" in raw and not normalize_move(raw.get("cameraMove")):
        issues.append(_issue(scene, "error", "contract_invalid_camera_move", f"契约运镜无法识别：{_text(raw.get('cameraMove'), 40)}"))
    if "axis" in raw:
        axis = raw.get("axis")
        if isinstance(axis, str):
            if not normalize_screen_direction(axis):
                issues.append(_issue(scene, "error", "contract_invalid_axis", f"契约屏幕方向无法识别：{_text(axis, 40)}"))
        elif isinstance(axis, dict):
            if axis.get("screenDirection") is not None and not normalize_screen_direction(axis.get("screenDirection")):
                issues.append(_issue(scene, "error", "contract_invalid_axis", f"契约屏幕方向无法识别：{_text(axis.get('screenDirection'), 40)}"))
        else:
            issues.append(_issue(scene, "error", "contract_invalid_axis", "契约 axis 必须是对象或方向字符串"))
    if "lighting" in raw:
        lighting = raw.get("lighting")
        if not isinstance(lighting, dict):
            issues.append(_issue(scene, "error", "contract_invalid_lighting", "契约 lighting 必须是对象"))
        elif lighting.get("timeOfDay") is not None and not normalize_time(_first(lighting, "timeOfDay", "time", "period")):
            issues.append(_issue(scene, "error", "contract_invalid_time_of_day", f"契约时段无法识别：{_text(lighting.get('timeOfDay'), 30)}"))
        if isinstance(lighting, dict) and lighting.get("direction") is not None and not normalize_direction(lighting.get("direction")):
            issues.append(_issue(scene, "warning", "contract_invalid_light_direction", f"契约光线方向无法识别：{_text(lighting.get('direction'), 30)}"))
    if "location" in raw:
        location = raw.get("location")
        if not isinstance(location, (dict, list)):
            issues.append(_issue(scene, "error", "contract_invalid_location", "契约 location 必须是对象或锚点列表"))
    if "cast" in raw:
        cast = raw.get("cast")
        if not isinstance(cast, list):
            issues.append(_issue(scene, "error", "contract_invalid_cast", "契约 cast 必须是数组"))
        else:
            for item in cast:
                if isinstance(item, str):
                    name = _text(item, 60)
                elif isinstance(item, dict):
                    name = _text(_first(item, "name", "character"), 60)
                else:
                    issues.append(_issue(scene, "error", "contract_invalid_cast", "契约 cast 条目必须是对象或角色名"))
                    continue
                if not name:
                    issues.append(_issue(scene, "error", "contract_invalid_cast", "契约 cast 条目缺少角色名"))
                elif not names or name not in names:
                    issues.append(_issue(scene, "error", "contract_unknown_cast", f"契约里出现本镜未绑定的角色「{name}」"))
    if "props" in raw:
        props = raw.get("props")
        if not isinstance(props, list):
            issues.append(_issue(scene, "error", "contract_invalid_prop", "契约 props 必须是数组"))
        else:
            for item in props:
                if isinstance(item, str):
                    name = _text(item, 60)
                elif isinstance(item, dict):
                    name = _text(_first(item, "name", "prop", "id"), 60)
                else:
                    issues.append(_issue(scene, "error", "contract_invalid_prop", "契约 props 条目必须是对象或道具名"))
                    continue
                if not name:
                    issues.append(_issue(scene, "error", "contract_invalid_prop", "契约 props 条目缺少道具名"))
                elif isinstance(item, dict) and item.get("state") not in (None, "") and str(item.get("state")).lower() not in PROP_STATES:
                    issues.append(_issue(scene, "warning", "contract_invalid_prop_state", f"道具「{name}」状态无法识别：{_text(item.get('state'), 20)}"))
    if "action" in raw:
        action = raw.get("action")
        if not isinstance(action, (dict, str)):
            issues.append(_issue(scene, "error", "contract_invalid_action", "契约 action 必须是对象或字符串"))
        elif isinstance(action, dict):
            entry = _text(_first(action, "entry", "start"), 300)
            exit_state = _text(_first(action, "exit", "end"), 300)
            scene_entry = _text(scene.get("entryState"), 300)
            scene_exit = _text(scene.get("exitState"), 300)
            if entry and scene_entry and entry not in scene_entry and scene_entry not in entry:
                issues.append(_issue(scene, "warning", "contract_action_mismatch", "契约起幅动作与镜头 entryState 不一致"))
            if exit_state and scene_exit and exit_state not in scene_exit and scene_exit not in exit_state:
                issues.append(_issue(scene, "warning", "contract_action_mismatch", "契约落幅动作与镜头 exitState 不一致"))
    if "dialogue" in raw:
        dialogue = raw.get("dialogue")
        if not isinstance(dialogue, list):
            issues.append(_issue(scene, "error", "contract_invalid_dialogue", "契约 dialogue 必须是数组"))
        else:
            known_speakers = {
                _text(item.get("speaker"), 40)
                for item in (scene.get("dialogue") or [])
                if isinstance(item, dict) and _text(item.get("speaker"), 40)
            }
            for item in dialogue:
                if not isinstance(item, dict):
                    issues.append(_issue(scene, "error", "contract_invalid_dialogue", "契约 dialogue 条目必须是对象"))
                    continue
                speaker = _text(item.get("speaker"), 40)
                if speaker and speaker not in names and speaker not in known_speakers and not item.get("uncast"):
                    issues.append(_issue(scene, "warning", "contract_dialogue_speaker_unknown", f"契约对白说话人「{speaker}」不在本镜角色/台词里"))
    return issues


def raw_contract_errors(
    scene: dict[str, Any],
    raw: Any,
    episode: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    """在规整前检查显式提交的原始契约，避免非法枚举被静默回落到推导值。"""
    probe = dict(scene)
    probe["contract"] = raw
    return [item for item in contract_raw_issues(probe, episode) if item["level"] == "error"]


def preflight_scene(
    scene: dict[str, Any],
    episode: dict[str, Any] | None = None,
    *,
    include_staging: bool = False,
) -> dict[str, Any]:
    """生成前校验：契约结构 + 可选的空间几何（staging）。"""
    episode = episode or {}
    issues = contract_raw_issues(scene, episode)
    if include_staging:
        for item in validate_scene_staging(scene, episode):
            issues.append(
                {
                    "level": item.get("level") or "warning",
                    "code": str(item.get("code") or "staging"),
                    "message": str(item.get("message") or ""),
                    "sceneId": str(scene.get("id") or ""),
                    "kind": "contract",
                }
            )
    errors = [item for item in issues if item["level"] == "error"]
    return {
        "ok": not errors,
        "issues": issues,
        "errors": errors,
        "warnings": [item for item in issues if item["level"] == "warning"],
        "contract": contract_of(scene, episode),
    }


def blocking_message(issues: list[dict[str, Any]], action: str = "生成") -> str:
    messages = [str(item.get("message") or "") for item in issues if item.get("level") == "error"]
    return f"{action}前镜头契约校验未通过：" + "；".join(dict.fromkeys(messages))[:600]


_MOVE_OPPOSITES = {
    "push_in": "pull_out",
    "pull_out": "push_in",
    "pan_left": "pan_right",
    "pan_right": "pan_left",
    "tilt_up": "tilt_down",
    "tilt_down": "tilt_up",
}


def _frame_path(image_id: str, config: Any, library: Any) -> tuple[bool, Any]:
    """返回 (可用, path)。缺 library/config 时视作无法检查。"""
    if not image_id or library is None or config is None:
        return True, None
    try:
        image = library.get_image(image_id)
    except Exception:
        return False, None
    if not image:
        return False, None
    try:
        path = Path(config.images_dir) / str(image.file)
    except Exception:
        return False, None
    try:
        return path.exists(), path
    except Exception:
        return False, None


def postflight_scene(
    scene: dict[str, Any],
    episode: dict[str, Any] | None = None,
    *,
    config: Any = None,
    library: Any = None,
) -> dict[str, Any]:
    """生成后校验：实际镜头参数、提示词运镜、首尾帧/关键帧是否偏离契约。"""
    episode = episode or {}
    contract = contract_of(scene, episode)
    issues: list[dict[str, str]] = []
    declared = contract.get("source") in {"explicit", "generated"}
    if declared:
        actual_size = strict_shot_size(scene.get("shotSize"))
        if actual_size and actual_size != contract.get("shotSize"):
            issues.append(
                _issue(
                    scene,
                    "warning",
                    "contract_shot_size_drift",
                    f"镜头快照景别「{actual_size}」与契约「{contract.get('shotSize')}」不一致；确认以哪个为准。",
                )
            )
        try:
            staging = staging_from_scene(scene, episode)
            feasible = list((staging_derive(staging) or {}).get("feasible") or [])
        except Exception:
            feasible = []
        if (
            feasible
            and scene.get("staging")
            and isinstance(scene.get("staging"), dict)
            and contract.get("shotSize") not in feasible
        ):
            issues.append(
                _issue(
                    scene,
                    "warning",
                    "contract_staging_drift",
                    f"显式空间参数允许的景别是「{'/'.join(feasible)}」，"
                    f"契约写的是「{contract.get('shotSize')}」。",
                )
            )
        move = contract.get("cameraMove")
        opposite = _MOVE_OPPOSITES.get(str(move or ""))
        if opposite:
            # 逐字段看：videoPrompt 可能覆盖旧 prompt 的运镜，别让先出现的词把冲突盖掉。
            for key in ("videoPrompt", "prompt", "camera"):
                value = str(scene.get(key) or "")
                if not value:
                    continue
                actual_move = infer_camera_move(value)
                if actual_move == opposite:
                    issues.append(
                        _issue(
                            scene,
                            "warning",
                            "contract_move_conflict",
                            f"契约运镜是「{CAMERA_MOVE_LABELS.get(move, move)}」，但镜头提示词写的是"
                            f"「{CAMERA_MOVE_LABELS.get(actual_move, actual_move)}」。",
                        )
                    )
                    break

    for role_key, role_label in (("firstFrameImageId", "首帧"), ("lastFrameImageId", "尾帧"), ("keyframeImageId", "关键帧")):
        image_id = str(scene.get(role_key) or "").strip()
        if not image_id:
            continue
        exists, _path = _frame_path(image_id, config, library)
        if not exists:
            issues.append(_issue(scene, "warning", "contract_frame_missing", f"已绑定的{role_label}图片不存在：{image_id}", "continuity"))

    first_id = str(scene.get("firstFrameImageId") or "").strip()
    last_id = str(scene.get("lastFrameImageId") or "").strip()
    if first_id and last_id:
        first_ok, first_path = _frame_path(first_id, config, library)
        last_ok, last_path = _frame_path(last_id, config, library)
        if first_ok and last_ok and first_path and last_path:
            try:
                from .frame_check import compare as compare_frames

                compared = compare_frames(first_path, last_path)
                score = float(compared.get("score") or 0.0)
                verdict = str(compared.get("verdict") or "")
                if score < _FRAME_DRIFT_THRESHOLD or verdict == "差异大":
                    issues.append(
                        _issue(
                            scene,
                            "warning",
                            "contract_frame_drift",
                            f"首尾帧一致性只有 {round(score * 100)}%（{verdict}），视频中段容易变形；"
                            "建议改用首帧派生尾帧，或把这一镜拆开。",
                            "continuity",
                        )
                    )
            except Exception:
                pass
    errors = [item for item in issues if item["level"] == "error"]
    return {
        "ok": not errors,
        "issues": issues,
        "errors": errors,
        "warnings": [item for item in issues if item["level"] == "warning"],
        "contract": contract,
    }


def _ordered_scenes(episode: dict[str, Any]) -> list[dict[str, Any]]:
    scenes = [
        scene
        for scene in (episode.get("scenes") or [])
        if isinstance(scene, dict) and not scene.get("trashed")
    ]
    indexed = list(enumerate(scenes))

    def sort_key(pair: tuple[int, dict[str, Any]]) -> tuple[int, int]:
        position, scene = pair
        try:
            index = int(scene.get("index") or 0)
        except (TypeError, ValueError):
            index = 0
        return (index if index > 0 else 10**9, position)

    return [scene for _, scene in sorted(indexed, key=sort_key)]


def _ledger_row(scene: dict[str, Any], contract: dict[str, Any], order: int) -> dict[str, Any]:
    return {
        "sceneId": str(scene.get("id") or ""),
        "order": order,
        "beatId": str(scene.get("beatId") or ""),
        "title": _text(scene.get("title"), 80),
        "locationId": contract["location"].get("sceneAssetId") or "",
        "locationName": contract["location"].get("name") or "",
        "timeOfDay": contract["lighting"].get("timeOfDay") or "unknown",
        "lightingSources": list(contract["lighting"].get("sources") or []),
        "cast": [
            {
                "name": item.get("name") or "",
                "wardrobe": item.get("wardrobe") or "",
                "lookId": item.get("lookId") or "",
                "screenSide": item.get("screenSide") or "center",
                "facing": item.get("facing") or "unknown",
            }
            for item in (contract.get("cast") or [])
            if isinstance(item, dict)
        ],
        "props": [
            {
                "name": item.get("name") or "",
                "state": item.get("state") or "present",
                "holder": item.get("holder") or "",
            }
            for item in (contract.get("props") or [])
            if isinstance(item, dict)
        ],
        "axis": {
            "line": list((contract.get("axis") or {}).get("line") or []),
            "screenDirection": (contract.get("axis") or {}).get("screenDirection") or "unknown",
            "eyeline": (contract.get("axis") or {}).get("eyeline") or "center",
        },
        "anchors": list(contract["location"].get("anchors") or []),
        "action": {
            "entry": (contract.get("action") or {}).get("entry") or "",
            "exit": (contract.get("action") or {}).get("exit") or "",
        },
        "source": contract.get("source") or "inferred",
    }


def build_ledger_rows(episode: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for order, scene in enumerate(_ordered_scenes(episode), start=1):
        contract = contract_of(scene, episode)
        rows.append(_ledger_row(scene, contract, order))
    return rows


def ledger_payload(episode: dict[str, Any]) -> dict[str, Any]:
    return {
        "schemaVersion": SCHEMA_VERSION,
        "entries": build_ledger_rows(episode),
        "updated": now_iso(),
    }


def _continuity_context(previous: dict[str, Any], scene: dict[str, Any]) -> bool:
    if scene.get("continuityFromSceneId") and str(scene.get("continuityFromSceneId")) == str(previous.get("id")):
        return True
    if scene.get("chainId") and str(scene.get("chainId")) == str(previous.get("chainId")):
        return True
    if previous.get("beatId") and str(previous.get("beatId")) == str(scene.get("beatId")):
        return True
    return False


def _continuity_issues(
    previous: dict[str, Any],
    previous_contract: dict[str, Any],
    scene: dict[str, Any],
    contract: dict[str, Any],
) -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []
    same_context = _continuity_context(previous, scene)
    same_location = bool(
        previous_contract["location"].get("sceneAssetId")
        and previous_contract["location"].get("sceneAssetId")
        == contract["location"].get("sceneAssetId")
    ) or bool(
        previous_contract["location"].get("name")
        and previous_contract["location"].get("name") == contract["location"].get("name")
        and not contract["location"].get("sceneAssetId")
    )
    text = _scene_text(scene)
    action_text = " ".join(
        str(scene.get(key) or "") for key in ("action", "prompt", "videoPrompt", "transition", "script")
    )

    if same_context:
        prev_loc = str(previous_contract["location"].get("sceneAssetId") or "")
        cur_loc = str(contract["location"].get("sceneAssetId") or "")
        if prev_loc and cur_loc and prev_loc != cur_loc:
            issues.append(
                _issue(
                    scene,
                    "warning",
                    "continuity_location_jump",
                    f"同一拍/衔接链里场景从 {prev_loc} 跳到 {cur_loc}；确认是不是该拆成不同节拍或补转场。",
                    "continuity",
                )
            )

    prev_time = str(previous_contract["lighting"].get("timeOfDay") or "unknown")
    cur_time = str(contract["lighting"].get("timeOfDay") or "unknown")
    if (
        (same_context or same_location)
        and prev_time != "unknown"
        and cur_time != "unknown"
        and prev_time != cur_time
    ):
        allowed = bool(scene.get("timeJump")) or bool(_TIME_JUMP_CUES.search(action_text))
        if not allowed:
            issues.append(
                _issue(
                    scene,
                    "warning",
                    "continuity_time_jump",
                    f"时段从「{LIGHT_TIME_LABELS.get(prev_time, prev_time)}」突然变成"
                    f"「{LIGHT_TIME_LABELS.get(cur_time, cur_time)}」，中间没有时间跳转交代。",
                    "continuity",
                )
            )

    prev_cast = {
        str(item.get("name") or ""): item
        for item in previous_contract.get("cast") or []
        if isinstance(item, dict) and item.get("name")
    }
    cur_cast = {
        str(item.get("name") or ""): item
        for item in contract.get("cast") or []
        if isinstance(item, dict) and item.get("name")
    }
    for name, prev_item in prev_cast.items():
        cur_item = cur_cast.get(name)
        if not cur_item:
            continue
        prev_wardrobe = str(prev_item.get("wardrobe") or "")
        cur_wardrobe = str(cur_item.get("wardrobe") or "")
        if (
            (same_context or same_location)
            and prev_wardrobe
            and cur_wardrobe
            and prev_wardrobe != cur_wardrobe
        ):
            if not scene.get("wardrobeChange") and not _WARDROBE_CUES.search(action_text):
                issues.append(
                    _issue(
                        scene,
                        "warning",
                        "continuity_wardrobe_change",
                        f"「{name}」服装从「{prev_wardrobe}」变成「{cur_wardrobe}」，但这一镜没有换装/披衣动作交代。",
                        "continuity",
                    )
                )
        prev_side = str(prev_item.get("screenSide") or "center")
        cur_side = str(cur_item.get("screenSide") or "center")
        moveless = contract.get("cameraMove") not in ("pan_left", "pan_right", "track")
        if (
            same_context
            and same_location
            and prev_side in ("left", "right")
            and cur_side in ("left", "right")
            and prev_side != cur_side
            and moveless
            and not _AXIS_CROSS_CUES.search(text + " " + action_text)
            and not scene.get("axisCross")
        ):
            issues.append(
                _issue(
                    scene,
                    "warning",
                    "continuity_axis_flip",
                    f"「{name}」从画面{'左' if prev_side == 'left' else '右'}侧跳到"
                    f"{'左' if cur_side == 'left' else '右'}侧，机位没有横移/越轴交代；检查 180° 轴线。",
                    "continuity",
                )
            )

    if same_context:
        prev_props = {
            str(item.get("name") or ""): item
            for item in previous_contract.get("props") or []
            if isinstance(item, dict) and item.get("name")
        }
        cur_props = {
            str(item.get("name") or ""): item
            for item in contract.get("props") or []
            if isinstance(item, dict) and item.get("name")
        }
        for name, prev_prop in prev_props.items():
            if prev_prop.get("state") == "missing":
                continue
            cur_prop = cur_props.get(name)
            if cur_prop is None:
                if contract.get("source") in {"explicit", "generated"} and not _TRANSFER_CUES.search(action_text):
                    issues.append(
                        _issue(
                            scene,
                            "warning",
                            "continuity_prop_disappeared",
                            f"上一镜还在场的道具「{name}」这一镜消失了，且没有放下/收起/丢弃的动作。",
                            "continuity",
                        )
                    )
                continue
            prev_holder = str(prev_prop.get("holder") or "")
            cur_holder = str(cur_prop.get("holder") or "")
            if prev_holder and cur_holder and prev_holder != cur_holder and not _TRANSFER_CUES.search(action_text):
                issues.append(
                    _issue(
                        scene,
                        "warning",
                        "continuity_prop_holder_change",
                        f"道具「{name}」从「{prev_holder}」手里变到「{cur_holder}」手里，却没有递/接/放的动作。",
                        "continuity",
                    )
                )
            prev_state = str(prev_prop.get("state") or "")
            cur_state = str(cur_prop.get("state") or "")
            if (
                prev_state == "held"
                and cur_state in ("on_table", "present")
                and not _TRANSFER_CUES.search(action_text)
            ):
                issues.append(
                    _issue(
                        scene,
                        "warning",
                        "continuity_prop_state_jump",
                        f"道具「{name}」从手持变成放置/在场，但没有放下或递出的动作。",
                        "continuity",
                    )
                )

    if same_location:
        prev_anchors = set(previous_contract["location"].get("anchors") or [])
        cur_anchors = set(contract["location"].get("anchors") or [])
        prev_inferred = set(previous_contract.get("inferredFields") or [])
        cur_inferred = set(contract.get("inferredFields") or [])
        if (
            prev_anchors
            and cur_anchors
            and not (prev_anchors & cur_anchors)
            and not ("location" in prev_inferred and "location" in cur_inferred)
        ):
            issues.append(
                _issue(
                    scene,
                    "warning",
                    "continuity_anchor_drift",
                    f"同一地点 {contract['location'].get('name') or contract['location'].get('sceneAssetId')} "
                    f"的场景锚点从「{'、'.join(sorted(prev_anchors))}」全换成「{'、'.join(sorted(cur_anchors))}」；确认空间没有悄悄重建。",
                    "continuity",
                )
            )
    return issues


def _summary_counts(issues: list[dict[str, str]]) -> dict[str, int]:
    codes = [item.get("code") or "" for item in issues]
    return {
        "timeJumps": codes.count("continuity_time_jump"),
        "wardrobeChanges": codes.count("continuity_wardrobe_change"),
        "propChanges": codes.count("continuity_prop_holder_change")
        + codes.count("continuity_prop_disappeared")
        + codes.count("continuity_prop_state_jump"),
        "axisFlips": codes.count("continuity_axis_flip"),
        "locationJumps": codes.count("continuity_location_jump"),
        "anchorDrifts": codes.count("continuity_anchor_drift"),
        "frameDrifts": codes.count("contract_frame_drift"),
    }


def audit_episode(
    episode: dict[str, Any],
    *,
    include_staging: bool = False,
    postflight: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """整集镜头契约 + 连续性账本体检（只读）。"""
    scenes = _ordered_scenes(episode)
    scene_results: list[dict[str, Any]] = []
    ledger: list[dict[str, Any]] = []
    contract_issues: list[dict[str, str]] = []
    continuity_issues: list[dict[str, str]] = []
    previous_scene: dict[str, Any] | None = None
    previous_contract: dict[str, Any] | None = None
    postflight = postflight or {}
    for order, scene in enumerate(scenes, start=1):
        contract = contract_of(scene, episode)
        preflight = preflight_scene(scene, episode, include_staging=include_staging)
        issues = list(preflight["issues"])
        if previous_scene is not None and previous_contract is not None:
            issues.extend(_continuity_issues(previous_scene, previous_contract, scene, contract))
        post = postflight.get(str(scene.get("id") or ""))
        if isinstance(post, dict):
            issues.extend(post.get("issues") or [])
        for item in issues:
            if item.get("kind") == "continuity":
                continuity_issues.append(item)
            else:
                contract_issues.append(item)
        scene_results.append(
            {
                "sceneId": str(scene.get("id") or ""),
                "order": order,
                "title": _text(scene.get("title"), 80),
                "beatId": str(scene.get("beatId") or ""),
                "source": contract.get("source") or "inferred",
                "contract": contract,
                "issues": issues,
            }
        )
        ledger.append(_ledger_row(scene, contract, order))
        previous_scene = scene
        previous_contract = contract
    all_issues = contract_issues + continuity_issues
    counts = _summary_counts(all_issues)
    declared = sum(
        1 for item in scene_results if item["source"] in {"explicit", "generated"}
    )
    summary = {
        "sceneCount": len(scene_results),
        "declaredContracts": declared,
        "explicitContracts": sum(1 for item in scene_results if item["source"] == "explicit"),
        "generatedContracts": sum(1 for item in scene_results if item["source"] == "generated"),
        "inferredContracts": sum(1 for item in scene_results if item["source"] == "inferred"),
        "errors": sum(1 for item in all_issues if item.get("level") == "error"),
        "warnings": sum(1 for item in all_issues if item.get("level") == "warning"),
        "contractErrors": sum(1 for item in contract_issues if item.get("level") == "error"),
        "contractWarnings": sum(1 for item in contract_issues if item.get("level") == "warning"),
        "continuityErrors": sum(1 for item in continuity_issues if item.get("level") == "error"),
        "continuityWarnings": sum(1 for item in continuity_issues if item.get("level") == "warning"),
        **counts,
    }
    return {
        "schemaVersion": SCHEMA_VERSION,
        "episodeId": str(episode.get("id") or ""),
        "summary": summary,
        "scenes": scene_results,
        "ledger": ledger,
        "issues": all_issues,
        "contractIssues": contract_issues,
        "continuityIssues": continuity_issues,
    }


def episode_state(
    episode: dict[str, Any],
    *,
    stage: str = "preflight",
    config: Any = None,
    library: Any = None,
) -> dict[str, Any]:
    """API/服务层入口：preflight / postflight / both。"""
    normalized = str(stage or "preflight").strip().lower()
    if normalized not in {"preflight", "postflight", "both"}:
        normalized = "preflight"
    post_results: dict[str, Any] = {}
    if normalized in {"postflight", "both"}:
        for scene in _ordered_scenes(episode):
            post_results[str(scene.get("id") or "")] = postflight_scene(
                scene, episode, config=config, library=library
            )
    audit = audit_episode(
        episode,
        include_staging=True,
        postflight=post_results if post_results else None,
    )
    post_issues = [
        issue
        for result in post_results.values()
        for issue in (result.get("issues") or [])
    ]
    if post_results:
        # audit_episode 已把 postflight issues 并入 summary/errors/warnings，这里只补细分字段，
        # 不能再加一次总数，否则"生成后校验"会被重复计数。
        audit["summary"]["postflightErrors"] = sum(
            1 for item in post_issues if item.get("level") == "error"
        )
        audit["summary"]["postflightWarnings"] = sum(
            1 for item in post_issues if item.get("level") == "warning"
        )
        # postflight 附到对应镜头结果，前端/Agent 能逐镜看
        by_id = {item["sceneId"]: item for item in audit["scenes"]}
        for scene_id, result in post_results.items():
            if scene_id in by_id:
                by_id[scene_id]["postflight"] = {
                    "ok": result.get("ok"),
                    "issues": result.get("issues") or [],
                }
    return {
        "schemaVersion": SCHEMA_VERSION,
        "episodeId": str(episode.get("id") or ""),
        "stage": normalized,
        "summary": audit["summary"],
        "scenes": audit["scenes"],
        "ledger": audit["ledger"],
        "issues": audit["issues"],
        "preflight": audit,
        "postflight": (
            {
                "scenes": list(post_results.values()),
                "issues": post_issues,
                "errors": sum(1 for item in post_issues if item.get("level") == "error"),
                "warnings": sum(1 for item in post_issues if item.get("level") == "warning"),
            }
            if post_results
            else None
        ),
    }


def prompt_block(contract: dict[str, Any] | None, *, force: bool = False) -> str:
    """镜头契约 → 生成提示词里的锁定块。旧项目的推导契约默认不注入，保持原提示词。"""
    if not isinstance(contract, dict):
        return ""
    if not force and contract.get("source") not in {"explicit", "generated"}:
        return ""
    parts: list[str] = []
    shot_size = _text(contract.get("shotSize"), 20)
    angle = CAMERA_ANGLE_LABELS.get(str(contract.get("cameraAngle") or ""), "")
    lens = contract.get("focalLengthMm")
    move = CAMERA_MOVE_LABELS.get(str(contract.get("cameraMove") or ""), "")
    shot_bits = [part for part in (shot_size, angle, f"{lens}mm" if lens else "", move) if part]
    if shot_bits:
        parts.append("镜头：" + " / ".join(shot_bits))
    axis = contract.get("axis") if isinstance(contract.get("axis"), dict) else {}
    direction = SCREEN_DIRECTION_LABELS.get(str(axis.get("screenDirection") or "unknown"), "")
    line = [str(value) for value in (axis.get("line") or []) if str(value).strip()]
    if line or direction not in ("", "未指定"):
        axis_bits = []
        if line:
            axis_bits.append("轴线 " + "↔".join(line[:2]))
        if direction and direction != "未指定":
            axis_bits.append(direction)
        if axis_bits:
            parts.append("方向：" + "，".join(axis_bits))
    lighting = contract.get("lighting") if isinstance(contract.get("lighting"), dict) else {}
    time_label = LIGHT_TIME_LABELS.get(str(lighting.get("timeOfDay") or "unknown"), "")
    sources = [str(value) for value in (lighting.get("sources") or []) if str(value).strip()]
    light_direction = LIGHT_DIRECTION_LABELS.get(str(lighting.get("direction") or "unknown"), "")
    light_bits = [
        part
        for part in (
            time_label if time_label != "未指定" else "",
            "、".join(sources[:3]),
            light_direction if light_direction != "未指定" else "",
        )
        if part
    ]
    if light_bits:
        parts.append("光线：" + " / ".join(light_bits))
    location = contract.get("location") if isinstance(contract.get("location"), dict) else {}
    anchors = [str(value) for value in (location.get("anchors") or []) if str(value).strip()]
    if anchors:
        parts.append("场景锚点：" + "、".join(anchors[:6]))
    cast = contract.get("cast") if isinstance(contract.get("cast"), list) else []
    cast_bits: list[str] = []
    for item in cast:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        side = SCREEN_SIDE_LABELS.get(str(item.get("screenSide") or "center"), "")
        facing = FACING_LABELS.get(str(item.get("facing") or "unknown"), "")
        wardrobe = _text(item.get("wardrobe"), 40)
        extras = "，".join(part for part in (side, facing, wardrobe) if part and part not in ("未指定",))
        cast_bits.append(f"{item['name']}（{extras}）" if extras else str(item["name"]))
    if cast_bits:
        parts.append("角色：" + "；".join(cast_bits[:4]))
    props = contract.get("props") if isinstance(contract.get("props"), list) else []
    prop_bits = []
    for item in props:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        state = PROP_STATE_LABELS.get(str(item.get("state") or "present"), "")
        holder = _text(item.get("holder"), 30)
        desc = f"{item['name']}（{state}{'·' + holder if holder else ''}）"
        prop_bits.append(desc)
    if prop_bits:
        parts.append("道具：" + "、".join(prop_bits[:6]))
    action = contract.get("action") if isinstance(contract.get("action"), dict) else {}
    entry = _text(action.get("entry"), 160)
    exit_state = _text(action.get("exit"), 160)
    if entry or exit_state:
        action_bits = []
        if entry:
            action_bits.append(f"起幅：{entry}")
        if exit_state:
            action_bits.append(f"落幅：{exit_state}")
        parts.append("动作：" + "；".join(action_bits))
    dialogue = contract.get("dialogue") if isinstance(contract.get("dialogue"), list) else []
    dialogue_bits = []
    for item in dialogue[:4]:
        if not isinstance(item, dict):
            continue
        speaker = _text(item.get("speaker"), 30)
        emotion = _text(item.get("emotion"), 30)
        if speaker and emotion and emotion != "neutral":
            dialogue_bits.append(f"{speaker}={emotion}")
    if dialogue_bits:
        parts.append("对白情绪：" + "、".join(dialogue_bits))
    if not parts:
        return ""
    return "镜头契约（必须遵守）：" + "；".join(parts) + "。"


def _contract_metrics_from_state(state: dict[str, Any]) -> dict[str, Any]:
    summary = state.get("summary") or {}
    scenes = []
    for item in state.get("scenes") or []:
        contract = item.get("contract") or {}
        scenes.append(
            {
                "id": str(item.get("sceneId") or ""),
                "order": int(item.get("order") or 0),
                "source": str(item.get("source") or "inferred"),
                "shotSize": str(contract.get("shotSize") or ""),
                "cameraAngle": str(contract.get("cameraAngle") or ""),
                "cameraMove": str(contract.get("cameraMove") or ""),
                "focalLengthMm": contract.get("focalLengthMm"),
                "timeOfDay": str((contract.get("lighting") or {}).get("timeOfDay") or "unknown"),
                "castCount": len(contract.get("cast") or []),
                "propCount": len(contract.get("props") or []),
                "issueCodes": sorted(
                    str(issue.get("code") or "")
                    for issue in (item.get("issues") or [])
                    if issue.get("code")
                ),
            }
        )
    ledger = []
    for row in state.get("ledger") or []:
        ledger.append(
            {
                "id": str(row.get("sceneId") or ""),
                "order": int(row.get("order") or 0),
                "locationId": str(row.get("locationId") or ""),
                "timeOfDay": str(row.get("timeOfDay") or "unknown"),
                "axisDirection": str((row.get("axis") or {}).get("screenDirection") or "unknown"),
                "cast": [
                    {
                        "name": str(cast.get("name") or ""),
                        "wardrobe": str(cast.get("wardrobe") or ""),
                        "screenSide": str(cast.get("screenSide") or "center"),
                    }
                    for cast in (row.get("cast") or [])
                ],
                "props": [
                    {
                        "name": str(prop.get("name") or ""),
                        "state": str(prop.get("state") or "present"),
                        "holder": str(prop.get("holder") or ""),
                    }
                    for prop in (row.get("props") or [])
                ],
            }
        )
    counts = _summary_counts(state.get("issues") or [])
    return {
        "episodeId": str(state.get("episodeId") or ""),
        "summary": {
            "sceneCount": int(summary.get("sceneCount") or 0),
            "declaredContracts": int(summary.get("declaredContracts") or 0),
            "explicitContracts": int(summary.get("explicitContracts") or 0),
            "generatedContracts": int(summary.get("generatedContracts") or 0),
            "inferredContracts": int(summary.get("inferredContracts") or 0),
            "errors": int(summary.get("errors") or 0),
            "warnings": int(summary.get("warnings") or 0),
            "contractErrors": int(summary.get("contractErrors") or 0),
            "contractWarnings": int(summary.get("contractWarnings") or 0),
            "continuityErrors": int(summary.get("continuityErrors") or 0),
            "continuityWarnings": int(summary.get("continuityWarnings") or 0),
            **counts,
        },
        "scenes": scenes,
        "ledger": ledger,
        "issues": sorted(
            [
                {
                    "sceneId": str(issue.get("sceneId") or ""),
                    "level": str(issue.get("level") or ""),
                    "code": str(issue.get("code") or ""),
                }
                for issue in (state.get("issues") or [])
            ],
            key=lambda item: (item["sceneId"], item["level"], item["code"]),
        ),
    }


def golden_metrics(
    episode: dict[str, Any],
    *,
    config: Any = None,
    library: Any = None,
) -> dict[str, Any]:
    """黄金集离线回归用：稳定、无时间戳的镜头契约/账本指标。"""
    state = episode_state(episode, stage="both", config=config, library=library)
    return _contract_metrics_from_state(state)


class ShotContractMixin:
    """Shot Contract + 连续性账本的服务方法（EpisodeService 混入）。"""

    def shot_contract_state(self, episode_id: str, stage: str = "preflight") -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            saved = episode.get("continuityLedger")
        state = episode_state(
            episode, stage=stage, config=self.config, library=self.library
        )
        state["savedLedgerUpdatedAt"] = (
            str(saved.get("updated") or "") if isinstance(saved, dict) else ""
        )
        return state

    def validate_shot_contracts(
        self,
        episode_id: str,
        *,
        stage: str = "preflight",
        refresh_ledger: bool = False,
    ) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            state = episode_state(
                episode, stage=stage, config=self.config, library=self.library
            )
            if refresh_ledger:
                episode["continuityLedger"] = {
                    "schemaVersion": SCHEMA_VERSION,
                    "entries": state.get("ledger") or [],
                    "updated": now_iso(),
                }
                self._save(episode)
                state["savedLedgerUpdatedAt"] = episode["continuityLedger"]["updated"]
            return state

    def refresh_continuity_ledger(self, episode_id: str) -> dict[str, Any]:
        return self.validate_shot_contracts(episode_id, stage="preflight", refresh_ledger=True)

    def update_scene_contract(
        self,
        episode_id: str,
        scene_id: str,
        raw: Any,
    ) -> dict[str, Any]:
        """手改镜头契约；空对象/None 清除契约回到推导模式。"""
        if isinstance(raw, dict) and "contract" in raw and len(raw) == 1:
            raw = raw.get("contract")
        with self.lock:
            episode = self._load(episode_id)
            scene = next(
                (
                    item
                    for item in (episode.get("scenes") or [])
                    if isinstance(item, dict) and str(item.get("id")) == str(scene_id)
                ),
                None,
            )
            if not scene:
                raise KeyError("分镜不存在")
            if raw in (None, "", {}):
                scene.pop("contract", None)
            else:
                if not isinstance(raw, dict):
                    raise ValueError("镜头契约必须是 JSON 对象")
                errors = raw_contract_errors(scene, raw, episode)
                if errors:
                    raise ValueError(blocking_message(errors, "保存"))
                scene["contract"] = normalize_contract(
                    raw, scene, episode, source="explicit"
                )
            scene["updated"] = now_iso()
            episode["continuityLedger"] = ledger_payload(episode)
            self._save(episode)
            return self._public(episode)

    def scene_previs(self, episode_id: str, scene_id: str) -> dict[str, Any]:
        """读取单镜白模控制覆盖（未设置时返回空对象）。"""
        from .previs_world import normalize_previs_override

        with self.lock:
            episode = self._load(episode_id)
            scene = next(
                (
                    item
                    for item in (episode.get("scenes") or [])
                    if isinstance(item, dict) and str(item.get("id")) == str(scene_id)
                ),
                None,
            )
            if not scene:
                raise KeyError("分镜不存在")
            raw = scene.get("previs")
            previs: dict[str, Any] = {}
            if raw:
                try:
                    previs = normalize_previs_override(raw)
                except ValueError:
                    previs = {}
            return {
                "episodeId": str(episode_id),
                "sceneId": str(scene_id),
                "previs": previs,
                "hasOverride": bool(previs),
            }

    def update_scene_previs(
        self,
        episode_id: str,
        scene_id: str,
        raw: Any,
    ) -> dict[str, Any]:
        """保存/清除单镜白模控制覆盖；优先级高于分镜镜头契约与原文推断。"""
        from .previs_world import normalize_previs_override

        if isinstance(raw, dict) and "previs" in raw and len(raw) == 1:
            raw = raw.get("previs")
        with self.lock:
            episode = self._load(episode_id)
            scene = next(
                (
                    item
                    for item in (episode.get("scenes") or [])
                    if isinstance(item, dict) and str(item.get("id")) == str(scene_id)
                ),
                None,
            )
            if not scene:
                raise KeyError("分镜不存在")
            if raw in (None, "", {}):
                scene.pop("previs", None)
                normalized: dict[str, Any] = {}
            else:
                if not isinstance(raw, dict):
                    raise ValueError("白模控制必须是 JSON 对象")
                normalized = normalize_previs_override(raw)
                if normalized:
                    scene["previs"] = normalized
                else:
                    scene.pop("previs", None)
            scene["updated"] = now_iso()
            self._save(episode)
            return {
                "episode": self._public(episode),
                "sceneId": str(scene_id),
                "previs": normalized,
                "hasOverride": bool(normalized),
            }

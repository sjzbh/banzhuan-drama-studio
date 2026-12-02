"""Tone layer: the taste of a show, separate from its art style.

The rest of the pipeline already answers "what does this shot look like?".
This module answers "what does this show feel like?" and, more importantly,
"how far may one scene drift from that before it stops being the same show?".

Design constraints
------------------
* Pure standard library.  It must stay testable without a model or a GPU.
* Backward compatible: no ``tone`` on a project means every render function
  returns an empty string and the old prompts are byte-for-byte unchanged.
* Physical facts, not adjectives: the S4 shot grammar forbids "happy / sad"
  as camera instructions, so the rendered blocks talk about rate, pause,
  completion, lens, light, silence and dB.
* Scene only writes a delta.  Home is owned by the project/season; a scene
  can be clamped, never promoted to a different genre.
"""

from __future__ import annotations

import copy
import re
from typing import Any

AXES: tuple[str, ...] = (
    "bright",
    "energy",
    "control",
    "warmth",
    "weight",
    "stylization",
)

AXIS_LABELS: dict[str, str] = {
    "bright": "明暗",
    "energy": "能量",
    "control": "控制",
    "warmth": "温度",
    "weight": "重量",
    "stylization": "表演",
}

AXIS_HINTS: dict[str, tuple[str, str]] = {
    "bright": ("阴郁 / 悲 / 压迫", "明亮 / 喜 / 暖"),
    "energy": ("静 / 缓 / 沉", "动 / 快 / 炸"),
    "control": ("弱 / 被压 / 退让", "强 / 主导 / 压迫"),
    "warmth": ("冷 / 疏 / 公事", "暖 / 亲 / 调情"),
    "weight": ("轻 / 飘 / 游戏", "重 / 实 / 血"),
    "stylization": ("收着 / 生活化", "夸张 / 舞台 / 漫画"),
}

DEFAULT_EXCURSION: dict[str, float] = {
    "bright": 0.18,
    "energy": 0.20,
    "control": 0.12,
    "warmth": 0.18,
    "weight": 0.15,
    "stylization": 0.10,
}

# Scene function -> default delta.  Positive bright = lighter; positive weight
# = heavier.  These are suggestions; an explicit scene.tone.delta wins.
FUNCTION_DELTAS: dict[str, dict[str, float]] = {
    "建立": {"bright": 0.0, "energy": -0.05, "control": 0.05, "warmth": 0.0, "weight": 0.0, "stylization": -0.05},
    "升级": {"bright": -0.05, "energy": 0.10, "control": 0.05, "warmth": -0.05, "weight": 0.05, "stylization": 0.0},
    "揭示": {"bright": -0.10, "energy": 0.05, "control": 0.10, "warmth": -0.05, "weight": 0.10, "stylization": -0.05},
    "爆发": {"bright": -0.15, "energy": 0.25, "control": 0.10, "warmth": -0.10, "weight": 0.10, "stylization": 0.05},
    "喘息": {"bright": 0.15, "energy": -0.10, "control": -0.10, "warmth": 0.15, "weight": -0.15, "stylization": 0.05},
    "收束": {"bright": 0.05, "energy": -0.10, "control": 0.0, "warmth": 0.10, "weight": -0.05, "stylization": -0.05},
    "钩子": {"bright": -0.20, "energy": 0.10, "control": 0.05, "warmth": -0.10, "weight": 0.15, "stylization": 0.0},
}

FUNCTION_KEYWORDS: dict[str, tuple[str, ...]] = {
    "喘息": ("放松", "笑", "喘", "庆", "和好", "拥抱", "玩笑", "打趣", "日常", "休息", "喝茶", "干杯"),
    "收束": ("结束", "葬", "墓", "告别", "离开", "收刀", "落幕", "散场", "最后一", "回岸"),
    "揭示": ("真相", "发现", "秘密", "揭示", "认出", "坦白", "揭开"),
    "爆发": ("杀", "血", "打", "冲", "吼", "崩", "断", "砸", "爆", "追", "逃"),
    "钩子": ("悬念", "突然", "门开", "电话", "黑屏", "不对劲", "谁", "脚步声"),
}

PRESETS: dict[str, dict[str, Any]] = {
    "sweet": {
        "label": "甜宠轻喜",
        "aliases": ("甜宠", "甜", "轻喜", "甜宠轻喜", "sweet"),
        "description": "轻、暖、近，笑到眼角",
        "home": {"bright": 0.78, "energy": 0.55, "control": 0.42, "warmth": 0.85, "weight": 0.22, "stylization": 0.55},
        "never": ("播音腔", "冷脸", "长静默", "低饱和丧乐", "说教"),
        "voice": {"rate": 1.04, "pitch": 1.5, "breath": 0.30, "volume": -1.0},
        "music": "轻拨弦 / 木琴 / 小房间混响，少低频",
    },
    "gag": {
        "label": "沙雕狂欢",
        "aliases": ("沙雕", "喜剧", "搞笑", "狂欢", "gag"),
        "description": "快、怪、响，允许变形",
        "home": {"bright": 0.85, "energy": 0.85, "control": 0.50, "warmth": 0.60, "weight": 0.18, "stylization": 0.95},
        "never": ("长镜头", "沉重低频", "正剧式停顿", "慢推"),
        "voice": {"rate": 1.08, "pitch": 2.0, "breath": 0.20, "volume": 0.0},
        "music": "卡通音效 / 弹跳贝斯，鼓点跟着梗走",
    },
    "shonen": {
        "label": "热血爽文",
        "aliases": ("热血", "爽文", "战斗", "少年", "shonen"),
        "description": "硬、快、向前压",
        "home": {"bright": 0.60, "energy": 0.86, "control": 0.72, "warmth": 0.42, "weight": 0.55, "stylization": 0.62},
        "never": ("撒娇", "拖长音", "软绵绵的腰", "没完没了的解释"),
        "voice": {"rate": 1.00, "pitch": -0.5, "breath": 0.15, "volume": 1.0},
        "music": "鼓 / 铜管 / 低频脉冲，落点干脆",
    },
    "intrigue": {
        "label": "权谋肃杀",
        "aliases": ("权谋", "肃杀", "朝堂", "宫斗", "intrigue"),
        "description": "冷、慢、静，话少而重",
        "home": {"bright": 0.28, "energy": 0.42, "control": 0.78, "warmth": 0.22, "weight": 0.78, "stylization": 0.22},
        "never": ("大笑", "环绕", "满屏暖黄", "叠词", "撒娇"),
        "voice": {"rate": 0.92, "pitch": -1.5, "breath": 0.25, "volume": -2.0},
        "music": "低频 drone + 单件弦乐，少鼓",
    },
    "tragic": {
        "label": "悲怆沉重",
        "aliases": ("悲怆", "沉重", "悲剧", "丧", "tragic"),
        "description": "暗、慢、空，声音先塌",
        "home": {"bright": 0.14, "energy": 0.24, "control": 0.30, "warmth": 0.34, "weight": 0.95, "stylization": 0.18},
        "never": ("俏皮话", "快切", "高饱和", "欢快配乐", "哭喊"),
        "voice": {"rate": 0.85, "pitch": -2.5, "breath": 0.40, "volume": -3.0},
        "music": "单件大提琴 / 低频 / 留白，宁可没有",
    },
    "suspense": {
        "label": "悬疑压迫",
        "aliases": ("悬疑", "惊悚", "压迫", "suspense"),
        "description": "藏、等、逼近",
        "home": {"bright": 0.30, "energy": 0.52, "control": 0.62, "warmth": 0.20, "weight": 0.72, "stylization": 0.28},
        "never": ("解释性台词", "暖光", "喜剧音效", "全知视角"),
        "voice": {"rate": 0.94, "pitch": -1.0, "breath": 0.20, "volume": -2.0},
        "music": "低频轰鸣 / 心跳 / 耳鸣，留大量静音",
    },
    "healing": {
        "label": "治愈日常",
        "aliases": ("治愈", "日常", "温暖", "healing"),
        "description": "软、慢、生活痕迹",
        "home": {"bright": 0.66, "energy": 0.32, "control": 0.38, "warmth": 0.82, "weight": 0.28, "stylization": 0.32},
        "never": ("强冲突", "血腥", "压迫低音", "快切"),
        "voice": {"rate": 0.94, "pitch": 0.5, "breath": 0.28, "volume": -1.0},
        "music": "木吉他 / 钢琴 / 环境声，少鼓",
    },
    "flirt": {
        "label": "暧昧拉扯",
        "aliases": ("暧昧", "拉扯", "恋爱", "调情", "flirt"),
        "description": "近、轻、停顿多",
        "home": {"bright": 0.56, "energy": 0.38, "control": 0.48, "warmth": 0.86, "weight": 0.38, "stylization": 0.40},
        "never": ("直白告白", "快切", "大音量", "当众表演"),
        "voice": {"rate": 0.92, "pitch": 0.5, "breath": 0.40, "volume": -2.5},
        "music": "近讲气声 / 单件钢琴 / 长混响，留白",
    },
    "cold": {
        "label": "冷峻纪实",
        "aliases": ("冷峻", "纪实", "现实", "cold"),
        "description": "不修饰、不解释",
        "home": {"bright": 0.32, "energy": 0.40, "control": 0.60, "warmth": 0.30, "weight": 0.62, "stylization": 0.18},
        "never": ("煽情配乐", "慢动作", "滤镜", "独白解释"),
        "voice": {"rate": 0.95, "pitch": -1.0, "breath": 0.15, "volume": -1.5},
        "music": "现场环境声优先，音乐只做底",
    },
    "dark_comedy": {
        "label": "荒诞黑色",
        "aliases": ("荒诞", "黑色幽默", "黑色", "darkcomedy", "dark_comedy"),
        "description": "冷幽默、突然见血",
        "home": {"bright": 0.36, "energy": 0.58, "control": 0.55, "warmth": 0.28, "weight": 0.58, "stylization": 0.78},
        "never": ("罐头笑声", "解释笑点", "卖萌", "温情收尾"),
        "voice": {"rate": 1.02, "pitch": 0.0, "breath": 0.20, "volume": 0.0},
        "music": "小调 / 不协和拨弦 / 突然静音",
    },
    "carnival": {
        "label": "狂欢庆典",
        "aliases": ("狂欢", "庆典", "群像", "carnival"),
        "description": "满、亮、群像",
        "home": {"bright": 0.88, "energy": 0.88, "control": 0.55, "warmth": 0.70, "weight": 0.25, "stylization": 0.80},
        "never": ("单人长镜", "低频压迫", "冷色", "安静"),
        "voice": {"rate": 1.08, "pitch": 2.0, "breath": 0.20, "volume": 1.0},
        "music": "群鼓 / 铜管 / 人声采样，满编",
    },
    "epic": {
        "label": "史诗庄严",
        "aliases": ("史诗", "庄严", "宏大", "epic"),
        "description": "大、慢、仪式感",
        "home": {"bright": 0.45, "energy": 0.55, "control": 0.80, "warmth": 0.35, "weight": 0.85, "stylization": 0.45},
        "never": ("轻浮玩笑", "快切", "小清新", "手持乱晃"),
        "voice": {"rate": 0.88, "pitch": -1.5, "breath": 0.25, "volume": 1.0},
        "music": "合唱 / 长号 / 大鼓，留长混响",
    },
}

PRESET_LOOKUP: dict[str, str] = {}
for _key, _preset in PRESETS.items():
    PRESET_LOOKUP[_key.casefold()] = _key
    for _alias in _preset.get("aliases") or ():
        PRESET_LOOKUP[str(_alias).casefold()] = _key
    PRESET_LOOKUP[str(_preset["label"]).casefold()] = _key


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------


def _clamp(value: Any, low: float = 0.0, high: float = 1.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return low
    return max(low, min(high, number))


def clamp(value: Any, low: float = 0.0, high: float = 1.0) -> float:
    """Public numeric clamp used by the API when patching scene deltas."""
    return _clamp(value, low, high)


def _clean_text(value: Any, limit: int = 400) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _axis_dict(value: Any, fallback: dict[str, float] | None = None) -> dict[str, float]:
    source = value if isinstance(value, dict) else {}
    fallback = fallback or {}
    return {axis: _clamp(source.get(axis, fallback.get(axis, 0.5))) for axis in AXES}


def normalize_key(value: Any) -> str:
    """Return a canonical preset key, or '' when the input is not known."""
    text = _clean_text(value, 80)
    if not text:
        return ""
    key = PRESET_LOOKUP.get(text.casefold())
    if key:
        return key
    # Accept "权谋肃杀 · 第三集" or "tone:intrigue" without guessing too hard.
    for token in re.split(r"[·/|:：\s]+", text):
        found = PRESET_LOOKUP.get(token.casefold())
        if found:
            return found
    return ""


def options() -> list[dict[str, Any]]:
    """Compact preset list for the UI."""
    result = []
    for key, preset in PRESETS.items():
        result.append(
            {
                "key": key,
                "label": preset["label"],
                "description": preset["description"],
                "home": dict(preset["home"]),
                "never": list(preset["never"]),
                "voice": dict(preset["voice"]),
                "music": preset["music"],
            }
        )
    return result


# ---------------------------------------------------------------------------
# tone construction
# ---------------------------------------------------------------------------


def default_tone(key: str) -> dict[str, Any] | None:
    clean = normalize_key(key)
    if not clean:
        return None
    preset = PRESETS[clean]
    home = _axis_dict(preset["home"])
    excursion = _axis_dict(preset.get("excursion"), DEFAULT_EXCURSION)
    floor = {axis: max(0.0, round(home[axis] - excursion[axis], 4)) for axis in AXES}
    ceiling = {axis: min(1.0, round(home[axis] + excursion[axis], 4)) for axis in AXES}
    return {
        "key": clean,
        "label": preset["label"],
        "description": preset["description"],
        "home": home,
        "excursion": excursion,
        "floor": floor,
        "ceiling": ceiling,
        "never": list(preset.get("never") or ()),
        "anchors": [],
        "voice": dict(preset.get("voice") or {}),
        "music": str(preset.get("music") or ""),
        "deltaScale": 1.0,
    }


def coerce_tone(value: Any, key: str = "") -> dict[str, Any] | None:
    """Normalize a stored/user tone object without mutating the input.

    Accepts a preset key, a dict with ``key``/``home``, or a dict that only has
    ``home`` (custom tone).  Returns ``None`` when there is nothing usable.
    """
    if value is None:
        return default_tone(key)
    if isinstance(value, str):
        return default_tone(value) or default_tone(key)

    if not isinstance(value, dict):
        return default_tone(key)

    raw_key = value.get("key") or value.get("toneKey") or key
    clean_key = normalize_key(raw_key)
    base = default_tone(clean_key) if clean_key else None

    has_home = isinstance(value.get("home"), dict) and bool(value.get("home"))
    if base is None and not has_home:
        return None

    if base is None:
        # Custom tone: start from a neutral canvas, then let the caller's home
        # and rules define the show.  Neutral is 0.5 on every axis.
        base = {
            "key": "custom",
            "label": _clean_text(value.get("label") or "自定义基调", 40) or "自定义基调",
            "description": _clean_text(value.get("description") or "", 120),
            "home": {axis: 0.5 for axis in AXES},
            "excursion": dict(DEFAULT_EXCURSION),
            "floor": {axis: 0.5 - DEFAULT_EXCURSION[axis] for axis in AXES},
            "ceiling": {axis: 0.5 + DEFAULT_EXCURSION[axis] for axis in AXES},
            "never": [],
            "anchors": [],
            "voice": {},
            "music": "",
            "deltaScale": 1.0,
        }

    tone = copy.deepcopy(base)
    if value.get("label"):
        tone["label"] = _clean_text(value.get("label"), 40) or tone["label"]
    if value.get("description"):
        tone["description"] = _clean_text(value.get("description"), 160)
    if isinstance(value.get("home"), dict):
        tone["home"] = _axis_dict(value["home"], tone["home"])
    if isinstance(value.get("excursion"), dict):
        tone["excursion"] = _axis_dict(value["excursion"], tone["excursion"])
        # Keep excursion positive and small; it is a permission, not a target.
        tone["excursion"] = {axis: _clamp(tone["excursion"][axis], 0.02, 0.45) for axis in AXES}
    if isinstance(value.get("floor"), dict):
        tone["floor"] = _axis_dict(value["floor"], tone["floor"])
    if isinstance(value.get("ceiling"), dict):
        tone["ceiling"] = _axis_dict(value["ceiling"], tone["ceiling"])
    if not isinstance(value.get("floor"), dict) or not isinstance(value.get("ceiling"), dict):
        tone["floor"] = {
            axis: max(0.0, round(tone["home"][axis] - tone["excursion"][axis], 4))
            for axis in AXES
        }
        tone["ceiling"] = {
            axis: min(1.0, round(tone["home"][axis] + tone["excursion"][axis], 4))
            for axis in AXES
        }
    if isinstance(value.get("never"), (list, tuple)):
        tone["never"] = [_clean_text(item, 40) for item in value["never"] if _clean_text(item, 40)][:12]
    if isinstance(value.get("anchors"), (list, tuple)):
        tone["anchors"] = [_clean_text(item, 160) for item in value["anchors"] if _clean_text(item, 160)][:6]
    if isinstance(value.get("voice"), dict):
        voice = dict(tone.get("voice") or {})
        for name in ("rate", "pitch", "breath", "volume"):
            if name in value["voice"]:
                try:
                    voice[name] = float(value["voice"][name])
                except (TypeError, ValueError):
                    pass
        tone["voice"] = voice
    if value.get("music"):
        tone["music"] = _clean_text(value.get("music"), 120)
    if "deltaScale" in value:
        tone["deltaScale"] = _clamp(value.get("deltaScale"), 0.0, 2.0)

    # A home outside floor/ceiling is a data error; clamp it back into the
    # allowed band instead of letting a scene silently escape the show.
    for axis in AXES:
        if tone["floor"][axis] > tone["ceiling"][axis]:
            tone["floor"][axis], tone["ceiling"][axis] = tone["ceiling"][axis], tone["floor"][axis]
        tone["home"][axis] = _clamp(tone["home"][axis], tone["floor"][axis], tone["ceiling"][axis])
    return tone


def tone_for_episode(episode: dict[str, Any] | None) -> dict[str, Any] | None:
    """Read the tone from an episode without mutating it."""
    if not isinstance(episode, dict):
        return None
    direct = episode.get("tone")
    tone = coerce_tone(direct) if direct else None
    if tone:
        return tone
    settings = episode.get("settings") if isinstance(episode.get("settings"), dict) else {}
    if isinstance(settings.get("tone"), dict):
        tone = coerce_tone(settings["tone"])
        if tone:
            return tone
    key = settings.get("toneKey") or settings.get("tone_key") or ""
    return default_tone(key) if normalize_key(key) else None


# ---------------------------------------------------------------------------
# scene delta + clamp
# ---------------------------------------------------------------------------


def _scene_tone_raw(scene: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(scene, dict):
        return {}
    value = scene.get("tone")
    if isinstance(value, dict):
        return value
    if isinstance(scene.get("toneDelta"), dict):
        return {"delta": scene["toneDelta"]}
    return {}


def infer_function(scene: dict[str, Any] | None) -> str:
    scene = scene or {}
    raw = _scene_tone_raw(scene)
    explicit = _clean_text(raw.get("function") or scene.get("toneFunction"), 20)
    if explicit in FUNCTION_DELTAS:
        return explicit
    base = _clean_text(scene.get("function"), 24).lower()
    if base in {"establishing", "insert", "transition"}:
        return "建立"
    if base in {"climax", "action"}:
        return "爆发"
    if base == "reaction":
        return "揭示"
    if base == "dialogue":
        return "升级"
    text = " ".join(
        _clean_text(scene.get(name), 240)
        for name in ("title", "subtext", "prompt", "videoPrompt", "performance", "script", "action")
    )
    for function, words in FUNCTION_KEYWORDS.items():
        if any(word in text for word in words):
            return function
    return "升级"


def scene_delta(tone: dict[str, Any], scene: dict[str, Any] | None) -> dict[str, float]:
    """Return a clamped per-axis delta for one scene."""
    raw = _scene_tone_raw(scene)
    function = infer_function(scene)
    base = dict(FUNCTION_DELTAS.get(function) or FUNCTION_DELTAS["升级"])
    scale = 1.0
    raw_scale = raw.get("scale", raw.get("deltaScale"))
    if raw_scale is not None:
        scale = _clamp(raw_scale, 0.0, 1.6)
    else:
        scale = _clamp(tone.get("deltaScale", 1.0), 0.0, 1.6)
    explicit = raw.get("delta") if isinstance(raw.get("delta"), dict) else None
    if explicit:
        delta = {
            axis: _clamp(explicit.get(axis, 0.0), -0.45, 0.45)
            for axis in AXES
        }
    else:
        delta = {axis: base.get(axis, 0.0) * scale for axis in AXES}
    excursion = tone.get("excursion") or DEFAULT_EXCURSION
    return {
        axis: round(
            max(
                -float(excursion.get(axis, DEFAULT_EXCURSION[axis])),
                min(float(excursion.get(axis, DEFAULT_EXCURSION[axis])), delta[axis]),
            ),
            4,
        )
        for axis in AXES
    }


def target_for(tone: dict[str, Any], delta: dict[str, float]) -> dict[str, float]:
    home = tone.get("home") or {axis: 0.5 for axis in AXES}
    floor = tone.get("floor") or {axis: max(0.0, home[axis] - DEFAULT_EXCURSION[axis]) for axis in AXES}
    ceiling = tone.get("ceiling") or {axis: min(1.0, home[axis] + DEFAULT_EXCURSION[axis]) for axis in AXES}
    return {
        axis: round(_clamp(home[axis] + delta.get(axis, 0.0), floor[axis], ceiling[axis]), 4)
        for axis in AXES
    }


def scene_target(tone: dict[str, Any] | None, scene: dict[str, Any] | None) -> dict[str, Any] | None:
    if not tone:
        return None
    raw = _scene_tone_raw(scene)
    function = infer_function(scene)
    delta = scene_delta(tone, scene)
    try:
        ramp = int(raw.get("ramp") or 0)
    except (TypeError, ValueError):
        ramp = 0
    invariants = raw.get("invariants")
    return {
        "function": function,
        "delta": delta,
        "target": target_for(tone, delta),
        "ramp": max(0, min(3, ramp)),
        "hinge": _clean_text(raw.get("hinge"), 160),
        "residual": _clean_text(raw.get("residual"), 160),
        "invariants": [
            _clean_text(item, 80) for item in invariants
            if _clean_text(item, 80)
        ][:4] if isinstance(invariants, (list, tuple)) else [],
    }


# ---------------------------------------------------------------------------
# prompt rendering
# ---------------------------------------------------------------------------


def _fmt(value: float) -> str:
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _axis_line(values: dict[str, float]) -> str:
    return " / ".join(f"{AXIS_LABELS[axis]} {_fmt(values.get(axis, 0.5))}" for axis in AXES)


def _delta_line(delta: dict[str, float]) -> str:
    parts = []
    for axis in AXES:
        value = delta.get(axis, 0.0)
        if abs(value) < 0.005:
            continue
        parts.append(f"{AXIS_LABELS[axis]} {value:+.2f}")
    return " / ".join(parts) if parts else "无偏移"


def _translation(tone: dict[str, Any], target: dict[str, float]) -> list[str]:
    lines: list[str] = []
    bright = target["bright"]
    energy = target["energy"]
    control = target["control"]
    warmth = target["warmth"]
    weight = target["weight"]
    stylization = target["stylization"]

    if bright >= 0.62:
        lines.append("台词句尾可以上扬，允许玩笑；笑到眼角，不靠台词解释笑点")
    elif bright >= 0.45:
        lines.append("台词句尾最多上扬半度；允许一句打趣，说完停半拍")
    else:
        lines.append("台词收住，少解释；句尾放平，不笑出声")

    if energy >= 0.66:
        lines.append("语速快半拍，动作幅度大，切点短")
    elif energy <= 0.34:
        lines.append("语速放慢，动作少，允许停顿和留白")
    else:
        lines.append("语速正常，动作只做一次")

    if control >= 0.70:
        lines.append("机位偏低、人物占画幅大；语气肯定，句间停顿清楚")
    elif control <= 0.36:
        lines.append("机位平或略高、人物占画幅小；语气退让，不抢话")
    else:
        lines.append("机位平视，语气不压人也不退")

    if warmth >= 0.66:
        lines.append("距离近半步，目光在对方脸上多停半拍；呼吸可见，手指有小动作")
    elif warmth <= 0.30:
        lines.append("距离保持，目光少停留；公事公办，不碰手")
    else:
        lines.append("距离正常，目光自然")

    if weight >= 0.70:
        lines.append("镜头长，环境声留空；动作慢、肩沉，不急着说完")
    elif weight <= 0.30:
        lines.append("镜头短，环境声轻；动作快而松")
    else:
        lines.append("镜头长度正常，环境声做底")

    if stylization >= 0.64:
        lines.append("允许夸张表情和动作；笑点可以定格，但不连做两个变形")
    elif stylization <= 0.28:
        lines.append("收着演：动作完成度 70%，不瞪眼、不挥手、不演给观众看")
    else:
        lines.append("表演幅度中等：动作完成度 80%，表情只动一处")
    return lines


def season_block(tone: dict[str, Any] | None, *, compact: bool = False) -> str:
    """Stable block repeated in every prompt: the show's home."""
    if not tone:
        return ""
    lines = [
        f"【基调（必须遵守）】{tone.get('label') or tone.get('key')}",
        f"六轴（0–1）：{_axis_line(tone.get('home') or {})}",
    ]
    description = _clean_text(tone.get("description"), 120)
    if description:
        lines.append(f"这部戏的味道：{description}。")
    never = [str(item) for item in (tone.get("never") or []) if str(item).strip()]
    if never:
        lines.append("绝不允许：" + "、".join(never[:8]) + "。")
    voice = tone.get("voice") if isinstance(tone.get("voice"), dict) else {}
    if voice:
        bits = []
        for name, label, unit in (("rate", "语速", "×"), ("pitch", "音高", "半音"), ("breath", "气声", ""), ("volume", "音量", "dB")):
            if name in voice:
                value = voice[name]
                bits.append(f"{label} {value}{unit}")
        if bits:
            lines.append("配音：" + "，".join(bits) + "。")
    if tone.get("music"):
        lines.append(f"音乐：{tone['music']}。")
    if not compact and tone.get("anchors"):
        lines.append("参考锚：" + "；".join(str(item) for item in tone["anchors"][:3]) + "。")
    return "\n".join(lines)


def scene_block(tone: dict[str, Any] | None, scene: dict[str, Any] | None, *, compact: bool = False) -> str:
    """Per-scene block: home + delta + physical translation."""
    if not tone:
        return ""
    info = scene_target(tone, scene)
    if not info:
        return ""
    target = info["target"]
    delta = info["delta"]
    function = info["function"]
    lines = [
        f"【本场基调】{tone.get('label') or tone.get('key')} · {function}"
        f"（{_axis_line(target)}）"
    ]
    if not compact:
        ceiling = tone.get("ceiling") or {}
        limits = " / ".join(
            f"{AXIS_LABELS[axis]} ≤{_fmt(ceiling[axis])}"
            for axis in ("bright", "warmth", "stylization")
            if axis in ceiling
        )
        lines.append(f"本场偏移：{_delta_line(delta)}" + (f"；上限：{limits}" if limits else ""))
    lines.append("翻译：" + "；".join(_translation(tone, target)[:3 if compact else 6]) + "。")
    if not compact:
        if info.get("ramp"):
            lines.append(f"偏移分 {info['ramp']} 镜完成，不要一镜跳到位。")
        if info.get("hinge"):
            lines.append(f"转折动作：{info['hinge']}。")
        if info.get("residual"):
            lines.append(f"回岸残留：{info['residual']}。")
        if info.get("invariants"):
            lines.append("保持不变：" + "、".join(info["invariants"]) + "。")
    return "\n".join(lines)


def keyframe_block(tone: dict[str, Any] | None, scene: dict[str, Any] | None) -> str:
    if not tone:
        return ""
    info = scene_target(tone, scene)
    if not info:
        return ""
    target = info["target"]
    bright = target["bright"]
    warmth = target["warmth"]
    weight = target["weight"]
    energy = target["energy"]
    stylization = target["stylization"]

    color_temp = int(round((bright - 0.5) * 600))
    saturation = int(round((bright - 0.5) * 20))
    bits = [f"色温 {color_temp:+d}K", f"饱和 {saturation:+d}%"]
    if weight >= 0.70:
        bits.append("低 key、硬光、暗部重")
    elif weight <= 0.30:
        bits.append("高调、柔光、阴影浅")
    if warmth >= 0.66:
        bits.append("暖色、逆光、柔焦")
    elif warmth <= 0.30:
        bits.append("冷色、硬光、少柔焦")
    if energy >= 0.66:
        bits.append("轻微手持感")
    else:
        bits.append("固定机位")
    if stylization >= 0.64:
        bits.append("表情幅度可到 60%，允许漫画符号")
    else:
        bits.append("表情只动一处，嘴角单侧提 30% 即收")
    return (
        f"【关键帧基调】{tone.get('label') or tone.get('key')} · {info['function']}："
        + "；".join(bits)
        + "。"
    )


def dialogue_clause(tone: dict[str, Any] | None, scene: dict[str, Any] | None) -> str:
    if not tone:
        return ""
    info = scene_target(tone, scene)
    if not info:
        return ""
    target = info["target"]
    rate = "偏快" if target["energy"] >= 0.66 else ("偏慢" if target["energy"] <= 0.34 else "正常")
    pitch = "句尾上扬" if target["bright"] >= 0.62 else ("句尾放平" if target["bright"] <= 0.38 else "句尾平稳")
    volume = "压低" if target["weight"] >= 0.70 else ("轻" if target["weight"] <= 0.30 else "自然")
    pause = "句间停顿清楚" if target["control"] >= 0.70 else ("少停顿" if target["energy"] >= 0.66 else "自然停顿")
    return (
        f"这一镜的对白按本场基调说：语速{rate}，{pitch}，音量{volume}，{pause}；"
        "不播音腔、不朗诵腔、不吼叫、不拖长音；口型幅度小，句间有呼吸。"
    )


def performance_clause(tone: dict[str, Any] | None, scene: dict[str, Any] | None) -> str:
    """A short acting note that does not contradict the tone's upper limits."""
    if not tone:
        return ""
    info = scene_target(tone, scene)
    if not info:
        return ""
    target = info["target"]
    lines = []
    if target["stylization"] >= 0.64:
        lines.append("允许夸张表情和动作，但一镜只做一个变形/一个笑点")
    elif target["stylization"] <= 0.28:
        lines.append("整场收着演：动作完成度 70%，不瞪眼、不挥手、不演给观众看")
    else:
        lines.append("动作完成度 80%，表情只动一处")
    if target["weight"] >= 0.70:
        lines.append("动作慢、肩沉，允许沉默")
    if target["warmth"] >= 0.66:
        lines.append("距离近，目光停留，呼吸可见")
    elif target["warmth"] <= 0.30:
        lines.append("保持距离，不碰手、不凑近")
    return "；".join(lines) + "。"


def delivery_for(
    tone: dict[str, Any] | None,
    scene: dict[str, Any] | None,
    line: dict[str, Any] | str,
    *,
    fallback: str = "",
) -> str:
    """Fill an empty delivery with a short, physical instruction."""
    if isinstance(line, dict):
        existing = _clean_text(line.get("delivery"), 80)
        text = _clean_text(line.get("line"), 400)
    else:
        existing = ""
        text = _clean_text(line, 400)
    if existing:
        return existing
    if not tone:
        return fallback
    info = scene_target(tone, scene)
    if not info:
        return fallback
    target = info["target"]
    parts: list[str] = []
    if target["energy"] >= 0.66:
        parts.append("语速偏快")
    elif target["energy"] <= 0.34:
        parts.append("语速偏慢")
    else:
        parts.append("语速正常")
    if target["bright"] >= 0.62:
        parts.append("句尾上扬")
    elif target["bright"] <= 0.38:
        parts.append("句尾放平")
    else:
        parts.append("句尾平稳")
    if target["weight"] >= 0.70:
        parts.append("音量压低")
    elif target["weight"] <= 0.30:
        parts.append("音量轻")
    if target["warmth"] >= 0.66:
        parts.append("带一点气声")
    if target["control"] >= 0.70:
        parts.append("句间停顿清楚")
    elif target["energy"] >= 0.66:
        parts.append("少停顿")
    if "？" in text:
        parts.append("尾音上挑")
    elif "！" in text:
        parts.append("短促")
    elif "…" in text or "……" in text:
        parts.append("放慢，尾音收住")
    return "，".join(parts)[:80] or fallback


def negative_for(tone: dict[str, Any] | None, scene: dict[str, Any] | None = None) -> str:
    if not tone:
        return ""
    items = [str(item) for item in (tone.get("never") or []) if str(item).strip()]
    info = scene_target(tone, scene) if scene else None
    if info and info["target"]["weight"] >= 0.82:
        items.extend(["血腥特写", "尸体细节", "伤口大特写"])
    # Stable de-dupe, keep order.
    return "、".join(dict.fromkeys(items))


# ---------------------------------------------------------------------------
# voice
# ---------------------------------------------------------------------------

VOICE_LABELS = ("happy", "angry", "sad", "afraid", "disgusted", "melancholic", "surprised", "calm")


def voice_named(tone: dict[str, Any] | None, scene: dict[str, Any] | None = None) -> dict[str, float]:
    if not tone:
        return {name: 0.0 for name in VOICE_LABELS}
    info = scene_target(tone, scene)
    target = info["target"] if info else (tone.get("home") or {axis: 0.5 for axis in AXES})
    bright = target["bright"]
    energy = target["energy"]
    control = target["control"]
    warmth = target["warmth"]
    weight = target["weight"]

    values = {
        "happy": 0.9 * bright * (1.0 - weight) + 0.3 * warmth - 0.2 * control,
        "angry": 0.7 * energy * control * (1.0 - warmth),
        "sad": 0.8 * weight * (1.0 - bright),
        "afraid": 0.6 * (1.0 - control) * weight,
        "disgusted": 0.3 * (1.0 - warmth) * (1.0 - bright),
        "melancholic": 0.6 * weight * (1.0 - energy),
        "surprised": 0.5 * energy * (1.0 - control),
        "calm": 0.7 * (1.0 - energy) + 0.3 * (1.0 - abs(bright - 0.5) * 2.0),
    }
    values = {name: _clamp(value) for name, value in values.items()}
    total = sum(values.values())
    if total > 1.5 and total > 0:
        values = {name: round(value * 1.5 / total, 4) for name, value in values.items()}
    return {name: round(value, 4) for name, value in values.items()}


def voice_vector(tone: dict[str, Any] | None, scene: dict[str, Any] | None = None) -> list[float]:
    named = voice_named(tone, scene)
    return [named[name] for name in VOICE_LABELS]


def voice_params(tone: dict[str, Any] | None, scene: dict[str, Any] | None = None) -> dict[str, float]:
    if not tone:
        return {"rate": 1.0, "pitch": 0.0, "breath": 0.2, "volume": 0.0, "durationFactor": 1.0}
    info = scene_target(tone, scene)
    target = info["target"] if info else (tone.get("home") or {axis: 0.5 for axis in AXES})
    energy = target["energy"]
    bright = target["bright"]
    weight = target["weight"]
    warmth = target["warmth"]
    control = target["control"]
    return {
        "rate": round(0.88 + 0.24 * energy, 3),
        "pitch": round(-3.0 + 5.0 * bright - 2.0 * weight, 2),
        "breath": round(_clamp(0.15 + 0.45 * warmth - 0.15 * control, 0.0, 0.75), 3),
        "volume": round(-2.0 + 3.0 * energy - 2.0 * weight, 2),
        "durationFactor": round(1.15 - 0.30 * energy, 3),
    }


def voice_summary(tone: dict[str, Any] | None, scene: dict[str, Any] | None = None) -> str:
    if not tone:
        return ""
    params = voice_params(tone, scene)
    named = voice_named(tone, scene)
    top = sorted(named.items(), key=lambda item: item[1], reverse=True)[:3]
    return (
        f"语速 {params['rate']}×，音高 {params['pitch']:+.1f} 半音，气声 {params['breath']}，"
        f"音量 {params['volume']:+.1f}dB；情绪 {', '.join(f'{name} {value:.2f}' for name, value in top)}"
    )


# ---------------------------------------------------------------------------
# validation / UI data
# ---------------------------------------------------------------------------


def budget_check(episode: dict[str, Any] | None) -> list[str]:
    tone = tone_for_episode(episode)
    if not tone or not isinstance(episode, dict):
        return []
    scenes = [
        scene for scene in (episode.get("scenes") or [])
        if isinstance(scene, dict) and scene.get("selected", True) and not scene.get("trashed")
    ]
    if not scenes:
        return []
    warnings: list[str] = []
    total = 0.0
    peaks = 0
    previous: dict[str, float] | None = None
    forbidden = [str(item) for item in (tone.get("never") or []) if str(item).strip()]
    for scene in scenes:
        info = scene_target(tone, scene)
        if not info:
            continue
        delta = info["delta"]
        target = info["target"]
        text = " ".join(
            _clean_text(scene.get(name), 500)
            for name in ("title", "subtext", "performance", "prompt", "videoPrompt", "script", "action")
        )
        for word in forbidden:
            if word and word in text and not any(
                f"{prefix}{word}" in text for prefix in ("不", "别", "禁", "勿", "无")
            ):
                warnings.append(
                    f"「{scene.get('title') or scene.get('id')}」出现预设禁区「{word}」；确认这是有意为之，或改掉。"
                )
        total += sum(abs(value) for value in delta.values())
        if sum(abs(target[axis] - tone["home"][axis]) for axis in AXES) >= 0.55:
            peaks += 1
        if previous:
            jump = max(abs(target[axis] - previous[axis]) for axis in AXES)
            if jump > 0.25:
                warnings.append(
                    f"「{scene.get('title') or scene.get('id')}」与上一场跳变 {jump:.2f}，超过 0.25；加过渡或拆镜。"
                )
        previous = target
    if total > 2.5:
        warnings.append(f"本集累计偏移 {total:.2f}，超过预算 2.5；减场次或降幅度。")
    if peaks > 3:
        warnings.append(f"本集峰值场 {peaks} 个，超过 3 个；观众会疲劳。")
    return warnings


def curve(episode: dict[str, Any] | None) -> list[dict[str, Any]]:
    tone = tone_for_episode(episode)
    if not tone or not isinstance(episode, dict):
        return []
    result = []
    for scene in episode.get("scenes") or []:
        if not isinstance(scene, dict) or scene.get("trashed") or not scene.get("selected", True):
            continue
        info = scene_target(tone, scene)
        if not info:
            continue
        result.append(
            {
                "id": scene.get("id"),
                "title": scene.get("title") or scene.get("id"),
                "function": info["function"],
                "delta": info["delta"],
                "target": info["target"],
            }
        )
    return result


def critique(episode: dict[str, Any] | None) -> dict[str, Any]:
    """Cheap, deterministic tone critic.

    It does not pretend to judge photography.  It checks the things a data
    layer can check: distance from home, jump between scenes, forbidden
    flavours, and whether an excursion has a declared hinge/residual.
    """
    tone = tone_for_episode(episode)
    if not tone or not isinstance(episode, dict):
        return {"label": "", "rows": [], "warnings": []}
    rows: list[dict[str, Any]] = []
    previous: dict[str, float] | None = None
    for scene in episode.get("scenes") or []:
        if not isinstance(scene, dict) or scene.get("trashed") or not scene.get("selected", True):
            continue
        info = scene_target(tone, scene)
        if not info:
            continue
        target = info["target"]
        distance = round(sum(abs(target[axis] - tone["home"][axis]) for axis in AXES), 4)
        flags: list[str] = []
        if distance >= 0.55:
            flags.append("峰值")
        if previous:
            jump = max(abs(target[axis] - previous[axis]) for axis in AXES)
            if jump > 0.25:
                flags.append(f"跳变 {jump:.2f}")
        raw = _scene_tone_raw(scene)
        if info["function"] in {"喘息", "收束"} and not raw.get("hinge"):
            flags.append("缺 hinge")
        if info["function"] in {"喘息", "收束"} and not raw.get("residual"):
            flags.append("缺 residual")
        rows.append(
            {
                "id": scene.get("id"),
                "title": scene.get("title") or scene.get("id"),
                "function": info["function"],
                "distance": distance,
                "target": target,
                "flags": flags,
            }
        )
        previous = target
    return {"label": tone.get("label") or tone.get("key"), "rows": rows, "warnings": budget_check(episode)}


def summary(episode: dict[str, Any] | None) -> dict[str, Any] | None:
    tone = tone_for_episode(episode)
    if not tone:
        return None
    report = critique(episode)
    return {
        "key": tone.get("key"),
        "label": tone.get("label"),
        "home": tone.get("home"),
        "floor": tone.get("floor"),
        "ceiling": tone.get("ceiling"),
        "never": tone.get("never") or [],
        "voice": voice_params(tone),
        "voiceVector": voice_named(tone),
        "curve": curve(episode),
        "critic": report,
        "warnings": report["warnings"],
    }

"""Voice cards, per-line TTS planning, picture-fit and the dialogue track.

The pipeline does not let the video model invent the dialogue track: words must
be exact, timbre must survive across shots, and one line must be re-recordable
without regenerating the picture.  This module keeps the model layer replaceable:

    voice card (per character)
      -> per-line voice plan (emotion vector / alpha / rate / acting note)
      -> TTS engine (fake / resident worker / IndexTTS / CosyVoice / GPT-SoVITS)
      -> WAV + measured duration
      -> fit to the shot that is actually in the cut (atempo <= 1.18x)
      -> dialogue track + subtitles + QC + compose

2026-12-05: 接回漫剧流水线。模型仍住在 ``<VOICE_ROOT>``
（``voiceRoot`` 可改），主服务只跑数据层，不 import torch；真实引擎走独立 venv
的常驻 worker（``--serve``，模型只加载一次），兼容旧的「一句一进程」。
"""

from __future__ import annotations

import atexit
import hashlib
import json
import math
import os
import queue
import random
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path
from typing import Any, Callable

from . import tone as tone_layer
from . import speech as speech_layer
from . import timing as timing_layer
from . import keyframe_chain
from .people import AGE_BAND_LABELS, age_band_of, gender_of
from .utils import atomic_write_json, clip_text, now_iso, read_json

AUDIO_MODES = {"native", "tts_ref", "tts_post"}
ENGINE_NAMES = {"fake", "doubao-api", "index-tts", "cosyvoice", "gpt-sovits", "command"}
EMOTION_KEYS = tone_layer.VOICE_LABELS
GAP_SECONDS = 0.12
DEFAULT_ENGINE = "fake"

GENDER_LABELS = {"male": "男", "female": "女", "neutral": "中性", "unknown": "未知", "": ""}
AGE_BAND_ORDER = ("child", "teen", "adult", "middle", "elder")
# 年龄段自带的语速偏置（只在卡上没填 baseRate 时生效）：老年更慢，儿童略快。
AGE_RATE = {"child": 1.05, "teen": 1.02, "adult": 1.0, "middle": 0.96, "elder": 0.9}
# 推断字段的 schema 版本：老版本推断记录（只补性别）会被当成过期，自动重跑一次。
VOICE_INFER_VERSION = 2

from .voice_presets import PRESET_ORDER, VOICE_PRESETS, preset_list


def preset_by_id(preset_id: Any) -> dict[str, Any] | None:
    """按预设 id（或中文名）取音色卡。"""
    key = str(preset_id or "").strip()
    if not key:
        return None
    return VOICE_PRESETS.get(key) or preset_by_label(key)


def preset_id_of(preset: dict[str, Any] | None) -> str:
    """反查预设 id（音色池按原型分组用）。"""
    if not preset:
        return ""
    for key, value in VOICE_PRESETS.items():
        if value is preset:
            return key
    return ""


def detect_voice_preset(*values: Any, gender: str = "") -> dict[str, Any] | None:
    """按名字/类型/标签猜一张音色卡；猜不到返回 None。

    给了角色性别时，跳过性别不符的卡（避免「少女」被套到男角色身上）。
    """
    text = " ".join(str(value) for value in values if value)
    if not text:
        return None
    wanted = str(gender or "").strip().lower()
    for preset in VOICE_PRESETS.values():
        preset_gender = str(preset.get("gender") or "").strip().lower()
        if wanted in {"male", "female"} and preset_gender in {"male", "female"} and preset_gender != wanted:
            continue
        if any(keyword and keyword in text for keyword in preset["keywords"]):
            return preset
    return None


def preset_by_label(label: Any) -> dict[str, Any] | None:
    wanted = str(label or "").strip()
    if not wanted:
        return None
    for preset in VOICE_PRESETS.values():
        if preset["label"] == wanted or preset is VOICE_PRESETS.get(wanted):
            return preset
    return None


def apply_voice_preset(
    card: dict[str, Any],
    preset: dict[str, Any],
    *,
    overwrite: bool = False,
    overwrite_fields: set[str] | None = None,
) -> list[str]:
    """把预设写进卡：默认只补空字段；``overwrite`` 用预设覆盖（首次套用 AI 推断值时）。

    ``overwrite_fields`` 给定时，只覆盖这些字段（人工填过的字段不会被 AI 预设冲掉）。
    返回实际改动的字段名，方便 UI/日志说明。
    """
    changed: list[str] = []

    def may_replace(key: str) -> bool:
        if overwrite_fields is not None:
            return key in overwrite_fields
        return overwrite

    for key, value in preset["fields"].items():
        if key.startswith("voiceProfile."):
            field = key.split(".", 1)[1]
            profile = dict(card.get("voiceProfile") or {})
            if may_replace(key) or not str(profile.get(field) or "").strip():
                profile[field] = value
                changed.append(key)
            card["voiceProfile"] = profile
        else:
            if may_replace(key) or not str(card.get(key) or "").strip():
                card[key] = value
                changed.append(key)
    profile = dict(card.get("voiceProfile") or {})
    try:
        base_rate = float(profile.get("baseRate") or 1.0)
    except (TypeError, ValueError):
        base_rate = 1.0
    base_key = "voiceProfile.baseRate"
    if (overwrite_fields is None and overwrite) or (overwrite_fields is not None and base_key in overwrite_fields) or abs(base_rate - 1.0) < 1e-6:
        profile["baseRate"] = float(preset.get("baseRate") or 1.0)
        card["voiceProfile"] = profile
        changed.append(base_key)
    card["voicePreset"] = str(preset.get("label") or "")
    return changed


VARIANT_PITCH = ("偏低半档", "标准", "偏高半档")
VARIANT_TEXTURE = ("偏干", "偏润", "略沙", "偏薄")
VARIANT_ENERGY = ("收三分", "标准", "外放一分")
VARIANT_TAIL = ("句尾收住", "句尾略拖", "句尾干脆")
VARIANT_RATE = (0.97, 1.0, 1.03)


def voice_variant(character_id: str, preset: dict[str, Any] | None = None) -> dict[str, Any]:
    """给每个角色一个**稳定**的个体差异（同一个名字永远得到同一组偏移）。

    原型卡负责「像哪一类」，个体差异负责「这一类里的哪一个人」：
    音高半档、质感偏干/偏润、能量收放、尾音习惯、语速 ±3%。
    """
    base = f"{character_id}|{(preset or {}).get('label', '')}"
    digest = hashlib.md5(base.encode("utf-8")).hexdigest()
    rng = random.Random(int(digest[:12], 16))
    return {
        "seed": digest[:8],
        "pitch": rng.choice(VARIANT_PITCH),
        "texture": rng.choice(VARIANT_TEXTURE),
        "energy": rng.choice(VARIANT_ENERGY),
        "tail": rng.choice(VARIANT_TAIL),
        "rate": rng.choice(VARIANT_RATE),
    }


def apply_voice_variant(card: dict[str, Any], variant: dict[str, Any]) -> list[str]:
    """把个体差异写进卡（改造音高/质感描述 + 语速基线）。只应套一次。"""
    profile = dict(card.get("voiceProfile") or {})
    changed: list[str] = []
    pitch = str(profile.get("pitch") or "").strip()
    if pitch and variant.get("pitch") not in {"", "标准"} and "偏" not in pitch:
        profile["pitch"] = f"{pitch}{variant['pitch']}"
        changed.append("voiceProfile.pitch")
    texture = str(profile.get("texture") or "").strip()
    if texture and variant.get("texture") and variant["texture"] not in texture:
        profile["texture"] = f"{texture}，{variant['texture']}"
        changed.append("voiceProfile.texture")
    energy = str(profile.get("energy") or "").strip()
    if energy and variant.get("energy") not in {"", "标准"} and variant["energy"] not in energy:
        profile["energy"] = f"{energy}，{variant['energy']}"
        changed.append("voiceProfile.energy")
    try:
        base_rate = float(profile.get("baseRate") or 1.0)
    except (TypeError, ValueError):
        base_rate = 1.0
    try:
        factor = float(variant.get("rate") or 1.0)
    except (TypeError, ValueError):
        factor = 1.0
    profile["baseRate"] = round(max(0.8, min(1.15, base_rate * factor)), 3)
    changed.append("voiceProfile.baseRate")
    card["voiceProfile"] = profile
    card["voiceVariant"] = dict(variant)
    return changed


def voice_variant_prompt(card: dict[str, Any]) -> str:
    """把个体差异写成设计提示词里的一句（给模型听，不是给 UI）。"""
    variant = card.get("voiceVariant") if isinstance(card.get("voiceVariant"), dict) else {}
    parts: list[str] = []
    if variant.get("pitch") and variant["pitch"] != "标准":
        parts.append(f"音高比同类{variant['pitch']}")
    if variant.get("texture"):
        parts.append(f"质感{variant['texture']}")
    if variant.get("energy") and variant["energy"] != "标准":
        parts.append(f"能量{variant['energy']}")
    if variant.get("tail"):
        parts.append(str(variant["tail"]))
    try:
        delta = round((float(variant.get("rate") or 1.0) - 1.0) * 100)
    except (TypeError, ValueError):
        delta = 0
    if delta:
        parts.append(f"语速比同类{'+' if delta > 0 else ''}{delta}%")
    return "；".join(parts)


def load_voice_pools(config: Any) -> dict[str, Any]:
    data = read_json(config.voices_dir / "pools.json", {}) or {}
    return data if isinstance(data, dict) else {}


def save_voice_pools(config: Any, data: dict[str, Any]) -> None:
    atomic_write_json(config.voices_dir / "pools.json", data)


def pool_key(preset_id: str, gender: str, age_band: str) -> str:
    return "|".join((str(preset_id or "none"), str(gender or "any"), str(age_band or "any")))


def assign_pool_voice(
    config: Any,
    key: str,
    character_id: str,
    max_reuse: int,
) -> dict[str, Any] | None:
    """从群演音色池里分一把：同角色复用已分配的；否则找占用未满的；都不行返回 None。"""
    pools = load_voice_pools(config)
    assets = [asset for asset in pools.get(key) or [] if isinstance(asset, dict) and asset.get("wav")]
    for index, asset in enumerate(assets):
        users = [str(user) for user in asset.get("users") or []]
        if character_id in users:
            return {**asset, "reused": True, "index": index}
        if len(users) < max(1, int(max_reuse)):
            users.append(character_id)
            asset["users"] = users
            pools[key] = assets
            save_voice_pools(config, pools)
            return {**asset, "reused": False, "index": index}
    return None


def register_pool_voice(
    config: Any,
    key: str,
    wav: str,
    character_id: str,
    seconds: float,
) -> dict[str, Any]:
    pools = load_voice_pools(config)
    assets = [asset for asset in pools.get(key) or [] if isinstance(asset, dict)]
    asset = {
        "wav": str(wav),
        "seconds": round(float(seconds or 0), 2),
        "users": [str(character_id)],
        "created": now_iso(),
    }
    assets.append(asset)
    pools[key] = assets
    save_voice_pools(config, pools)
    return {**asset, "reused": False, "index": len(assets) - 1}


def voice_design_prompt(card: dict[str, Any], preset: dict[str, Any] | None = None, world: str = "") -> str:
    """设计音色的提示词：有原型用原型配方，没有就按卡字段拼。"""
    if preset:
        base = str(preset.get("designPrompt") or "").strip()
    else:
        parts: list[str] = []
        gender = GENDER_LABELS.get(str(card.get("voiceGender") or ""), "")
        age = AGE_BAND_LABELS.get(str(card.get("voiceAgeBand") or ""), "")
        if gender and age:
            parts.append(f"{age}{gender}")
        elif gender:
            parts.append(gender)
        if str(card.get("voiceType") or "").strip():
            parts.append(str(card["voiceType"]).strip())
        profile = card.get("voiceProfile") if isinstance(card.get("voiceProfile"), dict) else {}
        labels = {"pitch": "音高", "texture": "质感", "energy": "能量", "accent": "口音"}
        for key, label in labels.items():
            value = str(profile.get(key) or "").strip()
            if value:
                parts.append(f"{label}{value}")
        if str(card.get("defaultEmotion") or "").strip():
            parts.append(f"情绪{str(card['defaultEmotion']).strip()}")
        base = "，".join(parts)
    world = str(world or "").strip()
    if world:
        base = f"{base}；语境：{world}" if base else f"语境：{world}"
    variant = voice_variant_prompt(card)
    if variant:
        base = f"{base}；个体差异：{variant}" if base else f"个体差异：{variant}"
    return base


def _clamp(value: Any, low: float, high: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return low
    return max(low, min(high, number))


def _as_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _safe_id(value: Any, limit: int = 60) -> str:
    """Filesystem-safe id that keeps CJK.

    Stripping every non-ASCII character used to fold "旁白" / "南华老仙" / 任何
    中文说话人 into the same ``voice`` card, so every uncast speaker shared one
    voice.  Keep Unicode word characters (minus path separators) instead.
    """
    text = re.sub(r"[^\w\-]", "", str(value or ""), flags=re.UNICODE).strip("_-")[:limit]
    return text or "voice"


def _voice_root(config: Any) -> Path:
    settings = config.load_settings()
    configured = str(settings.get("voiceRoot") or "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    env = str(os.environ.get("BANZHUAN_VOICE_ROOT") or "").strip()
    if env:
        return Path(env).expanduser().resolve()
    return (Path(config.project_root).parent / "voices").resolve()


def _worker_dir(config: Any) -> Path:
    settings = config.load_settings()
    configured = str(settings.get("voiceWorkersDir") or "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    return _voice_root(config) / "workers"


def _model_root(config: Any) -> Path:
    settings = config.load_settings()
    configured = str(settings.get("voiceModelRoot") or "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    return _voice_root(config) / "models"


def _episode_audio_dir(config: Any, episode_id: str) -> Path:
    path = config.episodes_dir / _safe_id(episode_id) / "audio"
    path.mkdir(parents=True, exist_ok=True)
    return path


# ---------------------------------------------------------------------------
# voice cards
# ---------------------------------------------------------------------------


def _normalize_emotion(value: Any, fallback: dict[str, float] | None = None) -> dict[str, float]:
    source = value if isinstance(value, dict) else {}
    fallback = fallback or {}
    return {
        name: round(_clamp(source.get(name, fallback.get(name, 0.0)), 0.0, 1.0), 4)
        for name in EMOTION_KEYS
    }


def _normalize_range(value: Any) -> dict[str, list[float]]:
    source = value if isinstance(value, dict) else {}
    result = {
        "rate": [0.85, 1.15],
        "alpha": [0.25, 0.85],
        "pitch": [-3.0, 3.0],
    }
    for name in ("rate", "alpha", "pitch"):
        pair = source.get(name)
        if isinstance(pair, (list, tuple)) and len(pair) == 2:
            low = _clamp(pair[0], -10, 10)
            high = _clamp(pair[1], -10, 10)
            if low > high:
                low, high = high, low
            result[name] = [round(low, 3), round(high, 3)]
    return result


def default_card(character_id: str, name: str = "", *, engine: str = DEFAULT_ENGINE) -> dict[str, Any]:
    return {
        "characterId": character_id,
        "name": name or character_id,
        "engine": engine if engine in ENGINE_NAMES else DEFAULT_ENGINE,
        "model": "",
        "refAudio": "",
        "refText": "",
        # 选角层：性别 / 声线三要素 / 口头禅 / 默认情绪 / 不能与谁共用参考
        "voiceGender": "",
        "voiceAgeBand": "",
        "voiceType": "",
        "voicePreset": "",
        "voiceVariant": {},
        "voicePool": {},
        "voiceInference": {},
        "voiceDesign": {},
        "voiceProfile": {"pitch": "", "texture": "", "energy": "", "accent": "", "baseRate": 1.0},
        "catchphrase": "",
        "defaultEmotion": "",
        "avoidReference": "",
        "home": {name: 0.0 for name in EMOTION_KEYS},
        "range": _normalize_range({}),
        "never": [],
        "notes": "",
        "emotionRefs": {},
        "created": now_iso(),
        "updated": now_iso(),
    }


def missing_card_fields(card: dict[str, Any]) -> list[str]:
    """声音卡里还能由模型推断的空白项（音色 ID/参考音频/口头禅不在此列）。"""
    missing: list[str] = []
    if not str(card.get("voiceGender") or "").strip():
        missing.append("voiceGender")
    if not str(card.get("voiceAgeBand") or "").strip():
        missing.append("voiceAgeBand")
    if not str(card.get("voiceType") or "").strip():
        missing.append("voiceType")
    profile = card.get("voiceProfile") if isinstance(card.get("voiceProfile"), dict) else {}
    for key in ("pitch", "texture", "energy", "accent"):
        if not str(profile.get(key) or "").strip():
            missing.append(f"voiceProfile.{key}")
    if not str(card.get("defaultEmotion") or "").strip():
        missing.append("defaultEmotion")
    return missing


def _normalize_voice_profile(value: Any) -> dict[str, Any]:
    source = value if isinstance(value, dict) else {}
    try:
        base_rate = float(source.get("baseRate") or 1.0)
    except (TypeError, ValueError):
        base_rate = 1.0
    return {
        "pitch": clip_text(source.get("pitch"), 40),
        "texture": clip_text(source.get("texture"), 40),
        "energy": clip_text(source.get("energy"), 40),
        "accent": clip_text(source.get("accent"), 60),
        "baseRate": round(max(0.7, min(1.3, base_rate)), 3),
    }


def normalize_card(value: Any, *, character_id: str = "", name: str = "") -> dict[str, Any]:
    source = value if isinstance(value, dict) else {}
    card = default_card(
        str(source.get("characterId") or character_id or ""),
        str(source.get("name") or name or ""),
        engine=str(source.get("engine") or DEFAULT_ENGINE),
    )
    for key in ("model", "refAudio", "refText", "notes", "doubaoVoice", "voicePreset",
                "voiceGender", "voiceAgeBand", "voiceType", "catchphrase", "defaultEmotion", "avoidReference"):
        if key in source:
            card[key] = clip_text(source.get(key), 400)
    gender = str(card.get("voiceGender") or "").strip().lower()
    card["voiceGender"] = gender if gender in GENDER_LABELS else ""
    age_band = str(card.get("voiceAgeBand") or "").strip().lower()
    card["voiceAgeBand"] = age_band if age_band in AGE_BAND_ORDER else ""
    if isinstance(source.get("voiceInference"), dict):
        raw = source["voiceInference"]
        card["voiceInference"] = {
            "source": clip_text(raw.get("source"), 20),
            "version": int(raw.get("version") or 0),
            "at": clip_text(raw.get("at"), 40),
            "model": clip_text(raw.get("model"), 60),
            "confidence": clip_text(raw.get("confidence"), 20),
            "reason": clip_text(raw.get("reason"), 300),
            "voiceHint": clip_text(raw.get("voiceHint"), 200),
            "fields": [
                clip_text(item, 40)
                for item in (raw.get("fields") or [])
                if clip_text(item, 40)
            ][:16],
        }
    if isinstance(source.get("voiceDesign"), dict):
        raw_design = source["voiceDesign"]
        card["voiceDesign"] = {
            key: clip_text(raw_design.get(key), 300)
            for key in ("at", "wav", "hint", "sampleText", "model", "previousSpeaker")
            if str(raw_design.get(key) or "").strip()
        }
        try:
            seconds = float(source["voiceDesign"].get("seconds") or 0)
        except (TypeError, ValueError):
            seconds = 0.0
        if seconds > 0:
            card["voiceDesign"]["seconds"] = round(seconds, 2)
    if isinstance(source.get("voiceVariant"), dict):
        raw_variant = source["voiceVariant"]
        card["voiceVariant"] = {
            key: clip_text(raw_variant.get(key), 40)
            for key in ("seed", "pitch", "texture", "energy", "tail")
            if str(raw_variant.get(key) or "").strip()
        }
        try:
            rate = float(raw_variant.get("rate") or 0)
        except (TypeError, ValueError):
            rate = 0.0
        if rate:
            card["voiceVariant"]["rate"] = round(rate, 3)
    if isinstance(source.get("voicePool"), dict):
        raw_pool = source["voicePool"]
        card["voicePool"] = {
            key: clip_text(raw_pool.get(key), 120)
            for key in ("key", "wav")
            if str(raw_pool.get(key) or "").strip()
        }
        users = [clip_text(user, 60) for user in (raw_pool.get("users") or []) if clip_text(user, 60)]
        if users:
            card["voicePool"]["users"] = users[:20]
    if isinstance(source.get("voiceProfile"), dict):
        card["voiceProfile"] = _normalize_voice_profile(source["voiceProfile"])
    if isinstance(source.get("home"), dict):
        card["home"] = _normalize_emotion(source["home"])
    if isinstance(source.get("range"), dict):
        card["range"] = _normalize_range(source["range"])
    if isinstance(source.get("never"), (list, tuple)):
        card["never"] = [clip_text(item, 40) for item in source["never"] if clip_text(item, 40)][:12]
    if isinstance(source.get("emotionRefs"), dict):
        card["emotionRefs"] = {
            clip_text(key, 20): clip_text(item, 300)
            for key, item in source["emotionRefs"].items()
            if clip_text(key, 20) and clip_text(item, 300)
        }
    card["updated"] = now_iso()
    if not card.get("created"):
        card["created"] = now_iso()
    return card


def card_path(config: Any, character_id: str) -> Path:
    return config.voices_dir / f"{_safe_id(character_id)}.json"


def load_card(config: Any, character_id: str, name: str = "") -> dict[str, Any] | None:
    if not character_id:
        return None
    data = read_json(card_path(config, character_id), None)
    if not isinstance(data, dict):
        return None
    return normalize_card(data, character_id=character_id, name=name)


def save_card(config: Any, character_id: str, value: dict[str, Any]) -> dict[str, Any]:
    card = normalize_card(value, character_id=character_id)
    if not card.get("characterId"):
        card["characterId"] = character_id
    atomic_write_json(card_path(config, character_id), card)
    return card


def patch_card(config: Any, character_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    """只覆盖调用方真正管理的字段。

    界面只发 name/engine/refAudio/refText/doubaoVoice，直接走 ``save_card``
    会用默认值把 ``home`` / ``range`` / ``notes`` / ``emotionRefs`` 清空 —— 那
    些字段没有 UI，但参与情绪与语速计算（``build_plan``）。
    """
    patch = patch if isinstance(patch, dict) else {}
    existing = load_card(config, character_id)
    merged = dict(existing) if existing else default_card(character_id)
    for key in (
        "name", "engine", "model", "refAudio", "refText", "notes", "doubaoVoice",
        "voiceGender", "voiceAgeBand", "voiceType", "voicePreset",
        "catchphrase", "defaultEmotion", "avoidReference",
    ):
        if key in patch:
            merged[key] = patch[key]
    for key in ("home", "range", "emotionRefs", "voiceProfile", "voiceInference", "voiceDesign", "voiceVariant", "voicePool"):
        if isinstance(patch.get(key), dict):
            merged[key] = patch[key]
    if isinstance(patch.get("never"), (list, tuple)):
        merged["never"] = patch["never"]
    return save_card(config, character_id, merged)


def list_cards(config: Any) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    if not config.voices_dir.exists():
        return items
    for path in sorted(config.voices_dir.glob("*.json")):
        data = read_json(path, None)
        if isinstance(data, dict):
            items.append(normalize_card(data, character_id=path.stem))
    return items


def resolve_ref_audio(config: Any, value: str) -> Path | None:
    text = str(value or "").strip()
    if not text:
        return None
    root = config.vault_dir.resolve()
    candidate = Path(text)
    if not candidate.is_absolute():
        candidate = root / candidate
    candidate = candidate.resolve()
    if candidate != root and root not in candidate.parents:
        return None
    return candidate if candidate.is_file() else None


# ---------------------------------------------------------------------------
# engines
# ---------------------------------------------------------------------------


class VoiceEngineError(RuntimeError):
    pass


class BaseEngine:
    name = "base"

    def available(self, config: Any) -> bool:
        return False

    def synthesize(
        self,
        *,
        text: str,
        card: dict[str, Any],
        emotion: dict[str, float],
        alpha: float,
        rate: float,
        out_path: Path,
        config: Any,
        direction: str = "",
    ) -> Path:
        raise NotImplementedError


class FakeEngine(BaseEngine):
    """Deterministic sine-wave placeholder used by tests and dry runs."""

    name = "fake"

    def available(self, config: Any) -> bool:
        return True

    def synthesize(
        self,
        *,
        text: str,
        card: dict[str, Any],
        emotion: dict[str, float],
        alpha: float,
        rate: float,
        out_path: Path,
        config: Any,
        direction: str = "",
    ) -> Path:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        duration = max(0.5, min(8.0, len(str(text or "")) * 0.16 / max(0.5, rate) + 0.25))
        sample_rate = 24000
        total = int(duration * sample_rate)
        base = 220.0 + 40.0 * float(emotion.get("happy", 0.0)) - 30.0 * float(emotion.get("sad", 0.0))
        with wave.open(str(out_path), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(sample_rate)
            frames = bytearray()
            for index in range(total):
                envelope = min(1.0, index / 480.0) * min(1.0, (total - index) / 480.0)
                value = int(9000.0 * envelope * math.sin(2.0 * math.pi * base * index / sample_rate))
                frames.extend(struct.pack("<h", value))
            handle.writeframes(bytes(frames))
        return out_path


class DoubaoAudioEngine(BaseEngine):
    """方舟音频生成（Seed-Audio 1.5）：同步接口，和出图共用同一把 ARK Key。

    请求：``POST {base_url}/contents/generations``，content 里放
    ``audio_url``（``speaker://音色ID``，role=reference_audio）和台词文本，
    返回 ``content.audios[0].url``（24 小时有效的 TOS 预签名地址）。
    """

    name = "doubao-api"

    def available(self, config: Any) -> bool:
        try:
            return bool(config.api_key()[0])
        except Exception:  # noqa: BLE001
            return False

    def synthesize(
        self,
        *,
        text: str,
        card: dict[str, Any],
        emotion: dict[str, float],
        alpha: float,
        rate: float,
        out_path: Path,
        config: Any,
        direction: str = "",
    ) -> Path:
        import json as _json
        import urllib.request

        settings = config.load_settings()
        key, _source = config.doubao_audio_api_key()
        if not key:
            raise VoiceEngineError("没有配置方舟 API Key，无法调用豆包音频")
        # 自建音色资产（提示词设计出来的 WAV）：走「模仿 @音频1」的参考生成。
        ref_path = resolve_ref_audio(config, str(card.get("refAudio") or ""))
        if ref_path is not None:
            from .seed_audio import SeedAudioClient

            try:
                rate_value = float(rate or 1.0)
            except (TypeError, ValueError):
                rate_value = 1.0
            SeedAudioClient(config).generate(
                text=str(text or "").strip(),
                out_path=out_path,
                ref_audio=ref_path,
                speech_rate=max(-50, min(100, int(round((rate_value - 1.0) * 100)))),
                voice_hint=card_voice_hint(card),
                style_hint=str(direction or "").strip(),
            )
            return out_path
        base = str(
            settings.get("doubaoBaseUrl") or settings.get("base_url") or "https://ark.cn-beijing.volces.com/api/v3"
        ).rstrip("/")
        model = str(settings.get("doubaoAudioModel") or "doubao-seed-audio-1-5-261128").strip()
        speaker = str(
            card.get("doubaoVoice") or card.get("voice") or settings.get("doubaoVoice") or ""
        ).strip()
        content: list[dict[str, Any]] = []
        if speaker:
            content.append(
                {
                    "type": "audio_url",
                    "audio_url": {"url": f"speaker://{speaker}"},
                    "role": "reference_audio",
                }
            )
        prompt = str(text or "").strip()
        if not prompt:
            raise VoiceEngineError("台词为空")
        # Seed-Audio 的官方骨架：角色画像 + 台词 + 表演提示（自然语言，不是参数）。
        profile = card.get("voiceProfile") if isinstance(card.get("voiceProfile"), dict) else {}
        portrait_parts = [
            str(profile.get(key) or "").strip()
            for key in ("pitch", "texture", "energy", "accent")
        ]
        portrait = "、".join(part for part in portrait_parts if part)
        note = str(direction or "").strip()
        if portrait and note:
            prompt = f"角色画像：{portrait}。\n{prompt}\n表演提示：{note}（台词必须逐字念完）"
        elif portrait:
            prompt = f"角色画像：{portrait}。\n{prompt}（台词必须逐字念完）"
        elif note:
            prompt = f"{prompt}\n表演提示：{note}（台词必须逐字念完）"
        content.append({"type": "text", "text": prompt})
        audio_cfg: dict[str, Any] = {"format": "wav", "sample_rate": 24000}
        try:
            rate_value = float(rate or 1.0)
        except (TypeError, ValueError):
            rate_value = 1.0
        if abs(rate_value - 1.0) > 0.02:
            audio_cfg["speech_rate"] = max(-50, min(100, int(round((rate_value - 1.0) * 100))))
        body = {"model": model, "content": content, "audio": audio_cfg}
        request = urllib.request.Request(
            base + "/contents/generations",
            data=_json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=300) as response:
                data = _json.loads(response.read().decode("utf-8", "replace"))
        except Exception as exc:  # noqa: BLE001
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")[:300]  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass
            raise VoiceEngineError(f"豆包音频请求失败：{detail or exc}") from exc
        audios = ((data.get("content") or {}).get("audios") or [])
        url = str((audios[0] or {}).get("url") or "") if audios else ""
        if not url:
            raise VoiceEngineError("豆包音频没有返回音频地址")
        try:
            with urllib.request.urlopen(url, timeout=300) as response:
                raw = response.read()
        except Exception as exc:  # noqa: BLE001
            raise VoiceEngineError(f"下载豆包音频失败：{exc}") from exc
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(raw)
        normalize_wav(out_path)
        return out_path


class CommandEngine(BaseEngine):
    """Run a small worker script in its own Python environment.

    The worker receives a JSON request file and writes a WAV to ``out``.  This
    keeps torch / model loading out of the web process and lets each model live
    in its own venv.
    """

    def __init__(
        self,
        name: str,
        worker: Path,
        python: str | None = None,
        model_dir: Path | None = None,
        repo_dir: Path | None = None,
        timeout: float = 600.0,
    ) -> None:
        self.name = name
        self.worker = worker
        self.python = python or sys.executable
        self.model_dir = model_dir
        self.repo_dir = repo_dir
        self.timeout = float(timeout)

    def available(self, config: Any) -> bool:
        return self.worker.is_file() and Path(self.python).exists()

    def synthesize(
        self,
        *,
        text: str,
        card: dict[str, Any],
        emotion: dict[str, float],
        alpha: float,
        rate: float,
        out_path: Path,
        config: Any,
        direction: str = "",
    ) -> Path:
        if not self.available(config):
            raise VoiceEngineError(f"{self.name} worker 不可用：{self.worker}")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        emotion_refs = {}
        if isinstance(card.get("emotionRefs"), dict):
            for key, value in card["emotionRefs"].items():
                resolved = resolve_ref_audio(config, str(value or ""))
                if resolved:
                    emotion_refs[str(key)] = str(resolved)
        payload_card = dict(card)
        payload_card["emotionRefs"] = emotion_refs
        request = {
            "engine": self.name,
            "text": str(text or "").strip(),
            "out": str(out_path),
            "refAudio": str(resolve_ref_audio(config, str(card.get("refAudio") or "")) or ""),
            "refText": str(card.get("refText") or ""),
            "emotion": emotion,
            "alpha": float(alpha),
            "rate": float(rate),
            "direction": clip_text(direction, 300),
            "modelDir": str(self.model_dir or ""),
            "repoDir": str(self.repo_dir or ""),
            "card": payload_card,
        }
        request_path = out_path.with_suffix(".request.json")
        atomic_write_json(request_path, request)
        try:
            result = subprocess.run(
                [self.python, str(self.worker), str(request_path)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout,
                cwd=str(self.worker.parent),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as exc:
            raise VoiceEngineError(f"{self.name} 合成超时") from exc
        if result.returncode != 0 or not out_path.is_file():
            detail = clip_text((result.stderr or result.stdout or "未知错误"), 500)
            raise VoiceEngineError(f"{self.name} 合成失败：{detail}")
        return out_path


class ServerEngine(CommandEngine):
    """Resident worker: the model loads once, then one JSON line per request.

    A one-shot worker pays the checkpoint load on every line (~30 s for
    IndexTTS-2.5).  For a 27-line episode that is the difference between ~7
    minutes and ~22 minutes, so the pipeline prefers the resident form and
    silently falls back to one-shot when a worker does not support it.
    """

    def __init__(
        self,
        name: str,
        worker: Path,
        python: str | None = None,
        model_dir: Path | None = None,
        repo_dir: Path | None = None,
        timeout: float = 900.0,
    ) -> None:
        super().__init__(name, worker, python, model_dir, repo_dir)
        self.timeout = float(timeout)
        self._proc: subprocess.Popen[str] | None = None
        self._queue: queue.Queue[str | None] | None = None
        self._lock = threading.RLock()
        self._failures = 0

    def _start(self) -> None:
        env = dict(os.environ)
        env.setdefault("PYTHONIOENCODING", "utf-8")
        self._proc = subprocess.Popen(
            [self.python, str(self.worker), "--serve"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            cwd=str(self.worker.parent),
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._queue = queue.Queue()
        proc, box = self._proc, self._queue

        def pump() -> None:
            try:
                assert proc.stdout is not None
                for line in proc.stdout:
                    box.put(line)
            except Exception:  # noqa: BLE001 - reader dies with the process
                pass
            finally:
                box.put(None)

        threading.Thread(target=pump, daemon=True).start()

    def _stop(self) -> None:
        proc, self._proc = self._proc, None
        self._queue = None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass

    def _request(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self._proc is None or self._proc.poll() is not None:
            self._stop()
            self._start()
        proc, box = self._proc, self._queue
        assert proc is not None and proc.stdin is not None and box is not None
        try:
            proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            proc.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise VoiceEngineError(f"{self.name} 常驻服务拒绝请求：{exc}") from exc
        try:
            reply = box.get(timeout=self.timeout)
        except queue.Empty as exc:
            raise VoiceEngineError(f"{self.name} 常驻服务 {self.timeout:.0f}s 没有回应") from exc
        if reply is None:
            raise VoiceEngineError(f"{self.name} 常驻服务已退出")
        data = json.loads(reply)
        if not data.get("ok"):
            raise VoiceEngineError(f"{self.name} 合成失败：{clip_text(data.get('error'), 400)}")
        return data

    def synthesize(self, **kwargs: Any) -> Path:
        out_path: Path = kwargs["out_path"]
        card: dict[str, Any] = kwargs["card"]
        config = kwargs["config"]
        emotion_refs: dict[str, str] = {}
        if isinstance(card.get("emotionRefs"), dict):
            for key, value in card["emotionRefs"].items():
                resolved = resolve_ref_audio(config, str(value or ""))
                if resolved:
                    emotion_refs[str(key)] = str(resolved)
        payload_card = dict(card)
        payload_card["emotionRefs"] = emotion_refs
        payload = {
            "engine": self.name,
            "text": str(kwargs.get("text") or "").strip(),
            "out": str(out_path),
            "refAudio": str(resolve_ref_audio(config, str(card.get("refAudio") or "")) or ""),
            "refText": str(card.get("refText") or ""),
            "emotion": kwargs.get("emotion") or {},
            "alpha": float(kwargs.get("alpha") or 0.6),
            "rate": float(kwargs.get("rate") or 1.0),
            "direction": clip_text(kwargs.get("direction") or "", 300),
            "modelDir": str(self.model_dir or ""),
            "repoDir": str(self.repo_dir or ""),
            "card": payload_card,
        }
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            last_error: Exception | None = None
            for attempt in range(2):
                try:
                    self._request(payload)
                    if not out_path.is_file():
                        raise VoiceEngineError("常驻服务没有产出文件")
                    self._failures = 0
                    return out_path
                except VoiceEngineError as exc:
                    last_error = exc
                    self._stop()  # next attempt starts from a clean model
                    if attempt == 0 and self._failures >= 2:
                        break
            self._failures += 1
        # Worker may predate the --serve flag: fall back to one process per line.
        if self._failures >= 2:
            return super().synthesize(**kwargs)
        raise last_error or VoiceEngineError(f"{self.name} 合成失败")


_SERVERS: dict[tuple[str, str, str, str], ServerEngine] = {}
_SERVERS_LOCK = threading.Lock()


def _shutdown_servers() -> None:
    with _SERVERS_LOCK:
        engines = list(_SERVERS.values())
        _SERVERS.clear()
    for engine in engines:
        engine._stop()


atexit.register(_shutdown_servers)


def _server_engine(
    name: str,
    worker: Path,
    python: str,
    model_dir: Path,
    repo_dir: Path,
    *,
    timeout: float,
) -> ServerEngine:
    key = (python, str(worker), str(model_dir), str(repo_dir))
    with _SERVERS_LOCK:
        engine = _SERVERS.get(key)
        if engine is None or engine.timeout != timeout:
            if engine is not None:
                engine._stop()
            engine = ServerEngine(name, worker, python, model_dir, repo_dir, timeout=timeout)
            _SERVERS[key] = engine
        return engine


def _engine_python(config: Any, name: str) -> str:
    settings = config.load_settings()
    mapping = settings.get("voicePythons")
    if isinstance(mapping, dict):
        value = str(mapping.get(name) or "").strip()
        if value and Path(value).exists():
            return value
    fallback = str(settings.get("voicePython") or "").strip()
    if fallback and Path(fallback).exists():
        return fallback
    return sys.executable


WORKER_NAMES = {
    "index-tts": "index_tts_worker.py",
    "cosyvoice": "cosyvoice_worker.py",
    "gpt-sovits": "gpt_sovits_worker.py",
}
MODEL_DIRS = {
    "index-tts": "IndexTTS-2.5",
    "cosyvoice": "CosyVoice3-0.5B",
    "gpt-sovits": "GPT-SoVITS",
}
REPO_DIRS = {
    "index-tts": "index-tts",
    "cosyvoice": "CosyVoice",
    "gpt-sovits": "GPT-SoVITS",
}


def engine_parts(config: Any, engine_name: str) -> tuple[Path, str, Path, Path]:
    """(worker, python, model_dir, repo_dir) for a local engine."""
    worker = _worker_dir(config) / WORKER_NAMES.get(engine_name, f"{engine_name}_worker.py")
    model_dir = _model_root(config) / MODEL_DIRS.get(engine_name, engine_name)
    repo_dir = _voice_root(config) / "repos" / REPO_DIRS.get(engine_name, engine_name)
    return worker, _engine_python(config, engine_name), model_dir, repo_dir


def get_engine(config: Any, name: str = "") -> BaseEngine:
    settings = config.load_settings()
    engine_name = str(name or settings.get("voiceEngine") or DEFAULT_ENGINE).strip().lower()
    if engine_name in {"", "fake", "none"}:
        return FakeEngine()
    if engine_name in {"doubao-api", "doubao", "seed-audio"}:
        return DoubaoAudioEngine()
    worker, python, model_dir, repo_dir = engine_parts(config, engine_name)
    if _as_bool(settings.get("voiceServer"), True):
        try:
            timeout = float(settings.get("voiceServerTimeout") or 900)
        except (TypeError, ValueError):
            timeout = 900.0
        return _server_engine(engine_name, worker, python, model_dir, repo_dir, timeout=max(60.0, timeout))
    return CommandEngine(engine_name, worker, python, model_dir, repo_dir)


# ---------------------------------------------------------------------------
# plan
# ---------------------------------------------------------------------------


def _character_for_speaker(episode: dict[str, Any], speaker: str) -> dict[str, Any]:
    for member in episode.get("cast") or []:
        if not isinstance(member, dict):
            continue
        if str(member.get("name") or "").strip() == speaker:
            return member
    return {}


def _merge_emotion(home: dict[str, float], scene: dict[str, float], *, home_weight: float = 0.35) -> dict[str, float]:
    merged = {
        name: _clamp(home.get(name, 0.0) * home_weight + scene.get(name, 0.0) * (1.0 - home_weight), 0.0, 1.0)
        for name in EMOTION_KEYS
    }
    total = sum(merged.values())
    if total > 1.5 and total > 0:
        merged = {name: round(value * 1.5 / total, 4) for name, value in merged.items()}
    return merged


def _as_list(value: Any, limit: int = 8) -> list[str]:
    if isinstance(value, str):
        values = re.split(r"[,，、;；/]+", value)
    elif isinstance(value, (list, tuple)):
        values = list(value)
    else:
        values = []
    return [clip_text(item, 40) for item in values if clip_text(item, 40)][:limit]


def normalize_performance(
    value: Any,
    *,
    text: str = "",
    rate: float = 1.0,
    volume_db: float = 0.0,
) -> dict[str, Any]:
    """Turn a line's acting note into stable, editable fields.

    ``value`` can be a dict, a free string (treated as direction), or the old
    ``delivery`` text.  Defaults are deliberately light: a short breath before,
    a short tail after, no overlap.
    """
    source = value if isinstance(value, dict) else {}
    direction = clip_text(source.get("direction") or (value if isinstance(value, str) else ""), 300)
    pace = clip_text(source.get("pace"), 20)
    if pace not in {"slow", "normal", "fast", "前慢后快", "前快后慢"}:
        pace = "slow" if rate < 0.95 else ("fast" if rate > 1.05 else "normal")
    volume = clip_text(source.get("volume"), 20)
    if volume not in {"low", "normal", "high"}:
        volume = "low" if volume_db < -2 else ("high" if volume_db > 1 else "normal")
    return {
        "intent": clip_text(source.get("intent"), 120),
        "listener": clip_text(source.get("listener"), 40),
        "subtext": clip_text(source.get("subtext"), 160),
        "direction": direction,
        "pace": pace,
        "volume": volume,
        "emphasis": _as_list(source.get("emphasis")),
        "nonverbal": _as_list(source.get("nonverbal")),
        "pauseBefore": round(_clamp(source.get("pauseBefore", 0.15), 0.0, 1.5), 3),
        "pauseAfter": round(_clamp(source.get("pauseAfter", 0.15), 0.0, 1.5), 3),
        "overlap": round(_clamp(source.get("overlap", 0.0), 0.0, 1.0), 3),
        "breath": bool(source.get("breath", False)),
    }


def infer_voice_gender(voice_id: Any) -> str:
    """从音色 ID 里读性别：豆包的 ``zh_female_*`` / ``zh_male_*`` 很直白。

    读不出来返回空串（宁可不判，也不猜错——猜错会把男角色拦下来）。
    """
    text = str(voice_id or "").strip().lower()
    if not text:
        return ""
    if any(word in text for word in ("female", "woman", "girl", "lady", "nv")):
        return "female"
    if any(word in text for word in ("male", "man", "boy", "nan")):
        return "male"
    if "neutral" in text:
        return "neutral"
    return ""


def character_gender(member: dict[str, Any] | None, card: dict[str, Any] | None) -> str:
    """角色性别：先看 cast 的 people（出图用的同一份），再看卡的声明。"""
    people = (member or {}).get("people") or []
    gender = gender_of(" ".join(str(item) for item in people))
    if gender:
        return gender
    declared = str((card or {}).get("voiceGender") or "").strip().lower()
    return declared if declared in {"male", "female", "neutral"} else ""


def character_age_band(member: dict[str, Any] | None, card: dict[str, Any] | None = None) -> str:
    people = (member or {}).get("people") or []
    band = age_band_of(" ".join(str(item) for item in people))
    if band:
        return band
    declared = str((card or {}).get("voiceAgeBand") or "").strip().lower()
    return declared if declared in AGE_BAND_ORDER else ""


def voice_library(settings: dict[str, Any]) -> list[dict[str, Any]]:
    from .config import normalize_voice_library

    return normalize_voice_library((settings or {}).get("voiceLibrary"))


_DIRECTION_QUOTE_RE = re.compile(r"「[^」]{0,80}」|“[^”]{0,80}”|‘[^’]{0,60}’|\"[^\"]{0,80}\"")
_DIRECTION_RATE_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:[×xX*]|倍)")
_SEGMENT_NOTE_RE = re.compile(r"语速按分句走[^。]*。?|不是整句匀速[^。]*。?")


def sanitize_direction(value: Any, limit: int = 90) -> str:
    """把表演提示洗成「只描述怎么念」的短句。

    台词提示词里出现「被引号括起来的台词片段」或「0.95×」这类倍率时，模型会把它们
    当成台词内容，念得又快又乱（实测同一句 7.56s vs 11.0s）。这里把片段、倍率、
    分句说明全部去掉，只留情绪/音色描述。
    """
    text = str(value or "")
    if not text:
        return ""
    text = _SEGMENT_NOTE_RE.sub("", text)
    text = _DIRECTION_QUOTE_RE.sub("", text)
    text = _DIRECTION_RATE_RE.sub("", text)
    text = re.sub(r"\s+", " ", text).strip(" ，,；;。")
    return text[:limit]


def card_voice_hint(card: dict[str, Any]) -> str:
    """把声音卡拼成一句「角色画像」，给 Seed-Audio 的文生语音/参考生成用。"""
    parts: list[str] = []
    gender = GENDER_LABELS.get(str(card.get("voiceGender") or ""), "")
    age = AGE_BAND_LABELS.get(str(card.get("voiceAgeBand") or ""), "")
    if gender:
        parts.append(gender)
    if age:
        parts.append(age)
    if str(card.get("voiceType") or "").strip():
        parts.append(str(card["voiceType"]).strip())
    profile = card.get("voiceProfile") if isinstance(card.get("voiceProfile"), dict) else {}
    for key in ("pitch", "texture", "energy", "accent"):
        value = str(profile.get(key) or "").strip()
        if value:
            parts.append(value)
    if str(card.get("defaultEmotion") or "").strip():
        parts.append(str(card["defaultEmotion"]).strip())
    return "，".join(parts)


def pick_library_voice(
    settings: dict[str, Any],
    gender: str,
    age_band: str = "",
) -> dict[str, Any] | None:
    """从音色库里按性别+年龄挑一条；挑不到返回 None。"""
    library = voice_library(settings)
    candidates = [entry for entry in library if entry.get("id")]
    if not candidates:
        return None
    want_age = str(age_band or "")

    def matches(entry: dict[str, Any], with_age: bool) -> bool:
        entry_gender = str(entry.get("gender") or "")
        entry_age = str(entry.get("ageBand") or "")
        if gender in {"male", "female"} and entry_gender and entry_gender != gender:
            return False
        if with_age and want_age and entry_age and entry_age != want_age:
            return False
        return True

    return (
        next((entry for entry in candidates if entry.get("default") and matches(entry, True)), None)
        or next((entry for entry in candidates if matches(entry, True)), None)
        or next((entry for entry in candidates if entry.get("default") and matches(entry, False)), None)
        or next((entry for entry in candidates if matches(entry, False)), None)
    )


def resolve_voice(
    settings: dict[str, Any],
    card: dict[str, Any],
    gender: str,
    age_band: str = "",
    *,
    has_ref: bool = False,
) -> dict[str, Any]:
    """决定这张卡**实际**用哪个音色，并把性别冲突说清楚。

    优先级：卡上写死的 speaker ID > 卡上的参考音频（自建音色资产）> 音色库按性别挑 > 全局默认。
    返回 ``{id, gender, source, uncertain, issue}``；``issue`` 非空表示这条不能用。
    """
    explicit = str(card.get("doubaoVoice") or card.get("voice") or "").strip()
    declared = str(card.get("voiceGender") or "").strip().lower()
    if explicit:
        vocal = infer_voice_gender(explicit) or (declared if declared in {"male", "female", "neutral"} else "")
        if gender in {"male", "female"} and vocal in {"male", "female"} and vocal != gender:
            # 卡上写死的音色性别不对：库里如果有对的声音，就自动改配（不改卡，只标注）。
            pick = pick_library_voice(settings, gender, age_band)
            if pick:
                return {
                    "id": str(pick["id"]),
                    "gender": str(pick.get("gender") or infer_voice_gender(pick["id"])),
                    "source": "auto-repair",
                    "uncertain": False,
                    "issue": "",
                    "note": (
                        f"卡上音色 {explicit} 是{GENDER_LABELS.get(vocal, vocal)}声，"
                        f"已按角色性别自动改用音色库的 {pick.get('label') or pick['id']}"
                    ),
                }
            return {
                "id": explicit,
                "gender": vocal,
                "source": "card",
                "uncertain": False,
                "issue": (
                    f"音色性别不符：角色是{GENDER_LABELS.get(gender, gender)}，"
                    f"音色 {explicit} 是{GENDER_LABELS.get(vocal, vocal)}声；音色库里没有可替换的"
                    f"{GENDER_LABELS.get(gender, gender)}声"
                ),
            }
        return {
            "id": explicit,
            "gender": vocal,
            "source": "card",
            # 卡上写死了音色，但没人告诉系统这个角色是什么性别：不能默不作声。
            "uncertain": not gender,
            "issue": "",
        }
    if has_ref:
        # 自建音色资产：用参考音频走「模仿 @音频1」，不需要 speaker ID。
        vocal = declared if declared in {"male", "female", "neutral"} else ""
        return {"id": "", "gender": vocal, "source": "design", "uncertain": False, "issue": ""}
    if not gender:
        return {
            "id": "",
            "gender": "",
            "source": "",
            "uncertain": True,
            "issue": (
                "还没确定这个角色的性别/音色（不在 cast 表里）："
                "先在声音卡里标「男/女/中性」并选一个音色"
            ),
        }
    pick = pick_library_voice(settings, gender, age_band)
    if pick:
        voice_id = str(pick["id"])
        return {
            "id": voice_id,
            "gender": str(pick.get("gender") or infer_voice_gender(voice_id)),
            "source": "library",
            "uncertain": False,
            "issue": "",
        }
    legacy = str(settings.get("doubaoVoice") or "").strip()
    if legacy:
        legacy_gender = infer_voice_gender(legacy)
        if gender in {"male", "female"} and legacy_gender in {"male", "female"} and legacy_gender != gender:
            return {
                "id": "",
                "gender": legacy_gender,
                "source": "legacy",
                "uncertain": False,
                "issue": (
                    f"缺{GENDER_LABELS.get(gender, gender)}声音色：全局默认 {legacy} 是"
                    f"{GENDER_LABELS.get(legacy_gender, legacy_gender)}声，音色库里也没有匹配的"
                ),
            }
        return {"id": legacy, "gender": legacy_gender, "source": "legacy", "uncertain": False, "issue": ""}
    return {
        "id": "",
        "gender": "",
        "source": "",
        "uncertain": False,
        "issue": f"缺豆包音色 ID（角色是{GENDER_LABELS.get(gender, gender) or '未知性别'}；音色库里还没有可用条目）",
    }


def fake_seconds(text: str, rate: float = 1.0) -> float:
    """The exact duration ``FakeEngine`` writes for a line (used to spot beeps)."""
    try:
        speed = float(rate or 1.0)
    except (TypeError, ValueError):
        speed = 1.0
    return round(max(0.5, min(8.0, len(str(text or "")) * 0.16 / max(0.5, speed) + 0.25)), 3)


def _looks_like_fake(text: str, take: dict[str, Any]) -> bool:
    """Legacy takes carry no engine name; the sine-wave length is a safe tell."""
    try:
        duration = float(take.get("duration") or 0)
    except (TypeError, ValueError):
        return False
    if duration <= 0:
        return False
    return abs(duration - fake_seconds(text, float(take.get("rate") or 1.0))) <= 0.02


def take_stamp(
    *,
    engine: str,
    card: dict[str, Any],
    text: str,
    direction: str,
    rate: float,
    alpha: float,
    emotion: dict[str, Any] | None,
    segments: list[dict[str, Any]] | None = None,
) -> str:
    """Fingerprint of everything that decides what a take sounds like.

    Stored on the take when it is recorded; ``build_plan`` compares it with the
    card as it is *now* so a changed engine / speaker id / acting note / 分句语速
    shows up as "需重配" instead of silently counting the old WAV as done.
    """
    payload = {
        "engine": str(engine or ""),
        "voice": str(card.get("doubaoVoice") or card.get("voice") or ""),
        "ref": str(card.get("refAudio") or ""),
        "refText": str(card.get("refText") or ""),
        "text": str(text or ""),
        "direction": str(direction or ""),
        "rate": round(float(rate or 1.0), 3),
        "alpha": round(float(alpha or 0.0), 3),
        "emotion": {
            str(key): round(float(value or 0.0), 3)
            for key, value in sorted((emotion or {}).items())
        },
        "segments": [
            [str(seg.get("text") or ""), round(float(seg.get("rate") or 1.0), 3)]
            for seg in (segments or [])
            if isinstance(seg, dict)
        ],
    }
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:12]


def missing_voice_reasons(
    engine: str,
    card: dict[str, Any],
    ref_audio: Path | None,
    settings: dict[str, Any],
    *,
    gender: str = "",
    resolved: dict[str, Any] | None = None,
) -> list[str]:
    """What this character still lacks for *this* engine, in plain Chinese.

    Only engines that actually clone a voice need ``refAudio``; the API engine
    is driven by ``speaker://<id>`` and must be blocked when that id does not
    exist *or* when it is the wrong gender for the character.
    """
    name = str(engine or DEFAULT_ENGINE).strip().lower()
    if name in {"fake", "none", ""}:
        return []
    if name == "command":
        return ["command 引擎未配置"]
    if name in {"doubao-api", "doubao", "seed-audio"}:
        if ref_audio is not None:
            # 自建音色资产（设计出来的参考音频）同样算「有声音」。
            return []
        info = resolved if isinstance(resolved, dict) else resolve_voice(settings, card, gender)
        if info.get("issue"):
            return [str(info["issue"])]
        if not str(info.get("id") or "").strip():
            return ["缺豆包音色 ID（在声音卡里填 speaker 后面的 ID）"]
        return []
    reasons: list[str] = []
    if ref_audio is None:
        reasons.append("缺参考音频（vault 内 3–10 秒干声）")
    if name == "gpt-sovits" and not str(card.get("refText") or "").strip():
        reasons.append("GPT-SoVITS 需要参考音频转写")
    return reasons


def build_plan(episode: dict[str, Any], config: Any) -> dict[str, Any]:
    tone = tone_layer.tone_for_episode(episode)
    settings = config.load_settings()
    default_engine = str(settings.get("voiceEngine") or DEFAULT_ENGINE)
    previous_plan = episode.get("voicePlan") if isinstance(episode.get("voicePlan"), dict) else {}
    previous_lines = {
        str(line.get("id")): line
        for line in (previous_plan.get("lines") or [])
        if isinstance(line, dict) and line.get("id")
    }
    scenes = [
        scene for scene in (episode.get("scenes") or [])
        if isinstance(scene, dict) and scene.get("selected", True) and not scene.get("trashed")
    ]
    lines: list[dict[str, Any]] = []
    index = 0
    for scene in scenes:
        dialogue = scene.get("dialogue") if isinstance(scene.get("dialogue"), list) else []
        for line_index, item in enumerate(dialogue):
            if not isinstance(item, dict):
                continue
            text = str(item.get("line") or "").strip()
            speaker = str(item.get("speaker") or "").strip()
            if not text:
                continue
            index += 1
            member = _character_for_speaker(episode, speaker)
            character_id = str(member.get("characterId") or member.get("identityCode") or speaker or "")
            card = load_card(config, character_id, speaker) if character_id else None
            has_card = bool(card)
            if not card:
                card = default_card(character_id or f"speaker-{index}", speaker, engine=default_engine)
            scene_emotion = tone_layer.voice_named(tone, scene) if tone else {name: 0.0 for name in EMOTION_KEYS}
            home = card.get("home") if isinstance(card.get("home"), dict) else {}
            emotion = _merge_emotion(home, scene_emotion) if any(home.values()) else scene_emotion
            params = tone_layer.voice_params(tone, scene) if tone else {
                "rate": 1.0, "pitch": 0.0, "breath": 0.2, "volume": 0.0, "durationFactor": 1.0
            }
            bounds = card.get("range") if isinstance(card.get("range"), dict) else {}
            rate_range = bounds.get("rate") or [0.85, 1.15]
            alpha_range = bounds.get("alpha") or [0.25, 0.85]
            profile = card.get("voiceProfile") if isinstance(card.get("voiceProfile"), dict) else {}
            try:
                base_rate = float(profile.get("baseRate") or 1.0)
            except (TypeError, ValueError):
                base_rate = 1.0
            rate = _clamp(
                float(params.get("rate", 1.0)) * base_rate,
                float(rate_range[0]),
                float(rate_range[1]),
            )
            alpha = _clamp(0.35 + 0.45 * max(emotion.values() or [0.0]), float(alpha_range[0]), float(alpha_range[1]))
            performance = normalize_performance(
                item.get("performance") if item.get("performance") else (item.get("delivery") or ""),
                text=text,
                rate=rate,
                volume_db=float(params.get("volume") or 0.0),
            )
            engine = str(card.get("engine") or default_engine)
            ref_audio = resolve_ref_audio(config, str(card.get("refAudio") or ""))
            gender = character_gender(member, card)
            age_band = character_age_band(member, card)
            # 卡上没写 baseRate（=1.0）时，用年龄段兜底：老年慢 10%、中年慢 4%。
            age_pace = AGE_RATE.get(age_band or "", 1.0) if abs(base_rate - 1.0) < 1e-6 else 1.0
            pace = round(_clamp(rate * age_pace, 0.7, 1.3), 3)
            resolved = (
                resolve_voice(settings, card, gender, age_band, has_ref=ref_audio is not None)
                if engine in {"doubao-api", "doubao", "seed-audio"}
                else {}
            )
            missing = missing_voice_reasons(
                engine, card, ref_audio, settings, gender=gender, resolved=resolved or None
            )
            direction = str(performance.get("direction") or "")
            segments = speech_layer.normalize_segments(text, item.get("segments"))
            segment_rows = speech_layer.segment_durations(text, direction, segments)
            estimate = {
                "seconds": round(sum(row["seconds"] for row in segment_rows) / max(pace, 0.5), 2),
                "cps": round(speech_layer.cps_for(direction), 2),
                "pace": pace,
                "segments": segment_rows,
            }
            expected_stamp = take_stamp(
                engine=engine,
                card=card,
                text=text,
                direction=direction,
                rate=rate,
                alpha=alpha,
                emotion=emotion,
                segments=segments,
            )
            line_id = f"v{index:03d}"
            preserved = previous_lines.get(line_id)
            if preserved and str(preserved.get("text") or "") == text and preserved.get("status") in {"ready", "stale"}:
                wav_value = str(preserved.get("wav") or "")
                wav_path = Path(wav_value) if wav_value else None
                if wav_path is not None and not wav_path.is_absolute():
                    wav_path = config.vault_dir / wav_path
                if wav_path is None or not wav_path.is_file():
                    preserved = None
            else:
                preserved = None
            preserved_takes: list[dict[str, Any]] = []
            if preserved:
                raw_takes = preserved.get("takes")
                if isinstance(raw_takes, list):
                    preserved_takes = [
                        dict(take) for take in raw_takes
                        if isinstance(take, dict) and take.get("wav")
                    ]
                if not preserved_takes and preserved.get("wav"):
                    preserved_takes = [{
                        "id": "t1",
                        "wav": str(preserved.get("wav") or ""),
                        "duration": float(preserved.get("duration") or 0),
                        "status": "ready",
                        "selected": True,
                        "alpha": float(preserved.get("alpha") or alpha),
                        "rate": float(preserved.get("rate") or rate),
                    }]
            # 旧 take 没有引擎名：正弦波的长度能精确反推出来，据此标成占位音。
            for take in preserved_takes:
                if not take.get("provider"):
                    take["provider"] = "fake" if _looks_like_fake(text, take) else ""
            selected_take_id = (str(preserved.get("selectedTakeId") or "") if preserved else "") or (
                str(preserved_takes[0].get("id") or "") if preserved_takes else ""
            )
            selected_take = next(
                (take for take in preserved_takes if str(take.get("id") or "") == selected_take_id),
                None,
            )
            if selected_take is None and preserved_takes:
                selected_take = preserved_takes[0]
                selected_take_id = str(selected_take.get("id") or "")
            stale = bool(
                selected_take
                and selected_take.get("stamp")
                and str(selected_take.get("stamp")) != expected_stamp
            )
            if missing:
                status, error = "missing_voice", "；".join(missing)
            elif stale:
                status, error = "stale", ""
            elif preserved:
                status, error = "ready", ""
            else:
                status, error = "draft", ""
            lines.append(
                {
                    "id": line_id,
                    "index": index,
                    "sceneId": scene.get("id"),
                    "lineIndex": line_index,
                    "speaker": speaker,
                    "characterId": character_id,
                    "engine": engine,
                    "model": str(card.get("model") or ""),
                    "refAudio": str(ref_audio) if ref_audio else "",
                    "voiceId": str(resolved.get("id") or "") if resolved else "",
                    "voiceRef": str(card.get("refAudio") or "") if ref_audio is not None else "",
                    "voiceGender": str(resolved.get("gender") or "") if resolved else "",
                    "voiceSource": str(resolved.get("source") or "") if resolved else "",
                    "voiceUncertain": bool(resolved.get("uncertain")) and not missing,
                    "voiceAutoFixed": bool(resolved and resolved.get("source") == "auto-repair"),
                    "voiceNote": str(resolved.get("note") or "") if resolved else "",
                    "characterGender": gender,
                    "characterAgeBand": age_band,
                    "voiceGenderConflict": bool(
                        resolved
                        and str(resolved.get("source")) == "card"
                        and gender in {"male", "female"}
                        and str(resolved.get("gender") or "") in {"male", "female"}
                        and str(resolved.get("gender")) != gender
                    ),
                    "text": text,
                    "emotion": emotion,
                    "alpha": round(alpha, 3),
                    "rate": round(rate, 3),
                    "pace": pace,
                    "performance": performance,
                    "segments": segments,
                    "estimate": estimate,
                    "pauseBefore": performance["pauseBefore"],
                    "pauseAfter": performance["pauseAfter"],
                    "overlap": performance["overlap"],
                    "takes": preserved_takes,
                    "selectedTakeId": selected_take_id,
                    "status": status,
                    "error": error,
                    "hasCard": has_card,
                    "placeholder": bool(selected_take and selected_take.get("provider") == "fake"),
                    "stamp": expected_stamp,
                    "wav": str(preserved.get("wav") or "") if preserved else "",
                    "duration": float(preserved.get("duration") or 0) if preserved else 0.0,
                    "created": str(preserved.get("created") or now_iso()) if preserved else now_iso(),
                }
            )
    for scene in scenes:
        ids = [line["id"] for line in lines if line.get("sceneId") == scene.get("id")]
        if ids:
            scene["voiceLineIds"] = ids
    if lines and all(line.get("status") == "ready" for line in lines):
        plan_status = "ready"
    elif any(line.get("status") == "ready" for line in lines):
        plan_status = "partial"
    else:
        plan_status = "draft"
    return {
        "status": plan_status,
        "mode": str((episode.get("settings") or {}).get("audioMode") or "native"),
        "created": str(previous_plan.get("created") or now_iso()) if previous_plan else now_iso(),
        "updated": now_iso(),
        "takesPerLine": max(1, min(3, int(settings.get("voiceTakes") or 1))),
        "lines": lines,
        # 重建计划 = 要重新定稿：旧签名对不上新卡片/新分段。
        "locked": False,
        "lockedAt": "",
        "warnings": validate_plan({"voicePlan": {"lines": lines}, "scenes": scenes}),
    }


def validate_plan(episode: dict[str, Any]) -> list[str]:
    plan = episode.get("voicePlan") if isinstance(episode.get("voicePlan"), dict) else {}
    lines = plan.get("lines") if isinstance(plan.get("lines"), list) else []
    warnings: list[str] = []
    if not lines:
        return ["还没有配音计划；先给角色建声音卡，再生成计划。"]
    for line in lines:
        if not isinstance(line, dict):
            continue
        if line.get("status") == "missing_voice" and line.get("error"):
            warnings.append(f"「{line.get('speaker') or line.get('characterId')}」：{line['error']}")
        if line.get("status") == "stale":
            warnings.append(
                f"「{line.get('speaker') or line.get('characterId')}」：声音卡或表演提示改过了，"
                f"这一句还是旧音频，需要重配。"
            )
        if line.get("placeholder"):
            warnings.append(
                f"「{line.get('speaker') or line.get('characterId')}」：这句是占位正弦波（fake 引擎），不是真配音。"
            )
        if line.get("voiceGenderConflict"):
            warnings.append(
                f"「{line.get('speaker') or line.get('characterId')}」：音色性别和角色不符"
                f"（角色 {GENDER_LABELS.get(line.get('characterGender'), '?')} / 音色 "
                f"{GENDER_LABELS.get(line.get('voiceGender'), '?')}），先改声音卡再配音。"
            )
        text = str(line.get("text") or "")
        if len(text) > 60:
            warnings.append(f"「{line.get('speaker')}」台词 {len(text)} 字，可能超过单镜 5 秒；建议拆句。")
    return warnings


def plan_summary(episode: dict[str, Any]) -> dict[str, Any] | None:
    plan = episode.get("voicePlan") if isinstance(episode.get("voicePlan"), dict) else None
    if not plan:
        return None
    lines = [line for line in plan.get("lines") or [] if isinstance(line, dict)]
    ready = [
        line for line in lines
        if line.get("status") == "ready" and line.get("duration") and not line.get("placeholder")
    ]
    stale = [line for line in lines if line.get("status") == "stale"]
    missing = [line for line in lines if line.get("status") == "missing_voice"]
    failed = [line for line in lines if line.get("status") == "failed"]
    placeholder = [line for line in lines if line.get("placeholder")]
    paced = [line for line in lines if isinstance(line.get("segments"), list) and len(line.get("segments") or []) > 1]
    conflicted = [line for line in lines if line.get("voiceGenderConflict")]
    uncertain = [line for line in lines if line.get("voiceUncertain")]
    auto_fixed = [line for line in lines if line.get("voiceAutoFixed")]
    estimated = sum(
        float((line.get("estimate") or {}).get("seconds") or 0)
        for line in lines
    )
    return {
        "status": plan.get("status") or "draft",
        "mode": plan.get("mode") or "native",
        "count": len(lines),
        "ready": len(ready),
        "stale": len(stale),
        "missing": len(missing),
        "failed": len(failed),
        "placeholder": len(placeholder),
        "pending": max(0, len(lines) - len(ready)),
        "paced": len(paced),
        "genderConflict": len(conflicted),
        "uncertain": len(uncertain),
        "autoFixed": len(auto_fixed),
        "estimated": round(estimated, 2),
        "duration": round(sum(float(line.get("duration") or 0) for line in ready), 3),
        "locked": bool(plan.get("locked")),
        "lockedAt": str(plan.get("lockedAt") or ""),
        "warnings": validate_plan(episode),
    }


def plan_checks(episode: dict[str, Any]) -> dict[str, list[str]]:
    """定稿检查：``blockers`` 必须解决，``notes`` 只是提醒。

    硬拦的只有两类：没声音可配（缺卡/缺音色/性别不符）和没有逐句计划。
    语速分段是「建议」——短句整句匀速也成立，但会提示一次。
    """
    plan = episode.get("voicePlan") if isinstance(episode.get("voicePlan"), dict) else {}
    lines = [line for line in plan.get("lines") or [] if isinstance(line, dict)]
    blockers: list[str] = []
    notes: list[str] = []
    if not lines:
        return {"blockers": ["还没有逐句计划"], "notes": []}
    for line in lines:
        if line.get("status") == "missing_voice":
            blockers.append(f"「{line.get('speaker')}」{line.get('error') or '缺声音'}")
        elif line.get("voiceGenderConflict"):
            blockers.append(
                f"「{line.get('speaker')}」音色性别不符（角色 {GENDER_LABELS.get(line.get('characterGender'), '?')} / "
                f"音色 {GENDER_LABELS.get(line.get('voiceGender'), '?')}）"
            )
    paced = [line for line in lines if isinstance(line.get("segments"), list) and len(line.get("segments")) > 1]
    if not paced:
        notes.append("全片还是整句匀速：可以点「重排语速」让文本模型分句配速，也可以保持现状。")
    elif len(paced) < len(lines):
        notes.append(f"{len(lines) - len(paced)} 句还没做语速分段（短句匀速也可以接受）。")
    uncertain = [line for line in lines if line.get("voiceUncertain")]
    if uncertain:
        names = list(dict.fromkeys(str(line.get("speaker") or line.get("characterId") or "") for line in uncertain))
        notes.append(
            "这些角色还没标性别（用的是卡上写死的音色，可能和角色对不上）：" + "、".join(names[:8])
        )
    auto_fixed = [line for line in lines if line.get("voiceAutoFixed")]
    if auto_fixed:
        names = list(dict.fromkeys(str(line.get("speaker") or line.get("characterId") or "") for line in auto_fixed))
        notes.append(
            "这些角色的卡上音色性别不对，已按角色性别自动改配音色库里的声音（卡本身未改）：" + "、".join(names[:8])
        )
    # 同一个角色多句会重复同一条原因，去重后再交给 UI。
    return {"blockers": list(dict.fromkeys(blockers))[:40], "notes": notes}


# ---------------------------------------------------------------------------
# synthesis + timing
# ---------------------------------------------------------------------------


def wav_duration(path: Path) -> float:
    try:
        with wave.open(str(path), "rb") as handle:
            rate = handle.getframerate() or 1
            return round(handle.getnframes() / float(rate), 3)
    except (wave.Error, OSError):
        return 0.0


def audio_duration(path: Path) -> float:
    duration = wav_duration(path)
    if duration > 0:
        return duration
    ffprobe = "ffprobe"
    try:
        result = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return round(float((result.stdout or "0").strip() or 0), 3)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 0.0


def media_duration(path: Path) -> float:
    """Duration of any audio/video clip; 0.0 when it cannot be read."""
    if not path.is_file():
        return 0.0
    return audio_duration(path)


def _episode_dir(config: Any, episode_id: str) -> Path:
    return config.episodes_dir / _safe_id(episode_id)


def _segment_seconds(
    episode: dict[str, Any], config: Any, scene: dict[str, Any], *, measured: bool
) -> float:
    """一镜多段的总成片时长：每段按帧距/显式窗口剪完相加。"""
    segments = keyframe_chain.usable_segments(scene)
    if not segments:
        return 0.0
    mapping = keyframe_chain.keyframe_map(scene)
    media = _episode_dir(config, str(episode.get("id") or "episode")) if config is not None else None
    total = 0.0
    for segment in segments:
        clip = 0.0
        if measured and media is not None and str(segment.get("videoFile") or "").strip():
            clip = media_duration(media / str(segment["videoFile"]))
        if clip <= 0:
            if measured:
                return 0.0
            clip = float(segment.get("duration") or keyframe_chain.DEFAULT_DURATION)
        total += keyframe_chain.segment_cut_seconds(segment, clip, keyframes=mapping)
    return round(total, 3)


def scene_clip_seconds(episode: dict[str, Any], config: Any, scene: dict[str, Any]) -> float:
    """Length of the finished clip for one shot; 0.0 when it has none yet."""
    if keyframe_chain.usable_segments(scene):
        return _segment_seconds(episode, config, scene, measured=True)
    clip = str(scene.get("videoFile") or "").strip()
    if not clip or config is None:
        return 0.0
    media = _episode_dir(config, str(episode.get("id") or "episode"))
    return media_duration(media / clip)


def scene_cut_seconds(episode: dict[str, Any], config: Any, scene: dict[str, Any]) -> float:
    """Playable length of one shot after ``useWindow``; 0.0 when it has no clip yet.

    成片里这一镜不一定整段都播：模型最少给 4 秒，节奏可能只需要其中 1–2 秒。
    ``scene.useWindow`` 就是那一截；它夹在素材实际长度内，避免手填越界。
    一镜多段时是各段帧距/剪窗之和。
    """
    if keyframe_chain.usable_segments(scene):
        measured_segments = _segment_seconds(episode, config, scene, measured=True)
        if measured_segments > 0:
            return measured_segments
        return _segment_seconds(episode, config, scene, measured=False)
    measured = scene_clip_seconds(episode, config, scene)
    if measured <= 0:
        return 0.0
    window = timing_layer.use_window_seconds(scene, measured)
    return round(window, 3) if window else round(measured, 3)


def scene_play_seconds(episode: dict[str, Any], config: Any) -> dict[str, float]:
    """How long each selected shot actually plays in the cut.

    A finished shot is as long as its clip (or its ``useWindow``), not as long
    as the plan said.  Voice has to line up with the actual cut, otherwise every
    re-timed or trimmed shot drifts a little and the last line lands on the
    wrong picture.
    """
    result: dict[str, float] = {}
    for scene in episode.get("scenes") or []:
        if not isinstance(scene, dict) or not scene.get("selected", True) or scene.get("trashed"):
            continue
        scene_id = str(scene.get("id") or "")
        if keyframe_chain.usable_segments(scene):
            measured_segments = _segment_seconds(episode, config, scene, measured=True)
            if measured_segments > 0:
                result[scene_id] = measured_segments
                continue
            planned = _segment_seconds(episode, config, scene, measured=False)
            result[scene_id] = round(planned or max(0.5, float(scene.get("duration") or 5)), 3)
            continue
        measured = scene_clip_seconds(episode, config, scene)
        base = measured if measured > 0 else max(0.5, float(scene.get("duration") or 5))
        window = timing_layer.use_window_seconds(scene, base)
        result[scene_id] = round(window if window else base, 3)
    return result


def normalize_wav(path: Path, *, rate: int = 24000) -> None:
    """Normalize any engine output to 24k mono PCM16 for the mix track.

    Failure is non-fatal: the duration reader still works, and a later compose
    can resample.  This keeps model workers simple (they just write their native
    WAV) while the pipeline gets one predictable format.
    """
    if not path.is_file():
        return
    try:
        with wave.open(str(path), "rb") as handle:
            already = (
                handle.getframerate() == rate
                and handle.getnchannels() == 1
                and handle.getsampwidth() == 2
            )
    except (wave.Error, OSError):
        already = False
    ffmpeg = shutil.which("ffmpeg")
    if already:
        _tame_peak(path, ffmpeg)
        return
    if not ffmpeg:
        return
    temp = path.with_suffix(".norm.wav")
    result = subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(path),
         "-ar", str(rate), "-ac", "1", "-c:a", "pcm_s16le", str(temp)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode == 0 and temp.is_file():
        os.replace(temp, path)
        _tame_peak(path, ffmpeg)
    else:
        try:
            temp.unlink()
        except OSError:
            pass


def _tame_peak(path: Path, ffmpeg: str | None, *, ceiling: float = 0.89) -> None:
    """Pull a too-hot line down to -1 dBFS so mixing cannot clip it.

    TTS models often normalise to 0 dBFS; after the compressor in the mix chain
    that turns into audible crackle.  One cheap gain pass is enough.
    """
    if not ffmpeg:
        return
    peak, _ = _wav_stats(path)
    if peak <= 0.95:
        return
    gain = max(0.05, ceiling / peak)
    temp = path.with_suffix(".peak.wav")
    result = subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(path),
         "-filter:a", f"volume={gain:.4f}", "-c:a", "pcm_s16le", str(temp)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode == 0 and temp.is_file():
        os.replace(temp, path)
    else:
        try:
            temp.unlink()
        except OSError:
            pass


API_ENGINE_NAMES = {"doubao-api", "doubao", "seed-audio"}


def _concat_wavs(parts: list[Path], gaps: list[float], out_path: Path) -> float:
    """把分段音频按气口拼成一条 24k 单声道 WAV。"""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise VoiceEngineError("没有 ffmpeg，无法拼分段音频")
    inputs: list[str] = []
    filters: list[str] = []
    for index, part in enumerate(parts):
        inputs.extend(["-i", str(part)])
        gap = gaps[index] if index < len(gaps) else 0.0
        filters.append(f"[{index}:a]apad=pad_dur={gap:.3f}[a{index}]")
    joined = "".join(f"[a{index}]" for index in range(len(parts)))
    filters.append(f"{joined}concat=n={len(parts)}:v=0:a=1[out]")
    result = subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *inputs,
         "-filter_complex", ";".join(filters), "-map", "[out]",
         "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le", str(out_path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode != 0 or not out_path.is_file():
        raise VoiceEngineError(clip_text(result.stderr or "拼接分段失败", 300))
    return audio_duration(out_path)


def synthesize_split_segments(
    engine: BaseEngine,
    *,
    line: dict[str, Any],
    card: dict[str, Any],
    config: Any,
    out_path: Path,
    direction: str,
    rate_scale: float = 1.0,
) -> float:
    """确定性句内语速：每段单独合成（rate=1），再按分段倍率 atempo，最后按气口拼起来。

    为什么不用 ``speech_rate``：实测同一句 0.75×/1.0×/1.25× 的时长是
    3.24 / 3.00 / 3.40 秒——不单调，模型对速率参数的响应被单次调用的随机韵律淹没。
    所以这里把「模型合成」和「变速」拆开，倍率由 ffmpeg 精确执行。
    """
    segments = [seg for seg in (line.get("segments") or []) if isinstance(seg, dict) and str(seg.get("text") or "").strip()]
    if len(segments) < 2:
        raise VoiceEngineError("没有可用的分段")
    work = out_path.parent / "_segments" / _safe_id(str(line.get("id") or "line")) / _safe_id(out_path.stem)
    work.mkdir(parents=True, exist_ok=True)
    parts: list[Path] = []
    gaps: list[float] = []
    for index, segment in enumerate(segments):
        raw = work / f"{index + 1:02d}.wav"
        engine.synthesize(
            text=str(segment.get("text") or ""),
            card=card,
            emotion=line.get("emotion") if isinstance(line.get("emotion"), dict) else {},
            alpha=float(line.get("alpha") or 0.6),
            rate=1.0,
            out_path=raw,
            config=config,
            direction=direction,
        )
        normalize_wav(raw)
        try:
            speed = float(segment.get("rate") or 1.0) * float(rate_scale or 1.0)
        except (TypeError, ValueError):
            speed = 1.0
        if abs(speed - 1.0) > 0.01:
            shaped = work / f"{index + 1:02d}.rate.wav"
            _atempo_copy(raw, shaped, speed)
            parts.append(shaped)
        else:
            parts.append(raw)
        gaps.append(speech_layer.SEGMENT_GAP)
    duration = _concat_wavs(parts, gaps, out_path)
    # 分段中间文件只在排查时有用；成功拼接后清掉，避免 audio/ 目录越积越大。
    shutil.rmtree(work, ignore_errors=True)
    return duration


def synthesize_plan(
    episode: dict[str, Any],
    config: Any,
    *,
    engine: BaseEngine | None = None,
    only_missing: bool = True,
    progress: Callable[[dict[str, Any]], None] | None = None,
    line_ids: Iterable[str] | None = None,
    split_line_ids: Iterable[str] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    plan = episode.get("voicePlan") if isinstance(episode.get("voicePlan"), dict) else build_plan(episode, config)
    all_lines = [line for line in plan.get("lines") or [] if isinstance(line, dict)]
    if line_ids is not None:
        wanted = {str(value) for value in line_ids}
        lines = [line for line in all_lines if str(line.get("id")) in wanted]
    else:
        lines = all_lines
    if not lines:
        plan["status"] = "failed"
        plan["error"] = "没有可配音的台词"
        episode["voicePlan"] = plan
        return plan
    audio_dir = _episode_audio_dir(config, str(episode.get("id") or "episode"))
    settings = config.load_settings()
    try:
        takes_per_line = max(1, min(3, int(settings.get("voiceTakes") or 1)))
    except (TypeError, ValueError):
        takes_per_line = 1
    # 整集配音永远走常规模式（一句话一条 take，成本可预估）。
    # 分段合成只作为单句「精修」：调用方必须显式传 split_line_ids。
    split_wanted = {str(value) for value in (split_line_ids or [])}
    errors: list[str] = []
    total_lines = len(lines)
    done_lines = 0
    stopped = False

    def report(line: dict[str, Any]) -> None:
        nonlocal done_lines
        done_lines += 1
        if progress is not None:
            progress(
                {
                    "done": done_lines,
                    "total": total_lines,
                    "lineId": line.get("id"),
                    "speaker": line.get("speaker"),
                    "status": line.get("status"),
                    "startedAt": now_iso(),
                }
            )

    for line in lines:
        # 「跑完这一句就停」：在每句开始前检查，不会把半句音频写盘。
        if should_stop is not None and should_stop():
            stopped = True
            break
        selected_wav = Path(str(line.get("wav") or ""))
        if not selected_wav.is_absolute():
            selected_wav = config.vault_dir / selected_wav if str(selected_wav) else selected_wav
        if (
            only_missing
            and line.get("status") == "ready"
            and not line.get("placeholder")
            and selected_wav.is_file()
        ):
            # fake 的正弦波不算「已配」：整集配音会把占位音重录成真音频。
            report(line)
            continue
        card = load_card(config, str(line.get("characterId") or ""), str(line.get("speaker") or "")) or default_card(
            str(line.get("characterId") or "speaker"),
            str(line.get("speaker") or ""),
            engine=str(line.get("engine") or DEFAULT_ENGINE),
        )
        # 计划已经把音色选好了（按性别/年龄从音色库挑的），这里只负责照做。
        if str(line.get("voiceId") or "").strip():
            card = dict(card)
            card["doubaoVoice"] = str(line["voiceId"])
        if line.get("status") == "missing_voice":
            errors.append(f"{line.get('speaker')}：{line.get('error')}")
            report(line)
            continue
        selected_engine = engine or get_engine(config, str(line.get("engine") or ""))
        engine_name = str(getattr(selected_engine, "name", "") or line.get("engine") or "")
        base_alpha = float(line.get("alpha") or 0.6)
        base_rate = float(line.get("rate") or 1.0)
        direction = str((line.get("performance") or {}).get("direction") or "")
        line_segments = line.get("segments") if isinstance(line.get("segments"), list) else []
        # 台词提示词只描述「怎么念」：引号里的台词片段、倍率、分句说明都会被模型当成台词
        # （实测同一句 7.56s vs 11.0s，念得又快又乱），一律洗掉。
        prompt_direction = sanitize_direction(direction)
        preset = preset_by_label(card.get("voicePreset"))
        if preset:
            # 原型自带的短表演提示（气声/句尾下沉/停顿留白），同样要短，不能再塞台词片段。
            prompt_direction = sanitize_direction(
                " ".join(part for part in (prompt_direction, str(preset.get("styleHint") or "")) if part)
            )
        emotion = line.get("emotion") if isinstance(line.get("emotion"), dict) else {}
        variations = [(base_alpha, base_rate)]
        for take_index in range(1, takes_per_line):
            variations.append(
                (
                    _clamp(base_alpha + 0.12 * take_index, 0.10, 1.0),
                    _clamp(base_rate * (1.0 + 0.04 * take_index), 0.70, 1.30),
                )
            )
        previous_takes = {
            str(take.get("id")): take
            for take in (line.get("takes") or [])
            if isinstance(take, dict) and take.get("id")
        }
        takes: list[dict[str, Any]] = []
        for take_index, (take_alpha, take_rate) in enumerate(variations, start=1):
            take_id = f"t{take_index}"
            if takes_per_line == 1:
                out_path = audio_dir / f"{_safe_id(str(line.get('id')))}.wav"
            else:
                out_path = audio_dir / f"{_safe_id(str(line.get('id')))}_{take_id}.wav"
            existing = previous_takes.get(take_id)
            if only_missing and existing and existing.get("status") == "ready" and existing.get("wav"):
                existing_path = Path(str(existing["wav"]))
                if not existing_path.is_absolute():
                    existing_path = config.vault_dir / existing_path
                if existing_path.is_file():
                    takes.append(dict(existing))
                    continue
            try:
                use_split = (
                    str(line.get("id")) in split_wanted
                    and len(line_segments) > 1
                    and engine_name in API_ENGINE_NAMES
                )
                if use_split:
                    duration = synthesize_split_segments(
                        selected_engine,
                        line=line,
                        card=card,
                        config=config,
                        out_path=out_path,
                        direction=prompt_direction,
                        rate_scale=take_rate,
                    )
                    normalize_wav(out_path)
                else:
                    # doubao：语速不交给 speech_rate（实测不单调），合成后统一用 atempo 定速。
                    engine_rate = 1.0 if engine_name in API_ENGINE_NAMES else take_rate
                    selected_engine.synthesize(
                        text=str(line.get("text") or ""),
                        card=card,
                        emotion=emotion,
                        alpha=take_alpha,
                        rate=engine_rate,
                        out_path=out_path,
                        config=config,
                        direction=prompt_direction,
                    )
                    normalize_wav(out_path)
                    if engine_name in API_ENGINE_NAMES:
                        # 以「预期时长」为目标做 atempo：模型每次输出的自然语速波动很大
                        # （同一句实测 7.56–13.1s），固定倍率压不住；按目标时长归一才稳定。
                        target = float((line.get("estimate") or {}).get("seconds") or 0)
                        measured = audio_duration(out_path)
                        if target > 1.0 and measured > 0:
                            speed = max(0.75, min(1.3, round(measured / target, 3)))
                            if abs(speed - 1.0) > 0.06:
                                paced_path = out_path.with_name(f"{out_path.stem}.pace{out_path.suffix}")
                                _atempo_copy(out_path, paced_path, speed)
                                os.replace(paced_path, out_path)
                    duration = audio_duration(out_path)
                if duration <= 0:
                    raise VoiceEngineError("生成的音频时长为 0")
                takes.append(
                    {
                        "id": take_id,
                        "wav": str(out_path.relative_to(config.vault_dir)) if out_path.is_relative_to(config.vault_dir) else str(out_path),
                        "duration": duration,
                        "alpha": round(take_alpha, 3),
                        "rate": round(take_rate, 3),
                        "status": "ready",
                        "selected": False,
                        "provider": engine_name,
                        "paced": len(line_segments) > 1,
                        "segmentMode": "split" if use_split else "prompt",
                        "promptDirection": clip_text(prompt_direction, 400),
                        "stamp": take_stamp(
                            engine=engine_name,
                            card=card,
                            text=str(line.get("text") or ""),
                            direction=direction,
                            rate=take_rate,
                            alpha=take_alpha,
                            emotion=emotion,
                            segments=line_segments,
                        ),
                        "created": now_iso(),
                    }
                )
            except Exception as exc:  # noqa: BLE001 - one bad take should not kill the line
                takes.append({
                    "id": take_id,
                    "wav": "",
                    "duration": 0.0,
                    "status": "failed",
                    "provider": engine_name,
                    "error": clip_text(str(exc), 240),
                })
        ready_takes = [take for take in takes if take.get("status") == "ready"]
        line["takes"] = takes
        if not ready_takes:
            line["status"] = "failed"
            line["error"] = next((str(take.get("error") or "") for take in takes if take.get("error")), "所有 take 都失败")
            errors.append(f"{line.get('speaker')}：{line['error']}")
            report(line)
            continue
        selected_id = str(line.get("selectedTakeId") or "")
        selected = next((take for take in ready_takes if take.get("id") == selected_id), ready_takes[0])
        for take in takes:
            take["selected"] = take is selected
        line["selectedTakeId"] = selected["id"]
        line["wav"] = selected["wav"]
        line["duration"] = float(selected.get("duration") or 0)
        line["status"] = "ready"
        line["error"] = ""
        line["placeholder"] = str(selected.get("provider") or "") == "fake"
        line["stamp"] = take_stamp(
            engine=engine_name,
            card=card,
            text=str(line.get("text") or ""),
            direction=direction,
            rate=float(selected.get("rate") or base_rate),
            alpha=float(selected.get("alpha") or base_alpha),
            emotion=emotion,
            segments=line_segments,
        )
        report(line)
    plan["lines"] = all_lines
    plan["takesPerLine"] = takes_per_line
    plan["updated"] = now_iso()
    if stopped:
        plan["stopped"] = True
    plan["status"] = "ready" if not errors and not stopped else (
        "partial" if any(line.get("status") == "ready" for line in all_lines) else "failed"
    )
    if errors:
        plan["warnings"] = errors[:12]
    episode["voicePlan"] = plan
    fit_plan(episode, config)
    apply_timing(episode, config)
    qc(episode, config)
    if progress is not None:
        progress({
            "done": len(lines),
            "total": len(lines),
            "status": plan["status"],
            "stopped": stopped,
        })
    return plan


def apply_timing(episode: dict[str, Any], config: Any = None, *, max_scene: float = 15.0) -> list[str]:
    """Decide how long each shot should be, given its dialogue.

    Two situations, two answers:

    * a shot that already has a clip is **locked**: the picture will not get
      longer, so a line that overruns is reported (and ``fit_plan`` tries a
      small tempo change first);
    * a shot that has no clip yet is **audio-first**: its planned duration is
      rounded up to whole seconds so Seedance generates a shot the dialogue
      actually fits into.
    """
    plan = episode.get("voicePlan") if isinstance(episode.get("voicePlan"), dict) else {}
    lines = [line for line in plan.get("lines") or [] if isinstance(line, dict)]
    if not lines:
        return []
    warnings: list[str] = []
    by_scene: dict[str, list[dict[str, Any]]] = {}
    for line in lines:
        by_scene.setdefault(str(line.get("sceneId") or ""), []).append(line)
    for scene in episode.get("scenes") or []:
        if not isinstance(scene, dict):
            continue
        scene_lines = by_scene.get(str(scene.get("id") or "")) or []
        if not scene_lines:
            continue
        total = _scene_need(scene_lines, fitted=True)
        scene["voiceDuration"] = round(total, 3)
        title = scene.get("title") or scene.get("id")
        clip = scene_cut_seconds(episode, config, scene) if config is not None else 0.0
        if clip > 0:
            if total > clip + 0.02:
                warnings.append(
                    f"「{title}」配音 {total:.1f}s 比已生成的 {clip:.1f}s 镜头长；"
                    f"要么拆句，要么重生成这一镜（{int(math.ceil(total + HEAD_PAD + TAIL_PAD))}s）。"
                )
            scene["duration"] = round(clip, 2)
            continue
        target = int(max(4, min(max_scene, math.ceil(total + HEAD_PAD + TAIL_PAD))))
        if total + HEAD_PAD + TAIL_PAD > max_scene:
            warnings.append(f"「{title}」配音 {total:.1f}s，超过单镜 {max_scene:g}s；建议拆镜。")
        scene["duration"] = target
    episode["voiceTimingWarnings"] = warnings
    return warnings


# ---------------------------------------------------------------------------
# fit: dubbing must not overrun the picture
# ---------------------------------------------------------------------------

HEAD_PAD = 0.12        # 每镜开头留气口
TAIL_PAD = 0.25        # 每镜结尾留气口
FIT_SPEED_MIN = 0.86   # 放慢上限：再慢就开始拖
FIT_SPEED_MAX = 1.18   # 加快上限：再快就开始尖


def line_wav(line: dict[str, Any], config: Any, *, fitted: bool = True) -> Path | None:
    """The WAV actually used for the mix (fitted copy first, original second)."""
    candidates = []
    if fitted:
        candidates.append(str(line.get("fitWav") or ""))
    candidates.append(str(line.get("wav") or ""))
    for value in candidates:
        if not value:
            continue
        path = Path(value)
        if not path.is_absolute():
            path = config.vault_dir / path
        if path.is_file():
            return path
    return None


def line_seconds(line: dict[str, Any]) -> float:
    """Duration used for timing: the fitted length when one exists."""
    fitted = float(line.get("fitDuration") or 0)
    if fitted > 0:
        return fitted
    return float(line.get("duration") or 0)


def _atempo_copy(source: Path, target: Path, speed: float) -> float:
    """Speed a clip up/down without changing pitch.  Returns the new length."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise VoiceEngineError("没有找到 ffmpeg，无法做时长适配")
    speed = max(0.5, min(2.0, float(speed)))
    target.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(source),
            "-filter:a", f"atempo={speed:.4f}",
            "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le",
            str(target),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode != 0 or not target.is_file():
        raise VoiceEngineError(clip_text(result.stderr or "atempo failed", 300))
    return audio_duration(target)


def _scene_need(lines: list[dict[str, Any]], *, fitted: bool) -> float:
    total = 0.0
    for line in lines:
        if line.get("status") != "ready":
            continue
        total += line_seconds(line) if fitted else float(line.get("duration") or 0)
        total += float(line.get("pauseBefore") or 0) + float(line.get("pauseAfter") or 0)
    total -= sum(float(line.get("overlap") or 0) for line in lines if line.get("status") == "ready")
    total += GAP_SECONDS * max(0, len([line for line in lines if line.get("status") == "ready"]) - 1)
    return max(0.0, total)


def _scene_static(lines: list[dict[str, Any]]) -> float:
    """The part of a scene's timing that tempo cannot compress (气口/抢话/句间间隙)."""
    ready = [line for line in lines if line.get("status") == "ready"]
    static = sum(float(line.get("pauseBefore") or 0) + float(line.get("pauseAfter") or 0) for line in ready)
    static -= sum(float(line.get("overlap") or 0) for line in ready)
    static += GAP_SECONDS * max(0, len(ready) - 1)
    return max(0.0, static)


def fit_plan(
    episode: dict[str, Any],
    config: Any,
    *,
    speed_min: float = FIT_SPEED_MIN,
    speed_max: float = FIT_SPEED_MAX,
    apply: bool = True,
) -> dict[str, Any]:
    """Conform each scene's dialogue to the shot it sits on.

    Priority: keep the recorded take, move the *tempo* a little.  A shot is only
    reported as overflowing when even ``speed_max`` cannot make it fit -- the fix
    then is a longer shot or a shorter line, not more chipmunk.
    """
    plan = episode.get("voicePlan") if isinstance(episode.get("voicePlan"), dict) else {}
    lines = [line for line in plan.get("lines") or [] if isinstance(line, dict)]
    by_scene: dict[str, list[dict[str, Any]]] = {}
    for line in lines:
        by_scene.setdefault(str(line.get("sceneId") or ""), []).append(line)
    audio_dir = _episode_audio_dir(config, str(episode.get("id") or "episode"))
    rows: list[dict[str, Any]] = []
    overflow: list[str] = []
    for scene in episode.get("scenes") or []:
        if not isinstance(scene, dict) or not scene.get("selected", True) or scene.get("trashed"):
            continue
        scene_id = str(scene.get("id") or "")
        scene_lines = [line for line in by_scene.get(scene_id) or [] if line.get("status") == "ready"]
        if not scene_lines:
            continue
        clip = scene_cut_seconds(episode, config, scene)
        need = _scene_need(scene_lines, fitted=False)
        if clip <= 0:
            # 还没生成画面：这一镜的时长由配音决定（audio-first），不逼台词变速。
            for line in scene_lines:
                line.pop("fitWav", None)
                line.pop("fitDuration", None)
                line.pop("fitRate", None)
            rows.append(
                {
                    "sceneId": scene_id,
                    "mode": "audio_first",
                    "play": 0.0,
                    "usable": 0.0,
                    "need": round(need, 3),
                    "speed": 1.0,
                    "fitted": round(need, 3),
                    "overflow": 0.0,
                }
            )
            continue
        play_seconds = clip
        # 气口是给「还来得及重做」的画面留的；画面已经生成时，宁可把气口
        # 收到 0.16s，也别为了 0.2 秒把台词压到变调。
        loose = max(0.6, play_seconds - HEAD_PAD - TAIL_PAD)
        tight = max(0.5, play_seconds - 0.16)
        usable = tight if need > loose else loose
        static = _scene_static(scene_lines)
        speech = max(0.0, need - static)
        room = max(0.3, usable - static)
        # 只压缩「说话」的部分；气口和抢话不进 atempo，否则整段会忽快忽慢。
        speed = 1.0 if speech <= room + 0.01 else min(speed_max, speech / room)
        speed = max(speed_min, speed)
        row = {
            "sceneId": scene_id,
            "mode": "clip",
            "play": round(play_seconds, 3),
            "usable": round(usable, 3),
            "need": round(need, 3),
            "speed": round(speed, 4),
            "fitted": 0.0,
            "overflow": 0.0,
        }
        if apply and speed > 1.001:
            for line in scene_lines:
                source = line_wav(line, config, fitted=False)
                if source is None:
                    continue
                target = audio_dir / f"{_safe_id(str(line.get('id')))}_fit.wav"
                try:
                    new_duration = _atempo_copy(source, target, speed)
                except VoiceEngineError as exc:
                    line["fitError"] = clip_text(str(exc), 240)
                    continue
                line["fitRate"] = round(speed, 4)
                line["fitWav"] = (
                    str(target.relative_to(config.vault_dir))
                    if target.is_relative_to(config.vault_dir)
                    else str(target)
                )
                line["fitDuration"] = new_duration
        elif apply:
            for line in scene_lines:
                line.pop("fitWav", None)
                line.pop("fitDuration", None)
                line.pop("fitRate", None)
        fitted_need = _scene_need(scene_lines, fitted=True) if apply else need
        row["fitted"] = round(fitted_need, 3)
        over = fitted_need - usable
        if over > 0.05:
            row["overflow"] = round(over, 3)
            overflow.append(
                f"「{scene.get('title') or scene_id}」配音 {fitted_need:.1f}s 放不进 {play_seconds:.1f}s 的镜头"
            )
        rows.append(row)
    episode["voiceFit"] = {
        "updated": now_iso(),
        "headPad": HEAD_PAD,
        "tailPad": TAIL_PAD,
        "speedMax": speed_max,
        "scenes": rows,
        "overflow": overflow,
    }
    return episode["voiceFit"]


def qc(episode: dict[str, Any], config: Any) -> dict[str, Any]:
    """Cheap, mechanical checks: the ones a person would do before mixing."""
    plan = episode.get("voicePlan") if isinstance(episode.get("voicePlan"), dict) else {}
    lines = [line for line in plan.get("lines") or [] if isinstance(line, dict)]
    play = scene_play_seconds(episode, config)
    issues: list[dict[str, Any]] = []
    ready = 0
    silent = 0
    clipped = 0
    total_seconds = 0.0
    for line in lines:
        line_id = str(line.get("id") or "")
        speaker = str(line.get("speaker") or "")
        status = str(line.get("status") or "")
        if status != "ready":
            if status == "stale":
                issues.append({"level": "warning", "lineId": line_id, "speaker": speaker, "code": "stale",
                               "message": f"{speaker} 这一句的声音卡或表演改过了，音频还是旧的"})
            elif status:
                issues.append({"level": "error", "lineId": line_id, "speaker": speaker, "code": status,
                               "message": line.get("error") or f"{speaker} 这一句还没有配音"})
            continue
        ready += 1
        if line.get("placeholder"):
            issues.append({"level": "warning", "lineId": line_id, "speaker": speaker, "code": "placeholder",
                           "message": f"{speaker} 这一句是 fake 引擎的正弦波占位，不是真配音"})
        path = line_wav(line, config)
        if path is None:
            issues.append({"level": "error", "lineId": line_id, "speaker": speaker, "code": "missing_wav",
                           "message": f"{speaker} 的 WAV 文件不见了"})
            continue
        duration = line_seconds(line)
        total_seconds += duration
        # 读得太快/太慢：提示词被污染时模型会赶着念（实测同一句 7.56s vs 11.0s），
        # 而字幕是回显原文的、查不出漏字，所以用「实测时长 vs 预期时长」兜底。
        estimate = float((line.get("estimate") or {}).get("seconds") or 0)
        if estimate > 1.0 and duration > 0:
            ratio = duration / estimate
            if ratio < 0.7:
                issues.append({"level": "error", "lineId": line_id, "speaker": speaker, "code": "too_fast",
                               "message": f"{speaker} 这句 {duration:.1f}s，比预期 {estimate:.1f}s 快很多，可能漏字/念错，建议重配"})
            elif ratio > 1.5:
                issues.append({"level": "warning", "lineId": line_id, "speaker": speaker, "code": "too_slow",
                               "message": f"{speaker} 这句 {duration:.1f}s，比预期 {estimate:.1f}s 慢很多"})
        peak, silent_ratio = _wav_stats(path)
        if silent_ratio > 0.9:
            silent += 1
            issues.append({"level": "error", "lineId": line_id, "speaker": speaker, "code": "silent",
                           "message": f"{speaker} 这一句 90% 是静音"})
        if peak >= 0.999:
            clipped += 1
            issues.append({"level": "warning", "lineId": line_id, "speaker": speaker, "code": "clipping",
                           "message": f"{speaker} 这一句削波了"})
        if float(line.get("fitRate") or 1.0) >= FIT_SPEED_MAX - 0.001:
            issues.append({"level": "warning", "lineId": line_id, "speaker": speaker, "code": "max_tempo",
                           "message": f"{speaker} 这一句已经压到 {FIT_SPEED_MAX}x，再快就听得出变调"})
        scene_seconds = play.get(str(line.get("sceneId") or ""))
        if scene_seconds and duration > scene_seconds:
            issues.append({"level": "warning", "lineId": line_id, "speaker": speaker, "code": "longer_than_shot",
                           "message": f"{speaker} 这句 {duration:.1f}s 比镜头还长"})
    fit = episode.get("voiceFit") if isinstance(episode.get("voiceFit"), dict) else {}
    for item in fit.get("overflow") or []:
        issues.append({"level": "error", "code": "scene_overflow", "message": str(item)})
    report = {
        "updated": now_iso(),
        "lines": len(lines),
        "ready": ready,
        "seconds": round(total_seconds, 2),
        "silent": silent,
        "clipped": clipped,
        "placeholder": sum(1 for line in lines if isinstance(line, dict) and line.get("placeholder")),
        "stale": sum(1 for line in lines if isinstance(line, dict) and line.get("status") == "stale"),
        "issues": issues[:60],
        "errors": sum(1 for item in issues if item["level"] == "error"),
        "warnings": sum(1 for item in issues if item["level"] == "warning"),
    }
    episode["voiceQc"] = report
    return report


def _wav_stats(path: Path) -> tuple[float, float]:
    """(peak 0..1, ratio of samples below a near-silence threshold)."""
    try:
        with wave.open(str(path), "rb") as handle:
            if handle.getsampwidth() != 2:
                return 0.0, 0.0
            frames = handle.readframes(handle.getnframes())
    except (wave.Error, OSError):
        return 0.0, 0.0
    total = len(frames) // 2
    if total <= 0:
        return 0.0, 1.0
    peak = 0
    quiet = 0
    for index in range(0, len(frames), 2):
        value = abs(struct.unpack_from("<h", frames, index)[0])
        if value > peak:
            peak = value
        if value < 200:
            quiet += 1
    return round(peak / 32767.0, 4), round(quiet / total, 4)


def _srt_time(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    millis = int(round((seconds - int(seconds)) * 1000))
    if millis >= 1000:
        secs += 1
        millis -= 1000
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def build_voice_subtitles(
    episode: dict[str, Any],
    scenes: list[dict[str, Any]] | None = None,
    config: Any = None,
) -> str:
    plan = episode.get("voicePlan") if isinstance(episode.get("voicePlan"), dict) else {}
    lines = [line for line in plan.get("lines") or [] if isinstance(line, dict)]
    if not lines or not any(line.get("duration") for line in lines):
        return ""
    scenes = scenes or [
        scene for scene in (episode.get("scenes") or [])
        if isinstance(scene, dict) and scene.get("selected", True) and not scene.get("trashed")
    ]
    by_scene: dict[str, list[dict[str, Any]]] = {}
    for line in lines:
        by_scene.setdefault(str(line.get("sceneId") or ""), []).append(line)
    cues: list[tuple[float, float, str]] = []
    cursor = 0.0
    play = scene_play_seconds(episode, config) if config is not None else {}
    for scene in scenes:
        duration = play.get(str(scene.get("id") or "")) or max(0.5, float(scene.get("duration") or 5))
        playhead = cursor + 0.1
        for line in by_scene.get(str(scene.get("id") or "")) or []:
            text = str(line.get("text") or "").strip()
            if not text:
                continue
            line_duration = line_seconds(line)
            if line_duration <= 0:
                line_duration = max(0.6, len(text) * 0.18)
            pause_before = float(line.get("pauseBefore") or 0)
            pause_after = float(line.get("pauseAfter") or 0)
            overlap = float(line.get("overlap") or 0)
            start = max(cursor, playhead + pause_before - overlap)
            end = min(cursor + duration - 0.05, start + max(0.4, line_duration - 0.03))
            if end <= start:
                break
            speaker = str(line.get("speaker") or "").strip()
            cues.append((start, end, f"{speaker}：{text}" if speaker else text))
            playhead = start + line_duration + pause_after
        cursor += duration
    if not cues:
        return ""
    blocks = []
    for index, (start, end, text) in enumerate(cues, start=1):
        blocks.append(f"{index}\n{_srt_time(start)} --> {_srt_time(end)}\n{text}\n")
    return "\n".join(blocks)


def build_scene_bed(
    episode: dict[str, Any],
    config: Any,
    scenes: list[dict[str, Any]] | None = None,
    *,
    kind: str = "sfx",
    gain_db: float = 0.0,
) -> Path | None:
    """Assemble one continuous bed track (sfx or bgm) from per-shot stems.

    Each shot's stem is padded/trimmed to the length of its clip, so the bed
    follows the real cut exactly like the dialogue track does.
    """
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    play = scene_play_seconds(episode, config)
    scenes = scenes or [
        scene for scene in (episode.get("scenes") or [])
        if isinstance(scene, dict) and scene.get("selected", True) and not scene.get("trashed")
    ]
    media = _episode_dir(config, str(episode.get("id") or "episode"))
    inputs: list[str] = []
    filters: list[str] = []
    for scene in scenes:
        stem = (scene.get("stems") or {}).get(kind) if isinstance(scene.get("stems"), dict) else ""
        if not stem:
            return None
        path = Path(str(stem))
        if not path.is_absolute():
            path = config.vault_dir / path
        if not path.is_file():
            return None
        fallback = play.get(str(scene.get("id") or "")) or float(scene.get("duration") or 5)
        seconds = float(fallback)
        index = len(inputs) // 2
        inputs.extend(["-i", str(path)])
        filters.append(
            f"[{index}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"apad,atrim=0:{seconds:.3f},asetpts=PTS-STARTPTS[a{index}]"
        )
    if not inputs:
        return None
    joined = "".join(f"[a{index}]" for index in range(len(scenes)))
    filters.append(f"{joined}concat=n={len(scenes)}:v=0:a=1[out]")
    if abs(gain_db) > 0.01:
        filters.append(f"[out]volume={gain_db:.2f}dB[gained]")
        out_label = "gained"
    else:
        out_label = "out"
    output = media / "audio" / f"bed_{kind}.wav"
    output.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *inputs,
         "-filter_complex", ";".join(filters), "-map", f"[{out_label}]",
         "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(output)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=600,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode != 0 or not output.is_file():
        return None
    return output


def build_episode_voice_track(
    episode: dict[str, Any],
    config: Any,
    *,
    scenes: list[dict[str, Any]] | None = None,
    interval_silence: float = 0.0,
) -> Path | None:
    """Build one 24k mono PCM dialogue track aligned to the real cut.

    Scene boundaries come from the *clips* that will be concatenated, not from
    the plan's ``duration``; that is what keeps a re-timed shot from pushing
    every following line off its picture.
    """
    plan = episode.get("voicePlan") if isinstance(episode.get("voicePlan"), dict) else {}
    lines = [line for line in plan.get("lines") or [] if isinstance(line, dict) and line.get("status") == "ready"]
    if not lines:
        return None
    play = scene_play_seconds(episode, config)
    scenes = scenes or [
        scene for scene in (episode.get("scenes") or [])
        if isinstance(scene, dict) and scene.get("selected", True) and not scene.get("trashed")
    ]
    durations = [
        play.get(str(scene.get("id") or "")) or max(0.5, float(scene.get("duration") or 5))
        for scene in scenes
    ]
    total = sum(durations)
    rate = 24000
    total_frames = int(round((total + max(0.0, interval_silence)) * rate))
    output = _episode_audio_dir(config, str(episode.get("id") or "episode")) / "voice_track.wav"
    buffer = bytearray(total_frames * 2)
    by_scene: dict[str, list[dict[str, Any]]] = {}
    for line in lines:
        by_scene.setdefault(str(line.get("sceneId") or ""), []).append(line)
    cursor = 0.0
    for scene, duration in zip(scenes, durations):
        playhead = HEAD_PAD
        for line in by_scene.get(str(scene.get("id") or "")) or []:
            wav_path = line_wav(line, config)
            if wav_path is None:
                continue
            pause_before = float(line.get("pauseBefore") or 0)
            pause_after = float(line.get("pauseAfter") or 0)
            overlap = float(line.get("overlap") or 0)
            start_seconds = max(cursor, cursor + playhead + pause_before - overlap)
            if start_seconds + line_seconds(line) > cursor + duration:
                start_seconds = max(cursor + HEAD_PAD, cursor + duration - line_seconds(line) - 0.02)
            start = int(round(start_seconds * rate))
            try:
                with wave.open(str(wav_path), "rb") as handle:
                    if handle.getframerate() != rate or handle.getnchannels() != 1 or handle.getsampwidth() != 2:
                        continue
                    frames = handle.readframes(handle.getnframes())
            except (wave.Error, OSError):
                continue
            end_byte = min(len(buffer), start * 2 + len(frames))
            start_byte = max(0, start * 2)
            buffer[start_byte:end_byte] = frames[: max(0, end_byte - start_byte)]
            playhead = (start_seconds - cursor) + line_seconds(line) + pause_after
        cursor += duration
    with wave.open(str(output), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(bytes(buffer))
    master_voice_track(output)
    return output


def master_voice_track(path: Path, *, target: float = -16.0) -> float:
    """Broadcast-style dialogue master: high-pass, compress, limit, then one static gain.

    The gain is static on purpose.  A dynamic normaliser here would pump between
    lines and, worse, fight the BGM ducking in ``compose``.  Returns the applied
    gain in dB (0.0 when the file was left alone).
    """
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or not path.is_file():
        return 0.0
    chain = (
        "highpass=f=80,"
        "acompressor=threshold=0.03:ratio=4:attack=5:release=150:makeup=8,"
        "alimiter=limit=0.891:level=false"
    )
    staged = path.with_suffix(".master.wav")
    result = subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(path),
         "-filter:a", chain, "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le", str(staged)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode != 0 or not staged.is_file():
        try:
            staged.unlink()
        except OSError:
            pass
        return 0.0
    current = measure_loudness(staged)
    gain_db = 0.0
    if current != 0.0:
        gain_db = max(-12.0, min(12.0, target - current))
    if abs(gain_db) >= 0.3:
        final = path.with_suffix(".gain.wav")
        result = subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(staged),
             "-filter:a", f"volume={gain_db:.2f}dB", "-ar", "24000", "-ac", "1",
             "-c:a", "pcm_s16le", str(final)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode == 0 and final.is_file():
            os.replace(final, path)
            staged.unlink(missing_ok=True)
            return round(gain_db, 2)
    os.replace(staged, path)
    return 0.0


def measure_loudness(path: Path) -> float:
    """Integrated loudness (LUFS) via ffmpeg's EBU R128 meter; 0.0 on failure."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or not path.is_file():
        return 0.0
    try:
        result = subprocess.run(
            [ffmpeg, "-hide_banner", "-nostats", "-i", str(path),
             "-af", "loudnorm=print_format=json", "-f", "null", os.devnull],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return 0.0
    match = re.search(r'"input_i"\s*:\s*"(-?\d+(?:\.\d+)?)"', result.stderr or "")
    if not match:
        return 0.0
    try:
        return float(match.group(1))
    except ValueError:
        return 0.0


def summary(episode: dict[str, Any]) -> dict[str, Any] | None:
    return plan_summary(episode)


def available_engines(config: Any) -> list[dict[str, Any]]:
    health = engine_health(config)
    result = []
    for name in ("doubao-api", "fake", "index-tts", "cosyvoice", "gpt-sovits"):
        engine = get_engine(config, name)
        available = engine.available(config)
        last = health.get(name) if isinstance(health.get(name), dict) else {}
        result.append(
            {
                "name": name,
                "available": available,
                "lastRun": last or {},
                # 装了不等于跑得动：上次试跑失败过就如实说。
                "usable": bool(available and not (last and last.get("ok") is False)),
            }
        )
    return result


# ── 本地音频模型：检测与下载 ──────────────────────────────────────────

ENGINE_HEALTH_FILE = "engine-health.json"
PROBE_TEXT = "这是试跑，用来检查这台机器能不能加载声音模型。"
PROBE_TIMEOUT = 240.0


def _engine_health_path(config: Any) -> Path:
    return config.voices_dir / ENGINE_HEALTH_FILE


def engine_health(config: Any) -> dict[str, Any]:
    data = read_json(_engine_health_path(config), {})
    return data if isinstance(data, dict) else {}


def _record_engine_health(config: Any, name: str, value: dict[str, Any]) -> None:
    data = engine_health(config)
    data[str(name)] = value
    try:
        atomic_write_json(_engine_health_path(config), data)
    except OSError:
        pass


def diagnose_engine_error(message: str) -> tuple[str, str]:
    """把 Windows 上的原生报错翻译成「这台机器跑不动 + 怎么办」。"""
    text = str(message or "")
    low = text.lower()
    if "1455" in text or "分页文件" in text or "paging file" in low:
        return (
            "1455",
            "页面文件（虚拟内存）太小，模型加载时提交内存不够。"
            "把系统虚拟内存调到 32GB 以上再试；调不了就用 doubao-api。",
        )
    if "0xc0000005" in low or "-1073741819" in text or "3221225477" in text:
        return (
            "0xC0000005",
            "native 崩溃（访问冲突），多半是这套模型和本机 CPU/依赖不兼容。"
            "换 doubao-api，或在别的机器上跑这套模型。",
        )
    if "超时" in text or "timed out" in low or "timeout" in low:
        return (
            "timeout",
            "加载/合成超过等待上限。CPU 上跑大模型很慢；先确认模型文件齐了，再考虑换 API 引擎。",
        )
    if "modulenotfound" in low or "no module named" in low:
        return ("missing-module", "这个 venv 缺依赖：按引擎文档 pip install 一遍，或删掉重建 venv。")
    if "不存在" in text or "no such file" in low:
        return ("missing-file", "worker / Python / 模型路径不对，先到设置页核对三个解释器与模型目录。")
    return ("", "")


def _probe_ref_audio(config: Any) -> str:
    """A local reference clip for engines that need one (probe only)."""
    refs = config.vault_dir / "voices" / "refs"
    if not refs.is_dir():
        return ""
    for path in sorted(refs.glob("*.wav")):
        if path.is_file():
            try:
                return str(path.relative_to(config.vault_dir))
            except ValueError:
                continue
    return ""


_PROBE_JOBS: dict[str, dict[str, Any]] = {}
_PROBE_LOCK = threading.Lock()


def _probe_worker(config: Any, name: str) -> None:
    job = _PROBE_JOBS[name]
    started = time.time()
    try:
        worker, python, model_dir, repo_dir = engine_parts(config, name)
        if not Path(python).is_file():
            raise VoiceEngineError(f"解释器不存在：{python}")
        if not worker.is_file():
            raise VoiceEngineError(f"worker 不存在：{worker}")
        card = default_card(f"probe-{name}", "试跑", engine=name)
        card["refAudio"] = _probe_ref_audio(config)
        out_path = _voice_root(config) / "tmp" / f"probe-{name}.wav"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        engine = CommandEngine(name, worker, python, model_dir, repo_dir, timeout=PROBE_TIMEOUT)
        engine.synthesize(
            text=PROBE_TEXT,
            card=card,
            emotion={},
            alpha=0.6,
            rate=1.0,
            out_path=out_path,
            config=config,
            direction="",
        )
        seconds = audio_duration(out_path)
        if seconds <= 0:
            raise VoiceEngineError("模型跑完但没有产出音频")
        result = {
            "ok": True,
            "at": now_iso(),
            "engine": name,
            "seconds": round(seconds, 2),
            "elapsedMs": int((time.time() - started) * 1000),
            "error": "",
            "errorCode": "",
            "hint": "",
        }
        job.update(status="done", ok=True, seconds=result["seconds"])
    except Exception as exc:  # noqa: BLE001 - a failed probe is a result, not a crash
        message = clip_text(str(exc), 480)
        code, hint = diagnose_engine_error(message)
        result = {
            "ok": False,
            "at": now_iso(),
            "engine": name,
            "seconds": 0.0,
            "elapsedMs": int((time.time() - started) * 1000),
            "error": message,
            "errorCode": code,
            "hint": hint,
        }
        job.update(status="failed", error=message, errorCode=code, hint=hint)
    finally:
        _record_engine_health(config, name, result)
        job["result"] = result
        job["updated"] = now_iso()


def start_local_probe(config: Any, name: str) -> dict[str, Any]:
    """Try to load the engine once and remember the verdict.

    跑在一句 5 秒样本上：本地引擎不计费，但加载慢/可能崩，所以放后台线程，
    结果写进 ``vault/voices/engine-health.json``。
    """
    if name not in LOCAL_ENGINES:
        raise KeyError("未知引擎")
    with _PROBE_LOCK:
        current = _PROBE_JOBS.get(name)
        if current and current.get("status") == "running":
            return dict(current)
        _PROBE_JOBS[name] = {
            "name": name,
            "status": "running",
            "started": now_iso(),
            "updated": now_iso(),
            "error": "",
            "errorCode": "",
            "hint": "",
        }
        threading.Thread(
            target=_probe_worker, args=(config, name), daemon=True, name=f"tts-probe-{name}"
        ).start()
        return dict(_PROBE_JOBS[name])


def local_probe_job(name: str) -> dict[str, Any]:
    return dict(_PROBE_JOBS.get(name) or {})


LOCAL_ENGINES: dict[str, dict[str, Any]] = {
    "index-tts": {
        "label": "IndexTTS-2.5",
        "repo": "https://github.com/index-tts/index-tts",
        "repoDir": "index-tts",
        "model": "IndexTeam/IndexTTS-2.5",
        "modelDir": "IndexTTS-2.5",
        "sizeGB": 10.2,
        "ramGB": 16,
        "pythonKey": "index-tts",
        "venv": "indextts",
        "note": "CPU 可跑；首次运行还会从 ModelScope 下 w2v-bert / BigVGAN 等辅助模型。",
    },
    "cosyvoice": {
        "label": "CosyVoice3-0.5B",
        "repo": "https://github.com/FunAudioLLM/CosyVoice",
        "repoDir": "CosyVoice",
        "model": "iic/CosyVoice3-0.5B",
        "modelDir": "CosyVoice3-0.5B",
        "sizeGB": 9.1,
        "ramGB": 16,
        "pythonKey": "cosyvoice",
        "venv": "cosyvoice",
        "note": "需要 pyworld / Matcha-TTS；本机实测曾原生崩溃，建议先用小项目验证。",
    },
    "gpt-sovits": {
        "label": "GPT-SoVITS",
        "repo": "https://github.com/RVC-Boss/GPT-SoVITS",
        "repoDir": "GPT-SoVITS",
        "model": "AI-ModelScope/GPT-SoVITS",
        "modelDir": "GPT-SoVITS",
        "sizeGB": 4.9,
        "ramGB": 12,
        "pythonKey": "gpt-sovits",
        "venv": "gptsovits",
        "note": "需要参考音频转写；模型要放进仓库的 GPT_SoVITS/pretrained_models/。",
    },
}

_INSTALL_JOBS: dict[str, dict[str, Any]] = {}
_INSTALL_LOCK = threading.Lock()


def _memory_status_gb() -> dict[str, float]:
    """物理内存 + 提交上限（page file）。1455 说的是后者，不是前者。"""
    try:
        import ctypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = MEMORYSTATUSEX()
        status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
        return {
            "ramGB": round(float(status.ullTotalPhys) / (1024 ** 3), 1),
            "commitGB": round(float(status.ullTotalPageFile) / (1024 ** 3), 1),
            "commitAvailGB": round(float(status.ullAvailPageFile) / (1024 ** 3), 1),
        }
    except Exception:  # noqa: BLE001
        return {"ramGB": 0.0, "commitGB": 0.0, "commitAvailGB": 0.0}


def _total_ram_gb() -> float:
    return _memory_status_gb().get("ramGB", 0.0)


def _dir_size_gb(path: Path) -> float:
    if not path or not path.exists():
        return 0.0
    try:
        total = 0
        for item in path.rglob("*"):
            if item.is_file():
                try:
                    total += item.stat().st_size
                except OSError:
                    continue
        return round(total / (1024 ** 3), 2)
    except OSError:
        return 0.0


def local_engine_status(config: Any) -> dict[str, Any]:
    settings = config.load_settings()
    root = _voice_root(config)
    repos = root / "repos"
    models = _model_root(config)
    pythons = settings.get("voicePythons") if isinstance(settings.get("voicePythons"), dict) else {}
    import shutil as _shutil

    disk = _shutil.disk_usage(str(root.anchor or root))
    free_gb = round(disk.free / (1024 ** 3), 1)
    memory = _memory_status_gb()
    ram_gb = memory.get("ramGB", 0.0)
    commit_gb = memory.get("commitGB", 0.0)
    health = engine_health(config)
    job_states = {name: dict(_INSTALL_JOBS.get(name) or {}) for name in LOCAL_ENGINES}
    probe_states = {name: dict(_PROBE_JOBS.get(name) or {}) for name in LOCAL_ENGINES}
    engine_python = {name: str(pythons.get(name) or "") for name in LOCAL_ENGINES}
    rows = []
    for name, spec in LOCAL_ENGINES.items():
        repo_path = repos / spec["repoDir"]
        model_path = models / spec["modelDir"]
        python_path = engine_python.get(name) or str(settings.get("voicePython") or "")
        repo_ready = repo_path.is_dir() and any(repo_path.iterdir()) if repo_path.is_dir() else False
        model_ready = model_path.is_dir() and any(model_path.iterdir()) if model_path.is_dir() else False
        python_ready = bool(python_path) and Path(python_path).is_file()
        need_gb = float(spec["sizeGB"])
        need_ram = float(spec["ramGB"])
        ram_ok = ram_gb >= need_ram
        # 提交上限（物理内存 + 页面文件）才是 1455 的来源：常驻 + 推理峰值 + 余量
        commit_ok = commit_gb <= 0 or commit_gb >= need_ram * 1.25 + 1.0
        disk_ok = free_gb >= need_gb * 1.3
        if ram_ok and commit_ok and disk_ok:
            verdict = "ok"
        elif ram_gb >= need_ram * 0.75 and disk_ok:
            verdict = "tight"
        else:
            verdict = "no"
        last_run = health.get(name) if isinstance(health.get(name), dict) else {}
        rows.append(
            {
                "name": name,
                "label": spec["label"],
                "repo": spec["repo"],
                "model": spec["model"],
                "repoPath": str(repo_path),
                "modelPath": str(model_path),
                "repoReady": bool(repo_ready),
                "modelReady": bool(model_ready),
                "installed": bool(repo_ready and model_ready),
                "repoSizeGB": _dir_size_gb(repo_path) if repo_ready else 0.0,
                "modelSizeGB": _dir_size_gb(model_path) if model_ready else 0.0,
                "python": python_path,
                "pythonReady": python_ready,
                "needGB": need_gb,
                "needRamGB": need_ram,
                "ramGB": ram_gb,
                "commitGB": commit_gb,
                "commitOK": bool(commit_ok),
                "freeDiskGB": free_gb,
                "verdict": verdict,
                "lastRun": last_run,
                # 硬件够 + 装齐了 + 上次没失败过，才算「真能跑」
                "usable": bool(verdict != "no" and repo_ready and model_ready and python_ready
                               and not (last_run and last_run.get("ok") is False)),
                "note": spec["note"],
                "job": job_states.get(name) or {},
                "probe": probe_states.get(name) or {},
            }
        )
    return {
        "voiceRoot": str(root),
        "ramGB": ram_gb,
        "commitGB": commit_gb,
        "freeDiskGB": free_gb,
        "engines": rows,
    }


def _install_worker(config: Any, name: str) -> None:
    job = _INSTALL_JOBS[name]
    spec = LOCAL_ENGINES[name]
    root = _voice_root(config)
    repos = root / "repos"
    models = _model_root(config)
    pythons = config.load_settings().get("voicePythons") or {}
    python = str(pythons.get(name) or "")

    def log(line: str) -> None:
        text = str(line or "").strip()
        if not text:
            return
        job["log"].append(text[:300])
        job["log"] = job["log"][-120:]
        job["updated"] = now_iso()

    try:
        import subprocess as _sp

        git = _sp.run(["git", "--version"], capture_output=True, text=True)
        if git.returncode != 0:
            raise RuntimeError("本机没有 git，先装 Git 再下载")
        repo_path = repos / spec["repoDir"]
        if not (repo_path.is_dir() and any(repo_path.iterdir())):
            repos.mkdir(parents=True, exist_ok=True)
            job["stage"] = "clone"
            log(f"git clone {spec['repo']}")
            proc = _sp.Popen(
                ["git", "clone", "--depth", "1", spec["repo"], str(repo_path)],
                stdout=_sp.PIPE,
                stderr=_sp.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            for line in proc.stdout or []:
                log(line)
            if proc.wait() != 0:
                raise RuntimeError("git clone 失败，看日志末尾")
        else:
            log(f"仓库已存在：{repo_path}")
        model_path = models / spec["modelDir"]
        if not (model_path.is_dir() and any(model_path.iterdir())):
            if not python or not Path(python).is_file():
                raise RuntimeError("引擎 Python 不存在，无法调用 modelscope 下载模型")
            job["stage"] = "model"
            log(f"modelscope download {spec['model']} → {model_path}")
            proc = _sp.Popen(
                [
                    python,
                    "-m",
                    "modelscope",
                    "download",
                    "--model",
                    spec["model"],
                    "--local_dir",
                    str(model_path),
                ],
                stdout=_sp.PIPE,
                stderr=_sp.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            for line in proc.stdout or []:
                log(line)
            if proc.wait() != 0:
                raise RuntimeError("模型下载失败，看日志末尾")
        else:
            log(f"模型已存在：{model_path}")
        job["status"] = "done"
        job["stage"] = "done"
        log("完成")
    except Exception as exc:  # noqa: BLE001
        job["status"] = "failed"
        job["error"] = str(exc)[:400]
        job["updated"] = now_iso()


def start_local_install(config: Any, name: str) -> dict[str, Any]:
    if name not in LOCAL_ENGINES:
        raise KeyError("未知引擎")
    with _INSTALL_LOCK:
        current = _INSTALL_JOBS.get(name)
        if current and current.get("status") == "running":
            return dict(current)
        _INSTALL_JOBS[name] = {
            "name": name,
            "status": "running",
            "stage": "prepare",
            "log": [],
            "error": "",
            "started": now_iso(),
            "updated": now_iso(),
        }
        threading.Thread(
            target=_install_worker, args=(config, name), daemon=True, name=f"tts-install-{name}"
        ).start()
        return dict(_INSTALL_JOBS[name])


def local_install_job(name: str) -> dict[str, Any]:
    return dict(_INSTALL_JOBS.get(name) or {})

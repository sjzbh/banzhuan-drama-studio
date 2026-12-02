"""Voice cards, per-line TTS planning and audio-first timing.

LEGACY (2026-11-29): TTS / 数字人声线已迁到
``G:\harness\大肥鱼数字形象\voice``。这个模块只为漫剧历史数据兼容保留，
前端入口已关闭，不再维护；新工作请去数字人项目。

The pipeline used to let the video model invent the dialogue track.  That is
fine for ambience and short reactions, but not for scripted drama: words must
be exact, timbre must survive across shots, and one line must be re-recordable
without regenerating the picture.

This module keeps the model layer replaceable:

    voice card (per character)
      -> per-line voice plan (emotion vector / alpha / rate)
      -> TTS engine (fake / command worker / IndexTTS / CosyVoice / GPT-SoVITS)
      -> WAV + measured duration
      -> scene timing + subtitles + compose

It is deliberately standard-library only for the data layer.  Real engines are
invoked through small worker scripts, so the main server never imports torch
or loads a multi-GB checkpoint.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import time
import wave
from pathlib import Path
from typing import Any

from . import tone as tone_layer
from .utils import atomic_write_json, clip_text, now_iso, read_json

AUDIO_MODES = {"native", "tts_ref", "tts_post"}
ENGINE_NAMES = {"fake", "index-tts", "cosyvoice", "gpt-sovits", "command"}
EMOTION_KEYS = tone_layer.VOICE_LABELS
GAP_SECONDS = 0.12
DEFAULT_ENGINE = "fake"


def _clamp(value: Any, low: float, high: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return low
    return max(low, min(high, number))


def _safe_id(value: Any, limit: int = 60) -> str:
    text = re.sub(r"[^A-Za-z0-9_-]", "", str(value or ""))[:limit]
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
        "home": {name: 0.0 for name in EMOTION_KEYS},
        "range": _normalize_range({}),
        "never": [],
        "notes": "",
        "emotionRefs": {},
        "created": now_iso(),
        "updated": now_iso(),
    }


def normalize_card(value: Any, *, character_id: str = "", name: str = "") -> dict[str, Any]:
    source = value if isinstance(value, dict) else {}
    card = default_card(
        str(source.get("characterId") or character_id or ""),
        str(source.get("name") or name or ""),
        engine=str(source.get("engine") or DEFAULT_ENGINE),
    )
    for key in ("model", "refAudio", "refText", "notes"):
        if key in source:
            card[key] = clip_text(source.get(key), 400)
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
    ) -> None:
        self.name = name
        self.worker = worker
        self.python = python or sys.executable
        self.model_dir = model_dir
        self.repo_dir = repo_dir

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
                timeout=600,
                cwd=str(self.worker.parent),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as exc:
            raise VoiceEngineError(f"{self.name} 合成超时") from exc
        if result.returncode != 0 or not out_path.is_file():
            detail = clip_text((result.stderr or result.stdout or "未知错误"), 500)
            raise VoiceEngineError(f"{self.name} 合成失败：{detail}")
        return out_path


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


def get_engine(config: Any, name: str = "") -> BaseEngine:
    settings = config.load_settings()
    engine_name = str(name or settings.get("voiceEngine") or DEFAULT_ENGINE).strip().lower()
    if engine_name in {"", "fake", "none"}:
        return FakeEngine()
    worker_names = {
        "index-tts": "index_tts_worker.py",
        "cosyvoice": "cosyvoice_worker.py",
        "gpt-sovits": "gpt_sovits_worker.py",
    }
    worker = _worker_dir(config) / worker_names.get(engine_name, f"{engine_name}_worker.py")
    model_dirs = {
        "index-tts": "IndexTTS-2.5",
        "cosyvoice": "CosyVoice3-0.5B",
        "gpt-sovits": "GPT-SoVITS",
    }
    repo_dirs = {
        "index-tts": "index-tts",
        "cosyvoice": "CosyVoice",
        "gpt-sovits": "GPT-SoVITS",
    }
    model_dir = _model_root(config) / model_dirs.get(engine_name, engine_name)
    repo_dir = _voice_root(config) / "repos" / repo_dirs.get(engine_name, engine_name)
    return CommandEngine(
        engine_name,
        worker,
        _engine_python(config, engine_name),
        model_dir,
        repo_dir,
    )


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
            rate = _clamp(params.get("rate", 1.0), float(rate_range[0]), float(rate_range[1]))
            alpha = _clamp(0.35 + 0.45 * max(emotion.values() or [0.0]), float(alpha_range[0]), float(alpha_range[1]))
            performance = normalize_performance(
                item.get("performance") if item.get("performance") else (item.get("delivery") or ""),
                text=text,
                rate=rate,
                volume_db=float(params.get("volume") or 0.0),
            )
            engine = str(card.get("engine") or default_engine)
            ref_audio = resolve_ref_audio(config, str(card.get("refAudio") or ""))
            missing = []
            if engine not in {"fake", "command"} and not ref_audio:
                missing.append("缺少参考音频")
            if engine == "command":
                missing.append("command 引擎未配置")
            line_id = f"v{index:03d}"
            preserved = previous_lines.get(line_id)
            if preserved and str(preserved.get("text") or "") == text and preserved.get("status") == "ready":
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
                    "text": text,
                    "emotion": emotion,
                    "alpha": round(alpha, 3),
                    "rate": round(rate, 3),
                    "performance": performance,
                    "pauseBefore": performance["pauseBefore"],
                    "pauseAfter": performance["pauseAfter"],
                    "overlap": performance["overlap"],
                    "takes": preserved_takes,
                    "selectedTakeId": (
                        str(preserved.get("selectedTakeId") or "")
                        if preserved else ""
                    ) or (preserved_takes[0]["id"] if preserved_takes else ""),
                    "status": "ready" if preserved else ("draft" if not missing else "missing_voice"),
                    "error": "" if preserved else "；".join(missing),
                    "wav": str(preserved.get("wav") or "") if preserved else "",
                    "duration": float(preserved.get("duration") or 0) if preserved else 0.0,
                    "created": str(preserved.get("created") or now_iso()) if preserved else now_iso(),
                }
            )
    for scene in scenes:
        ids = [line["id"] for line in lines if line.get("sceneId") == scene.get("id")]
        if ids:
            scene["voiceLineIds"] = ids
    return {
        "status": "ready" if lines and all(line.get("status") == "ready" for line in lines) else "draft",
        "mode": str((episode.get("settings") or {}).get("audioMode") or "native"),
        "created": str(previous_plan.get("created") or now_iso()) if previous_plan else now_iso(),
        "updated": now_iso(),
        "lines": lines,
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
        text = str(line.get("text") or "")
        if len(text) > 60:
            warnings.append(f"「{line.get('speaker')}」台词 {len(text)} 字，可能超过单镜 5 秒；建议拆句。")
    return warnings


def plan_summary(episode: dict[str, Any]) -> dict[str, Any] | None:
    plan = episode.get("voicePlan") if isinstance(episode.get("voicePlan"), dict) else None
    if not plan:
        return None
    lines = [line for line in plan.get("lines") or [] if isinstance(line, dict)]
    ready = [line for line in lines if line.get("status") == "ready" and line.get("duration")]
    return {
        "status": plan.get("status") or "draft",
        "mode": plan.get("mode") or "native",
        "count": len(lines),
        "ready": len(ready),
        "duration": round(sum(float(line.get("duration") or 0) for line in ready), 3),
        "warnings": validate_plan(episode),
    }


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
            if handle.getframerate() == rate and handle.getnchannels() == 1 and handle.getsampwidth() == 2:
                return
    except (wave.Error, OSError):
        pass
    ffmpeg = shutil.which("ffmpeg")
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
    else:
        try:
            temp.unlink()
        except OSError:
            pass


def synthesize_plan(
    episode: dict[str, Any],
    config: Any,
    *,
    engine: BaseEngine | None = None,
    only_missing: bool = True,
) -> dict[str, Any]:
    plan = episode.get("voicePlan") if isinstance(episode.get("voicePlan"), dict) else build_plan(episode, config)
    lines = [line for line in plan.get("lines") or [] if isinstance(line, dict)]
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
    errors: list[str] = []
    for line in lines:
        selected_wav = Path(str(line.get("wav") or ""))
        if not selected_wav.is_absolute():
            selected_wav = config.vault_dir / selected_wav if str(selected_wav) else selected_wav
        if only_missing and line.get("status") == "ready" and selected_wav.is_file():
            continue
        card = load_card(config, str(line.get("characterId") or ""), str(line.get("speaker") or "")) or default_card(
            str(line.get("characterId") or "speaker"),
            str(line.get("speaker") or ""),
            engine=str(line.get("engine") or DEFAULT_ENGINE),
        )
        if line.get("status") == "missing_voice":
            errors.append(f"{line.get('speaker')}：{line.get('error')}")
            continue
        selected_engine = engine or get_engine(config, str(line.get("engine") or ""))
        base_alpha = float(line.get("alpha") or 0.6)
        base_rate = float(line.get("rate") or 1.0)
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
                selected_engine.synthesize(
                    text=str(line.get("text") or ""),
                    card=card,
                    emotion=line.get("emotion") if isinstance(line.get("emotion"), dict) else {},
                    alpha=take_alpha,
                    rate=take_rate,
                    out_path=out_path,
                    config=config,
                    direction=str((line.get("performance") or {}).get("direction") or ""),
                )
                normalize_wav(out_path)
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
                    }
                )
            except Exception as exc:  # noqa: BLE001 - one bad take should not kill the line
                takes.append({"id": take_id, "wav": "", "duration": 0.0, "status": "failed", "error": clip_text(str(exc), 240)})
        ready_takes = [take for take in takes if take.get("status") == "ready"]
        line["takes"] = takes
        if not ready_takes:
            line["status"] = "failed"
            line["error"] = next((str(take.get("error") or "") for take in takes if take.get("error")), "所有 take 都失败")
            errors.append(f"{line.get('speaker')}：{line['error']}")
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
    plan["lines"] = lines
    plan["takesPerLine"] = takes_per_line
    plan["updated"] = now_iso()
    plan["status"] = "ready" if not errors else ("partial" if any(line.get("status") == "ready" for line in lines) else "failed")
    if errors:
        plan["warnings"] = errors[:12]
    episode["voicePlan"] = plan
    apply_timing(episode)
    return plan


def apply_timing(episode: dict[str, Any], *, max_scene: float = 15.0) -> list[str]:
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
        total = sum(
            float(line.get("duration") or 0)
            + float(line.get("pauseBefore") or 0)
            + float(line.get("pauseAfter") or 0)
            for line in scene_lines
            if line.get("status") == "ready"
        )
        total -= sum(float(line.get("overlap") or 0) for line in scene_lines if line.get("status") == "ready")
        total = max(0.0, total)
        total += GAP_SECONDS * max(0, len(scene_lines) - 1)
        scene["voiceDuration"] = round(total, 3)
        current = float(scene.get("duration") or 5)
        target = max(current, min(max_scene, math.ceil((total + 0.3) * 2) / 2))
        if total + 0.3 > max_scene:
            warnings.append(f"「{scene.get('title') or scene.get('id')}」配音 {total:.1f}s，超过单镜 {max_scene:g}s；建议拆镜。")
        scene["duration"] = round(target, 2)
    episode["voiceTimingWarnings"] = warnings
    return warnings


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


def build_voice_subtitles(episode: dict[str, Any], scenes: list[dict[str, Any]] | None = None) -> str:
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
    for scene in scenes:
        duration = max(0.5, float(scene.get("duration") or 5))
        playhead = cursor + 0.1
        for line in by_scene.get(str(scene.get("id") or "")) or []:
            text = str(line.get("text") or "").strip()
            if not text:
                continue
            line_duration = float(line.get("duration") or 0)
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


def build_episode_voice_track(episode: dict[str, Any], config: Any) -> Path | None:
    """Build one 24k mono PCM track aligned to scene durations.

    The track is deliberately simple: scene start -> line WAVs -> gaps.  It is
    enough for a first ``tts_post`` compose and easy to inspect.
    """
    plan = episode.get("voicePlan") if isinstance(episode.get("voicePlan"), dict) else {}
    lines = [line for line in plan.get("lines") or [] if isinstance(line, dict) and line.get("status") == "ready"]
    if not lines:
        return None
    scenes = [
        scene for scene in (episode.get("scenes") or [])
        if isinstance(scene, dict) and scene.get("selected", True) and not scene.get("trashed")
    ]
    total = sum(max(0.5, float(scene.get("duration") or 5)) for scene in scenes)
    rate = 24000
    total_frames = int(round(total * rate))
    output = _episode_audio_dir(config, str(episode.get("id") or "episode")) / "voice_track.wav"
    buffer = bytearray(total_frames * 2)
    by_scene: dict[str, list[dict[str, Any]]] = {}
    for line in lines:
        by_scene.setdefault(str(line.get("sceneId") or ""), []).append(line)
    cursor = 0.0
    for scene in scenes:
        scene_start = int(round(cursor * rate))
        playhead = 0.1
        for line in by_scene.get(str(scene.get("id") or "")) or []:
            wav_path = Path(str(line.get("wav") or ""))
            if not wav_path.is_absolute():
                wav_path = config.vault_dir / wav_path
            pause_before = float(line.get("pauseBefore") or 0)
            pause_after = float(line.get("pauseAfter") or 0)
            overlap = float(line.get("overlap") or 0)
            start_seconds = max(cursor, cursor + playhead + pause_before - overlap)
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
            playhead = (start_seconds - cursor) + float(line.get("duration") or 0) + pause_after
        cursor += max(0.5, float(scene.get("duration") or 5))
    with wave.open(str(output), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(bytes(buffer))
    return output


def summary(episode: dict[str, Any]) -> dict[str, Any] | None:
    return plan_summary(episode)


def available_engines(config: Any) -> list[dict[str, Any]]:
    result = []
    for name in ("fake", "index-tts", "cosyvoice", "gpt-sovits"):
        engine = get_engine(config, name)
        result.append({"name": name, "available": engine.available(config)})
    return result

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

2026-12-05: 接回漫剧流水线。模型仍住在 ``G:\\harness\\大肥鱼数字形象\\voice``
（``voiceRoot`` 可改），主服务只跑数据层，不 import torch；真实引擎走独立 venv
的常驻 worker（``--serve``，模型只加载一次），兼容旧的「一句一进程」。
"""

from __future__ import annotations

import atexit
import json
import math
import os
import queue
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


def _as_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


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
    python = _engine_python(config, engine_name)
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


def media_duration(path: Path) -> float:
    """Duration of any audio/video clip; 0.0 when it cannot be read."""
    if not path.is_file():
        return 0.0
    return audio_duration(path)


def _episode_dir(config: Any, episode_id: str) -> Path:
    return config.episodes_dir / _safe_id(episode_id)


def scene_clip_seconds(episode: dict[str, Any], config: Any, scene: dict[str, Any]) -> float:
    """Length of the finished clip for one shot; 0.0 when it has none yet."""
    clip = str(scene.get("videoFile") or "").strip()
    if not clip or config is None:
        return 0.0
    media = _episode_dir(config, str(episode.get("id") or "episode"))
    return media_duration(media / clip)


def scene_play_seconds(episode: dict[str, Any], config: Any) -> dict[str, float]:
    """How long each selected shot actually plays in the cut.

    A finished shot is as long as its clip, not as long as the plan said.  Voice
    has to line up with the clip, otherwise every re-timed shot drifts a little
    and the last line lands on the wrong picture.
    """
    result: dict[str, float] = {}
    for scene in episode.get("scenes") or []:
        if not isinstance(scene, dict) or not scene.get("selected", True) or scene.get("trashed"):
            continue
        measured = scene_clip_seconds(episode, config, scene)
        if measured > 0:
            result[str(scene.get("id") or "")] = round(measured, 3)
            continue
        result[str(scene.get("id") or "")] = round(max(0.5, float(scene.get("duration") or 5)), 3)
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


def synthesize_plan(
    episode: dict[str, Any],
    config: Any,
    *,
    engine: BaseEngine | None = None,
    only_missing: bool = True,
    progress: Callable[[dict[str, Any]], None] | None = None,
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
    total_lines = len(lines)
    done_lines = 0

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
                }
            )

    for line in lines:
        selected_wav = Path(str(line.get("wav") or ""))
        if not selected_wav.is_absolute():
            selected_wav = config.vault_dir / selected_wav if str(selected_wav) else selected_wav
        if only_missing and line.get("status") == "ready" and selected_wav.is_file():
            report(line)
            continue
        card = load_card(config, str(line.get("characterId") or ""), str(line.get("speaker") or "")) or default_card(
            str(line.get("characterId") or "speaker"),
            str(line.get("speaker") or ""),
            engine=str(line.get("engine") or DEFAULT_ENGINE),
        )
        if line.get("status") == "missing_voice":
            errors.append(f"{line.get('speaker')}：{line.get('error')}")
            report(line)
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
        report(line)
    plan["lines"] = lines
    plan["takesPerLine"] = takes_per_line
    plan["updated"] = now_iso()
    plan["status"] = "ready" if not errors else ("partial" if any(line.get("status") == "ready" for line in lines) else "failed")
    if errors:
        plan["warnings"] = errors[:12]
    episode["voicePlan"] = plan
    fit_plan(episode, config)
    apply_timing(episode, config)
    qc(episode, config)
    if progress is not None:
        progress({"done": len(lines), "total": len(lines), "status": plan["status"]})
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
        clip = scene_clip_seconds(episode, config, scene) if config is not None else 0.0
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
        clip = scene_clip_seconds(episode, config, scene)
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
            if status:
                issues.append({"level": "error", "lineId": line_id, "speaker": speaker, "code": status,
                               "message": line.get("error") or f"{speaker} 这一句还没有配音"})
            continue
        ready += 1
        path = line_wav(line, config)
        if path is None:
            issues.append({"level": "error", "lineId": line_id, "speaker": speaker, "code": "missing_wav",
                           "message": f"{speaker} 的 WAV 文件不见了"})
            continue
        duration = line_seconds(line)
        total_seconds += duration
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
    result = []
    for name in ("fake", "index-tts", "cosyvoice", "gpt-sovits"):
        engine = get_engine(config, name)
        result.append({"name": name, "available": engine.available(config)})
    return result

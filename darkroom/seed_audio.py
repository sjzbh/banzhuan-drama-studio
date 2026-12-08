"""Seed-Audio 1.5：分轨 / 按台词生成（火山方舟 contents/generations）。

只做漫剧流水线真正用得上的两件事：

* ``separate``：把一条镜头音轨拆成 speaker / sfx / bgm，用来「保留环境声、
  只换对白」，或者从旧成片里捞干净人声当 TTS 参考；
* ``generate``：一段文本 + 参考音色（本地文件走 data: URL）+ 时间窗，出一段
  带逐字时间戳的人声。

价格（2026-12 控制台）：音频生成 1 元/分钟；音频分轨 0.35 元/分钟，但返回几
轨就按几倍时长计费（30s 输入 → 90s 用量），所以 5 秒一镜约 0.09 元。

主服务不 import torch；这里只走 HTTP。
"""

from __future__ import annotations

import base64
import json
import mimetypes
import subprocess
import shutil
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .providers import ArkClient, ProviderError, _urlopen

MODEL = "doubao-seed-audio-1-5-261128"
PATH = "/contents/generations"
STEM_TYPES = ("speaker", "sfx", "bgm")


def _data_url(path: Path) -> str:
    mime = mimetypes.guess_type(path.name)[0] or "audio/wav"
    return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode("ascii")


class SeedAudioClient(ArkClient):
    name = "seed-audio"

    def _download(self, url: str, target: Path) -> Path:
        target.parent.mkdir(parents=True, exist_ok=True)
        request = urllib.request.Request(url, headers={"User-Agent": "BanzhuanStudio/0.1 (+local)"})
        with _urlopen(request, max(120, self.timeout), self.settings) as response:
            data = response.read()
        target.write_bytes(data)
        return target

    def separate(self, source: Path, out_dir: Path, *, prefix: str = "") -> dict[str, Any]:
        """Split one clip's audio into speaker / sfx / bgm WAVs.

        Returns ``{"stems": {kind: Path}, "usage": {...}}``.
        """
        self._require_key()
        payload = {
            "model": MODEL,
            "content": [
                {"type": "text", "text": "帮我分轨：所有人声一轨，背景音乐一轨，所有音效一轨。"},
                {"type": "audio_url", "audio_url": {"url": _data_url(source)}, "role": "separate_audio"},
            ],
            "output_format": "wav",
            "audio_config": {"sample_rate": 44100},
            "watermark": False,
        }
        response = self._request("POST", PATH, payload, timeout=max(300, self.timeout))
        audios = ((response.get("content") or {}).get("audios")) or []
        if len(audios) < 2:
            raise ProviderError("分轨没有返回足够的音轨", status=502)
        stems: dict[str, Path] = {}
        for item in audios:
            kind = str(item.get("type") or "").strip().lower()
            if kind not in STEM_TYPES:
                kind = STEM_TYPES[len(stems)] if len(stems) < len(STEM_TYPES) else f"stem{len(stems)}"
            target = out_dir / f"{prefix}{kind}.wav"
            self._download(str(item["url"]), target)
            stems[kind] = target
        return {"stems": stems, "usage": response.get("usage") or {}}

    def generate(
        self,
        text: str,
        out_path: Path,
        *,
        ref_audio: Path | None = None,
        ref_video: str | None = None,
        start: float = 0.3,
        end: float | None = None,
        extra_refs: list[Path] | None = None,
        speech_rate: int = 0,
        pitch_rate: int = 0,
        voice_hint: str = "",
        style_hint: str = "",
        raw_prompt: str = "",
    ) -> dict[str, Any]:
        """One scripted line with an optional reference voice.

        ``ref_audio`` is inlined as a data: URL, so local voice cards work without
        an upload step.  Returns the WAV path plus per-character timestamps.
        """
        self._require_key()
        window = f"[{start:.2f}s:{end:.2f}s]" if end else ""
        content: list[dict[str, Any]] = []
        style = str(style_hint or "").strip()
        if ref_audio is not None or ref_video or extra_refs:
            # 有参考音频：音色和「说话方式」都跟着参考走
            instructions = "模仿 @音频1 这个人的音色和说话方式，只说以下台词"
        else:
            instructions = f"用{str(voice_hint).strip() or '自然的中文'}说话，只说以下台词"
        if style:
            instructions += f"；语气：{style}"
        if "撒娇" not in instructions:
            instructions += "；不要撒娇、不要上扬尾音、不要甜、不要念稿感"
        instructions += "；不得补写、改写、翻译或添加其他可识别人声，不添加背景音乐。"
        prompt = f"{instructions}{window}“{text}”"
        if raw_prompt:
            prompt = raw_prompt
        content.append({"type": "text", "text": prompt})
        if ref_video:
            content.append({"type": "video_url", "video_url": {"url": ref_video}, "role": "reference_video"})
        if ref_audio is not None:
            content.append(
                {"type": "audio_url", "audio_url": {"url": _data_url(ref_audio)}, "role": "reference_audio"}
            )
        for extra in extra_refs or []:
            content.append(
                {"type": "audio_url", "audio_url": {"url": _data_url(extra)}, "role": "reference_audio"}
            )
        payload = {
            "model": MODEL,
            "content": content,
            "output_format": "wav",
            "audio_config": {"sample_rate": 44100, "speech_rate": int(speech_rate), "loudness_rate": 0, "pitch_rate": int(pitch_rate)},
            "include": ["subtitles.srt", "subtitles.jsonl"],
            "watermark": False,
        }
        response = self._request("POST", PATH, payload, timeout=max(300, self.timeout))
        audios = (response.get("content") or {}).get("audios") or []
        if not audios:
            raise ProviderError("Seed-Audio 没有返回音频", status=502)
        self._download(str(audios[0]["url"]), out_path)
        chars: list[dict[str, Any]] = []
        for sub in (response.get("content") or {}).get("subtitles") or []:
            if str(sub.get("format")) != "jsonl":
                continue
            request = urllib.request.Request(str(sub["url"]), headers={"User-Agent": "BanzhuanStudio/0.1 (+local)"})
            with _urlopen(request, 120, self.settings) as handle:
                for line in handle.read().decode("utf-8", "replace").splitlines():
                    line = line.strip()
                    if line:
                        try:
                            chars.append(json.loads(line))
                        except json.JSONDecodeError:
                            continue
            break
        return {"path": out_path, "chars": chars, "usage": response.get("usage") or {}}


def extract_audio(video: Path, target: Path, *, seconds: float | None = None) -> Path:
    """Pull a 44.1k stereo WAV out of a clip for the separation API."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise ProviderError("没有找到 ffmpeg，无法抽取音轨", status=400)
    command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(video), "-vn"]
    if seconds:
        command += ["-t", f"{seconds:.3f}"]
    command += ["-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", str(target)]
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode != 0 or not target.is_file():
        raise ProviderError(f"抽音轨失败：{(result.stderr or '')[:200]}", status=500)
    return target

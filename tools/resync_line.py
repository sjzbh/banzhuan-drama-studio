# -*- coding: utf-8 -*-
"""按原片人声窗口重录 s2 的分句：先按目标时长调 speech_rate，再微调摆位。

    python tools/resync_line.py --episode ep0008 --scene s2
"""

from __future__ import annotations

import io
import re
import subprocess
import sys
import wave
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
sys.path.insert(0, r"G:\harness\prompt-darkroom")
sys.path.insert(0, r"G:\harness\prompt-darkroom\tools")

from darkroom import voice_style  # noqa: E402
from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import EpisodeService  # noqa: E402
from darkroom.seed_audio import SeedAudioClient  # noqa: E402
from darkroom.store import Library  # noqa: E402

VAULT = Path(r"C:\Users\30244\AppData\Local\BanzhuanStudio\vault")


def ffmpeg(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )


def wav_seconds(path: Path) -> float:
    with wave.open(str(path), "rb") as handle:
        return round(handle.getnframes() / float(handle.getframerate() or 1), 3)


def speech_windows(path: Path, *, noise: str = "-32dB", min_gap: float = 0.25) -> list[tuple[float, float]]:
    result = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", str(path), "-af", f"silencedetect=noise={noise}:d=0.18", "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    total = wav_seconds(path)
    silences, current = [], None
    for line in result.stderr.splitlines():
        start = re.search(r"silence_start: ([\d.]+)", line)
        end = re.search(r"silence_end: ([\d.]+)", line)
        if start:
            current = float(start.group(1))
        if end and current is not None:
            silences.append((current, float(end.group(1))))
            current = None
    windows, cursor = [], 0.0
    for start, end in silences:
        if start - cursor >= min_gap:
            windows.append((round(cursor, 3), round(start, 3)))
        cursor = end
    if total - cursor >= 0.2:
        windows.append((round(cursor, 3), round(total, 3)))
    return [window for window in windows if window[1] - window[0] >= 0.25]


def merge_windows(windows: list[tuple[float, float]], count: int) -> list[tuple[float, float]]:
    """把 VAD 窗口并成 count 段。

    两步：先把气口（<0.45s）并进相邻段；仍多出来的，合并最短的那个窗口
    （通常是吸气声）。不能按平均切，否则 0.36s 的气口会被当成一句台词。
    """
    if not windows or count <= 0:
        return []
    merged = [list(windows[0])]
    for start, end in windows[1:]:
        if start - merged[-1][1] < 0.45:
            merged[-1][1] = end
        else:
            merged.append([start, end])
    while len(merged) > count:
        shortest = min(range(len(merged)), key=lambda i: merged[i][1] - merged[i][0])
        if shortest == 0:
            merged[1][0] = merged[0][0]
            merged.pop(0)
        else:
            merged[shortest - 1][1] = merged[shortest][1]
            merged.pop(shortest)
    while len(merged) < count:
        last = merged[-1]
        merged.append([last[1] + 0.3, last[1] + 0.3 + 1.2])
    return [(round(a, 3), round(b, 3)) for a, b in merged]


def main() -> int:
    scene_id = sys.argv[sys.argv.index("--scene") + 1] if "--scene" in sys.argv else "s2"
    only = set()
    if "--only" in sys.argv:
        raw = sys.argv[sys.argv.index("--only") + 1]
        only = {int(part) for part in raw.split(",") if part.strip().isdigit()}
    episode_id = sys.argv[sys.argv.index("--episode") + 1] if "--episode" in sys.argv else "ep0008"
    config = Config(VAULT)
    service = EpisodeService(config, Library(config))
    episode = service.get(episode_id)
    scene = next(item for item in episode["scenes"] if item["id"] == scene_id)
    video = VAULT / "episodes" / episode_id / scene["videoFile"]
    audio_dir = VAULT / "episodes" / episode_id / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    original = audio_dir / f"{scene_id}-original.wav"
    if not original.exists():
        ffmpeg("-i", str(video), "-vn", "-ar", "44100", "-ac", "1", str(original))

    windows = merge_windows(speech_windows(original), len(scene.get("dialogue") or [{}]) and 4)
    print("目标窗口：", " | ".join(f"{s:.2f}–{e:.2f} ({e-s:.2f}s)" for s, e in windows))

    line = (scene.get("dialogue") or [{}])[0]
    segments = [seg for seg in (line.get("segments") or []) if str(seg.get("text") or "").strip()]
    if not segments:
        print("没有分句数据")
        return 2
    member = next((m for m in episode.get("cast") or [] if m.get("name") == line.get("speaker")), None)
    card = (member or {}).get("voice") or {}
    base = card.get("base") if isinstance(card.get("base"), dict) else {}
    ref_value = str(card.get("refAudio") or "")
    ref = VAULT / ref_value if ref_value else None
    style = voice_style.resolve(line.get("voiceStyle") or "quarrel")
    role = str(base.get("role") or "")

    client = SeedAudioClient(config)
    out_dir = audio_dir / f"{scene_id}-resync"
    out_dir.mkdir(parents=True, exist_ok=True)
    parts: list[tuple[Path, float, float]] = []
    for index, (segment, (win_start, win_end)) in enumerate(zip(segments, windows)):
        text = str(segment["text"])
        target = max(0.45, win_end - win_start)
        path = out_dir / f"seg-{index}.wav"
        prompt = voice_style.build_prompt(
            setting=str(scene.get("setting") or ""),
            role=role,
            style=style,
            line_text=text,
        )
        # 先按倍率估一档，量完再补一档
        rate = service._speech_rate_for(float(segment.get("rate") or 1.0))
        if only and index not in only and (out_dir / f"seg-{index}-fit.wav").exists():
            print(f"  段 {index} 已有成品，跳过", flush=True)
            parts.append((out_dir / f"seg-{index}-fit.wav", win_start, wav_seconds(out_dir / f"seg-{index}-fit.wav")))
            continue
        best = None
        for attempt, rate_value in enumerate([rate, max(rate, service._speech_rate_for(1.45)), max(rate, service._speech_rate_for(1.9))]):
            seconds = None
            for retry in range(3):
                try:
                    client.generate(text, path, speech_rate=rate_value, ref_audio=ref, raw_prompt=prompt)
                    seconds = wav_seconds(path)
                    break
                except Exception as exc:
                    print(f"  段 {index} 第 {retry + 1} 次失败：{exc}", flush=True)
                    if retry == 2:
                        break
                    import time as _time
                    _time.sleep(4)
            if seconds is None:
                break
            score = abs(seconds - target)
            if best is None or score < best[0]:
                best = (score, rate_value, seconds, path.read_bytes())
                path.write_bytes(best[3])
            print(f"  段 {index} 试 {attempt + 1}: {seconds:.2f}s（目标 {target:.2f}s, speech_rate={rate_value}）", flush=True)
            if score <= 0.12:
                break
        if best is None:
            return 3
        path.write_bytes(best[3])
        seconds = best[2]
        tempo = max(0.85, min(1.25, seconds / target))
        fitted = out_dir / f"seg-{index}-fit.wav"
        ffmpeg("-i", str(path), "-filter:a", f"atempo={tempo:.4f}", "-ar", "44100", "-ac", "1", str(fitted))
        parts.append((fitted, win_start, wav_seconds(fitted)))
        print(f"  段 {index} 落位：{win_start:.2f}s，{wav_seconds(fitted):.2f}s（{tempo:.2f}×）", flush=True)

    total = wav_seconds(original)
    buffer = bytearray(int(round(total * 44100)) * 2)
    for path, start_seconds, _ in parts:
        with wave.open(str(path), "rb") as handle:
            frames = handle.readframes(handle.getnframes())
        start = max(0, int(round(start_seconds * 44100)))
        end = min(len(buffer), start * 2 + len(frames))
        buffer[start * 2:end] = frames[: max(0, end - start * 2)]
    aligned = audio_dir / f"{scene_id}-resync.wav"
    with wave.open(str(aligned), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(44100)
        handle.writeframes(bytes(buffer))
    preview = VAULT / "episodes" / episode_id / f"{scene_id}-resync.mp4"
    ffmpeg("-i", str(video), "-i", str(aligned), "-map", "0:v:0", "-map", "1:a:0",
           "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest", str(preview))
    print("对齐轨：", aligned)
    print("预览：", preview)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

# -*- coding: utf-8 -*-
"""把已经合成好的分句语音，对齐到原视频里的人声窗口（口型）。

做法：从原片音轨用静音检测找出"她在说话的几段"，再把我们的分句
逐段时移 + 变速塞进这些窗口。不做语音识别，只对齐节奏。

    python tools/sync_dialogue.py --episode ep0008 --scene s2 [--preview]
"""

from __future__ import annotations

import argparse
import io
import json
import re
import subprocess
import sys
import wave
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
sys.path.insert(0, r"<workspace>\prompt-darkroom")

PROJECT = Path(r"<workspace>\prompt-darkroom")
VAULT = Path(r"C:\Users\30244\AppData\Local\BanzhuanStudio\vault")
FFMPEG = "ffmpeg"


def ffmpeg(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def wav_seconds(path: Path) -> float:
    with wave.open(str(path), "rb") as handle:
        return round(handle.getnframes() / float(handle.getframerate() or 1), 3)


def speech_windows(path: Path, *, noise: str = "-32dB", min_gap: float = 0.25) -> list[tuple[float, float]]:
    result = subprocess.run(
        [FFMPEG, "-hide_banner", "-i", str(path), "-af", f"silencedetect=noise={noise}:d=0.18", "-f", "null", "-"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    total = wav_seconds(path)
    silences = []
    current = None
    for line in result.stderr.splitlines():
        start = re.search(r"silence_start: ([\d.]+)", line)
        end = re.search(r"silence_end: ([\d.]+)", line)
        if start:
            current = float(start.group(1))
        if end and current is not None:
            silences.append((current, float(end.group(1))))
            current = None
    windows = []
    cursor = 0.0
    for start, end in silences:
        if start - cursor >= min_gap:
            windows.append((round(cursor, 3), round(start, 3)))
        cursor = end
    if total - cursor >= 0.2:
        windows.append((round(cursor, 3), round(total, 3)))
    return [window for window in windows if window[1] - window[0] >= 0.25]


def place(parts: list[tuple[Path, float, float]], target: Path, total: float, rate: int = 44100) -> Path:
    """把 (文件, 起点, 时长) 摆到一条总长 total 的静音轨上。"""
    buffer = bytearray(int(round(total * rate)) * 2)
    for path, start_seconds, _ in parts:
        with wave.open(str(path), "rb") as handle:
            frames = handle.readframes(handle.getnframes())
        start = max(0, int(round(start_seconds * rate)))
        end = min(len(buffer), start * 2 + len(frames))
        buffer[start * 2 : end] = frames[: max(0, end - start * 2)]
    with wave.open(str(target), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(bytes(buffer))
    return target


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--episode", default="ep0008")
    parser.add_argument("--scene", default="s2")
    parser.add_argument("--preview", action="store_true")
    parser.add_argument(
        "--mode",
        default="balanced",
        choices=["fit", "balanced"],
        help="fit=每段压到窗口内（变速大）；balanced=只压到不撞下一句（上限 1.30×）",
    )
    parser.add_argument("--max-tempo", type=float, default=1.30)
    args = parser.parse_args()

    from darkroom.config import Config
    from darkroom.pipeline import EpisodeService
    from darkroom.store import Library

    config = Config(VAULT)
    service = EpisodeService(config, Library(config))
    episode = service.get(args.episode)
    scene = next(item for item in episode["scenes"] if item["id"] == args.scene)
    video = VAULT / "episodes" / args.episode / scene["videoFile"]
    audio_dir = VAULT / "episodes" / args.episode / "audio"
    original = audio_dir / f"{args.scene}-original.wav"
    if not original.exists():
        ffmpeg("-i", str(video), "-vn", "-ar", "44100", "-ac", "1", str(original))

    windows = speech_windows(original)
    # 吸气/噪音的短窗口不是台词：丢掉，只留真正的说话段
    windows = [window for window in windows if window[1] - window[0] >= 0.45]
    print(f"原片人声窗口（{len(windows)} 段）：")
    for start, end in windows:
        print(f"  {start:6.2f} – {end:6.2f}  ({end - start:.2f}s)")

    plan_lines = [
        line for line in (episode.get("voicePlan") or {}).get("lines") or []
        if line.get("sceneId") == args.scene
    ]
    segments: list[Path] = []
    for line in plan_lines:
        for index in range(99):
            path = audio_dir / f"line-{args.scene}-{line.get('index', 0)}-{index}.wav"
            if not path.exists():
                break
            segments.append(path)
    if not segments:
        segments = sorted(audio_dir.glob(f"line-{args.scene}-0-*.wav"))
    if not segments:
        print("没有分句音频")
        return 2
    print(f"我们的分句（{len(segments)} 段）：" + "，".join(f"{wav_seconds(p):.2f}s" for p in segments))

    if len(windows) != len(segments):
        print(f"窗口数({len(windows)}) 和分句数({len(segments)}) 不一致：按顺序把多余窗口并进来")
        if len(windows) > len(segments):
            merged = []
            index = 0
            while index < len(windows):
                remain = len(windows) - index
                take = max(1, round(remain / max(1, len(segments) - len(merged))))
                group = windows[index:index + take]
                merged.append((group[0][0], group[-1][1]))
                index += take
            windows = merged
        for window_index in range(len(segments) - len(windows)):
            last = windows[-1]
            windows.append((last[1] + 0.35, last[1] + 0.35 + 1.2))

    # 逐段摆位：起点对齐原片开口，长度按可用间隙决定（balanced 不再硬塞进窗口）
    parts: list[tuple[Path, float, float]] = []
    aligned_dir = audio_dir / f"{args.scene}-{args.mode}"
    aligned_dir.mkdir(parents=True, exist_ok=True)
    total = wav_seconds(original)
    cursor = 0.0
    for index, (segment, (win_start, win_end)) in enumerate(zip(segments, windows)):
        source_seconds = wav_seconds(segment)
        start = max(cursor, win_start)
        if args.mode == "fit":
            available = max(0.4, win_end - win_start)
            tempo = max(0.8, min(1.45, source_seconds / available))
        else:
            next_start = windows[index + 1][0] if index + 1 < len(windows) else total - 0.05
            available = max(0.6, next_start - start - 0.06)
            tempo = max(1.0, min(args.max_tempo, source_seconds / available))
        target = aligned_dir / f"seg-{index}.wav"
        ffmpeg("-i", str(segment), "-filter:a", f"atempo={tempo:.4f}", "-ar", "44100", "-ac", "1", str(target))
        seconds = wav_seconds(target)
        print(
            f"  段 {index}: {source_seconds:.2f}s → {tempo:.2f}× → {seconds:.2f}s @ {start:.2f}s"
            f"（原片窗口 {win_start:.2f}–{win_end:.2f}）",
            flush=True,
        )
        parts.append((target, start, seconds))
        cursor = start + seconds + 0.04

    total = wav_seconds(original)
    aligned = audio_dir / f"{args.scene}-{args.mode}.wav"
    place(parts, aligned, total)
    print(f"对齐轨：{aligned}  {wav_seconds(aligned):.2f}s")

    if args.preview:
        preview = VAULT / "episodes" / args.episode / f"{args.scene}-tts-{args.mode}.mp4"
        ffmpeg(
            "-i", str(video), "-i", str(aligned),
            "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
            "-shortest", str(preview),
        )
        print(f"预览：{preview}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

# -*- coding: utf-8 -*-
"""用系统 TTS（SAPI）试「按短语调速」：同一句台词，不同分句给不同语速，听听差别。

只做实验，不改任何剧集数据；输出到 vault/voices/experiments/。

    python tools/tts_probe.py --scene s2            # 用 ep0008 s2 的台词
    python tools/tts_probe.py --text "两个？价格一模一样…" --voice "Microsoft Huihui"

为什么要分句：真人说话不是匀速的——追问会慢半拍，吐槽会突然加速。
把一句台词切成几段、每段给一个倍率，比整句给一个倍率自然得多。
"""

from __future__ import annotations

import argparse
import io
import json
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PROJECT = Path(r"<workspace>\prompt-darkroom")
VAULT = Path(r"C:\Users\30244\AppData\Local\BanzhuanStudio\vault")
FFMPEG = Path(r"G:\板砖漫剧工坊\_internal\bin\ffmpeg.exe")
sys.path.insert(0, str(PROJECT))

# 用户提的那句分词：追问慢、吐槽快、后半段继续快
S2_SEGMENTS = [
    {"text": "两个？", "rate": 1.00},
    {"text": "价格一模一样，却比隔壁镇子的小了一圈！", "rate": 1.25},
    {"text": "大叔，我知道你这面包硬的和铁锤一样，", "rate": 1.10},
    {"text": "但铁匠卖锤子也不会缺斤少两啊！", "rate": 1.15},
]


def _ps_script() -> str:
    return r"""
param([string]$TextPath, [string]$OutPath, [string]$Voice, [double]$Rate, [int]$Volume)
Add-Type -AssemblyName System.Speech
$text = [System.IO.File]::ReadAllText($TextPath, [System.Text.Encoding]::UTF8)
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
try { if ($Voice) { $synth.SelectVoice($Voice) } } catch { }
$synth.Rate = [int]$Rate
$synth.Volume = $Volume
$synth.SetOutputToWaveFile($OutPath)
$synth.Speak($text)
$synth.Dispose()
"""


def speak(text: str, out_path: Path, voice: str, sapi_rate: int, volume: int = 100) -> float:
    """合成一段，返回时长（秒）。"""
    with tempfile.TemporaryDirectory(prefix="tts-probe-") as tmp:
        tmp_dir = Path(tmp)
        text_file = tmp_dir / "text.txt"
        text_file.write_text(text, encoding="utf-8")
        script = tmp_dir / "speak.ps1"
        script.write_text(_ps_script(), encoding="utf-8")
        subprocess.run(
            [
                "pwsh", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
                "-TextPath", str(text_file), "-OutPath", str(out_path),
                "-Voice", voice, "-Rate", str(sapi_rate), "-Volume", str(volume),
            ],
            capture_output=True,
            timeout=120,
        )
    if not out_path.exists():
        raise RuntimeError(f"TTS 没有产出文件：{out_path}")
    with wave.open(str(out_path), "rb") as handle:
        return round(handle.getnframes() / float(handle.getframerate() or 1), 3)


def rate_for_target(text: str, target_rate: float, work: Path, voice: str) -> tuple[int, float]:
    """反查 SAPI 的 Rate：先量 Rate=0 的时长，再试几档找最接近目标倍率的。"""
    base_path = work / "base.wav"
    base_seconds = speak(text, base_path, voice, 0)
    target = base_seconds / max(0.5, target_rate)
    best = (0, base_seconds)
    for sapi_rate in (-4, -3, -2, -1, 1, 2, 3, 4, 5, 6):
        probe = work / f"probe-{sapi_rate}.wav"
        try:
            seconds = speak(text, probe, voice, sapi_rate)
        except Exception:
            continue
        if abs(seconds - target) < abs(best[1] - target):
            best = (sapi_rate, seconds)
    return best


def build_variant(name: str, segments: list[dict], out_dir: Path, voice: str, work: Path) -> dict:
    parts: list[Path] = []
    rows = []
    for index, segment in enumerate(segments):
        text = str(segment["text"])
        target = float(segment.get("rate") or 1.0)
        sapi_rate, seconds = rate_for_target(text, target, work, voice)
        path = out_dir / f"{name}-{index}.wav"
        speak(text, path, voice, sapi_rate)
        with wave.open(str(path), "rb") as handle:
            measured = round(handle.getnframes() / float(handle.getframerate() or 1), 3)
        rows.append({"text": text, "target": target, "sapiRate": sapi_rate, "seconds": measured})
        parts.append(path)
    # 用 ffmpeg 把每段接起来，段间留 120ms 气口
    list_file = work / f"{name}.txt"
    list_lines = []
    for path in parts:
        list_lines.append(f"file '{path.as_posix()}'")
        list_lines.append("file 'silence.wav'")
    silence = work / "silence.wav"
    if not silence.exists():
        subprocess.run(
            [str(FFMPEG), "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
             "-t", "0.12", "-q:a", "9", str(silence)],
            capture_output=True,
        )
    list_file.write_text("\n".join(list_lines), encoding="utf-8")
    merged = out_dir / f"{name}.wav"
    subprocess.run(
        [str(FFMPEG), "-y", "-f", "concat", "-safe", "0", "-i", str(list_file),
         "-ar", "44100", "-ac", "1", str(merged)],
        capture_output=True,
    )
    total = 0.0
    if merged.exists():
        with wave.open(str(merged), "rb") as handle:
            total = round(handle.getnframes() / float(handle.getframerate() or 1), 3)
    return {"name": name, "file": str(merged), "seconds": total, "segments": rows}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--voice", default="Microsoft Huihui Desktop")
    parser.add_argument("--text", default="")
    parser.add_argument("--scene", default="s2")
    args = parser.parse_args()

    out_dir = VAULT / "voices" / "experiments"
    out_dir.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="tts-build-"))

    segments = S2_SEGMENTS
    if args.text:
        segments = [{"text": args.text, "rate": 1.0}]
    elif args.scene != "s2":
        print(f"只内置了 s2 的分句，--scene {args.scene} 没有词表")
        return 2

    full_text = "".join(segment["text"] for segment in segments)
    print(f"台词：{full_text}")
    print(f"语音：{args.voice}\n")

    variants = [
        ("A-全程1.00", [{"text": full_text, "rate": 1.00}]),
        ("B-全程1.15", [{"text": full_text, "rate": 1.15}]),
        ("C-按分句", segments),
    ]
    results = []
    for name, variant_segments in variants:
        result = build_variant(name, variant_segments, out_dir, args.voice, work)
        results.append(result)
        print(f"[{name}] 总时长 {result['seconds']}s")
        for row in result["segments"]:
            print(f"    {row['target']:.2f}× (SAPI {row['sapiRate']:+d}) {row['seconds']:.2f}s  {row['text']}")
        print()
    shutil.rmtree(work, ignore_errors=True)
    print("输出目录：", out_dir)
    print(json.dumps([{"name": r["name"], "seconds": r["seconds"]} for r in results], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

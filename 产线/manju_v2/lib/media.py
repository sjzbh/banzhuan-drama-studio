"""
剪辑封装：按段裁切拼接、烧字幕、取时长。全部走工坊自带的 ffmpeg。
"""
from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
FFMPEG = CONFIG["media"]["ffmpeg"]
FFPROBE = CONFIG["media"]["ffprobe"]
FONT = CONFIG["media"]["font"]
OUT_SIZE = CONFIG["media"]["out_size"]
FPS = CONFIG["media"]["fps"]


def _run(args: list[str], timeout: int = 600) -> str:
    p = subprocess.run(args, capture_output=True, timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError(p.stderr.decode("utf-8", "ignore")[-1500:])
    return p.stdout.decode("utf-8", "ignore")


def duration(path: Path) -> float:
    out = _run([FFPROBE or FFMPEG.replace("ffmpeg", "ffprobe"),
                "-v", "error", "-show_entries", "format=duration",
                "-of", "csv=p=0", str(path)])
    return float(out.strip())


def concat_segments(segments: list[dict], out_path: Path, audio: Path | None = None) -> Path:
    """segments: [{"src": Path, "start": s, "end": s}, ...]

    audio 给定时，整片音频取自 audio 的一条连续音轨（从 0 开始），
    这是「音桥」：画面切几刀都不影响声音连续。
    """
    out_path.parent.mkdir(parents=True, exist_ok=True)
    inputs: list[str] = []
    for seg in segments:
        inputs += ["-i", str(seg["src"])]
    if audio:
        inputs += ["-i", str(audio)]

    chains, labels = [], []
    for i, seg in enumerate(segments):
        chains.append(
            f"[{i}:v]trim={seg['start']}:{seg['end']},setpts=PTS-STARTPTS,"
            f"scale={OUT_SIZE},fps={FPS}[v{i}]"
        )
        labels.append(f"[v{i}]")
    total = sum(float(s["end"]) - float(s["start"]) for s in segments)
    chains.append("".join(labels) + f"concat=n={len(segments)}:v=1:a=0[v]")

    if audio:
        ai = len(segments)
        chains.append(f"[{ai}:a]atrim=0:{total:.3f},asetpts=PTS-STARTPTS[a]")
        maps = ["-map", "[v]", "-map", "[a]"]
    else:
        maps = ["-map", "[v]"]

    filter_complex = ";".join(chains)
    args = [FFMPEG, "-y", "-loglevel", "error", "-threads", "2", *inputs,
            "-filter_complex", filter_complex, *maps,
            "-c:v", "libx264", "-preset", "veryfast", "-threads", "2",
            "-crf", "20", "-pix_fmt", "yuv420p"]
    if audio:
        args += ["-c:a", "aac", "-b:a", "160k"]
    args += [str(out_path)]
    _run(args)
    return out_path


def _filter_path(path) -> str:
    """ffmpeg 滤镜里的 Windows 路径：冒号要转义，反斜杠换成正斜杠。

    直接写 ``fontfile=C:\\Windows\\...`` 会被滤镜解析成选项分隔符；
    正确写法是 ``fontfile='C\\:/Windows/...'``（单引号 + 转义冒号）。
    """
    text = str(path).replace("\\", "/").replace(":", "\\:")
    return f"'{text}'"


def _has_audio(path: Path) -> bool:
    probe = FFPROBE or FFMPEG.replace("ffmpeg", "ffprobe")
    try:
        out = _run([probe, "-v", "error", "-select_streams", "a",
                    "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path)])
    except Exception:
        return False
    return "audio" in out


def burn_subs(src: Path, subs: list[dict], out_path: Path, fontsize: int = 40) -> Path:
    """subs: [{"start": s, "end": s, "text": "..."}]

    源片没有音轨时不要 ``-map 0:a``（工坊的粗剪默认是无声视频）。
    """
    common = (f"fontfile={_filter_path(FONT)}:fontsize={fontsize}:fontcolor=white:"
              f"borderw=3:bordercolor=black@0.9:x=(w-text_w)/2:y=h-90")
    parts, tmpfiles = [], []
    for i, s in enumerate(subs):
        tmp = Path(tempfile.gettempdir()) / f"_sub_{i}.txt"
        tmp.write_text(s["text"], encoding="utf-8")
        tmpfiles.append(tmp)
        parts.append(f"drawtext={common}:textfile={_filter_path(tmp)}:"
                     f"enable='between(t,{s['start']},{s['end']})'")
    chain = "[0:v]" + ",".join(parts) + "[v]"
    with_audio = _has_audio(src)
    args = [FFMPEG, "-y", "-loglevel", "error", "-threads", "2", "-i", str(src),
            "-filter_complex", chain, "-map", "[v]"]
    if with_audio:
        args += ["-map", "0:a", "-c:a", "copy"]
    args += ["-c:v", "libx264", "-preset", "veryfast", "-threads", "2",
             "-crf", "20", "-pix_fmt", "yuv420p", str(out_path)]
    _run(args)
    return out_path


def strip_frame(src: Path, times: list[float], out_png: Path, tile: str = "2x2") -> Path:
    sel = "+".join(f"eq(n\\,{int(t * FPS)})" for t in times)
    _run([FFMPEG, "-y", "-loglevel", "error", "-threads", "2", "-i", str(src),
          "-vf", f"select='{sel}',scale=420:-1,tile={tile}", "-frames:v", "1", str(out_png)])
    return out_png

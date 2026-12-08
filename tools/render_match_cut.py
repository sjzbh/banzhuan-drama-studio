"""匹配剪辑版：集市卡 → 主街卡，塔位对切 + 2D 人群/尘埃 overlay。

不做大幅平移，所以没有透视变形；人群是 2D 走动剪影，不是视频模型。
用法：
    python tools/render_match_cut.py
"""

from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
FFMPEG = Path("G:/板砖漫剧工坊/_internal/bin/ffmpeg.exe")
W, H = 1920, 1080


def _smoothstep(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)


def _vignette(strength: float = 0.16) -> np.ndarray:
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    cx, cy = (W - 1) / 2.0, (H - 1) / 2.0
    r = np.sqrt(((xx - cx) / cx) ** 2 + ((yy - cy) / cy) ** 2)
    return np.clip(1.0 - strength * np.clip(r, 0, 1.4) ** 2, 0, 1)[..., None]


def _draw_walker(draw: ImageDraw.ImageDraw, x: float, y: float, h: float, phase: float, color):
    swing = math.sin(phase)
    bob = abs(math.sin(phase)) * h * 0.018
    y = y - bob
    hip = y - h * 0.44
    shoulder = y - h * 0.70
    head_y = y - h * 0.86
    head_r = max(1.2, h * 0.10)
    width = max(2, int(round(h * 0.07)))
    # 影子
    draw.ellipse((x - h * 0.16, y - h * 0.035, x + h * 0.16, y + h * 0.035), fill=(0, 0, 0, 40))
    # 腿
    draw.line((x, hip, x + h * 0.11 * swing, y), fill=color, width=width)
    draw.line((x, hip, x - h * 0.11 * swing, y), fill=color, width=width)
    # 躯干
    draw.line((x, hip, x, shoulder), fill=color, width=max(2, width + 1))
    # 手臂
    draw.line((x, shoulder, x + h * 0.12 * swing, hip), fill=color, width=max(1, width - 1))
    draw.line((x, shoulder, x - h * 0.12 * swing, hip), fill=color, width=max(1, width - 1))
    # 头
    draw.ellipse((x - head_r, head_y - head_r, x + head_r, head_y + head_r), fill=color)


def _walker_specs(count: int, seed: int, *, y_range, x_range, h_range, speed_range):
    rng = np.random.default_rng(seed)
    specs = []
    for _ in range(count):
        specs.append(
            {
                "x": float(rng.uniform(*x_range)),
                "y": float(rng.uniform(*y_range)),
                "h": float(rng.uniform(*h_range)),
                "speed": float(rng.uniform(*speed_range)),
                "phase": float(rng.uniform(0, math.tau)),
                "tone": int(rng.integers(0, 3)),
            }
        )
    return specs


def _dust(count: int, seed: int):
    rng = np.random.default_rng(seed)
    return [
        {
            "x": float(rng.uniform(0, W)),
            "y": float(rng.uniform(0, H)),
            "vx": float(rng.uniform(3, 12)),
            "vy": float(rng.uniform(-6, -1)),
            "r": float(rng.uniform(0.8, 2.4)),
            "a": int(rng.integers(18, 46)),
        }
        for _ in range(count)
    ]


def _render_shot(
    img: Image.Image,
    *,
    frames: int,
    fps: int,
    push_start: float,
    push_end: float,
    walkers: list[dict],
    dust: list[dict],
    rng: np.random.Generator,
    duration: float,
) -> list[Image.Image]:
    out = []
    base = img.convert("RGB").resize((W, H), Image.Resampling.LANCZOS)
    for index in range(frames):
        t = index / max(1, frames - 1)
        e = _smoothstep(t)
        scale = push_start + (push_end - push_start) * e
        sw, sh = int(W * scale), int(H * scale)
        scaled = base.resize((sw, sh), Image.Resampling.LANCZOS)
        cx, cy = sw / 2.0, sh / 2.0
        left = max(0, min(sw - W, cx - W / 2))
        top = max(0, min(sh - H, cy - H / 2))
        frame = scaled.crop((int(left), int(top), int(left) + W, int(top) + H)).convert("RGBA")

        overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        colors = [(42, 32, 24, 205), (62, 48, 34, 180), (86, 68, 48, 155)]
        for walker in walkers:
            x = walker["x"] + walker["speed"] * t * duration
            x = (x - 100) % (W + 200) - 100
            phase = walker["phase"] + t * math.tau * 1.55
            _draw_walker(draw, x, walker["y"], walker["h"], phase, colors[walker["tone"]])
        for p in dust:
            x = (p["x"] + p["vx"] * t * duration) % W
            y = (p["y"] + p["vy"] * t * duration) % H
            draw.ellipse((x - p["r"], y - p["r"], x + p["r"], y + p["r"]), fill=(238, 224, 198, p["a"]))
        frame = Image.alpha_composite(frame, overlay).convert("RGB")

        arr = np.asarray(frame, dtype=np.float32) * _vignette()
        arr += rng.normal(0.0, 2.1, arr.shape).astype(np.float32)
        out.append(Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8)))
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--market", default="docs/scene_集市_世界母版裁切.png")
    parser.add_argument("--street", default="docs/scene_主街_世界母版裁切.png")
    parser.add_argument("--out", default="docs/transition_集市到主街_匹配剪辑_3s.mp4")
    parser.add_argument("--duration", type=float, default=3.0)
    parser.add_argument("--fps", type=int, default=30)
    parser.add_argument("--walkers", type=int, default=-1, help="2D 走动剪影数量；0=不加火柴人")
    parser.add_argument("--ffmpeg", default=str(FFMPEG))
    args = parser.parse_args(argv)

    def resolve(value: str) -> Path:
        path = Path(value)
        return path if path.is_absolute() else ROOT / path

    market = Image.open(resolve(args.market)).convert("RGB")
    street = Image.open(resolve(args.street)).convert("RGB")
    out_path = resolve(args.out)
    ffmpeg = Path(args.ffmpeg)
    if not ffmpeg.exists():
        ffmpeg = Path("ffmpeg")

    fps = max(12, int(args.fps))
    total = max(2, int(round(args.duration * fps)))
    half = total // 2
    rng = np.random.default_rng(20261206)

    # 集市：人群在中景街道；主街：人群沿街走
    walker_count = 11 if args.walkers < 0 else args.walkers
    walkers_a = (
        _walker_specs(walker_count, 11, y_range=(780, 980), x_range=(720, 1720), h_range=(26, 48), speed_range=(10, 26))
        if walker_count > 0
        else []
    )
    walkers_b = (
        _walker_specs(walker_count, 22, y_range=(760, 980), x_range=(700, 1500), h_range=(24, 46), speed_range=(10, 24))
        if walker_count > 0
        else []
    )
    dust_a = _dust(42, 33)
    dust_b = _dust(36, 44)

    frames_a = _render_shot(
        market, frames=half, fps=fps, push_start=1.0, push_end=1.045,
        walkers=walkers_a, dust=dust_a, rng=rng, duration=args.duration / 2.0,
    )
    frames_b = _render_shot(
        street, frames=total - half, fps=fps, push_start=1.02, push_end=1.065,
        walkers=walkers_b, dust=dust_b, rng=rng, duration=args.duration / 2.0,
    )
    frames = frames_a + frames_b

    cmd = [
        str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{W}x{H}", "-r", str(fps), "-i", "-",
        "-c:v", "libx264", "-preset", "medium", "-crf", "18",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        str(out_path),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    assert proc.stdin is not None
    for frame in frames:
        proc.stdin.write(np.asarray(frame, dtype=np.uint8).tobytes())
    proc.stdin.close()
    if proc.wait() != 0:
        print("ffmpeg failed", file=sys.stderr)
        return 1

    # 预览条：0 / 0.6 / 1.2 / 1.8 / 2.4 / 3.0
    picks = [0, int(total * 0.2), int(total * 0.4), int(total * 0.6), int(total * 0.8), total - 1]
    thumb_w, thumb_h = 480, 270
    sheet = Image.new("RGB", (thumb_w * 3 + 40, (thumb_h + 36) * 2 + 20), (247, 241, 227))
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 16)
    for i, idx in enumerate(picks):
        col, row = i % 3, i // 3
        x = 10 + col * (thumb_w + 10)
        y = 10 + row * (thumb_h + 36)
        sheet.paste(frames[idx].resize((thumb_w, thumb_h), Image.Resampling.LANCZOS), (x, y))
        draw.text((x, y + thumb_h + 6), f"{idx / fps:.1f}s", font=font, fill=(92, 76, 58))
    preview = out_path.with_name(out_path.stem + "_预览.png")
    sheet.save(preview)

    meta = {
        "out": str(out_path),
        "preview": str(preview),
        "duration": args.duration,
        "fps": fps,
        "size": [W, H],
        "mode": "match_cut + dust overlay" if walker_count <= 0 else "match_cut + 2D walker/dust overlay",
        "note": "两镜各约 1.5s，塔位对切；无大幅平移，无透视变形；"
        + ("只有尘埃 overlay，不加火柴人。" if walker_count <= 0 else "人群为 2D 剪影。"),
    }
    out_path.with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(meta, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

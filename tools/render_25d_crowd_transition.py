"""2.5D 人群转场：集市卡 → 主街卡，缓推 + 真实角色 sprite 走动，无火柴人。

用法：
    python tools/render_25d_crowd_transition.py
"""

from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
FFMPEG = Path("G:/板砖漫剧工坊/_internal/bin/ffmpeg.exe")
W, H = 1920, 1080


def _smooth(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)


def _vignette(strength: float = 0.15) -> np.ndarray:
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    cx, cy = (W - 1) / 2.0, (H - 1) / 2.0
    r = np.sqrt(((xx - cx) / cx) ** 2 + ((yy - cy) / cy) ** 2)
    return np.clip(1.0 - strength * np.clip(r, 0, 1.4) ** 2, 0, 1)[..., None]


def _sprite(path: Path) -> Image.Image:
    return Image.open(path).convert("RGBA")


def _spec(path: Path, x: float, y: float, h: float, speed: float, bright: float = 1.0, alpha: float = 1.0, blur: float = 0.0):
    return {
        "image": _sprite(path), "x": x, "y": y, "h": h, "speed": speed,
        "bright": bright, "alpha": alpha, "blur": blur,
    }


def _render_shot(img: Image.Image, frames: int, duration: float, sprites: list[dict], dust: list[dict], rng):
    base = img.convert("RGB").resize((W, H), Image.Resampling.LANCZOS)
    out = []
    for index in range(frames):
        t = index / max(1, frames - 1)
        e = _smooth(t)
        scale = 1.0 + 0.04 * e
        sw, sh = int(W * scale), int(H * scale)
        scaled = base.resize((sw, sh), Image.Resampling.LANCZOS)
        left = (sw - W) // 2
        top = (sh - H) // 2
        frame = scaled.crop((left, top, left + W, top + H)).convert("RGBA")

        overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        for spec in sprites:
            x = spec["x"] + spec["speed"] * t * duration
            x = (x - 120) % (W + 240) - 120
            bob = math.sin(t * math.tau * 1.35 + spec["x"] * 0.01) * 2.2
            h = int(spec["h"])
            sprite = spec["image"].copy()
            ratio = h / sprite.height
            sprite = sprite.resize((max(1, int(sprite.width * ratio)), h), Image.Resampling.LANCZOS)
            if spec["bright"] != 1.0:
                sprite = ImageEnhance.Brightness(sprite).enhance(spec["bright"])
            # 暖调，接住集市的暖金日光；压掉定妆棚拍的冷白
            r, g, b, a = sprite.split()
            r = r.point(lambda v: min(255, int(v * 1.06)))
            g = g.point(lambda v: min(255, int(v * 0.98)))
            b = b.point(lambda v: int(v * 0.82))
            sprite = Image.merge("RGBA", (r, g, b, a))
            if spec.get("blur"):
                sprite = sprite.filter(ImageFilter.GaussianBlur(float(spec["blur"])))
            if spec["alpha"] < 1.0:
                alpha = sprite.getchannel("A").point(lambda v: int(v * spec["alpha"]))
                sprite.putalpha(alpha)
            feet = spec["y"] + bob
            # 接地阴影
            draw.ellipse(
                (x - h * 0.22, feet - h * 0.035, x + h * 0.22, feet + h * 0.035),
                fill=(20, 12, 8, 45),
            )
            overlay.alpha_composite(sprite, (int(x - sprite.width / 2), int(feet - sprite.height)))
        for p in dust:
            x = (p["x"] + p["vx"] * t * duration) % W
            y = (p["y"] + p["vy"] * t * duration) % H
            draw.ellipse((x - p["r"], y - p["r"], x + p["r"], y + p["r"]), fill=(238, 224, 198, p["a"]))

        frame = Image.alpha_composite(frame, overlay).convert("RGB")
        arr = np.asarray(frame, dtype=np.float32) * _vignette()
        arr += rng.normal(0.0, 2.0, arr.shape).astype(np.float32)
        out.append(Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8)))
    return out


def _dust(count: int, seed: int):
    rng = np.random.default_rng(seed)
    return [
        {"x": float(rng.uniform(0, W)), "y": float(rng.uniform(0, H)),
         "vx": float(rng.uniform(3, 11)), "vy": float(rng.uniform(-7, -1)),
         "r": float(rng.uniform(0.8, 2.3)), "a": int(rng.integers(16, 42))}
        for _ in range(count)
    ]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--market", default="docs/pipeline_scene_集市_地标锁.png")
    parser.add_argument("--street", default="docs/pipeline_scene_主街_地标锁_干净.png")
    parser.add_argument("--out", default="docs/transition_集市到主街_2.5D人群_3s.mp4")
    parser.add_argument("--duration", type=float, default=3.0)
    parser.add_argument("--fps", type=int, default=30)
    parser.add_argument("--ffmpeg", default=str(FFMPEG))
    args = parser.parse_args(argv)

    def resolve(value: str) -> Path:
        path = Path(value)
        return path if path.is_absolute() else ROOT / path

    market = Image.open(resolve(args.market)).convert("RGB")
    street = Image.open(resolve(args.street)).convert("RGB")
    sprite_dir = ROOT / "docs" / "sprites"
    vendor = sprite_dir / "vendor.png"
    newsboy = sprite_dir / "newsboy.png"
    if not vendor.exists() or not newsboy.exists():
        print("缺 sprite，先跑 tools/cutout_crowd_sprites.py", file=sys.stderr)
        return 1
    vf = sprite_dir / "vendor_flip.png"
    nf = sprite_dir / "newsboy_flip.png"

    market_sprites = [
        _spec(vendor, 930, 915, 82, 10, 0.80, 1.0, 0.5),
        _spec(newsboy, 1400, 900, 64, 13, 0.82, 1.0, 0.6),
        _spec(vf, 720, 885, 54, 8, 0.72, 0.92, 0.7),
        _spec(nf, 1580, 875, 48, 11, 0.70, 0.9, 0.8),
        _spec(nf, 430, 860, 42, 8, 0.65, 0.82, 0.9),
    ]
    street_sprites = [
        _spec(newsboy, 1250, 910, 72, 12, 0.80, 1.0, 0.6),
        _spec(nf, 840, 905, 58, 10, 0.72, 0.94, 0.8),
        _spec(newsboy, 1460, 890, 50, 11, 0.68, 0.9, 0.9),
        _spec(nf, 520, 865, 44, 7, 0.64, 0.82, 1.0),
    ]

    fps = max(12, int(args.fps))
    total = max(2, int(round(args.duration * fps)))
    half = total // 2
    rng = np.random.default_rng(20261206)

    frames = _render_shot(market, half, args.duration / 2.0, market_sprites, _dust(40, 33), rng)
    frames += _render_shot(street, total - half, args.duration / 2.0, street_sprites, _dust(34, 44), rng)

    out_path = resolve(args.out)
    ffmpeg = Path(args.ffmpeg)
    if not ffmpeg.exists():
        ffmpeg = Path("ffmpeg")
    cmd = [
        str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(fps), "-i", "-",
        "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
        "-movflags", "+faststart", str(out_path),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    assert proc.stdin is not None
    for frame in frames:
        proc.stdin.write(np.asarray(frame, dtype=np.uint8).tobytes())
    proc.stdin.close()
    if proc.wait() != 0:
        print("ffmpeg failed", file=sys.stderr)
        return 1

    picks = [0, int(total * 0.2), int(total * 0.4), int(total * 0.6), int(total * 0.8), total - 1]
    tw, th = 480, 270
    sheet = Image.new("RGB", (tw * 3 + 40, (th + 36) * 2 + 20), (247, 241, 227))
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 16)
    for i, idx in enumerate(picks):
        col, row = i % 3, i // 3
        x = 10 + col * (tw + 10)
        y = 10 + row * (th + 36)
        sheet.paste(frames[idx].resize((tw, th), Image.Resampling.LANCZOS), (x, y))
        draw.text((x, y + th + 6), f"{idx / fps:.1f}s", font=font, fill=(92, 76, 58))
    preview = out_path.with_name(out_path.stem + "_预览.png")
    sheet.save(preview)

    meta = {
        "out": str(out_path), "preview": str(preview), "duration": args.duration, "fps": fps,
        "size": [W, H],
        "mode": "2.5D crowd transition: clean plates + real character sprites + push-in + match cut",
        "note": "无火柴人；sprite 来自角色定妆图抠像；只用 4% 缓推，避免透视变形。",
    }
    out_path.with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(meta, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

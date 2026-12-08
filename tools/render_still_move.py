"""从一张世界母版渲染 2–3s 的「静帧运镜」：集市 CAM A → 主街 CAM B。

这是 2.5D 裁切窗口动画，不调用视频模型：
- 起点裁切集市前景，终点裁切主街/协会塔；
- smoothstep 缓动 + 轻微手持 + 颗粒 + 暗角；
- 直接 pipe 给 ffmpeg 编码 1080p H.264。

用法：
    python tools/render_still_move.py
    python tools/render_still_move.py --duration 2.8
"""

from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
FFMPEG = Path("G:/板砖漫剧工坊/_internal/bin/ffmpeg.exe")


def _smoothstep(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)


def _vignette(w: int, h: int, strength: float = 0.18) -> np.ndarray:
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    cx, cy = (w - 1) / 2.0, (h - 1) / 2.0
    r = np.sqrt(((xx - cx) / cx) ** 2 + ((yy - cy) / cy) ** 2)
    mask = 1.0 - strength * np.clip(r, 0.0, 1.4) ** 2
    return np.clip(mask, 0.0, 1.0)[..., None]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", default="docs/world_master_奥斯尔洛.png")
    parser.add_argument("--out", default="docs/transition_集市到主街_3s.mp4")
    parser.add_argument("--duration", type=float, default=3.0)
    parser.add_argument("--fps", type=int, default=30)
    parser.add_argument("--width", type=int, default=1920)
    parser.add_argument("--height", type=int, default=1080)
    parser.add_argument("--start", default="0,810,2600,1462", help="x,y,w,h in master")
    parser.add_argument("--end", default="1100,0,3300,1238", help="x,y,w,h in master")
    parser.add_argument("--ffmpeg", default=str(FFMPEG))
    args = parser.parse_args(argv)

    image_path = Path(args.image)
    if not image_path.is_absolute():
        image_path = ROOT / image_path
    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = ROOT / out_path
    ffmpeg = Path(args.ffmpeg)
    if not ffmpeg.exists():
        ffmpeg = Path("ffmpeg")

    img = Image.open(image_path).convert("RGB")
    W, H = img.size
    sx, sy, sw, sh = (float(v) for v in args.start.split(","))
    ex, ey, ew, eh = (float(v) for v in args.end.split(","))
    out_w, out_h = args.width, args.height
    fps = max(12, int(args.fps))
    frames = max(2, int(round(args.duration * fps)))
    vignette = _vignette(out_w, out_h)
    rng = np.random.default_rng(20261206)

    cmd = [
        str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{out_w}x{out_h}", "-r", str(fps), "-i", "-",
        "-c:v", "libx264", "-preset", "medium", "-crf", "18",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        str(out_path),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    assert proc.stdin is not None

    preview_frames = []
    for index in range(frames):
        t = index / max(1, frames - 1)
        e = _smoothstep(t)
        x = sx + (ex - sx) * e
        y = sy + (ey - sy) * e
        w = sw + (ew - sw) * e
        h = sh + (eh - sh) * e
        # 轻微手持：2px 级别，避免像幻灯片
        x += 2.2 * math.sin(t * math.pi * 3.1 + 0.7)
        y += 1.6 * math.sin(t * math.pi * 2.3 + 1.9)
        x = max(0.0, min(W - w - 1.0, x))
        y = max(0.0, min(H - h - 1.0, y))
        frame = img.transform(
            (out_w, out_h),
            Image.Transform.EXTENT,
            (x, y, x + w, y + h),
            resample=Image.Resampling.BICUBIC,
        )
        arr = np.asarray(frame, dtype=np.float32)
        arr = arr * vignette
        arr += rng.normal(0.0, 2.0, arr.shape).astype(np.float32)
        arr = np.clip(arr, 0, 255).astype(np.uint8)
        proc.stdin.write(arr.tobytes())
        if index in {0, frames // 5, 2 * frames // 5, 3 * frames // 5, 4 * frames // 5, frames - 1}:
            preview_frames.append((t, Image.fromarray(arr)))

    proc.stdin.close()
    code = proc.wait()
    if code != 0:
        print(f"ffmpeg failed: {code}", file=sys.stderr)
        return code

    # 6 帧预览条
    thumb_w, thumb_h = 480, 270
    sheet = Image.new("RGB", (thumb_w * 3 + 40, (thumb_h + 36) * 2 + 20), (247, 241, 227))
    from PIL import ImageDraw, ImageFont

    draw = ImageDraw.Draw(sheet)
    font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 16)
    for i, (t, frame) in enumerate(preview_frames[:6]):
        col, row = i % 3, i // 3
        x = 10 + col * (thumb_w + 10)
        y = 10 + row * (thumb_h + 36)
        sheet.paste(frame.resize((thumb_w, thumb_h), Image.Resampling.LANCZOS), (x, y))
        draw.text((x, y + thumb_h + 6), f"{t * args.duration:.1f}s", font=font, fill=(92, 76, 58))
    sheet_path = out_path.with_name(out_path.stem + "_预览.png")
    sheet.save(sheet_path)

    meta = {
        "image": str(image_path),
        "out": str(out_path),
        "preview": str(sheet_path),
        "duration": args.duration,
        "fps": fps,
        "size": [out_w, out_h],
        "start": [sx, sy, sw, sh],
        "end": [ex, ey, ew, eh],
        "easing": "smoothstep",
        "note": "2.5D 裁切窗口动画；不是视频模型生成。",
    }
    meta_path = out_path.with_suffix(".json")
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(meta, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

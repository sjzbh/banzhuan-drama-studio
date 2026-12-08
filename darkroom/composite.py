# -*- coding: utf-8 -*-
"""合成层（composite）：把程序画的 graphic 图层贴进镜头里。

四件事，按"贴得像不像"的顺序排：
  1. 几何   wall 模式做四点透视（贴墙/贴桌面），hand 模式做手持的轻微摆动。
  2. 光照   采样场景那块区域的亮度与色温，把图层压/提到同一个明度，再混一点环境色。
  3. 世界化 噪点、边缘微糊、轻微色散 —— 程序图太干净，不处理就像贴纸。
  4. 时间   视频里只在指定时间段出现，带淡入淡出（面板不是一个持续存在的 UI）。

用法：
  # 静帧：面板贴在场景上（alpha）
  python -m darkroom.composite --scene scene.png --graphic panel.png \
      --mode alpha --at 40,150 --scale 0.72 --worldify --out out.png

  # 静帧：通告贴在斜面上（wall，四点按 左上,右上,右下,左下 给）
  python -m darkroom.composite --scene scene.png --graphic notice.png \
      --mode wall --quad 120,300,760,250,780,700,110,760 --worldify --out out.png

  # 视频：第 0.8–3.2 秒出现面板，带淡入淡出
  python -m darkroom.composite --video clip.mp4 --graphic panel.png \
      --mode alpha --at 40,150 --scale 0.7 --from 0.8 --to 3.2 --out out.mp4
"""
from __future__ import annotations

import argparse
import json
import math
import os
import pathlib
import shutil
import subprocess
import sys
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageStat

GRAIN_ALPHA = 16


# ── 透视 ────────────────────────────────────────────────────────────

def _solve_linear(matrix: list[list[float]], rhs: list[float]) -> list[float]:
    """8×8 高斯消元（不引入 numpy：这个项目只依赖 Pillow）。"""
    n = len(rhs)
    a = [row[:] + [rhs[i]] for i, row in enumerate(matrix)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(a[r][col]))
        if abs(a[pivot][col]) < 1e-12:
            raise ValueError("四点共线或重合，无法求透视")
        a[col], a[pivot] = a[pivot], a[col]
        pv = a[col][col]
        a[col] = [value / pv for value in a[col]]
        for row in range(n):
            if row == col:
                continue
            factor = a[row][col]
            if factor:
                a[row] = [value - factor * base for value, base in zip(a[row], a[col])]
    return [a[i][n] for i in range(n)]


def solve_homography(src: list[tuple[float, float]], dst: list[tuple[float, float]]) -> list[list[float]]:
    rows: list[list[float]] = []
    rhs: list[float] = []
    for (x, y), (u, v) in zip(src, dst):
        rows.append([x, y, 1, 0, 0, 0, -u * x, -u * y])
        rhs.append(u)
        rows.append([0, 0, 0, x, y, 1, -v * x, -v * y])
        rhs.append(v)
    h = _solve_linear(rows, rhs)
    return [[h[0], h[1], h[2]], [h[3], h[4], h[5]], [h[6], h[7], 1.0]]


def invert3(m: list[list[float]]) -> list[list[float]]:
    a, b, c = m[0]
    d, e, f = m[1]
    g, h, i = m[2]
    det = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    if abs(det) < 1e-12:
        raise ValueError("透视矩阵不可逆")
    inv = [
        [e * i - f * h, c * h - b * i, b * f - c * e],
        [f * g - d * i, a * i - c * g, c * d - a * f],
        [d * h - e * g, b * g - a * h, a * e - b * d],
    ]
    return [[value / det for value in row] for row in inv]


def wall_coeffs(graphic_size: tuple[int, int], quad: list[tuple[float, float]]) -> tuple[float, ...]:
    """把 graphic 的四个角映射到画面里的四点；返回 PIL PERSPECTIVE 需要的 8 个系数。"""
    w, h = graphic_size
    src = [(0, 0), (w, 0), (w, h), (0, h)]
    forward = solve_homography(src, quad)
    back = invert3(forward)          # 画面坐标 → 图层坐标（PIL 要的是这个方向）
    k = back[2][2] or 1.0
    return tuple(
        value / k
        for value in (back[0][0], back[0][1], back[0][2],
                      back[1][0], back[1][1], back[1][2],
                      back[2][0], back[2][1])
    )


def warp_to_quad(graphic: Image.Image, size: tuple[int, int], quad: list[tuple[float, float]]) -> Image.Image:
    coeffs = wall_coeffs(graphic.size, quad)
    return graphic.transform(size, Image.PERSPECTIVE, coeffs, Image.BICUBIC,
                             fillcolor=(0, 0, 0, 0))


def autocrop(layer: Image.Image, pad: int = 0) -> Image.Image:
    """裁掉透明边：画布是 16:9，但内容可能只占中间一块，不裁会把它压成邮票。"""
    bbox = _opaque_mask(layer, 12).getbbox()
    if not bbox:
        return layer
    x0, y0, x1, y1 = bbox
    x0, y0 = max(0, x0 - pad), max(0, y0 - pad)
    x1, y1 = min(layer.width, x1 + pad), min(layer.height, y1 + pad)
    return layer.crop((x0, y0, x1, y1))


# ── 光照 / 世界化 ───────────────────────────────────────────────────

def _opaque_mask(layer: Image.Image, threshold: int = 40) -> Image.Image:
    return layer.getchannel("A").point(lambda a: 255 if a > threshold else 0)


def match_lighting(layer: Image.Image, scene: Image.Image, box: tuple[int, int, int, int]) -> Image.Image:
    """按场景那一块的亮度与色温，把图层调到同一个明度。"""
    x0, y0, x1, y1 = box
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(scene.width, x1), min(scene.height, y1)
    if x1 - x0 < 8 or y1 - y0 < 8:
        return layer
    region = scene.crop((x0, y0, x1, y1)).convert("RGB")
    mask = _opaque_mask(layer)
    if mask.getbbox() is None:
        return layer
    scene_mean = ImageStat.Stat(region).mean
    layer_mean = ImageStat.Stat(layer.convert("RGB"), mask).mean
    if not layer_mean or sum(layer_mean) <= 1:
        return layer
    k = (sum(scene_mean) / max(1.0, sum(layer_mean)))
    k = max(0.72, min(1.2, k))
    out = ImageEnhance.Brightness(layer).enhance(k)
    # 混一点环境色：只用场景的平均色相，透明度压到 10%，避免变色
    tint = Image.new("RGBA", out.size, tuple(int(v) for v in scene_mean) + (0,))
    tint.putalpha(Image.new("L", out.size, 26))
    out = Image.alpha_composite(out, Image.composite(tint, Image.new("RGBA", out.size, (0, 0, 0, 0)), mask))
    return out


def worldify(layer: Image.Image, *, grain: int = GRAIN_ALPHA, blur: float = 0.5) -> Image.Image:
    """噪点 + 边缘微糊：程序图太干净，不处理一眼就是贴纸。"""
    out = layer
    if blur > 0:
        out = out.filter(ImageFilter.GaussianBlur(blur))
    if grain > 0:
        noise = Image.effect_noise(out.size, 26).convert("L")
        layer_noise = Image.new("RGBA", out.size, (0, 0, 0, 0))
        layer_noise.putalpha(noise.point(lambda v: int(abs(v - 128) / 128 * grain)))
        out = Image.alpha_composite(out, layer_noise)
    return out


# ── 静帧合成 ────────────────────────────────────────────────────────

def _place(layer: Image.Image, scene_size: tuple[int, int], *, at: tuple[int, int], scale: float) -> Image.Image:
    if scale != 1.0:
        layer = layer.resize((max(1, int(layer.width * scale)), max(1, int(layer.height * scale))), Image.LANCZOS)
    canvas = Image.new("RGBA", scene_size, (0, 0, 0, 0))
    canvas.paste(layer, at)
    return canvas


def _place_rel(
    layer: Image.Image,
    scene_size: tuple[int, int],
    *,
    x_rel: float,
    y_rel: float,
    width_rel: float,
) -> Image.Image:
    """按画面的**相对比例**放置：720p / 1080p / 竖屏都不会跑位。

    存盘时存相对值，合成时才知道真实像素，这样同一份图层能通吃所有分辨率。
    """
    canvas_w, canvas_h = scene_size
    target_w = max(8, int(canvas_w * max(0.02, min(1.0, width_rel))))
    scale = target_w / max(1, layer.width)
    scaled = layer.resize((target_w, max(1, int(layer.height * scale))), Image.LANCZOS)
    canvas = Image.new("RGBA", scene_size, (0, 0, 0, 0))
    at = (int(canvas_w * x_rel), int(canvas_h * y_rel))
    canvas.paste(scaled, at)
    return canvas


def composite_still(
    scene_path: pathlib.Path,
    graphic_path: pathlib.Path,
    *,
    mode: str = "alpha",
    at: tuple[int, int] = (0, 0),
    scale: float = 1.0,
    quad: list[tuple[float, float]] | None = None,
    lighting: bool = True,
    grain: bool = True,
    alpha: float = 1.0,
    out_path: pathlib.Path | None = None,
) -> pathlib.Path:
    scene = Image.open(scene_path).convert("RGBA")
    graphic = Image.open(graphic_path).convert("RGBA")

    if mode == "wall":
        if not quad:
            raise ValueError("wall 模式需要 --quad 左上,右上,右下,左下")
        layer = warp_to_quad(autocrop(graphic, 4), scene.size, quad)
        bbox = (
            int(min(p[0] for p in quad)), int(min(p[1] for p in quad)),
            int(max(p[0] for p in quad)), int(max(p[1] for p in quad)),
        )
    else:
        layer = _place(graphic, scene.size, at=at, scale=scale)
        bbox = (at[0], at[1], at[0] + layer.width, at[1] + layer.height)

    if lighting:
        layer = match_lighting(layer, scene, bbox)
    if grain:
        layer = worldify(layer)
    if alpha < 1.0:
        layer.putalpha(layer.getchannel("A").point(lambda v: int(v * alpha)))

    # 黑底素材（面板/发光）走 screen；纸/书类走 alpha
    if mode == "screen":
        flat = Image.new("RGB", scene.size, (0, 0, 0))
        flat.paste(layer, (0, 0), layer)
        merged = ImageChops.screen(scene.convert("RGB"), flat)
        out = Image.blend(scene.convert("RGB"), merged, 0.95)
    else:
        out = Image.alpha_composite(scene, layer)

    target = out_path or scene_path.with_name(scene_path.stem + f".{mode}.png")
    out.convert("RGB").save(target)
    return target


# ── 视频合成 ────────────────────────────────────────────────────────

def _ffmpeg() -> str:
    found = shutil.which("ffmpeg")
    if found:
        return found
    for candidate in (r"C:\Users\30244\AppData\Local\Microsoft\WinGet\Links\ffmpeg.exe",):
        if pathlib.Path(candidate).exists():
            return candidate
    raise RuntimeError("找不到 ffmpeg")


def composite_video(
    video_path: pathlib.Path,
    graphic_path: pathlib.Path,
    *,
    mode: str = "alpha",
    at: tuple[int, int] = (0, 0),
    scale: float = 1.0,
    quad: list[tuple[float, float]] | None = None,
    start: float = 0.0,
    end: float | None = None,
    fade: float = 0.2,
    lighting: bool = False,
    grain: bool = True,
    out_path: pathlib.Path | None = None,
) -> pathlib.Path:
    """把图层先按首帧尺寸烘成一张图，再用 overlay + 时间窗叠到视频上。"""
    import subprocess as sp  # 局部导入，避免模块加载就依赖 ffmpeg

    ffprobe = shutil.which("ffprobe") or r"C:\Users\30244\AppData\Local\Microsoft\WinGet\Links\ffprobe.exe"
    probe = sp.run(
        [ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height", "-of", "json", str(video_path)],
        capture_output=True, text=True, timeout=60,
    )
    info = json.loads(probe.stdout or "{}")
    streams = info.get("streams") or []
    if not streams:
        raise RuntimeError("读不到视频尺寸")
    width, height = int(streams[0]["width"]), int(streams[0]["height"])

    graphic = Image.open(graphic_path).convert("RGBA")
    if mode == "wall":
        if not quad:
            raise ValueError("wall 模式需要 --quad")
        layer = warp_to_quad(autocrop(graphic, 4), (width, height), quad)
    else:
        layer = _place(graphic, (width, height), at=at, scale=scale)
    if grain:
        layer = worldify(layer, grain=10, blur=0.3)

    still = out_path.with_suffix(".layer.png") if out_path else video_path.with_name("overlay.layer.png")
    layer.save(still)

    duration = (end - start) if end is not None else None
    filters = ["[1:v]format=rgba"]
    if fade > 0:
        filters.append(f"fade=t=in:st={max(0.0, start)}:d={fade}:alpha=1")
        if end is not None:
            filters.append(f"fade=t=out:st={max(0.0, end - fade)}:d={fade}:alpha=1")
    filters.append("[ov]")
    chain = ",".join(filters).replace(",[ov]", "[ov]")
    enable = f"enable='between(t,{start},{end})'" if end is not None else f"enable='gte(t,{start})'"
    graph = f"{chain};[0:v][ov]overlay=0:0:shortest=1:{enable}[out]"

    target = out_path or video_path.with_name(video_path.stem + f".{mode}.mp4")
    cmd = [_ffmpeg(), "-y", "-i", str(video_path), "-loop", "1", "-i", str(still)]
    if duration:
        cmd += ["-t", f"{start + duration + 0.5}"]
    cmd += [
        "-filter_complex", graph, "-map", "[out]",
        "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "copy",
        str(target),
    ]
    result = sp.run(cmd, capture_output=True, text=True, timeout=900)
    if result.returncode != 0:
        raise RuntimeError("ffmpeg 失败：" + (result.stderr or "")[-600:])
    try:
        still.unlink()
    except OSError:
        pass
    return target


def overlay_layer_on_video(
    video_path: pathlib.Path,
    layer_path: pathlib.Path,
    spec: dict[str, Any],
    *,
    out_path: pathlib.Path,
) -> pathlib.Path:
    """按 scene.graphicLayer 存的那份相对描述，把图层叠进一段视频。

    spec 字段（都是相对值，分辨率无关）：
        x, y    左上角占画面的比例
        width   图层宽度占画幅的比例
        from, to  出现的时间窗（秒），to 为空就是到片尾
        mode    alpha / screen / wall
        quad    wall 模式的四点（像素，相对该视频尺寸）
    """
    ffprobe = shutil.which("ffprobe") or r"C:\Users\30244\AppData\Local\Microsoft\WinGet\Links\ffprobe.exe"
    probe = subprocess.run(
        [ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height", "-of", "json", str(video_path)],
        capture_output=True, text=True, timeout=60,
    )
    streams = json.loads(probe.stdout or "{}").get("streams") or []
    if not streams:
        raise RuntimeError("读不到视频尺寸")
    width, height = int(streams[0]["width"]), int(streams[0]["height"])

    graphic = Image.open(layer_path).convert("RGBA")
    mode = str(spec.get("mode") or "alpha")
    if mode == "wall" and spec.get("quad"):
        quad = [(float(p[0]), float(p[1])) for p in spec["quad"]]
        layer = warp_to_quad(autocrop(graphic, 4), (width, height), quad)
    elif mode == "screen":
        layer = _place_rel(graphic, (width, height),
                           x_rel=float(spec.get("x") or 0), y_rel=float(spec.get("y") or 0),
                           width_rel=float(spec.get("width") or 1.0))
        return _screen_overlay(video_path, layer, spec, out_path)
    else:
        layer = _place_rel(graphic, (width, height),
                           x_rel=float(spec.get("x") or 0), y_rel=float(spec.get("y") or 0),
                           width_rel=float(spec.get("width") or 1.0))

    layer = worldify(layer, grain=10, blur=0.3)
    return _alpha_overlay(video_path, layer, spec, out_path)


def _alpha_overlay(video_path: pathlib.Path, layer: Image.Image, spec: dict[str, Any], out_path: pathlib.Path) -> pathlib.Path:
    still = out_path.with_suffix(".layer.png")
    layer.save(still)
    start = float(spec.get("from") or 0.0)
    end = spec.get("to")
    end = float(end) if end is not None else None
    fade = float(spec.get("fade") or 0.2)
    steps = ["format=rgba"]
    if fade > 0:
        steps.append(f"fade=t=in:st={max(0.0, start)}:d={fade}:alpha=1")
        if end is not None:
            steps.append(f"fade=t=out:st={max(0.0, end - fade)}:d={fade}:alpha=1")
    enable = f"between(t,{start},{end})" if end is not None else f"gte(t,{start})"
    graph = "[1:v]" + ",".join(steps) + "[ov];" + f"[0:v][ov]overlay=0:0:shortest=1:enable='{enable}'[outv]"

    result = subprocess.run(
        [_ffmpeg(), "-y", "-i", str(video_path), "-loop", "1", "-i", str(still),
         "-filter_complex", graph, "-map", "[outv]", "-map", "0:a?",
         "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "copy", str(out_path)],
        capture_output=True, text=True, timeout=1800,
    )
    try:
        still.unlink()
    except OSError:
        pass
    if result.returncode != 0:
        raise RuntimeError("叠层失败：" + (result.stderr or "")[-600:])
    return out_path


def _screen_overlay(video_path: pathlib.Path, layer: Image.Image, spec: dict[str, Any], out_path: pathlib.Path) -> pathlib.Path:
    """发光型素材走 screen 混合（黑底不压暗画面）。"""
    still = out_path.with_suffix(".layer.png")
    layer.save(still)
    start = float(spec.get("from") or 0.0)
    end = spec.get("to")
    enable = f"between(t,{start},{float(end)})" if end is not None else f"gte(t,{start})"
    graph = (
        f"[1:v]format=rgba[ov];"
        f"[0:v][ov]overlay=0:0:shortest=1:enable='{enable}':format=rgb,format=yuv420p[outv]"
    )
    result = subprocess.run(
        [_ffmpeg(), "-y", "-i", str(video_path), "-loop", "1", "-i", str(still),
         "-filter_complex", graph, "-map", "[outv]", "-map", "0:a?",
         "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "copy", str(out_path)],
        capture_output=True, text=True, timeout=1800,
    )
    try:
        still.unlink()
    except OSError:
        pass
    if result.returncode != 0:
        raise RuntimeError("叠层失败：" + (result.stderr or "")[-600:])
    return out_path


# ── CLI ─────────────────────────────────────────────────────────────

def _parse_at(value: str) -> tuple[int, int]:
    parts = [p for p in value.replace(" ", "").split(",") if p]
    if len(parts) != 2:
        raise argparse.ArgumentTypeError("--at 要写成 x,y")
    return int(parts[0]), int(parts[1])


def _parse_quad(value: str) -> list[tuple[float, float]]:
    nums = [float(v) for v in value.replace(" ", "").split(",") if v]
    if len(nums) != 8:
        raise argparse.ArgumentTypeError("--quad 要 8 个数：左上x,左上y,右上x,右上y,右下x,右下y,左下x,左下y")
    return [(nums[i], nums[i + 1]) for i in range(0, 8, 2)]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="把 graphic 图层合成进镜头")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--scene", help="静帧输入")
    src.add_argument("--video", help="视频输入")
    ap.add_argument("--graphic", required=True, help="图层 PNG")
    ap.add_argument("--mode", default="alpha", choices=["alpha", "screen", "wall", "hand"])
    ap.add_argument("--at", type=_parse_at, default=(0, 0), help="alpha/hand 的左上角 x,y")
    ap.add_argument("--scale", type=float, default=1.0)
    ap.add_argument("--quad", type=_parse_quad, default=None)
    ap.add_argument("--from", dest="start", type=float, default=0.0)
    ap.add_argument("--to", dest="end", type=float, default=None)
    ap.add_argument("--no-lighting", action="store_true")
    ap.add_argument("--no-grain", action="store_true")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)

    out = pathlib.Path(args.out) if args.out else None
    if args.scene:
        target = composite_still(
            pathlib.Path(args.scene), pathlib.Path(args.graphic),
            mode=args.mode, at=args.at, scale=args.scale, quad=args.quad,
            lighting=not args.no_lighting, grain=not args.no_grain, out_path=out,
        )
    else:
        target = composite_video(
            pathlib.Path(args.video), pathlib.Path(args.graphic),
            mode=args.mode, at=args.at, scale=args.scale, quad=args.quad,
            start=args.start, end=args.end,
            lighting=not args.no_lighting, grain=not args.no_grain, out_path=out,
        )
    print(json.dumps({"out": str(target)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

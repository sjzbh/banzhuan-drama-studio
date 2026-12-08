# -*- coding: utf-8 -*-
"""首尾帧一致性检查：这两张图到底是不是"同一个画面"。

只做**本地像素比较**，不调模型、不花钱。三层：

1. **构图**：灰度缩略图的整体差（机位/景别/人物位置）；
2. **局部**：把画面切成网格，逐格比平均色/亮度——细节（脸、手、道具、面包颜色）变了会在这里露出来；
3. **结构**：边缘图差异——轮廓/姿势变了会掉分。

分数低说明首尾帧"不像同一镜"，这种组合送进视频模型，中段只能靠变形过渡。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

SIZE = (160, 90)
GRID = (8, 5)


def _open(path: Path):
    from PIL import Image

    with Image.open(path) as img:
        return img.convert("RGB")


def _center_crop(img, ratio: float):
    width, height = img.size
    current = width / max(1, height)
    if abs(current - ratio) < 0.02:
        return img
    if current > ratio:
        new_width = int(height * ratio)
        left = (width - new_width) // 2
        return img.crop((left, 0, left + new_width, height))
    new_height = int(width / ratio)
    top = (height - new_height) // 2
    return img.crop((0, top, width, top + new_height))


def _histogram_similarity(first, second) -> float:
    scores = []
    for channel in range(3):
        h1 = first.getchannel(channel).histogram()
        h2 = second.getchannel(channel).histogram()
        total1 = sum(h1) or 1
        total2 = sum(h2) or 1
        overlap = sum(min(a / total1, b / total2) for a, b in zip(h1, h2))
        scores.append(overlap)
    return round(sum(scores) / len(scores), 4)


def _gray_layout(first, second) -> tuple[float, float]:
    from PIL import ImageChops

    g1 = first.convert("L")
    g2 = second.convert("L")
    diff = ImageChops.difference(g1, g2)
    pixels = list(diff.getdata())
    mean_diff = sum(pixels) / max(1, len(pixels))
    layout = 1.0 - mean_diff / 255.0
    b1 = sum(g1.getdata()) / max(1, len(g1.getdata()))
    b2 = sum(g2.getdata()) / max(1, len(g2.getdata()))
    return round(layout, 4), round(abs(b1 - b2) / 255.0, 4)


def _cell_similarity(first, second) -> tuple[float, float, str]:
    """按网格比局部色块；返回 (平均相似度, 最差一格相似度, 最差格位置)。"""
    width, height = SIZE
    cols, rows = GRID
    cell_w, cell_h = width // cols, height // rows
    worst_diff = 0.0
    worst_similarity = 1.0
    worst_label = ""
    total = 0.0
    count = 0
    for row in range(rows):
        for col in range(cols):
            box = (col * cell_w, row * cell_h, (col + 1) * cell_w, (row + 1) * cell_h)
            c1 = first.crop(box).resize((8, 8))
            c2 = second.crop(box).resize((8, 8))
            p1 = list(c1.getdata())
            p2 = list(c2.getdata())
            diff = sum(
                abs(a[0] - b[0]) + abs(a[1] - b[1]) + abs(a[2] - b[2])
                for a, b in zip(p1, p2)
            ) / max(1, len(p1) * 3 * 255)
            similarity = 1.0 - diff
            total += similarity
            count += 1
            if diff > worst_diff:
                worst_diff = diff
                worst_similarity = similarity
                horizontal = "左" if col < cols * 0.3 else ("右" if col > cols * 0.7 else "中")
                vertical = "上" if row < rows * 0.3 else ("下" if row > rows * 0.7 else "中")
                worst_label = f"{vertical}{horizontal}"
    return round(total / max(1, count), 4), round(worst_similarity, 4), worst_label


def _edge_similarity(first, second) -> float:
    from PIL import ImageChops, ImageFilter

    e1 = first.convert("L").filter(ImageFilter.FIND_EDGES)
    e2 = second.convert("L").filter(ImageFilter.FIND_EDGES)
    diff = ImageChops.difference(e1, e2)
    pixels = list(diff.getdata())
    mean_diff = sum(pixels) / max(1, len(pixels))
    return round(max(0.0, 1.0 - mean_diff / 96.0), 4)


def compare(first_path: Path | str, last_path: Path | str) -> dict[str, Any]:
    """比较两张图，返回分数、结论和具体差在哪。"""
    first_file = Path(first_path)
    second_file = Path(last_path)
    if not first_file.exists() or not second_file.exists():
        raise FileNotFoundError("对比图不存在")
    first_img = _open(first_file)
    second_img = _open(second_file)
    ratio = first_img.size[0] / max(1, first_img.size[1])
    first_small = _center_crop(first_img, ratio).resize(SIZE)
    second_small = _center_crop(second_img, ratio).resize(SIZE)

    layout, brightness = _gray_layout(first_small, second_small)
    color = _histogram_similarity(first_small, second_small)
    cells, worst_cell_score, worst_cell = _cell_similarity(first_small, second_small)
    edges = _edge_similarity(first_small, second_small)

    score = round(0.35 * layout + 0.25 * color + 0.30 * cells + 0.10 * edges, 4)

    notes: list[str] = []
    if layout < 0.70:
        notes.append("构图差得多（机位/景别/人物位置对不上）")
    if color < 0.72:
        notes.append("整体色彩/色温差得多")
    if cells < 0.78 or worst_cell_score < 0.85:
        notes.append(f"局部细节变了（差异最大在画面{worst_cell or '中央'}）")
    if edges < 0.45:
        notes.append("轮廓/姿势变了")
    if brightness > 0.18:
        notes.append("明暗差得多")
    if score >= 0.82:
        verdict = "一致"
    elif score >= 0.68:
        verdict = "有差异"
    else:
        verdict = "差异大"
    # 整张图大片相同会把分数拉高；只要有一格明显变了（脸、手、道具颜色），就不算一致
    if worst_cell_score < 0.85 and verdict == "一致":
        verdict = "有差异"
    return {
        "score": score,
        "verdict": verdict,
        "layout": layout,
        "color": color,
        "cells": cells,
        "worstCellScore": worst_cell_score,
        "worstCell": worst_cell,
        "edges": edges,
        "brightness": brightness,
        "notes": notes,
        "note": (
            "；".join(notes)
            if notes
            else (
                "构图、色彩、局部细节和轮廓都接近，可以直接当首尾帧"
                if verdict == "一致"
                else "整体接近但不完全一致；首尾帧的差异会被视频放大，建议用首帧派生的尾帧再确认一次"
            )
        ),
    }


def describe(result: dict[str, Any]) -> str:
    return f"与首帧 {round(float(result.get('score') or 0) * 100)}%（{result.get('verdict')}）：{result.get('note')}"

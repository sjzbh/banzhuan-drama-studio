"""从角色定妆图抠出 2.5D 人群 sprite（grabCut，无 rembg 依赖）。

用法：
    python tools/cutout_crowd_sprites.py
"""

from __future__ import annotations

import argparse
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
ITEMS = [
    (
        "vendor",
        Path("C:/Users/30244/AppData/Local/BanzhuanStudio/vault/images/0327-面包商贩-·-角色图-·-Seedream.jpg"),
        (300, 60, 1480, 2290),
        [(870, 250), (870, 700), (870, 1100), (870, 1550), (870, 2150)],
    ),
    (
        "newsboy",
        Path("C:/Users/30244/AppData/Local/BanzhuanStudio/vault/images/0329-报童-·-新造型-·-Seedream.jpg"),
        (320, 60, 1440, 2290),
        [(800, 300), (800, 800), (800, 1500), (800, 2100)],
    ),
]


def cutout(image_path: Path, rect: tuple[int, int, int, int], seeds: list[tuple[int, int]]) -> Image.Image:
    data = np.fromfile(str(image_path), dtype=np.uint8)
    image = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if image is None:
        raise FileNotFoundError(image_path)
    h, w = image.shape[:2]
    mask = np.full((h, w), cv2.GC_PR_BGD, np.uint8)
    x0, y0, x1, y1 = rect
    mask[: max(0, y0), :] = cv2.GC_BGD
    mask[min(h, y1) :, :] = cv2.GC_BGD
    mask[:, : max(0, x0)] = cv2.GC_BGD
    mask[:, min(w, x1) :] = cv2.GC_BGD
    # 人物大致范围设为“可能前景”；再用脸/衣/裤/鞋的种子点钉住前景。
    mask[y0 + 40 : y1 - 40, x0 + 40 : x1 - 40] = cv2.GC_PR_FGD
    for sx, sy in seeds:
        cv2.circle(mask, (sx, sy), 40, cv2.GC_FGD, -1)
    bgd = np.zeros((1, 65), np.float64)
    fgd = np.zeros((1, 65), np.float64)
    cv2.grabCut(image, mask, None, bgd, fgd, 8, cv2.GC_INIT_WITH_MASK)
    alpha = np.where((mask == cv2.GC_FGD) | (mask == cv2.GC_PR_FGD), 255, 0).astype(np.uint8)
    kernel = np.ones((5, 5), np.uint8)
    alpha = cv2.morphologyEx(alpha, cv2.MORPH_OPEN, kernel)
    alpha = cv2.morphologyEx(alpha, cv2.MORPH_CLOSE, kernel)
    # 填内部洞（grabCut 常把浅色衣服判成背景，形成白洞）
    contours, _ = cv2.findContours(alpha, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if contours:
        filled = np.zeros_like(alpha)
        cv2.drawContours(filled, contours, -1, 255, -1)
        alpha = filled
    # 收边：二值化 + 腐蚀，去掉背景亮边/白边，再轻微羽化
    alpha = np.where(alpha > 220, 255, 0).astype(np.uint8)
    alpha = cv2.erode(alpha, np.ones((3, 3), np.uint8), iterations=2)
    alpha = cv2.GaussianBlur(alpha, (3, 3), 0)
    rgba = cv2.cvtColor(image, cv2.COLOR_BGR2RGBA)
    rgba[:, :, 3] = alpha
    ys, xs = np.where(alpha > 8)
    if len(xs) == 0:
        raise RuntimeError(f"没有抠出前景：{image_path}")
    box = (max(0, xs.min() - 4), max(0, ys.min() - 4), min(w, xs.max() + 5), min(h, ys.max() + 5))
    return Image.fromarray(rgba, "RGBA").crop(box)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="docs/sprites")
    args = parser.parse_args(argv)
    out_dir = ROOT / args.out
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, path, rect, seeds in ITEMS:
        sprite = cutout(path, rect, seeds)
        png = out_dir / f"{name}.png"
        sprite.save(png)
        sprite.transpose(Image.Transpose.FLIP_LEFT_RIGHT).save(out_dir / f"{name}_flip.png")
        print(f"{name}: {sprite.size} -> {png}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

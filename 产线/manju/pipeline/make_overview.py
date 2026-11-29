"""把本项目的所有角色图拼成一张总览图。"""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
from _paths import MANJU_ROOT

CH = MANJU_ROOT / "work/pipeline_out/artifacts/_chars"
RF = MANJU_ROOT / "work/pipeline_out/artifacts/_refs"
OUT = MANJU_ROOT / "work/pipeline_out/artifacts/_refs/总览_所有产出.jpg"

ITEMS = [
    ("沈砚 三视图", CH / "沈砚_sheet.jpg"),
    ("沈砚 立绘(黑白)", CH / "沈砚_portrait.jpg"),
    ("沈砚 彩色v1", CH / "沈砚_color.jpg"),
    ("沈砚 彩色v2", CH / "沈砚_color_v2.jpg"),
    ("沈禾 三视图(失败)", CH / "沈禾_sheet.jpg"),
    ("沈禾 立绘(黑白)", CH / "沈禾_portrait.jpg"),
    ("沈禾 彩色", CH / "沈禾_color.jpg"),
    ("周通判 三视图", CH / "周通判_sheet.jpg"),
    ("周通判 彩色", CH / "周通判_color.jpg"),
    ("钱惟善 三视图", CH / "钱惟善_sheet.jpg"),
    ("钱惟善 彩色", CH / "钱惟善_color.jpg"),
    ("姜月初(教程提示词)", RF / "姜月初_教程提示词产出.jpg"),
]

TH = 460          # 缩略图高度
COLS = 4
PAD = 16
LABEL_H = 34
FONT = "C:/Windows/Fonts/msyh.ttc"

tiles = []
for label, p in ITEMS:
    if not p.exists():
        print("缺失:", p.name); continue
    im = Image.open(p).convert("RGB")
    w = int(im.width * TH / im.height)
    tiles.append((label, im.resize((w, TH), Image.LANCZOS)))

if not tiles:
    raise SystemExit("没有图片")

rows = (len(tiles) + COLS - 1) // COLS
col_w = [0] * COLS
for i, (_, im) in enumerate(tiles):
    c = i % COLS
    col_w[c] = max(col_w[c], im.width)
total_w = sum(col_w) + PAD * (COLS + 1)
total_h = rows * (TH + LABEL_H + PAD) + PAD

canvas = Image.new("RGB", (total_w, total_h), (24, 24, 28))
dr = ImageDraw.Draw(canvas)
try:
    f = ImageFont.truetype(FONT, 22)
except Exception:
    f = ImageFont.load_default()

y = PAD
for r in range(rows):
    x = PAD
    row_items = tiles[r * COLS:(r + 1) * COLS]
    for c, (label, im) in enumerate(row_items):
        canvas.paste(im, (x, y))
        dr.text((x + 4, y + TH + 6), label, font=f, fill=(225, 225, 230))
        x += col_w[c] + PAD
    y += TH + LABEL_H + PAD

canvas.save(OUT, quality=90)
print("saved", OUT, canvas.size, f"{OUT.stat().st_size/1024:.0f}KB")

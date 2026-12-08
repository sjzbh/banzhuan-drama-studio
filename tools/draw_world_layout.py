"""画一张奥斯尔洛「集市 → 主街 → 协会」的俯视布局图。

这不是美术图，是生产图：
- 定路网、地标、光向、机位；
- 给世界母版/场景卡裁切用；
- 程序绘制，不花生图额度。

用法：
    python tools/draw_world_layout.py
    python tools/draw_world_layout.py --out docs/layout_奥斯尔洛.png
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

W, H = 2400, 1500
FONT_REG = "C:/Windows/Fonts/msyh.ttc"
FONT_BOLD = "C:/Windows/Fonts/msyhbd.ttc"

INK = (43, 35, 26, 255)
INK_SOFT = (92, 76, 58, 255)
PAPER = (247, 241, 227, 255)
PAPER_DARK = (236, 226, 205, 255)
ROAD = (214, 198, 168, 255)
ROAD_EDGE = (150, 128, 98, 255)
PLAZA = (232, 220, 196, 255)
BUILD = (190, 172, 146, 255)
BUILD_EDGE = (108, 88, 64, 255)
INDUSTRY = (176, 190, 190, 255)
ASSOC = (176, 146, 112, 255)
GOLD = (200, 160, 75, 255)
STALL = (176, 122, 74, 255)
CAM_A = (47, 111, 142, 255)
CAM_B = (122, 82, 150, 255)
SUN = (217, 131, 36, 255)
GREEN = (110, 128, 86, 255)


def _font(size: int, bold: bool = False):
    return ImageFont.truetype(FONT_BOLD if bold else FONT_REG, size)


def _text(draw, xy, text, size=24, fill=INK, bold=False, anchor="la", bg=None, pad=8):
    f = _font(size, bold)
    if bg:
        box = draw.textbbox(xy, text, font=f, anchor=anchor)
        draw.rounded_rectangle(
            (box[0] - pad, box[1] - pad // 2, box[2] + pad, box[3] + pad // 2),
            radius=6,
            fill=bg,
        )
    draw.text(xy, text, font=f, fill=fill, anchor=anchor)


def _arrow(draw, start, end, color, width=4, head=18):
    x1, y1 = start
    x2, y2 = end
    angle = math.atan2(y2 - y1, x2 - x1)
    left = (x2 - head * math.cos(angle - 0.42), y2 - head * math.sin(angle - 0.42))
    right = (x2 - head * math.cos(angle + 0.42), y2 - head * math.sin(angle + 0.42))
    draw.line((x1, y1, x2, y2), fill=color, width=width)
    draw.polygon([(x2, y2), left, right], fill=color)


def _camera(overlay, draw, pos, look, fov_deg, label, color):
    x, y = pos
    lx, ly = look
    base = math.atan2(ly - y, lx - x)
    half = math.radians(fov_deg / 2)
    length = 360
    left = (x + length * math.cos(base - half), y + length * math.sin(base - half))
    right = (x + length * math.cos(base + half), y + length * math.sin(base + half))
    odraw = ImageDraw.Draw(overlay)
    odraw.polygon([pos, left, right], fill=(color[0], color[1], color[2], 46))
    draw.line([pos, left], fill=color, width=2)
    draw.line([pos, right], fill=color, width=2)
    draw.ellipse((x - 11, y - 11, x + 11, y + 11), fill=PAPER, outline=color, width=4)
    draw.line((x - 6, y, x + 6, y), fill=color, width=3)
    draw.line((x, y - 6, x, y + 6), fill=color, width=3)
    _text(draw, (x + 18, y - 20), label, 20, color, bold=True, bg=(247, 241, 227, 235))


def _building(draw, x, y, w, h):
    draw.rectangle((x, y, x + w, y + h), fill=BUILD, outline=BUILD_EDGE, width=3)
    # 简单屋顶线，避免像纯色块
    draw.line((x + 12, y + 12, x + w - 12, y + 12), fill=(150, 128, 98, 255), width=2)
    draw.line((x + 12, y + 20, x + w - 50, y + 20), fill=(150, 128, 98, 255), width=1)


def _stall(draw, x, y, w=66, h=42, striped=True):
    draw.rectangle((x, y, x + w, y + h), fill=STALL, outline=(90, 58, 34, 255), width=2)
    if striped:
        step = 12
        for i in range(x + 2, x + w - 2, step * 2):
            draw.rectangle((i, y + 3, min(i + step, x + w - 3), y + 12), fill=(228, 204, 170, 255))


def _cylinder(draw, cx, cy, r, h):
    draw.rectangle((cx - r, cy - h, cx + r, cy), fill=INDUSTRY, outline=(80, 90, 90, 255), width=3)
    draw.ellipse((cx - r, cy - h - r * 0.32, cx + r, cy - h + r * 0.32), fill=(200, 212, 210, 255), outline=(80, 90, 90, 255), width=2)
    draw.ellipse((cx - r, cy - r * 0.32, cx + r, cy + r * 0.32), fill=(160, 174, 174, 255), outline=(80, 90, 90, 255), width=2)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="docs/layout_奥斯尔洛_集市到主街.png")
    args = parser.parse_args(argv)
    out = Path(args.out)
    if not out.is_absolute():
        out = Path(__file__).resolve().parent.parent / out
    out.parent.mkdir(parents=True, exist_ok=True)

    img = Image.new("RGBA", (W, H), PAPER)
    draw = ImageDraw.Draw(img)

    # ── 底板 / 边框 ────────────────────────────────────────────────
    draw.rounded_rectangle((60, 150, W - 60, 1370), radius=18, fill=(249, 244, 232, 255), outline=(80, 64, 48, 255), width=4)

    # ── 同一条长街：南段集市 → 北段主街 → 协会 ────────────────────
    # 原文是“长街”，不是独立广场；集市和主街共用一条南北向街道。
    draw.rectangle((1040, 420, 1320, 1320), fill=ROAD, outline=ROAD_EDGE, width=4)
    draw.rectangle((1044, 1000, 1316, 1316), fill=(219, 202, 172, 255))
    for y in range(450, 1316, 46):
        draw.line((1048, y, 1312, y), fill=(190, 172, 144, 255), width=1)
    draw.line((1180, 440, 1180, 1300), fill=(200, 184, 154, 255), width=2)
    # 两条横向小巷
    for y in (700, 850):
        draw.rectangle((640, y, 1040, y + 56), fill=ROAD, outline=ROAD_EDGE, width=3)
        draw.rectangle((1320, y, 1760, y + 56), fill=ROAD, outline=ROAD_EDGE, width=3)

    # ── 协会广场 + 塔 ─────────────────────────────────────────────
    draw.rectangle((980, 240, 1380, 420), fill=PLAZA, outline=ROAD_EDGE, width=4)
    draw.ellipse((1100, 270, 1260, 430), fill=ASSOC, outline=(84, 60, 40, 255), width=5)
    draw.ellipse((1128, 298, 1232, 402), fill=(196, 170, 130, 255), outline=GOLD, width=6)
    draw.ellipse((1160, 330, 1200, 370), fill=(120, 88, 54, 255), outline=(84, 60, 40, 255), width=3)
    _arrow(draw, (1180, 330), (1180, 250), GOLD, width=4, head=14)

    # ── 两侧建筑 ─────────────────────────────────────────────────
    for x, y, w, h in [
        (700, 450, 320, 120), (700, 600, 320, 80), (700, 780, 320, 60), (700, 920, 320, 70),
        (1340, 450, 320, 120), (1340, 600, 320, 80), (1340, 780, 320, 60), (1340, 920, 320, 70),
    ]:
        _building(draw, x, y, w, h)

    # ── 集市长街：摊位沿街两侧，不是独立广场 ─────────────────────
    for row in range(5):
        y = 1030 + row * 52
        _stall(draw, 1052, y, 62, 38)
        _stall(draw, 1246, y, 62, 38)
    # 面包摊（★）：左侧中段，金色描边
    draw.rectangle((1052, 1134, 1114, 1172), outline=SUN, width=4)
    _text(draw, (900, 1124), "面包摊 ★", 22, (150, 90, 30, 255), bold=True, bg=(247, 241, 227, 240))
    draw.line((1000, 1140, 1052, 1152), fill=(150, 90, 30, 255), width=2)
    # 报童：流动叫卖，不设固定报摊
    draw.ellipse((1270, 936, 1300, 966), fill=(228, 204, 170, 255), outline=(90, 58, 34, 255), width=2)
    draw.line((1285, 966, 1285, 982), fill=(90, 58, 34, 255), width=2)
    draw.line((1285, 976, 1274, 988), fill=(90, 58, 34, 255), width=2)
    draw.line((1285, 976, 1296, 988), fill=(90, 58, 34, 255), width=2)
    _text(draw, (1340, 1004), "报童（流动）", 18, INK_SOFT, bold=True, bg=(247, 241, 227, 235))
    draw.line((1338, 1012, 1302, 970), fill=INK_SOFT, width=2)
    # 魔导步行机通道：主街右侧，虚线
    for y in range(980, 440, -36):
        draw.line((1282, y, 1282, y - 18), fill=(110, 82, 54, 180), width=3)
    _text(draw, (1338, 720), "魔导步行机通道", 17, (110, 82, 54, 255), bg=(247, 241, 227, 235))
    draw.line((1336, 730, 1290, 720), fill=(110, 82, 54, 255), width=2)

    # ── 工业园区（西北） ─────────────────────────────────────────
    draw.rounded_rectangle((250, 300, 640, 780), radius=16, fill=(226, 228, 218, 255), outline=(120, 110, 90, 255), width=4)
    _cylinder(draw, 340, 520, 42, 150)
    _cylinder(draw, 460, 500, 50, 190)
    _cylinder(draw, 565, 560, 38, 130)
    draw.line((340, 520, 565, 560), fill=(110, 120, 118, 255), width=6)
    draw.line((460, 500, 640, 470), fill=(110, 120, 118, 255), width=5)
    _text(draw, (268, 312), "工业园区", 24, (70, 80, 78, 255), bold=True, bg=(236, 238, 228, 240))
    _text(draw, (268, 348), "高炉 / 地脉塔 / 彩色辉光", 17, (90, 100, 96, 255), bg=(236, 238, 228, 235))

    # ── 城镇边界 / 零散树木 ─────────────────────────────────────
    draw.line((120, 980, 120, 1250), fill=(140, 120, 92, 255), width=6)
    draw.line((W - 120, 980, W - 120, 1250), fill=(140, 120, 92, 255), width=6)
    for x, y in [(640, 1080), (1560, 1060), (620, 1220), (1580, 1230), (1700, 620), (600, 560)]:
        draw.ellipse((x - 18, y - 18, x + 18, y + 18), fill=GREEN, outline=(70, 88, 54, 255), width=2)

    # ── 阴影 / 机位半透明层 ─────────────────────────────────────
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    for x, y, w, h in [
        (700, 450, 320, 120), (700, 600, 320, 80), (700, 780, 320, 60), (700, 920, 320, 70),
        (1340, 450, 320, 120), (1340, 600, 320, 80), (1340, 780, 320, 60), (1340, 920, 320, 70),
    ]:
        odraw.polygon(
            [(x, y + h), (x + 18, y + h - 18), (x + w + 18, y + h - 18), (x + w, y + h)],
            fill=(70, 55, 40, 38),
        )
        odraw.polygon(
            [(x + w, y), (x + w + 18, y - 18), (x + w + 18, y + h - 18), (x + w, y + h)],
            fill=(70, 55, 40, 28),
        )
    _camera(overlay, draw, (1180, 1300), (1180, 900), 55, "CAM A 集市 → 主街", CAM_A)
    _camera(overlay, draw, (1180, 820), (1180, 380), 45, "CAM B 主街 → 协会", CAM_B)
    img = Image.alpha_composite(img, overlay)
    draw = ImageDraw.Draw(img)

    # ── 步行动线 / 协会塔视线 ───────────────────────────────────
    for y in range(1260, 400, -44):
        draw.line((1180, y, 1180, y - 22), fill=(47, 111, 142, 190), width=4)
    _arrow(draw, (1180, 1260), (1180, 400), (47, 111, 142, 170), width=3, head=16)

    # ── 区域标签 ─────────────────────────────────────────────────
    _text(draw, (690, 1000), "集市长街 / SCN-0001", 26, INK, bold=True, bg=(247, 241, 227, 240))
    _text(draw, (690, 1036), "同一长街南段 · 木板摊 / 人群 / 面粉灰尘", 18, INK_SOFT, bg=(247, 241, 227, 235))
    draw.line((930, 1048, 1050, 1078), fill=INK_SOFT, width=2)
    _text(draw, (1330, 470), "主街 / SCN-0002（北段）", 24, INK, bold=True, bg=(247, 241, 227, 240))
    _text(draw, (1330, 506), "同一条长街 · 向北到协会", 18, INK_SOFT, bg=(247, 241, 227, 235))
    draw.line((1332, 522, 1318, 560), fill=INK_SOFT, width=2)
    _text(draw, (1010, 230), "魔女协会", 26, (84, 60, 40, 255), bold=True, anchor="ma", bg=(247, 241, 227, 240))
    _text(draw, (1010, 266), "道路尽头 / 铜环塔", 18, (110, 82, 54, 255), anchor="ma", bg=(247, 241, 227, 235))

    # ── 太阳方向 / 指北针 ───────────────────────────────────────
    sx, sy = 300, 1250
    draw.ellipse((sx - 34, sy - 34, sx + 34, sy + 34), fill=(250, 220, 160, 255), outline=SUN, width=4)
    for i in range(8):
        a = i * math.pi / 4
        draw.line((sx + 42 * math.cos(a), sy + 42 * math.sin(a), sx + 62 * math.cos(a), sy + 62 * math.sin(a)), fill=SUN, width=5)
    _arrow(draw, (sx + 30, sy - 30), (sx + 170, sy - 170), SUN, width=5, head=18)
    _text(draw, (sx, sy + 80), "太阳：西南 / 高度角 55°", 20, (150, 90, 30, 255), bold=True, anchor="ma", bg=(247, 241, 227, 240))
    _text(draw, (sx, sy + 110), "阴影向东北 · 所有场景卡同一光向", 17, INK_SOFT, anchor="ma", bg=(247, 241, 227, 235))

    nx, ny = 2180, 280
    draw.ellipse((nx - 54, ny - 54, nx + 54, ny + 54), fill=(249, 244, 232, 255), outline=INK, width=3)
    _arrow(draw, (nx, ny + 28), (nx, ny - 34), INK, width=4, head=14)
    _text(draw, (nx, ny - 16), "N", 26, INK, bold=True, anchor="mm")

    # ── 右侧衔接说明 ─────────────────────────────────────────────
    panel = (1760, 520, 2290, 1260)
    draw.rounded_rectangle(panel, radius=14, fill=(252, 248, 238, 255), outline=(90, 72, 54, 255), width=3)
    px = panel[0] + 28
    _text(draw, (px, panel[1] + 24), "衔接点 / CONTINUITY", 24, INK, bold=True)
    _text(draw, (px, panel[1] + 62), "同一世界母版裁切 · 不独立生图", 18, INK_SOFT)
    draw.line((px, panel[1] + 94, panel[2] - 28, panel[1] + 94), fill=(150, 128, 98, 255), width=2)
    bullets = [
        ("长街", "集市=南段，主街=北段，连续无广场边界"),
        ("A → B", "协会塔始终在道路尽头"),
        ("集市镜末尾", "塔在画面上方，留出剪影"),
        ("主街镜开头", "塔在相同位置，观众自己接上"),
        ("报童", "流动叫卖，不设固定报摊"),
        ("工业园", "北部偏西（原文只写北部）"),
        ("协会塔", "塔形为设计假设，可改"),
        ("光向", "西南 → 东北，阴影一致"),
        ("禁止", "赛博霓虹 / 玻璃幕墙 / 未来都市"),
    ]
    y = panel[1] + 116
    for key, value in bullets:
        _text(draw, (px, y), key, 17, (110, 82, 54, 255), bold=True)
        _text(draw, (px + 128, y), value, 16, INK_SOFT)
        y += 34
    # 色板
    y += 10
    _text(draw, (px, y), "色板 / PALETTE", 17, (110, 82, 54, 255), bold=True)
    y += 28
    palette = ["#f2e2c4", "#c9a66b", "#8a5a3b", "#5b4636", "#c8a04b"]
    for i, color in enumerate(palette):
        x = px + i * 88
        rgb = tuple(int(color[j:j + 2], 16) for j in (1, 3, 5))
        draw.rounded_rectangle((x, y, x + 46, y + 30), radius=5, fill=rgb, outline=(90, 72, 54, 255), width=2)
        _text(draw, (x, y + 36), color.upper(), 12, INK_SOFT)
    # 机位 / 裁切
    y += 82
    draw.line((px, y, panel[2] - 28, y), fill=(150, 128, 98, 255), width=2)
    _text(draw, (px, y + 16), "机位", 17, (110, 82, 54, 255), bold=True)
    _text(draw, (px + 78, y + 16), "CAM A 55° / CAM B 45°", 17, INK_SOFT)
    _text(draw, (px, y + 52), "裁切", 17, (110, 82, 54, 255), bold=True)
    _text(draw, (px + 78, y + 52), "集市卡 = 前景；主街卡 = 中景/背景", 16, INK_SOFT)

    # ── 底部图例 / 比例尺 ───────────────────────────────────────
    legend_y = 1432
    items = [
        (PAPER_DARK, "集市长街"),
        (ROAD, "主街 / 巷道"),
        (BUILD, "建筑"),
        (INDUSTRY, "工业"),
        (ASSOC, "协会"),
        (CAM_A, "机位 A"),
        (CAM_B, "机位 B"),
        (SUN, "光向"),
    ]
    x = 90
    for color, label in items:
        draw.rectangle((x, legend_y - 10, x + 22, legend_y + 12), fill=color, outline=INK_SOFT, width=2)
        _text(draw, (x + 30, legend_y - 12), label, 18, INK_SOFT)
        x += 30 + (len(label) * 18) + 30

    draw.line((1780, legend_y + 2, 2160, legend_y + 2), fill=INK_SOFT, width=3)
    for i in range(3):
        x = 1780 + i * 190
        draw.line((x, legend_y - 8, x, legend_y + 12), fill=INK_SOFT, width=3)
        _text(draw, (x, legend_y + 22), f"{i * 25}m", 16, INK_SOFT, anchor="ma")
    _text(draw, (1970, legend_y + 48), "约 0–50m（示意）", 15, INK_SOFT, anchor="ma")

    # ── 标题 / 注记 ─────────────────────────────────────────────
    _text(draw, (90, 36), "奥斯尔洛 · 集市到主街", 48, INK, bold=True)
    _text(draw, (92, 96), "同一长街：集市南段 → 主街北段 → 协会 / 机位 A→B / 同一光向", 22, INK_SOFT)
    _text(
        draw,
        (W - 90, 96),
        "母版取景：集市前景 → 主街纵深 → 协会塔背景",
        20,
        (110, 82, 54, 255),
        anchor="ra",
        bg=(247, 241, 227, 235),
    )

    img.convert("RGB").save(out, quality=95)
    print(f"written: {out}")

    spec = {
        "world": "奥斯尔洛",
        "version": 1,
        "canvas": [W, H],
        "north": "up",
        "axis": "market_south_to_association_north",
        "sun": {"azimuth": "西南", "elevation_deg": 55, "shadow": "东北", "note": "原文未写方位，设计值"},
        "locations": [
            {"id": "SCN-0001", "name": "奥斯尔洛集市街", "kind": "market", "rect": [1040, 1000, 280, 320], "camera": "CAM-A"},
            {"id": "SCN-0002", "name": "奥斯尔洛主街", "kind": "street", "rect": [1040, 420, 280, 580], "camera": "CAM-B"},
        ],
        "landmarks": [
            {"id": "LM-ASSOC", "name": "魔女协会塔", "kind": "tower", "pos": [1180, 310], "note": "原文只说道路尽头；塔形为设计假设"},
            {"id": "LM-INDUSTRY", "name": "工业园区", "kind": "industrial", "rect": [250, 300, 390, 480], "note": "原文只写北部；此处为北部偏西"},
            {"id": "LM-BREAD", "name": "面包摊", "kind": "stall", "pos": [1083, 1153]},
            {"id": "LM-NEWS", "name": "报童", "kind": "newsboy", "pos": [1285, 951], "note": "流动叫卖，非固定报摊"},
            {"id": "LM-WALKER", "name": "魔导步行机通道", "kind": "lane", "rect": [1270, 440, 24, 540]},
        ],
        "cameras": [
            {"id": "CAM-A", "pos": [1180, 1300], "look": [1180, 900], "fov_deg": 55, "shot": "集市→主街"},
            {"id": "CAM-B", "pos": [1180, 820], "look": [1180, 380], "fov_deg": 45, "shot": "主街→协会"},
        ],
        "locks": {
            "time": "正午",
            "light": "西南高角度硬光，阴影向东北",
            "palette": ["#f2e2c4", "#c9a66b", "#8a5a3b", "#5b4636", "#c8a04b"],
            "architecture": "魔导工业：木石结构 + 黄铜/铸铁细节；协会塔为石塔 + 铜环",
            "forbidden": ["赛博霓虹", "玻璃幕墙", "未来都市", "换建筑风格"],
            "assumptions": [
                "协会塔形（铜环塔）为设计假设",
                "太阳西南 55° 为设计值，原文只写烈日",
                "木石+黄铜的建筑细节为设计延伸",
                "报童为流动叫卖，不设固定报摊",
            ],
        },
    }
    json_path = out.with_suffix(".json")
    json_path.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"written: {json_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

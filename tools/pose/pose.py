"""把关节坐标画成 OpenPose 控制图（BODY_18）。

为什么要有这一步：
    文字 → 画面 之间缺一层"结构"。抽卡是碰运气，骨架是把"她转身、手撑门框、
    重心在左脚"这类描述固定成几何约束的中间语言。

用法：
    python pose.py            # 渲染 demo_poses 里的几个姿势
    python pose.py my.json    # 渲染 JSON 里的姿势 { "名字": {关节: [x, y], ...} }

坐标是 0–1 的归一化值，(0,0) 左上，x 向右、y 向下。
只给关键关节即可，缺的会跳过。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw

# OpenPose BODY_18 关节点
JOINTS = [
    "nose", "neck",
    "Rshoulder", "Relbow", "Rwrist",
    "Lshoulder", "Lelbow", "Lwrist",
    "Rhip", "Rknee", "Rankle",
    "Lhip", "Lknee", "Lankle",
    "Reye", "Leye", "Rear", "Lear",
]

# 骨架连线（索引对应 JOINTS）
LIMBS = [
    (1, 2), (1, 5), (2, 3), (3, 4), (5, 6), (6, 7),
    (1, 8), (8, 9), (9, 10), (1, 11), (11, 12), (12, 13),
    (1, 0), (0, 14), (14, 16), (0, 15), (15, 17),
]

# 标准配色（接近 controlnet 的 openpose 渲染）
COLORS = [
    (255, 0, 0), (255, 85, 0), (255, 170, 0), (255, 255, 0), (170, 255, 0), (85, 255, 0),
    (0, 255, 0), (0, 255, 85), (0, 255, 170), (0, 255, 255), (0, 170, 255), (0, 85, 255),
    (0, 0, 255), (85, 0, 255), (170, 0, 255), (255, 0, 255), (255, 0, 170), (255, 0, 85),
]

STICK = 14


def render(pose: dict[str, list[float]], size: int = 1024, bg: int = 0) -> Image.Image:
    image = Image.new("RGB", (size, size), (bg, bg, bg))
    draw = ImageDraw.Draw(image)
    points: dict[int, tuple[float, float]] = {}
    for index, name in enumerate(JOINTS):
        value = pose.get(name)
        if not value or len(value) < 2:
            continue
        points[index] = (float(value[0]) * size, float(value[1]) * size)

    for order, (a, b) in enumerate(LIMBS):
        if a not in points or b not in points:
            continue
        draw.line([points[a], points[b]], fill=COLORS[order % len(COLORS)], width=STICK)
    for index, point in points.items():
        r = 9
        draw.ellipse([point[0] - r, point[1] - r, point[0] + r, point[1] + r], fill=(255, 255, 255))
    return image


def main(argv: list[str]) -> None:
    out_dir = Path(r"<workspace>\.tmp\lora-gen\poses")
    out_dir.mkdir(parents=True, exist_ok=True)

    if len(argv) > 1:
        data = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    else:
        data = DEMO_POSES

    for name, pose in data.items():
        image = render(pose)
        path = out_dir / f"{name}.png"
        image.save(path)
        print(f"{name:24s} -> {path}")


# ---------------------------------------------------------------------------
# 示例：仙侠题材常见的三种调度
# 这些坐标是手摆的，目的是说明"姿势可以被写成数字"，不是唯一解。
# ---------------------------------------------------------------------------
DEMO_POSES: dict[str, dict[str, list[float]]] = {
    # 正面站立、负手（双手背在身后）——"她站在崖边，衣袂不动"
    "01-负手而立": {
        "nose": [0.500, 0.150], "neck": [0.500, 0.210],
        "Rshoulder": [0.440, 0.225], "Relbow": [0.400, 0.330], "Rwrist": [0.455, 0.400],
        "Lshoulder": [0.560, 0.225], "Lelbow": [0.600, 0.330], "Lwrist": [0.545, 0.400],
        "Rhip": [0.462, 0.445], "Rknee": [0.458, 0.620], "Rankle": [0.452, 0.790],
        "Lhip": [0.538, 0.445], "Lknee": [0.542, 0.620], "Lankle": [0.548, 0.790],
        "Reye": [0.486, 0.140], "Leye": [0.514, 0.140],
        "Rear": [0.468, 0.145], "Lear": [0.532, 0.145],
    },
    # 侧身回眸：身体朝右上，头向左回看——"她停下脚步，回头"
    "02-回眸": {
        "nose": [0.430, 0.150], "neck": [0.470, 0.210],
        "Rshoulder": [0.430, 0.228], "Relbow": [0.395, 0.330], "Rwrist": [0.410, 0.430],
        "Lshoulder": [0.535, 0.222], "Lelbow": [0.590, 0.320], "Lwrist": [0.640, 0.405],
        "Rhip": [0.470, 0.445], "Rknee": [0.490, 0.625], "Rankle": [0.505, 0.795],
        "Lhip": [0.540, 0.440], "Lknee": [0.520, 0.630], "Lankle": [0.500, 0.800],
        "Reye": [0.418, 0.140], "Leye": [0.442, 0.138],
        "Rear": [0.400, 0.145], "Lear": [0.458, 0.142],
    },
    # 拔剑/掐诀：右手抬到胸前，左手垂——"他抬手，剑意起"
    "03-抬手起势": {
        "nose": [0.500, 0.148], "neck": [0.500, 0.208],
        "Rshoulder": [0.440, 0.222], "Relbow": [0.360, 0.280], "Rwrist": [0.330, 0.170],
        "Lshoulder": [0.560, 0.222], "Lelbow": [0.600, 0.330], "Lwrist": [0.615, 0.430],
        "Rhip": [0.462, 0.445], "Rknee": [0.470, 0.625], "Rankle": [0.480, 0.795],
        "Lhip": [0.538, 0.445], "Lknee": [0.530, 0.625], "Lankle": [0.520, 0.795],
        "Reye": [0.486, 0.138], "Leye": [0.514, 0.138],
        "Rear": [0.468, 0.143], "Lear": [0.532, 0.143],
    },
    # 跪地/倒地：重心低、头下垂——"她被击退，单膝触地"
    "04-单膝触地": {
        "nose": [0.520, 0.300], "neck": [0.515, 0.360],
        "Rshoulder": [0.460, 0.375], "Relbow": [0.390, 0.470], "Rwrist": [0.400, 0.600],
        "Lshoulder": [0.570, 0.370], "Lelbow": [0.640, 0.460], "Lwrist": [0.620, 0.580],
        "Rhip": [0.480, 0.590], "Rknee": [0.455, 0.730], "Rankle": [0.430, 0.870],
        "Lhip": [0.550, 0.585], "Lknee": [0.610, 0.680], "Lankle": [0.660, 0.780],
        "Reye": [0.506, 0.290], "Leye": [0.534, 0.290],
        "Rear": [0.488, 0.295], "Lear": [0.552, 0.295],
    },
}


if __name__ == "__main__":
    main(sys.argv)


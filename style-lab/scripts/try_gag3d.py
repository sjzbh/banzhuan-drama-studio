# -*- coding: utf-8 -*-
"""验证 gag3d（3D 国漫喜剧）预设 + 喜剧变形层。

三种镜头，一次跑完：
1. 方块头（头变标准正方体 + 2D 纯白圆眼）
2. 随地大小变（缩成巴掌大，站在桌面上）
3. 2D 白眼特写（无语反应）

跑之前确认工坊在跑（源码版）：http://127.0.0.1:8765/api/health
"""

import json
import sys
import urllib.request

BASE = "http://127.0.0.1:8765"
STYLE = (
    "3D 国漫动画的一帧，允许叠 2D 卡通喜剧符号，不是实拍，也不是整帧平涂；"
    "3D 国漫三渲二喜剧：次世代建模的立体人物，动漫式五官——眼睛大而亮、鼻子极小、嘴型清楚；"
    "皮肤干净通透、保留少量质感；头发成组、有顺光光泽；服装有真实布料与硬表面细节；"
    "电影感体积光、冷蓝霓虹的环境色、浅景深；允许在同一画面里叠加扁平的 2D 卡通喜剧符号"
    "（纯白圆洞眼、O 型嘴、汗滴、黑线、「？！」、方块头）——这些符号是贴在 3D 画面上的第二层，"
    "不是整帧平涂"
)
NEGATIVE = (
    "反向约束（画面不要出现）：实拍真人，真人照片，真实毛孔，整帧 2D 平涂，低模，塑料手办感，"
    "盲盒感，恐怖谷，五官崩坏，换脸，变成另一个人，画面文字，水印。"
)

SHOTS = {
    "gag_cube_head": (
        "内景·会议室，白天。一个二十多岁的年轻男研究员穿着深色西装外套、白衬衫，"
        "站在会议桌旁，手里拿着报告。他的头已经变成一颗边缘干净的标准正方体："
        "正面保留原本的发型轮廓，眼睛是两个纯白圆洞（2D 卡通白眼），嘴巴是一条短线；"
        "身体和服装仍是 3D 渲染的原本质感，头与脖子之间是硬切边。"
        "桌上有水杯、摊开的文件和笔，窗外是冷蓝色城市。"
    ),
    "gag_shrink": (
        "内景·会议室，白天。同一个年轻男研究员整体按成年人原比例缩小到约 15 厘米高"
        "（头身比不变，不是 Q 版大头娃娃），站在桌面上摊开的文件上，"
        "衣服、头发和手里的笔一起按比例缩小，五官与发型保持原样；"
        "旁边是巨大的水杯、笔筒和摊开的文件，会议桌木纹在对比下像广场。"
        "机位压低到桌面高度，浅景深，笑点靠大小对比。"
    ),
    "gag_white_eyes": (
        "内景·会议室，近景特写。白发双马尾的少女坐在会议桌边，被人点名念到，"
        "眼睛变成两个纯白色圆洞（2D 卡通白眼，没有瞳孔没有高光），嘴巴抿成一条短线；"
        "其余五官、皮肤、头发与服装全部保持 3D 渲染的正常质感；"
        "头顶斜上方飘着一个 2D 的「？」符号，扁平矢量质感。"
    ),
}


def post(path, data, timeout=600):
    body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=body, method="POST")
    req.add_header("Content-Type", "application/json; charset=utf-8")
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


for tag, body in SHOTS.items():
    if len(sys.argv) > 1 and sys.argv[1] not in ("all", tag):
        continue
    prompt = f"单帧关键画面，电影级构图，画面只表现一个瞬间。画面比例：16:9。{body}{STYLE}。{NEGATIVE}"
    result = post("/api/generate/image", {
        "prompt": prompt,
        "model": "doubao-seedream-5-5-261028",
        "size": "2048x1152",
        "watermark": False,
        "titleSuffix": "喜剧变形验证-" + tag,
        "extraTags": ["gag3d", "喜剧变形"],
    })
    print(tag, json.dumps(result, ensure_ascii=False)[:600])

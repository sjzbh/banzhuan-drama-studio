"""镜头语言的几何层（staging）：先算空间，再写提示词。

为什么需要这一层
----------------
提示词里原来把景别写成一个固定常数（“中近景＝占画面高度 60% 以上”）。
一旦条件变化，这个常数就不成立：

- 双人对坐中间有餐桌：桌沿吃掉下缘，人物不缩小就会顶到画框，缩小又变成中景；
- 西式长桌两端相距 4 米：中近景同框在光学上无解，只能长焦压缩 / 分切 / 运镜；
- 9:16 竖幅：横向视野只有 16:9 的 0.56 倍，双人并置的中近景同样无解。

所以正确的顺序是：

    距离 / 两人间距 / 中间物 → 机位与焦段约束 → 景别 → 头高 + 裁切点 → 遮挡预算

画面占比是这条链的**结果**，不是可以单独填的参数。本模块只做几何与查表，
不调用模型、不花钱；阈值是工程近似，标定方法见 docs/STAGING.md。

两个核心度量
------------
- ``headRatio``：头部高度 / 画面高度。裁切之后仍然单调、可以在首帧上量，
  因此比“人物占画面高度”更适合当唯一口径（后者在裁切镜头里会退化）。
- ``widthFit``：两人能否在给定机位距离下并置进画面。广角能塞进去，但透视
  会把近端脸拉变形，所以“塞得进去”只算警告，不算合法。
"""

from __future__ import annotations

import re
from typing import Any

# 宽 → 紧。索引越大越紧。
SHOT_SIZES: tuple[str, ...] = (
    "大远景",
    "远景",
    "全景",
    "中全景",
    "中景",
    "中近景",
    "近景",
    "特写",
)

# head: 头高占画面高度的区间；crop: 画框下缘裁在哪里；
# single: 单人最宽处占画面宽度；two: 双人合计占画面宽度。
SHOT_TABLE: dict[str, dict[str, Any]] = {
    "大远景": {"head": (0.00, 0.03), "crop": "环境", "single": (0.02, 0.06), "two": None},
    "远景": {"head": (0.03, 0.06), "crop": "全身或环境", "single": (0.04, 0.10), "two": (0.18, 0.34)},
    "全景": {"head": (0.06, 0.10), "crop": "脚底", "single": (0.08, 0.15), "two": (0.30, 0.46)},
    "中全景": {"head": (0.10, 0.15), "crop": "膝上", "single": (0.12, 0.20), "two": (0.42, 0.56)},
    "中景": {"head": (0.15, 0.22), "crop": "腰 / 胯", "single": (0.18, 0.28), "two": (0.55, 0.72)},
    "中近景": {"head": (0.22, 0.30), "crop": "腋下 / 胸", "single": (0.25, 0.38), "two": (0.70, 0.86)},
    "近景": {"head": (0.30, 0.42), "crop": "胸口", "single": (0.34, 0.50), "two": None},
    "特写": {"head": (0.42, 0.55), "crop": "肩线", "single": (0.45, 0.65), "two": None},
}

# 距离带（机位到主体中点）。只决定“基准景别”，不决定占比。
DISTANCE_BANDS: tuple[tuple[float, str], ...] = (
    (0.7, "亲密"),
    (1.5, "个人"),
    (2.5, "社交"),
    (4.0, "公共"),
    (float("inf"), "远距"),
)

BASE_BY_DISTANCE: dict[str, tuple[str, ...]] = {
    "亲密": ("近景", "特写"),
    "个人": ("中近景", "近景"),
    "社交": ("中景", "中近景"),
    "公共": ("中全景", "中景"),
    "远距": ("远景", "全景"),
}

# 中间物：高度（cm）、下缘预算、上沿上限、是否逼着退景别。
# 关键结论：**家具只吃构图预算，不吃景别**。桌子不会让人变小，只会让画框
# 下缘被占掉；只有“两人间距”和“画幅”才真的改变可用的景别。
BETWEEN: dict[str, dict[str, Any]] = {
    "none": {"label": "无遮挡", "height": 0, "bottom": 0.0, "topLimit": 1.0, "widen": 0},
    "coffee_table": {"label": "茶几 / 矮桌", "height": 40, "bottom": 0.18, "topLimit": 0.72, "widen": 0},
    "table": {"label": "餐桌 / 书桌", "height": 75, "bottom": 0.30, "topLimit": 0.60, "widen": 0},
    "desk": {"label": "书桌 / 办公桌", "height": 75, "bottom": 0.30, "topLimit": 0.60, "widen": 0},
    "counter": {"label": "吧台 / 柜台", "height": 110, "bottom": 0.34, "topLimit": 0.64, "widen": 0},
    "rail": {"label": "栏杆 / 牢门", "height": 100, "bottom": 0.26, "topLimit": 0.58, "widen": 0},
    "glass": {"label": "车窗 / 玻璃", "height": 0, "bottom": 0.0, "topLimit": 1.0, "widen": 0},
    "car": {"label": "车内", "height": 0, "bottom": 0.0, "topLimit": 1.0, "widen": 1},
    "bed": {"label": "床 / 低姿", "height": 45, "bottom": 0.20, "topLimit": 0.75, "widen": 0},
}

# 表演职能：反应镜头要比说话镜头紧一档——这条只作为建议（见 check 里的
# reaction 警告），不参与“可行景别”的集合推导，否则会跟写出来的景别打架。

# 双人并置需要的横向余量：两人肩宽合计 + 一点负空间（3/4 角度下两肩会重叠）。
TWO_SHOT_EXTENT = 0.8
# 可用画宽 ≈ 系数 × 机位距离，按约 26–28mm 的可接受广角估。
# 9:16 横向视野缩到 0.63 倍（这就是竖屏必须用前后纵深/过肩的几何原因）。
WIDTH_FACTOR = 1.55
VERTICAL_WIDTH_FACTOR = 0.98

# 反应幅度换算：人物在画面里的像素高度 ≈ 头高 × 7.5 个头身。
HEAD_TO_BODY = 7.5
# 观众能读到的位移下限（1080p）。
MIN_REACTION_PX = 8.0

REACTION_WORDS = re.compile(r"反应|一愣|愣住|惊|吓|皱眉|回头|转头|抬眼|垂眼|咬唇|后退|后仰|缩肩|松肩|握拳")
# 只有脸部能表达的反应：宽景里会被抹平，必须给到中近景以上。
FACIAL_WORDS = re.compile(r"皱眉|眼角|眼神|嘴角|咬唇|抿嘴|垂眼|抬眼|红眼|鼻翼")
# 过肩/前景遮挡：第二个人只作为前景出现，不算“双人并置”。
DEPTH_WORDS = re.compile(r"过肩|越肩|越过.{0,6}肩|前景.{0,20}(后脑|肩|背影|虚焦)|虚化.{0,14}(肩|后脑|背影)")
# 同框双人：只有明确写“两个人一起入画”时才按双人几何判，避免把群像横移误判。
TWO_SHOT_WORDS = re.compile(r"双人|两人|二人|同框|对坐|并排|并肩|面对面")
# 横移/摇镜/跟拍：同一帧里通常只有一个人。
PAN_WORDS = re.compile(r"横移|平移|摇镜|摇过|跟摇|跟拍|环绕|推轨|移镜|甩镜")
# 手部/道具特写不是“双人同框”，哪怕原文写了两个人。
HAND_WORDS = re.compile(r"掌心|指尖|手部|双手|指节|手背|剑身|葫芦|袖口")
FACE_WORDS = re.compile(r"面部|脸|眼|表情|嘴唇|眉")

BETWEEN_HINTS: tuple[tuple[str, str], ...] = (
    ("counter", r"吧台|柜台|收银台|服务台|讲台"),
    ("rail", r"栏杆|扶手|栅栏|牢门|铁栏|铁窗"),
    ("glass", r"车窗|玻璃窗|橱窗|挡风玻璃|玻璃门"),
    ("car", r"车内|驾驶座|副驾|后座|车厢"),
    ("bed", r"床上|床头|病床|躺在|卧在"),
    ("coffee_table", r"茶几|矮桌"),
    ("table", r"餐桌|饭桌|长桌|会议桌|书桌|办公桌|桌沿|桌面|隔着.{0,4}桌"),
)

# 间距提示：(正则, 两人间距 m, 机位距离 m)
SEPARATION_HINTS: tuple[tuple[str, float, float], ...] = (
    (r"两端|隔着.{0,6}长桌|长桌.{0,4}对坐", 4.0, 3.4),
    (r"隔着.{0,4}(餐桌|饭桌|桌)|对坐|对桌|面对面|对面", 1.5, 1.8),
    (r"并排|并肩|挨着|同侧", 0.7, 1.6),
    (r"贴在|耳边|搂|抱住|拦腰", 0.5, 0.9),
)


def _aspect_is_vertical(aspect: str) -> bool:
    text = str(aspect or "").replace("：", ":").strip()
    match = re.match(r"^(\d+)\s*:\s*(\d+)$", text)
    if not match:
        return False
    return int(match.group(2)) > int(match.group(1))


def shot_index(label: str) -> int:
    """景别在“宽→紧”轴上的位置；认不出返回 -1。

    按**长度降序**匹配，避免“中近景”被认成“近景”、“大远景”被认成“远景”。
    """
    text = str(label or "")
    for index in sorted(range(len(SHOT_SIZES)), key=lambda i: len(SHOT_SIZES[i]), reverse=True):
        if SHOT_SIZES[index] in text:
            return index
    return -1


def shot_of(text: str) -> str:
    """从镜头语言里认出景别（最长匹配，避免“中近景”被认成“近景”）。"""
    index = shot_index(text)
    return SHOT_SIZES[index] if index >= 0 else ""


def band_of(distance: float) -> str:
    for limit, label in DISTANCE_BANDS:
        if distance <= limit:
            return label
    return "远距"


def parse_between(text: str) -> str:
    body = str(text or "")
    for key, pattern in BETWEEN_HINTS:
        if re.search(pattern, body):
            return key
    return "none"


def parse_separation(text: str) -> tuple[float, float]:
    """从文字里猜（两人间距, 机位距离）。猜不到给 0.9 / 1.4。"""
    hint = separation_hint(text)
    return hint if hint else (0.9, 1.4)


def separation_hint(text: str) -> tuple[float, float] | None:
    body = str(text or "")
    for pattern, separation, distance in SEPARATION_HINTS:
        if re.search(pattern, body):
            return separation, distance
    return None


# 反推：写出来的景别本身就在说机位有多远。没有其它线索时用它，别用 1.4m 去
# 判一张特写——那会把所有正常特写都报成“比空间允许的更紧”。
DISTANCE_BY_SIZE: dict[str, float] = {
    "大远景": 12.0,
    "远景": 7.0,
    "全景": 4.5,
    "中全景": 3.0,
    "中景": 2.0,
    "中近景": 1.3,
    "近景": 0.8,
    "特写": 0.5,
}


def staging_from_scene(scene: dict[str, Any], episode: dict[str, Any] | None = None) -> dict[str, Any]:
    """把镜头对象归一成一个几何描述。

    - ``scene["staging"]`` 是拆镜模型给的显式值（最可信）；
    - 否则从 ``setting / prompt / camera`` 里推断，并标 ``explicit=False``，
      推断出来的问题只报警告，不拦生成。
    """
    episode = episode or {}
    raw = scene.get("staging") if isinstance(scene.get("staging"), dict) else {}
    text = " ".join(
        str(scene.get(key) or "") for key in ("setting", "prompt", "videoPrompt", "camera", "action")
    )
    names = [str(name) for name in (scene.get("characters") or []) if str(name).strip()]
    aspect = str(scene.get("aspect") or episode.get("ratio") or "16:9")

    shot_size = str(scene.get("shotSize") or "").strip() or shot_of(text)
    function = str(scene.get("function") or "").strip()
    hint = separation_hint(text)
    size_distance = DISTANCE_BY_SIZE.get(shot_of(shot_size) or shot_size, 0.0)

    explicit = bool(raw) and any(key in raw for key in ("distance", "separation", "between"))
    if explicit:
        between_key = str(raw.get("between") or "none").strip().lower()
        if between_key not in BETWEEN:
            between_key = parse_between(between_key + " " + text)
        try:
            distance = float(raw.get("distance") or 0)
        except (TypeError, ValueError):
            distance = 0.0
        try:
            separation = float(raw.get("separation") or 0)
        except (TypeError, ValueError):
            separation = 0.0
        if distance <= 0:
            distance = (hint[1] if hint else 0.0) or size_distance or 1.4
        if separation <= 0:
            separation = (hint[0] if hint else 0.0) if len(names) >= 2 else 0.0
        angle = str(raw.get("angle") or "").strip()
    else:
        between_key = parse_between(text)
        angle = ""
        if hint:
            separation, distance = hint if len(names) >= 2 else (0.0, hint[1])
        else:
            # 没写距离时，用写出来的景别反推机位距离，别拿 1.4m 去判特写。
            separation = 0.0
            distance = size_distance or 1.4

    if len(names) < 2:
        separation = 0.0

    subject_text = shot_size + " " + text
    # 过肩不是“双人同框”：第二个人只以前景后脑/肩线出现，紧景别完全合法。
    depth = angle == "over_shoulder" or bool(DEPTH_WORDS.search(subject_text))
    # 横移/摇镜/跟拍：同一帧里通常只有一个人，不能按双人并置去判。
    pan = bool(PAN_WORDS.search(subject_text))
    inferred_two = bool(TWO_SHOT_WORDS.search(subject_text))
    if HAND_WORDS.search(subject_text) and not FACE_WORDS.search(subject_text):
        inferred_two = False
    if "twoShot" in raw:
        two_shot = bool(raw.get("twoShot"))
    else:
        two_shot = inferred_two and not depth and not pan
    two_shot = two_shot and len(names) >= 2
    return {
        "explicit": explicit,
        "shotSize": shot_size,
        "function": function,
        "castCount": len(names),
        "subjectCount": 2 if two_shot else 1,
        "twoShot": two_shot,
        "depth": depth,
        "pan": pan,
        "distance": max(0.3, min(12.0, distance)),
        "separation": max(0.0, min(12.0, separation)),
        "between": between_key,
        "angle": angle,
        "aspect": aspect,
        "vertical": _aspect_is_vertical(aspect),
        "sourceText": text,
    }


def derive(staging: dict[str, Any]) -> dict[str, Any]:
    """由空间描述推出：基准景别、可行景别、头高区间、双人合计宽、遮挡预算。"""
    distance = float(staging.get("distance") or 1.2)
    separation = float(staging.get("separation") or 0.0)
    cast = int(staging.get("subjectCount") or 1)
    between_key = str(staging.get("between") or "none")
    between = BETWEEN.get(between_key, BETWEEN["none"])
    band = band_of(distance)
    base = list(BASE_BY_DISTANCE[band])
    notes: list[str] = []

    # 家具只吃下缘预算；只有模型明确写“中间物很高”才退一档。
    widen = int(between.get("widen") or 0)
    if between["height"] >= 110 and cast == 1:
        notes.append(f"人站在{between['label']}后面，画框下缘被挡住，只拍到胸以上；头高不变。")

    # 双人并置：塞不塞得下只决定“要多广的镜头 / 要不要退机位”，不改变景别——
    # 景别由机位距离决定，横向构图由焦段决定，两者不要混在一起。
    vertical = bool(staging.get("vertical")) or _aspect_is_vertical(str(staging.get("aspect") or ""))
    width_factor = VERTICAL_WIDTH_FACTOR if vertical else WIDTH_FACTOR
    available = width_factor * distance
    required = separation + TWO_SHOT_EXTENT if cast >= 2 else 0.0
    fits = cast < 2 or required <= available
    if cast >= 2 and not fits:
        notes.append(
            f"两人间距 {separation:.1f}m、机位 {distance:.1f}m：并置需要约 {required:.1f}m 画宽，"
            f"这个距离只有约 {available:.1f}m；要么把机位退到 {required / max(width_factor, 0.01):.1f}m，"
            "要么用 20mm 级广角（脸会变形），要么改前后纵深 / 过肩。"
        )
    if cast >= 2 and separation >= 2.5:
        notes.append(
            "两人相距超过 2.5m（长桌/隔房）：同框的中近景在光学上无解，"
            "只能 ①长焦压缩讲距离 ②反打单人讲对峙 ③沿轴推轨讲转移。"
        )

    index_lo = max(0, shot_index(base[0]) - widen)
    index_hi = max(0, shot_index(base[-1]) - widen)
    if index_hi < index_lo:
        index_lo, index_hi = index_hi, index_lo

    feasible = [SHOT_SIZES[i] for i in range(index_lo, index_hi + 1)]
    if cast >= 2:
        # 双人同框比近景更紧基本不成立。
        feasible = [size for size in feasible if shot_index(size) <= shot_index("中近景")]
        if not feasible:
            feasible = ["中景"]
    if cast >= 3:
        feasible = [size for size in feasible if shot_index(size) <= shot_index("中景")] or ["中景"]

    head_lo = min(SHOT_TABLE[size]["head"][0] for size in feasible)
    head_hi = max(SHOT_TABLE[size]["head"][1] for size in feasible)
    two_width = SHOT_TABLE[feasible[-1]]["two"] if cast >= 2 else None

    return {
        "band": band,
        "between": between_key,
        "betweenLabel": between["label"],
        "betweenHeight": between["height"],
        "feasible": feasible,
        "base": base,
        "head": (round(head_lo, 3), round(head_hi, 3)),
        "twoWidth": two_width,
        "bottomBudget": float(between.get("bottom") or 0.0),
        "topLimit": float(between.get("topLimit") or 1.0),
        "notes": notes,
        "widthFactor": width_factor,
        "fits": fits,
        "available": round(available, 2),
        "required": round(required, 2),
    }


def resolve_size(staging: dict[str, Any]) -> str:
    """这一镜最终写进提示词的景别。

    请求的景别在空间里不成立时，取几何算出的最紧可行景别，让首帧和空间自洽；
    偏离本身由 ``check`` 报出来，不在这里静默吞掉。
    """
    geometry = derive(staging)
    shot_size = str(staging.get("shotSize") or "").strip()
    if shot_size not in SHOT_TABLE:
        shot_size = shot_of(shot_size)
    if shot_size not in SHOT_TABLE or shot_size not in geometry["feasible"]:
        shot_size = geometry["feasible"][-1]
    return shot_size


def framing_lock(staging: dict[str, Any], geometry: dict[str, Any] | None = None) -> str:
    """生成首帧时用的构图锁定句。换掉原来“中近景 60% 以上”那种常数。"""
    geometry = geometry or derive(staging)
    subject_count = int(staging.get("subjectCount") or staging.get("castCount") or 0)
    if subject_count <= 0:
        return ""
    shot_size = resolve_size(staging)
    table = SHOT_TABLE[shot_size]
    head_lo, head_hi = table["head"]
    head_px = (round(head_lo * 1080), round(head_hi * 1080))
    parts = [
        f"景别锁定：{shot_size}（{table['crop']}以下出画）；"
        f"头高占画面高度 {head_lo:.0%}–{head_hi:.0%}（1080p 约 {head_px[0]}–{head_px[1]}px），"
        "头顶留白 8%–12%，不要顶到画框。"
    ]
    if staging.get("depth"):
        parts.append(
            "过肩：前景只保留对手的后脑/肩线，虚焦，占画面一角 15%–25%，"
            "不要画成第二个完整的人；主体是画面里说话/反应的那一个。"
        )
    if subject_count >= 2 and table.get("two") and not staging.get("depth"):
        low, high = table["two"]
        parts.append(
            f"双人同框：两人合计占画面宽度 {low:.0%}–{high:.0%}，中间留 15%–25% 负空间，不要挤满。"
        )
    bottom = float(geometry.get("bottomBudget") or 0.0)
    if bottom > 0:
        parts.append(
            f"遮挡预算：{geometry['betweenLabel']}上沿不高于画面 {geometry['topLimit']:.0%}，"
            f"占下缘不超过 {bottom:.0%}；人物头高不因为家具而缩小，桌子和道具围绕人物布置，不要缩到画面角落。"
        )
    for note in geometry.get("notes") or []:
        parts.append(note)
    return " ".join(parts)


def react_shift_px(head_ratio: float, action_m: float, frame_height: int = 1080) -> float:
    """画面里能看到多少像素的位移。低于 8px 观众基本读不到。"""
    body_px = float(head_ratio) * frame_height * HEAD_TO_BODY
    return round(float(action_m) / 1.7 * body_px, 1)


# 头高容差：±20% 以内不算问题。人脸检测会把侧脸/低头判小，卡太死会误报。
FRAMING_TOLERANCE = 0.2


def judge_framing(measure: dict[str, Any], staging: dict[str, Any], tolerance: float = FRAMING_TOLERANCE) -> dict[str, Any]:
    """首帧构图验收：把量出来的头高/留白，和这一镜该有的景别对齐。

    ``measure`` 由 scoring.measure_frame 给出：``head``（头高/画高）、
    ``headroom``（头顶到画框）、``faces``（检出人脸数）。纯函数，不依赖模型。
    """
    size = resolve_size(staging)
    low, high = SHOT_TABLE[size]["head"]
    faces = int(measure.get("faces") or 0)
    head = measure.get("head")
    headroom = measure.get("headroom")
    problems: list[str] = []
    if faces <= 0:
        problems.append("没检出人脸：确认这一镜是不是背影/侧脸，或者人物被裁出画")
    else:
        if head is not None:
            if head < low * (1 - tolerance):
                problems.append(
                    f"头高 {head:.0%} 偏松（目标 {low:.0%}–{high:.0%}）：景别被拉远，人像太小"
                )
            elif head > high * (1 + tolerance):
                problems.append(
                    f"头高 {head:.0%} 偏紧（目标 {low:.0%}–{high:.0%}）：景别被推近，构图会切头"
                )
        if headroom is not None:
            if headroom < 0.04:
                problems.append(f"头顶留白 {headroom:.0%}：头发/头冠会被裁掉")
            elif headroom > 0.25:
                problems.append(f"头顶留白 {headroom:.0%}：人物被压到画面下半，上方空太多")
        if int(staging.get("subjectCount") or 1) >= 2 and faces == 1:
            problems.append("双人同框只检出 1 张脸：另一人可能被裁、背对镜头，或被画成同一个人")
    return {
        "ok": not problems,
        "size": size,
        "target": [low, high],
        "head": head,
        "headroom": headroom,
        "faces": faces,
        "problems": problems,
    }


def check(staging: dict[str, Any], *, frame_height: int = 1080) -> list[dict[str, str]]:
    """几何检查。硬矛盾返回 error，其余返回 warning；调用方决定要不要拦。"""
    geometry = derive(staging)
    shot_size = str(staging.get("shotSize") or "").strip()
    if shot_size not in SHOT_TABLE:
        shot_size = shot_of(shot_size)
    if shot_size not in SHOT_TABLE:
        return []
    index = shot_index(shot_size)
    issues: list[dict[str, str]] = []
    if index < 0:
        return issues
    cast = int(staging.get("subjectCount") or 1)
    cast_count = int(staging.get("castCount") or cast)
    depth = bool(staging.get("depth"))
    pan = bool(staging.get("pan"))
    separation = float(staging.get("separation") or 0.0)
    distance = float(staging.get("distance") or 1.2)
    between = BETWEEN.get(str(staging.get("between") or "none"), BETWEEN["none"])
    vertical = bool(staging.get("vertical")) or _aspect_is_vertical(str(staging.get("aspect") or ""))
    tight = index >= shot_index("中近景")

    explained = False
    if cast >= 2 and tight and separation >= 2.5:
        issues.append(
            {
                "level": "error",
                "code": "staging_no_two_shot",
                "message": (
                    f"两人相距 {separation:.1f}m，却要求{shot_size}同框：这是光学上不存在的镜头。"
                    "改成 ①低机位沿轴长焦压缩（两人各占 12%–20% 画高，桌面占 40%–55%，讲距离）"
                    "②反打单人（头高 22%–30%，桌沿只作下缘 10%–15%，讲对峙）"
                    "③从一人肩后推到另一人（头高 7%→26%，讲转移）。"
                ),
            }
        )
        explained = True
    if not explained and cast >= 2 and index >= shot_index("近景"):
        issues.append(
            {
                "level": "error",
                "code": "staging_two_shot_too_tight",
                "message": f"双人同框不能用{shot_size}：两人至少要到中近景（头高 22%–30%），否则必然裁掉一个人。改为双人中近景，或拆成单人反打。",
            }
        )
        explained = True
    if not explained and distance >= 3.0 and index >= shot_index("近景"):
        issues.append(
            {
                "level": "error",
                "code": "staging_lens_impossible",
                "message": (
                    f"机位距离 {distance:.1f}m 要拍{shot_size}，等效焦距得超过 200mm，室内没有落脚点。"
                    "把机位推到 1.2m 以内，或改成中景/全景并用画面里的距离讲关系。"
                ),
            }
        )
    if between["height"] >= 110 and index >= shot_index("特写"):
        issues.append(
            {
                "level": "error",
                "code": "staging_counter_blocks",
                "message": f"中间有{between['label']}（约 {between['height']}cm），特写会被挡住脖子以下，只剩一张脸悬空；改中近景并让人略微前倾越过台面。",
            }
        )

    # 只拦“明显比空间允许的更紧”：留一档容差，避免 1.5m 拍近景这种边界情况被误报。
    tightest = shot_index(geometry["feasible"][-1])
    if not explained and index > tightest + 1:
        suggestion = "、".join(geometry["feasible"])
        issues.append(
            {
                "level": "warning",
                "code": "staging_size_drift",
                "message": (
                    f"{shot_size}比这个空间允许的更紧：机位 {distance:.1f}m、间距 {separation:.1f}m、"
                    f"画幅 {staging.get('aspect')} 下最紧只能到 {geometry['feasible'][-1]}（可行：{suggestion}）。"
                    "模型会自己改景别或把人裁掉，建议直接写可行景别。"
                ),
            }
        )
    if not geometry.get("fits", True) and cast >= 2:
        issues.append(
            {
                "level": "warning",
                "code": "staging_wide_angle_needed",
                "message": (
                    f"双人并置要 {geometry['required']:.1f}m 画宽，机位 {distance:.1f}m + "
                    f"画幅 {staging.get('aspect')} 只有 {geometry['available']:.1f}m："
                    "要么机位后退、要么用 20mm 级广角（脸会变形），要么改前后纵深 / 过肩。"
                ),
            }
        )
    elif vertical and cast >= 2 and tight:
        issues.append(
            {
                "level": "warning",
                "code": "staging_vertical_two_shot",
                "message": (
                    "竖屏横向视野只有 16:9 的 0.63 倍：双人中近景并置即便塞得下，两侧脸也会被拉伸。"
                    "改前后纵深（一人在前景虚化）、上下站位或过肩。"
                ),
            }
        )
    crowd_tight = (cast_count >= 3 and index >= shot_index("近景")) or (
        cast_count >= 4 and index >= shot_index("中近景")
    )
    if crowd_tight and not pan and not depth:
        issues.append(
            {
                "level": "warning",
                "code": "staging_crowd_tight",
                "message": f"{cast_count} 人同框用{shot_size}，前排会挡死后排；改中景分层站位，或拆成主次两个镜头。",
            }
        )

    function = str(staging.get("function") or "")
    text = str(staging.get("sourceText") or "")
    # 横移/摇镜里景别是变化的，拿一个静态景别去判反应幅度没有意义。
    is_reaction = (function == "reaction" or bool(REACTION_WORDS.search(text))) and not pan
    if is_reaction and index <= shot_index("全景"):
        head = SHOT_TABLE[shot_size]["head"][0]
        shift = react_shift_px(head, 0.10, frame_height)
        if shift < MIN_REACTION_PX:
            issues.append(
                {
                    "level": "warning",
                    "code": "staging_reaction_too_wide",
                    "message": (
                        f"反应镜头放在{shot_size}：人物高约 {head * HEAD_TO_BODY * 100:.0f}% 画高，"
                        f"10cm 的后仰只有约 {shift:.0f}px，观众读不到（低于 {MIN_REACTION_PX:.0f}px）。"
                        "反应单独给中近景，或把动作幅度加大。"
                    ),
                }
            )
    if is_reaction and FACIAL_WORDS.search(text) and SHOT_TABLE[shot_size]["head"][0] < 0.15:
        issues.append(
            {
                "level": "warning",
                "code": "staging_reaction_facial_wide",
                "message": (
                    f"{shot_size}里读不到表情：头高不到 15% 画高（约 {SHOT_TABLE[shot_size]['head'][0] * 1080:.0f}px），"
                    "皱眉/咬唇/眼神这类微表情会被抹平。表情交给中近景或近景，全景只承担身体动作。"
                ),
            }
        )
    return issues


def validate_scene(scene: dict[str, Any], episode: dict[str, Any] | None = None) -> list[dict[str, str]]:
    """给 validate_scenes 用的入口：推断出来的问题降级成 warning。"""
    staging = staging_from_scene(scene, episode)
    issues = check(staging)
    if staging.get("explicit"):
        return issues
    downgraded: list[dict[str, str]] = []
    for item in issues:
        if item["level"] == "error":
            item = dict(item)
            item["level"] = "warning"
            item["message"] = "（按镜头文字推断，未必是拆镜本意）" + item["message"]
        downgraded.append(item)
    return downgraded


def advise(staging: dict[str, Any]) -> str:
    """给拆镜/重拆的提示词用：一句话说清这个空间该怎么拍。"""
    geometry = derive(staging)
    parts = [
        f"空间：机位 {float(staging.get('distance') or 1.2):.1f}m，两人间距 {float(staging.get('separation') or 0.0):.1f}m，"
        f"中间物 {geometry['betweenLabel']}，画幅 {staging.get('aspect')}。",
        f"可行景别：{'、'.join(geometry['feasible'])}（头高 {geometry['head'][0]:.0%}–{geometry['head'][1]:.0%}）。",
    ]
    parts.extend(geometry.get("notes") or [])
    return " ".join(parts)

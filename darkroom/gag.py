"""喜剧变形层（gag layer）：让镜头里「随地大小变」和卡通表情变成可执行的指令。

工坊默认的表演条款是**克制**的：「收着演、不要夸张表情和大动作、情绪靠眼神和呼吸」。
这套写法治正剧很稳，写沙雕喜剧却刚好把笑点掐死——模型会老老实实拍一张「正常」的
画面，大小变、方块头、2D 白眼这些梗一个都不会发生。所以喜剧不能只靠换 style 预设，
还要有一层**反向条款**：在喜剧风格下放开夸张表演，并把「怎么变、变多大、几秒完成、
变的时候脸还是不是这个人」写成模型能执行的空间与动作描述。

参考样本：B站《最野救世小队，在线肘击世界！》（魔策1982，3D 国漫 AI 漫剧）。它的
笑点结构很固定：

1. **主画面永远是 3D**：电影感光照、体积光、浅景深，人物按正剧演；
2. **笑点用 2D 符号空降**：纯白圆洞眼、O 型嘴、汗滴、黑线、「！？」、方块头；
3. **体积突然变化**：角色「噗」地缩成巴掌大，或顶着天花板涨大，周围物件跟着变；
4. **一本正经**：角色自己不当回事，台词照念，反差才是笑点。

本模块只出**提示词片段**，不碰调度与计费；由 pipeline 在关键帧与视频两处调用。

2026-11-28 修订：词表改为**以实拍截图为依据**（用户要求：不要按口述描述建库）。
23 张代表帧与分类见 `style-lab/anchors/gag3d/catalog/`，每个 move 的 note 都标了对应帧和时间码。
两条修正：
* 「2D 白眼」是本剧最高频的做法——**只换眼球，不换脸**，可以全员同款（45:26 十二人同框）；
* 「头变成标准正方体」在 P1 全片扫描里**没有找到真帧**；剧里那个电视头角色是固定设定，
  不是变形。`cube_head` 保留为用户设想，验证图是工坊生成的，不当样本实证。
"""

from __future__ import annotations

from typing import Any, Iterable

# 这些 styleKey 走喜剧条款（新增喜剧画风时往这里加）。
COMEDY_STYLE_KEYS: tuple[str, ...] = ("gag3d",)

# 角色卡上出现这些词，就认为它具备「随地大小变」这类体积变化能力。
SIZE_MORPH_MARKERS: tuple[str, ...] = (
    "随地大小变",
    "大小变",
    "大小随心",
    "变大变小",
    "可大可小",
    "缩骨",
)

# 每个 move 三段：image 是「关键帧那一瞬」的画法，video 是「视频里怎么变」，
# negative 是这个梗专属的禁区（会并进反向约束）。aliases 用来从场景文本里认梗。
GAG_MOVES: dict[str, dict[str, Any]] = {
    "shrink": {
        "label": "缩小",
        "aliases": ("缩小", "变小", "缩成", "缩到", "缩成一小", "拇指大", "巴掌大", "迷你化"),
        "image": (
            "角色整体按成年人原比例缩小到约 15 厘米高（头身比不变，不是 Q 版大头娃娃、头不变大），"
            "站在桌面上摊开的文件上，衣服、头发和随身道具一起按比例缩小，五官与发型保持原样；"
            "桌子、水杯、笔筒在对比下显得巨大"
        ),
        "video": (
            "「噗」地一下缩成巴掌大小（0.3–0.5 秒内完成，不是慢慢变小），"
            "头身比和五官比例不变，衣服和手里的东西一起缩；镜头跟着压低到桌面高度，背景物件相对变大"
        ),
        "negative": "不要变成 Q 版大头娃娃、不要只缩小头部、不要换脸",
        "note": "本剧最常用的梗：先给正常景别，再一秒缩水，靠参照物制造笑点。",
    },
    "grow": {
        "label": "变大",
        "aliases": ("变大", "巨大化", "巨人化", "涨大", "撑大", "顶到天花板", "顶破"),
        "image": (
            "角色已经涨到充满画面（头顶顶到画框上沿或天花板），"
            "身体比例还是本人，衣服被撑紧但没破，表情一本正经；"
            "原来齐腰的桌子现在只到小腿"
        ),
        "video": (
            "整个人「咚」地涨大（0.5 秒内顶满画框），肩背撑住画面边缘，"
            "道具和家具在对比下变小；机位不动，让体积变化自己顶出来"
        ),
        "negative": "不要换成肌肉怪物或另一个人的脸；不要撑破衣服露出皮肤；不要整帧 Q 版化",
        "note": "适合威胁、耍赖、抢东西；和 shrink 连用可以做「一大一小」同框。",
    },
    "cube_head": {
        "label": "方块头",
        "aliases": ("正方体", "方块头", "方块", "立方体", "方脑袋", "变方", "成方"),
        "image": (
            "角色的头已经变成一颗边缘干净的标准正方体：六个面是平的，"
            "正面保留原本的发型轮廓与五官位置，眼睛是两个纯白色圆洞（2D 卡通白眼），"
            "嘴巴是一条短线或 O 型；身体和服装仍是原来的 3D 渲染质感；"
            "头与脖子之间是硬切边，不做渐变和融化"
        ),
        "video": (
            "第 1 秒末，头部「啪」地弹成标准正方体：正面朝镜头、边缘平直、"
            "眼睛在同一瞬间变成两个纯白圆洞，身体保持原来的动作；"
            "保持约 1 秒后弹回原样，全程角色自己不当回事"
        ),
        "negative": "方块头不要做成写实石膏像、不要带恐怖感；不要连身体一起变方；脸要认得出来是谁",
        "note": (
            "**样本剧里没有找到对应的真帧**（P1 全片眼睛类扫描 + 雪碧图抽样都没命中），"
            "本条按用户设想保留，验证图见 style-lab/samples/gag3d/01_方块头.jpg。"
            "另：剧里那个电视头角色是固定设定，不是变形，别拿它当证据。"
        ),
    },
    "white_eyes": {
        "label": "2D 白眼",
        "aliases": ("白眼", "翻白眼", "白洞", "卡通眼", "眼神死", "死鱼眼", "集体白眼"),
        "image": (
            "只替换眼球：两个纯白色圆形或椭圆形，没有瞳孔、没有高光、边缘是干净的矢量线；"
            "脸型、发型、皮肤、服装、光照和身体姿势全部保持 3D 原样；"
            "可以只给一个角色换，也可以同框所有角色一起换（集体白眼）"
        ),
        "video": (
            "眼睛在 0.2 秒内「唰」地变成两个纯白圆洞，保持约 1 秒再恢复；"
            "身体动作不停，角色照常说话；集体白眼时全员同时换"
        ),
        "negative": "不要把所有五官都改成 2D；不要整张脸平涂；不要变成恐怖的空眼",
        "note": (
            "样本最高频的一招（catalog/01_白眼）：**只换眼睛，不换脸**。"
            "45:26 是十二人同框集体白眼，成本最低的群戏笑点。"
        ),
    },
    "pancake": {
        "label": "压扁",
        "aliases": ("压扁", "拍扁", "扁了", "压成饼", "贴地", "摊平"),
        "image": (
            "角色被压成一张薄片贴在桌面上，厚度只有几厘米，"
            "脸在薄片的正面还能认出来（五官压扁但没糊），四肢摊开"
        ),
        "video": (
            "整个人被一拍「啪」地压成饼（0.2 秒），贴在地面或桌面上，"
            "镜头给俯拍；停 0.5 秒后像纸一样弹回原状"
        ),
        "negative": "不要画成血污或肢体伤害；保持卡通物理，不要写实受伤",
        "note": "挨打的喜剧处理：不见血，只变形；和「汗滴」「黑线」一起用。",
    },
    "stretch": {
        "label": "拉长/弹簧",
        "aliases": ("拉长", "面条", "弹簧", "弹开", "扯长", "伸长"),
        "image": (
            "角色的身体或手臂被拉成一条细长的面条状，末端还连着原来的位置，"
            "表情是「怎么会这样」的一本正经"
        ),
        "video": (
            "被拽住的瞬间身体像橡皮筋一样拉长到两倍（0.3 秒），"
            "然后「嘭」地弹回原位，头发和衣角跟着回弹"
        ),
        "negative": "不要画出断裂、伤口或写实疼痛",
        "note": "抓人、被拽、拦不住的时候用；回弹那一下要留 2–3 帧余震。",
    },
    "chibi": {
        "label": "Q 版化",
        "aliases": ("q 版", "q版", "二头身", "变成小人", "简笔", "豆豆眼", "沙雕化"),
        "image": (
            "角色切换成 Q 版二头身：大头、圆脸、短手短脚，豆豆眼或纯白圆眼，"
            "服装配色与发型保留可辨认的特征；背景仍是原来的 3D 场景"
        ),
        "video": (
            "整个人「叮」地切换成 Q 版二头身（一瞬间完成，不是渐变），"
            "动作频率变快、幅度变小，背景和机位不变"
        ),
        "negative": "不要连背景一起 Q 版化；Q 版化后仍要认得出是谁",
        "note": (
            "样本里出现频率最高的一类（catalog/02_Q版化）：整套切二头身，背景保持 3D。"
            "同类帧里还带「炸毛」「婴儿哭」「持枪哭」等变体。"
        ),
    },
    "spiral_eyes": {
        "label": "蚊香眼",
        "aliases": ("蚊香眼", "蚊香圈", "圈圈眼", "螺旋眼", "转圈眼"),
        "image": (
            "只替换瞳孔：两只眼睛里各是一圈同心螺旋（扁平单色线稿，像蚊香），"
            "眼白和眼眶保持原样，脸部其他部分完全不动；可以全员同款"
        ),
        "video": (
            "瞳孔在 0.15 秒内转成螺旋，然后缓慢旋转半圈；人物保持呆滞、身体晃一下"
        ),
        "negative": "不要把整张脸画成卡通；螺旋不要发光也不要 3D 立体",
        "note": "样本 catalog/03_圈圈眼：晕眩、被绕晕、听不懂。05:56 单人，158:08 四人同款。",
    },
    "money_eyes": {
        "label": "金钱眼/星星眼",
        "aliases": ("金钱眼", "星星眼", "发财眼", "金光眼", "星星瞳孔"),
        "image": (
            "只替换瞳孔：眼里是金色星芒或金币符号（扁平、带高光点），"
            "眼睛和脸的其他部分仍是原来的 3D 渲染；表情是压不住的兴奋"
        ),
        "video": (
            "瞳孔「叮」地变成金色星芒（0.15 秒），眼里光点闪两下；人物保持张嘴兴奋的表情"
        ),
        "negative": "不要把整张脸换成 2D；金币不要做成写实金属",
        "note": "样本 catalog/04_星星金钱眼（182:08）；Q 版形态的「$ 眼」见 anchors/02。",
    },
    "tears": {
        "label": "Q 版大哭",
        "aliases": ("大哭", "眼泪", "泪奔", "哭成", "抹泪", "两行泪"),
        "image": (
            "角色是 Q 版二头身，眼睛闭成向下弯的弧线，两行大颗泪珠挂在脸颊外，"
            "嘴巴张成方形或波浪线，双手在脸边抹泪；背景保持 3D 原样"
        ),
        "video": (
            "整个人「哇」地切 Q 版（0.2 秒），两行泪珠垂直往下砸，肩膀一抽一抽；停 1 秒"
        ),
        "negative": "不要画成写实哭泣或红眼眶；眼泪不要做成 3D 水珠特效",
        "note": "样本 catalog/02_Q版化 里的 59:07、279:20、233:03；Q 版哭要配「抹泪」动作。",
    },
    "paper_face": {
        "label": "纸片表情包",
        "aliases": ("表情包", "纸片脸", "贴纸脸", "2d 头", "平脸"),
        "image": (
            "角色的头被一张扁平 2D 表情包取代：简笔线条、纯色块、闭眼笑或无语脸，"
            "像一张纸片贴脖子上，不参与 3D 光影；身体和服装保持原来的 3D 渲染"
        ),
        "video": (
            "头「啪」地被一张 2D 表情包盖住（0.1 秒），纸片随身体动作轻微晃动；停 1 秒后换回"
        ),
        "negative": "不要给纸片头加立体光影；不要做成面具或写实头套",
        "note": (
            "样本 catalog/06_颜艺/01_大头表情包（137:41）：2D 表情包直接盖在 3D 身体上，"
            "是本剧「头变 2D」的真实做法——不是头变方块。"
        ),
    },
    "symbol": {
        "label": "漫画符号",
        "aliases": ("汗滴", "黑线", "无语", "感叹号", "问号", "井号", "青筋", "闪电"),
        "image": (
            "角色头顶或脸侧出现 2D 漫画符号：白色汗滴、三条黑线、「？」或「！」、"
            "青筋井号；符号是扁平矢量质感，和 3D 人物形成层次对比，不遮挡脸"
        ),
        "video": (
            "符号「啪」地弹出来（0.1 秒），停 1 秒后消失；人物保持原本动作与表情"
        ),
        "negative": "符号不要做成字幕或对白气泡；不要遮挡眼睛和嘴",
        "note": "最便宜的笑点放大器；没有变形时也可以单独用。",
    },
}

# 反向条款：喜剧放开的是「变形和符号」，不是「换脸和崩坏」。
# 只写画风负向里没有的词，避免整段反向约束越滚越长（实测会稀释前面的禁令）。
COMEDY_NEGATIVE = (
    "换脸，变成另一个人，五官漂移，恐怖谷，"
    "把漫画符号做成字幕或对白气泡，对话框，画面文字"
)

# 替代「收着演」的喜剧表演条款。
COMEDY_PERFORMANCE = (
    "整场按喜剧演：允许夸张表情、体积突变、Q 版变形与 2D 漫画符号；"
    "笑点靠「一瞬间的变化 + 一个停顿 + 角色自己一本正经」，不靠台词解释；"
    "变形前后必须还是同一个人，脸、发型和服装配色保持可辨认。"
)


# 视觉模型能读出来的表现手法（对应 vision.EXPRESSION_DEVICES）。
# 只有这些 move 能被「看图复核」验证；缩小/变大/压扁/拉长这类体积变化不在此列
# （视觉提示词里没有问尺寸），复核时直接跳过，不硬判。
GAG_DEVICE_HINTS: dict[str, tuple[str, ...]] = {
    "white_eyes": ("白眼",),
    "spiral_eyes": ("圈圈眼",),
    "money_eyes": ("星星眼",),
    "chibi": ("Q版二头身",),
    "paper_face": ("纸片表情",),
    "tears": ("Q版二头身",),
    "symbol": ("汗滴问号等符号",),
}

# 复核时允许的近邻情绪（视觉模型会把愤怒读成恐惧这类，别要求逐字相等）。
GAG_EMOTION_HINTS: dict[str, tuple[str, ...]] = {
    "white_eyes": ("无语", "呆滞", "平静", "惊讶"),
    "spiral_eyes": ("晕眩",),
    "money_eyes": ("开心", "得意"),
    "paper_face": ("开心", "得意", "平静"),
    "tears": ("悲伤", "尴尬"),
}


def expected_devices(moves: list[str]) -> list[str]:
    """这些梗应该在图里看到哪些 2D 手法。"""
    devices: list[str] = []
    for move in moves:
        for device in GAG_DEVICE_HINTS.get(move, ()):
            if device not in devices:
                devices.append(device)
    return devices


def expected_emotions(moves: list[str]) -> list[str]:
    """这些梗对应的可接受情绪（并集）。"""
    emotions: list[str] = []
    for move in moves:
        for emotion in GAG_EMOTION_HINTS.get(move, ()):
            if emotion not in emotions:
                emotions.append(emotion)
    return emotions


def check_expression(moves: list[str], reply: dict[str, Any]) -> dict[str, Any]:
    """把视觉模型的输出和「这一镜该出什么梗」对一遍。

    reply 是 `VisualAuditor.expression()` 的返回：{emotion, intensity, devices, evidence, confidence}。
    只用于**软检查**：never raises，返回 {ok, problems, ...}。
    """
    reply = reply or {}
    emotion = str(reply.get("emotion") or "不确定")
    devices = [str(item) for item in (reply.get("devices") or [])]
    try:
        confidence = float(reply.get("confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    want_devices = expected_devices(moves)
    want_emotions = expected_emotions(moves)
    problems: list[str] = []
    if want_devices and not any(device in devices for device in want_devices):
        problems.append(
            f"没读出「{'/'.join(want_devices)}」（模型读成：{'、'.join(devices) or '无'}）"
        )
    if want_emotions and emotion not in want_emotions:
        problems.append(f"情绪偏了：预期 {'/'.join(want_emotions)}，读到「{emotion}」")
    if confidence < 0.7:
        problems.append(f"模型置信度低（{confidence:.2f}）")
    if emotion == "不确定":
        problems.append("模型认不出表情")
    return {
        "ok": not problems,
        "problems": problems,
        "emotion": emotion,
        "devices": devices,
        "confidence": round(confidence, 2),
        "evidence": str(reply.get("evidence") or "")[:120],
        "expectedDevices": want_devices,
        "expectedEmotions": want_emotions,
    }


def is_comedy_style(style_key: Any) -> bool:
    """这个画风是否走喜剧条款。"""
    return str(style_key or "").strip().lower() in COMEDY_STYLE_KEYS


_TRUE_WORDS = {"1", "true", "on", "yes", "是", "开", "开启", "打开"}


def _as_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in _TRUE_WORDS


def coerce_enabled(value: Any, default: bool = False) -> bool:
    """把 API/表单传来的开关值收成 bool。"""
    return _as_bool(value, default)


def gag_enabled(episode: Any) -> bool:
    """喜剧变形能力开关（软开关，默认关闭）。

    存在 `episode.settings.gagEnabled`；兼容 `comedyEnabled / gag / comedy` 三种旧写法。
    这是**能力**，不是画风：选了 `gag3d` 也只是「画得像喜剧」，开不开梗由这个开关决定。
    """
    if not isinstance(episode, dict):
        return False
    settings = episode.get("settings") if isinstance(episode.get("settings"), dict) else {}
    for key in ("gagEnabled", "comedyEnabled", "gag", "comedy"):
        if key in settings:
            return _as_bool(settings.get(key))
    return False


def _gag_on(style_key: Any, enabled: bool | None) -> bool:
    """enabled 显式给了就听它的；没给才退回「画风是不是喜剧」。"""
    if enabled is not None:
        return bool(enabled)
    return is_comedy_style(style_key)


def _scene_text(scene: dict[str, Any], *, include_title: bool = True) -> str:
    parts = [
        scene.get("title") if include_title else "",
        scene.get("prompt"),
        scene.get("videoPrompt"),
        scene.get("performance"),
        scene.get("visualDetail"),
        scene.get("action"),
        scene.get("script"),
        scene.get("entryState"),
        scene.get("exitState"),
    ]
    return " ".join(str(part or "") for part in parts)


def _explicit_moves(value: Any) -> list[str]:
    """场景上显式写的 gag 字段：可以是 move key，也可以是中文关键词。"""
    if not value:
        return []
    items: list[str] = []
    if isinstance(value, str):
        items = [item for item in value.replace("，", ",").replace("、", ",").split(",") if item.strip()]
    elif isinstance(value, (list, tuple)):
        items = [str(item) for item in value if str(item).strip()]
    resolved: list[str] = []
    for item in items:
        key = item.strip().lower()
        if key in GAG_MOVES:
            resolved.append(key)
            continue
        for move_key, move in GAG_MOVES.items():
            if any(alias in key for alias in move["aliases"]):
                resolved.append(move_key)
                break
    return resolved


def normalize_gag(value: Any) -> str:
    """把外部传来的 gag（key / 中文 / 逗号串 / 数组）收成规范化的 key 串。"""
    return ",".join(_explicit_moves(value))


def moves_in(scene: dict[str, Any], *, include_title: bool = True) -> list[str]:
    """场景里出现了哪些梗，按 GAG_MOVES 定义顺序去重返回。

    ``include_title=False`` 用于质检：标题常写「全员无语」这类描述，
    拿它当梗会误报，期望值只看镜头正文。
    """
    explicit = _explicit_moves(scene.get("gag") or scene.get("comedy"))
    text = _scene_text(scene, include_title=include_title).lower()
    found: list[str] = list(explicit)
    for key, move in GAG_MOVES.items():
        if key in found:
            continue
        if any(alias.lower() in text for alias in move["aliases"]):
            found.append(key)
    # 按定义顺序排，保证提示词稳定（同样的文本永远得到同样的顺序）。
    return [key for key in GAG_MOVES if key in found]


def has_size_morph(character: Any) -> bool:
    """角色卡上是否登记了「随地大小变」这类体积能力。"""
    if isinstance(character, dict):
        chunks = [
            character.get("tags"),
            character.get("notes"),
            character.get("personality"),
            character.get("one_liner"),
        ]
        text = " ".join(
            " ".join(str(item) for item in chunk) if isinstance(chunk, (list, tuple)) else str(chunk or "")
            for chunk in chunks
        )
    else:
        text = " ".join(
            [
                " ".join(str(item) for item in (getattr(character, "tags", None) or [])),
                str(getattr(character, "notes", "") or ""),
                str(getattr(character, "personality", "") or ""),
                str(getattr(character, "one_liner", "") or ""),
            ]
        )
    return any(marker in text for marker in SIZE_MORPH_MARKERS)


def ability_line(name: str, character: Any) -> str:
    """给会「随地大小变」的角色补一行能力锁定。"""
    if not has_size_morph(character):
        return ""
    return (
        f"能力锁定（{name}）：会随地大小变——可以在同一镜头内瞬间缩小或变大，"
        "体型变化时衣服、头发和随身道具一起缩放，脸、发型和配色始终保持同一个人；"
        "变小后动作幅度按小体型来，变回正常体型时位置不跳。"
    )


def image_lines(
    scene: dict[str, Any], style_key: Any = "", *, limit: int = 2, enabled: bool | None = None
) -> list[str]:
    """关键帧用的喜剧片段；能力没开、或没认到梗时返回空列表。"""
    if not _gag_on(style_key, enabled):
        return []
    moves = moves_in(scene)[:limit]
    if not moves:
        return []
    pieces = "；".join(f"「{GAG_MOVES[key]['label']}」{GAG_MOVES[key]['image']}" for key in moves)
    return [
        f"喜剧演出（这一张就画笑点本身，不要画「准备变形」）：{pieces}。",
        "变形后仍然是同一张脸、同一套发型和配色；小体型时动作幅度按小体型来，不要把人画成玩偶。",
    ]


def video_lines(
    scene: dict[str, Any], style_key: Any = "", *, seconds: int = 5, limit: int = 2, enabled: bool | None = None
) -> list[str]:
    """视频用的喜剧时间线；返回 [] 表示这一镜不用加菜。"""
    if not _gag_on(style_key, enabled):
        return []
    total = max(3, int(seconds or 5))
    # 5 秒塞两个变形必糊：一个梗至少留 4 秒，两个梗才排得开。
    allowed = max(1, min(limit, total // 4))
    moves = moves_in(scene)[:allowed]
    if not moves:
        return []
    beats: list[str] = []
    if len(moves) == 1:
        beats.append(GAG_MOVES[moves[0]]["video"])
    else:
        # 两个梗按镜头时长分前后段：前 60% 做第一个，后 40% 做第二个。
        beats.append(f"前半段：{GAG_MOVES[moves[0]]['video']}")
        beats.append(f"后半段：{GAG_MOVES[moves[1]]['video']}")
    timeline = "；".join(beats)
    return [
        f"喜剧变形（本镜 {total} 秒，按顺序做，别拖成慢动作）：{timeline}。",
        "变形瞬间要「一秒内完成」，后面留半秒给反应和停顿；角色自己不当回事，台词照念。",
    ]


def negative_extra(
    scene: dict[str, Any], style_key: Any = "", *, limit: int = 2, enabled: bool | None = None
) -> str:
    """这一镜专属的反向词（并进总的 negative）。"""
    if not _gag_on(style_key, enabled):
        return ""
    moves = moves_in(scene)[:limit]
    parts = [COMEDY_NEGATIVE]
    parts.extend(str(GAG_MOVES[key].get("negative") or "") for key in moves)
    return "；".join(part.strip("；;。 ") for part in parts if part.strip())


def performance_clause() -> str:
    return COMEDY_PERFORMANCE


def summarize(text: str) -> list[str]:
    """给文档/调试用：一段文本里能认出哪些梗（返回中文标签）。"""
    return [GAG_MOVES[key]["label"] for key in moves_in({"prompt": text})]


def merge_negative(base: str, extra: str) -> str:
    """把两段反向词合成一段，去重且保持顺序。"""
    seen: list[str] = []
    for chunk in (base, extra):
        for part in str(chunk or "").replace("；", "，").split("，"):
            part = part.strip(" 。;；")
            if part and part not in seen:
                seen.append(part)
    return "，".join(seen)


def describe_moves(keys: Iterable[str]) -> str:
    return "、".join(GAG_MOVES[key]["label"] for key in keys if key in GAG_MOVES)



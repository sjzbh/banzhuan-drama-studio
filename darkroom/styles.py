"""Visual style presets for the 漫剧 pipeline.

A style is not one adjective in `visualStyle`: it has to reach the character
reference sheet, the scene prompt and the negative prompt, otherwise the
showrunner gets 2D scenes with photoreal faces.  Each preset carries all five
fragments; the pipeline resolves them by `styleKey`.

``anchor`` exists because ``scene`` alone is a *photography* brief: "PBR 材质 /
电影级光影 / 浅景深" is exactly how you describe a photo shoot, so a preset
whose scene text is only materials and light comes back as a live-action
plate — the scene card then looks nothing like the character card, and since
the scene card is also fed to keyframes as the space reference, the mismatch
spreads into every shot.  The anchor states the medium first ("这是动画的一帧，
不是实拍影像"); keep it short and punctuation-free enough to survive the 80-char
clip in lean scene prompts.
"""

from __future__ import annotations

import re
from typing import Any

DEFAULT_STYLE_KEY = "semi"

# Bump a revision when a preset's actual prompt changes in a way that makes
# old images wrong.  Images keep the revision they were generated with; the
# pipeline treats an older revision as "画风待重做" and never reuses it as an
# identity reference for the new look.
STYLE_REVISIONS: dict[str, int] = {
    # 6 = 2026-11-28 起，semi 槽位从「3D 国漫高模 2.5D」换成《瞒不住了，
    # 绝世魔女竟是个纯爷们》的 2.5D 漫剧半写实。旧定妆（revision 5）自动待重做。
    # 7 = 同日晚：6 版被写成了扁平 2D 插画（半厚涂/笔触那些词被模型当成了插画简报），
    # 换成「动漫五官 + 电影级半写实光照 + 极细发丝」的配方，6 版的图一并作废。
    "semi": 7,
}


def style_revision(value: Any = "") -> int:
    key = normalize_style_key(value)
    return int(STYLE_REVISIONS.get(key, 0))

STYLE_PRESETS: dict[str, dict[str, Any]] = {
    # semi 是历史槽位 id：2026-11-28 之前它是「2.5D 半写实（3D 国漫高模）」，
    # 现在承载对标《瞒不住了，绝世魔女竟是个纯爷们》的 2.5D 漫剧画风。
    # 换画风只改内容 + bump STYLE_REVISIONS，不要改 key：剧集、人物卡、图片里存的
    # 都是这个 key，换 key 会让旧数据掉回默认档，画风切换的「待重做」判定也会失效。
    "semi": {
        "label": "2.5D 漫剧半写实",
        "visual": (
            "电影镜头下的 2.5D 半写实动漫角色（AI 漫剧成片）：二次元五官比例——"
            "眼睛大而圆长、虹膜大而亮、层次与高光清楚、上睫毛成束；"
            "鼻子极小、只留鼻梁一点高光；嘴小、唇形简化；脸颊平、下巴尖而干净；"
            "皮肤瓷白通透、柔光、无毛孔无油光、薄腮红；"
            "头发是极细发丝、边缘柔、带顺光光泽与轻微透光；"
            "服装是接近实拍的布料与呢料，褶皱柔和；"
            "环境半写实，浅景深与散景、柔和暖光加轮廓光、低对比、轻微空气雾；"
            "画面像电影镜头拍出来的动画，不是实拍，也不是扁平插画"
        ),
        "character": (
            "电影镜头下的 2.5D 半写实角色设定图（AI 漫剧成片画风）："
            "二次元五官比例——眼睛大而圆长、虹膜大而亮、高光与上睫毛清楚；"
            "鼻子极小、只留鼻梁一点高光；嘴小、唇形简化；脸颊平、下巴尖而干净；"
            "皮肤瓷白通透、柔光、无毛孔无油光、薄腮红；"
            "头发是极细发丝、边缘柔、带顺光光泽；五官、发色与发型严格按人物卡；"
            "服装是接近实拍的布料与呢料；"
            "柔和暖棚光加轮廓光，干净浅灰或奶油背景；"
            "半身像（腰部以上），不要全身和鞋子；画面是动画角色设定，不是实拍"
        ),
        "scene": (
            "电影感的 2.5D 半写实场景（AI 漫剧成片背景）：接近实拍的建筑与陈设材质，"
            "浅景深与散景、柔和暖光加轮廓光、低对比、轻微空气雾；"
            "画面是动画的一帧，不是扁平插画，也不是写实概念图"
        ),
        "anchor": "2.5D 半写实漫剧的电影感画面，不是实拍，也不是二维插画",
        "negative": (
            "写实真人五官，欧式大鼻，写实人脸，真人照片，实拍，真实毛孔，皮肤纹理，油光，"
            "2D 平涂，赛璐璐，粗线稿，插画风，色块头发，厚涂笔触，"
            "手办，盲盒，BJD 娃娃，塑料皮肤，玩具感，Q 版，二头身，夸张大头，"
            "高饱和糖果色，过曝，HDR，水印，文字，画风漂移"
        ),
        "palette": ["#f2e6d8", "#8e2f3a", "#232a3f", "#c8a04b"],
        "note": (
            "对标本剧《瞒不住了，绝世魔女竟是个纯爷们》（AI 漫剧，2026-11 首播）。"
            "2026-11-28 两版对比的结论：写「半厚涂 / 笔触 / 手绘感」会被理解成扁平 2D 插画"
            "（i0175 就是那样翻车的）；写「电影镜头 + 半写实材质 + 浅景深」才是原作的味道"
            "（小样 i0177 最贴）。要抓的是四件事：①动漫五官比例（大眼、极小鼻、小嘴、尖下巴）"
            "②瓷白柔光肌 + 极细发丝 ③暖光轮廓光 + 低对比 + 散景 ④立体感，不是平涂色块。"
        ),
    },
    "guoman": {
        "label": "国漫半厚涂",
        "visual": "国漫半厚涂动画风，干净线稿与半厚涂上色，低饱和国风配色，光影通透，人物五官统一，表演克制",
        "character": "国漫半厚涂角色设定图，清晰线稿，半厚涂上色，皮肤有柔和渐变与高光，服饰有布料与笔触质感，统一面部特征与发型",
        "scene": "国漫半厚涂动画质感，干净线稿与半厚涂光影，画面层次分明，动作连贯，角色画风统一",
        "anchor": "国漫动画的一帧，不是实拍影像",
        "negative": "照片写实，真人皮肤纹理，写实摄影，3D 渲染，美式厚涂，五官变形，画风漂移",
        "palette": ["#1b2238", "#e4573f", "#f1d5a8", "#7f93b8"],
        "note": "修仙、玄幻、都市异能的主流选择，容错最高。",
    },
    "cel": {
        "label": "日漫赛璐璐",
        "visual": "日系赛璐璐动画风，细线勾边，平涂上色与两层阴影，明亮通透，色调清爽",
        "character": "日系赛璐璐角色设定图，细线勾边，平涂加两层阴影，发丝分组清晰，眼睛高光明确，统一面部特征与发型",
        "scene": "日系赛璐璐动画质感，细线勾边，平涂阴影，色彩明快，动作利落",
        "anchor": "日系动画的一帧，不是实拍影像",
        "negative": "厚涂，照片写实，3D 渲染，笔触粗粝，阴影过脏，五官比例漂移",
        "palette": ["#f7f3e8", "#7fb3d5", "#f5b7b1", "#34495e"],
        "note": "校园、日常、轻喜剧；线条干净，快节奏不吃亏。",
    },
    "korean": {
        "label": "韩漫厚涂",
        "visual": "韩漫厚涂，柔和体积光影，精致五官，都市清冷配色，质感细腻",
        "character": "韩漫厚涂角色设定图，柔和体积光影，精致五官与皮肤高光，发丝有层次，服装质感细腻",
        "scene": "韩漫厚涂动画质感，柔和体积光，都市冷调，人物轮廓干净",
        "anchor": "韩漫画面的一帧，不是实拍影像",
        "negative": "平涂赛璐璐，照片写实，3D 渲染，过度磨皮，五官扭曲",
        "palette": ["#23262e", "#c8a2a8", "#e8e2d6", "#5d6d7e"],
        "note": "甜宠、都市、女性向；脸部好看，情绪戏占优。",
    },
    "gag3d": {
        "label": "3D 国漫喜剧",
        "visual": (
            "3D 国漫三渲二喜剧（AI 漫剧成片）：次世代建模的立体人物，动漫式五官——"
            "眼睛大而亮、鼻子极小、嘴型清楚；皮肤干净通透、保留少量质感；"
            "头发成组、有顺光光泽；服装有真实布料与硬表面细节；"
            "电影感体积光、冷蓝霓虹的环境色、浅景深；"
            "允许在同一画面里叠加扁平的 2D 卡通喜剧符号（纯白圆洞眼、O 型嘴、汗滴、"
            "黑线、「？！」、方块头）——这些符号是贴在 3D 画面上的第二层，不是整帧平涂；"
            "画面是 3D 动画的一帧，不是实拍"
        ),
        "character": (
            "3D 国漫三渲二喜剧角色设定图：半身像，次世代模型质感与卡通渲染描边，"
            "动漫式五官——大眼、小鼻、小嘴；五官、发色与发型严格按人物卡；"
            "皮肤干净通透，服装有布料与硬表面细节；"
            "柔和棚光加轮廓光，干净中性灰或奶油背景；"
            "画面是 3D 动画角色设定，不是实拍"
        ),
        "scene": (
            "3D 国漫喜剧场景：电影感 3D 渲染的空间与陈设，冷蓝霓虹或暖金逆光，"
            "浅景深与体积光；同一画面允许出现 Q 版路人与 2D 漫画符号作点缀，"
            "但主画面必须仍是 3D 渲染"
        ),
        "anchor": "3D 国漫动画的一帧，允许叠 2D 卡通喜剧符号，不是实拍，也不是整帧平涂",
        "negative": (
            "实拍真人，真人照片，真实毛孔，纪录片质感，整帧 2D 平涂，赛璐璐整帧，"
            "低模，塑料手办感，盲盒感，恐怖谷，五官崩坏，血污与写实伤口，"
            "画面文字，水印，画风漂移"
        ),
        "palette": ["#0f1b2a", "#2d6f8e", "#e9eef4", "#e05a4f"],
        "note": (
            "对标 B站《最野救世小队，在线肘击世界！》（魔策1982，3D 国漫 AI 漫剧）。"
            "它的笑点不是「整部剧画成卡通」，而是：①主画面永远按正剧做 3D（体积光、浅景深、"
            "该帅的照帅）②笑点用 2D 符号空降（纯白圆洞眼、O 型嘴、汗滴、方块头）"
            "③体积突然变化（缩成巴掌大、顶到天花板）④角色自己一本正经。"
            "画风只是画风：喜剧梗是另一个软开关（settings.gagEnabled，默认关）；"
            "选中画风不会自动开梗；开了能力，pipeline 才会启用 gag 层的喜剧条款（放开夸张表演），"
            "场景文本里认出「变小/方块头/白眼」等关键词就自动生成变形提示词，"
            "详见 darkroom/gag.py 与 docs/COMEDY.md。"
        ),
    },
    "cg3d": {
        "label": "3D 国漫三渲二",
        "visual": "3D 国漫三渲二，次世代建模与卡通渲染，材质细节丰富，光影电影化，动作流畅",
        "character": "3D 国漫三渲二角色设定图，次世代模型质感，卡通渲染描边，布料与金属细节，统一面部结构",
        "scene": "3D 国漫三渲二动画质感，卡通渲染描边，体积光与景深，动作连贯",
        "anchor": "3D 国漫动画的一帧，不是实拍影像",
        "negative": "纯 2D 平涂，照片写实，低模，塑料质感，面部崩坏",
        "palette": ["#101820", "#d4af37", "#7f8c8d", "#c0392b"],
        "note": "大场面修仙、战斗；观感高级，但角色一致性最难控。",
    },
    "ink": {
        "label": "水墨国风",
        "visual": "水墨国风，宣纸质感与墨色晕染，留白构图，青绿与赭石点缀，意境优先",
        "character": "国风工笔人物设定图，墨线勾勒，淡彩晕染，衣纹有笔意，面部清雅，统一五官与发式",
        "scene": "水墨动画质感，宣纸纹理，墨色晕染与留白，烟云雾气，镜头缓慢",
        "anchor": "水墨动画的一帧，不是实拍影像",
        "negative": "照片写实，厚涂，3D 渲染，高饱和大色块，线稿脏乱",
        "palette": ["#f2efe6", "#2c3e50", "#4a6b5d", "#a67c52"],
        "note": "仙侠、古风、意境向；空镜极美，动作戏偏弱。",
    },
    "retro": {
        "label": "复古连环画",
        "visual": "八十年代连环画风，钢笔线描与淡彩，纸张泛黄，构图讲究，人物造型质朴",
        "character": "复古连环画角色设定图，钢笔线描，淡彩平涂，纸张质感，五官朴素有年代感",
        "scene": "复古连环画动画质感，线描与淡彩，纸纹颗粒，色调偏暖旧",
        "anchor": "连环画的一帧，不是实拍影像",
        "negative": "现代赛璐璐，照片写实，3D 渲染，荧光色，过度锐化",
        "palette": ["#e8dcc0", "#5b4636", "#8c6a4a", "#3b3b3b"],
        "note": "年代、武侠、志怪；风格强，受众偏窄但记忆点足。",
    },
    "chibi": {
        "label": "Q 版沙雕",
        "visual": "Q 版沙雕动画风，二头身比例，圆润线条，表情夸张，色块明快",
        "character": "Q 版角色设定图，二头身，圆润线条，简化五官，表情包式夸张，统一配色",
        "scene": "Q 版动画质感，二头身角色，圆润线条，明快色块，动作夸张",
        "anchor": "Q 版动画的一帧，不是实拍影像",
        "negative": "写实比例，照片写实，3D 渲染，阴郁色调，五官复杂",
        "palette": ["#fff4d6", "#ff9f68", "#6ec6ff", "#3d3d3d"],
        "note": "搞笑、日常、泡面番；成本最低，情感戏撑不住。",
    },
    "realistic": {
        "label": "写实电影感",
        "visual": "写实电影感，自然皮肤纹理，浅景深，胶片颗粒，克制表演",
        "character": "写实角色设定图，自然皮肤纹理与毛孔，柔和棚拍光，统一面部特征与发型",
        "scene": "电影级写实质感，自然光影，浅景深，胶片颗粒，动作自然",
        "negative": "卡通，赛璐璐，厚涂，3D 渲染，塑料皮肤，五官失真",
        "palette": ["#1c1c1c", "#8d7b68", "#d9cbb3", "#4b5d67"],
        "note": "AI 短剧常用；漫剧里容易撞脸、恐怖谷。",
    },
    "photo": {
        "label": "真人写真",
        "visual": "真人感写真风，真实光影与肤色层次，侧逆光，干净背景，克制表演",
        "character": (
            "真人感写真类角色设定图，半身像，皮肤干净细腻保留真实肤色层次与质感，"
            "侧逆光发丝透光，柔和棚拍补光，统一面部特征与发型"
        ),
        "scene": "真人感写真质感，真实光影层次，侧逆光，干净背景，浅景深，动作自然",
        "negative": (
            "2D 平涂，赛璐璐，卡通，Q 版，盲盒感，手办感，中等建模，低模，塑料皮肤，硅胶感，"
            "国产 3D 动画角色，放大眼睛，锥子脸，削尖下巴，整容感，网红脸，水印，文字"
        ),
        "palette": ["#e8d5c4", "#b08d6a", "#3a3226", "#f5efe6"],
        "note": (
            "漫剧/短剧的真人感主力档（锚图 i0071，已验证可跨角色迁移）；"
            "骨相必须在人物卡里写死，否则会撞脸；不要加 3D 动画类词，会掉进手办感。"
        ),
    },
    "cgcine": {
        "label": "CG 电影感",
        # 2026-11-28：用户要求保留这个选项、但把画风提示词清空，等新配方再补。
        # 空串是合法状态——pipeline 里各拼装点都要跳过空片段，别把「画风：。」「反向约束：。」写进提示词。
        "visual": "",
        "character": "",
        "scene": "",
        "anchor": "",
        "negative": "",
        "palette": ["#e8c9a0", "#b0703c", "#3a2a1c", "#f2e6d6"],
        "note": (
            "画风提示词已清空待补（2026-11-28 用户要求）：选中时只出图、不带任何画风词。"
            "补齐时填 visual / character / scene / anchor / negative 五件套，"
            "并 bump STYLE_REVISIONS，让旧图自动标成待重做。"
        ),
    },
    # 图生图专用：没有自己的提示词，画风完全交给参考图。它不能出现在
    # 项目/剧集的画风下拉里（那些地方要求一个可复现的预设），所以 hidden。
    "original": {
        "label": "原图画风",
        "visual": "",
        "character": "",
        "scene": "",
        "anchor": "",
        "negative": "",
        "palette": [],
        "hidden": True,
        "note": (
            "仅用于图生图：不追加任何画风词，保持参考图的线条、上色、材质、"
            "光影和渲染方式；没有参考图时不可用。"
        ),
    },
}


def style_options() -> list[dict[str, Any]]:
    return [
        {
            "key": key,
            "label": preset["label"],
            "visual": preset["visual"],
            "character": preset["character"],
            "scene": preset.get("scene", ""),
            "anchor": preset.get("anchor", ""),
            "negative": preset["negative"],
            "note": preset.get("note", ""),
            "palette": preset.get("palette", []),
        }
        for key, preset in STYLE_PRESETS.items()
        if not preset.get("hidden")
    ]


def img2img_style_options() -> list[dict[str, Any]]:
    """Styles that only make sense when a reference image is supplied."""
    return [
        {
            "key": key,
            "label": preset["label"],
            "note": preset.get("note", ""),
        }
        for key, preset in STYLE_PRESETS.items()
        if preset.get("hidden") and key == "original"
    ]


def normalize_style_key(value: Any) -> str:
    """Accept a key or a human label; unknown values fall back to the default."""
    text = str(value or "").strip()
    if not text:
        return DEFAULT_STYLE_KEY
    if text in STYLE_PRESETS:
        return text
    for key, preset in STYLE_PRESETS.items():
        if text == preset["label"]:
            return key
    return infer_style_key(text)


def infer_style_key(text: Any) -> str:
    """Guess a preset from free-text style words (old projects have no key)."""
    value = str(text or "")
    rules = (
        ("gag3d", ("3D 国漫喜剧", "沙雕 3D", "3D 喜剧", "救世小队", "肘击")),
        ("semi", ("2.5D", "2.5d", "半写实", "拟真", "真人比例")),
        ("cgcine", ("CG 电影感", "CG 角色", "3D CG", "PBR")),
        ("photo", ("写真",)),
        ("realistic", ("写实", "真人", "摄影", "电影感", "胶片")),
        ("cel", ("赛璐璐", "日漫", "日系", "漫画风", "anime")),
        ("korean", ("韩漫", "厚涂都市", "条漫")),
        ("cg3d", ("3D", "三渲二", "三维", "次世代")),
        ("ink", ("水墨", "工笔", "宣纸", "墨色")),
        ("retro", ("连环画", "复古", "港漫", "年代")),
        ("chibi", ("Q版", "Q 版", "沙雕", "二头身")),
        ("guoman", ("国漫", "半厚涂", "国风")),
    )
    for key, words in rules:
        if any(word in value for word in words):
            return key
    return DEFAULT_STYLE_KEY


def resolve_style(value: Any = "") -> dict[str, Any]:
    key = normalize_style_key(value)
    preset = dict(STYLE_PRESETS[key])
    preset["key"] = key
    return preset


def style_visual(value: Any = "") -> str:
    return str(resolve_style(value)["visual"])


def style_character(value: Any = "") -> str:
    return str(resolve_style(value)["character"])


def style_scene(value: Any = "") -> str:
    return str(resolve_style(value)["scene"])


def style_negative(value: Any = "") -> str:
    return str(resolve_style(value)["negative"])


def style_anchor(value: Any = "") -> str:
    """媒材锚点：「这是动画的一帧，不是实拍影像」。

    写实/真人两档故意没有锚点——它们本来就要照片感。
    """
    return str(resolve_style(value).get("anchor") or "").strip()


def style_scene_line(value: Any = "") -> str:
    """场景空镜用的画风串：锚点在前，材质与光线在后。

    锚点放在最前，是因为 lean 模式会把整行截到 80 字；如果锚点在末尾，
    一截就没了，场景图又会退回写实板。
    """
    preset = resolve_style(value)
    parts = (
        str(preset.get("anchor") or "").strip(),
        str(preset.get("scene") or "").strip(),
    )
    return "；".join(part for part in parts if part)


def style_visual_line(value: Any = "") -> str:
    """关键帧用的整体画风串：同样是锚点在前，visual 在后。"""
    preset = resolve_style(value)
    parts = (
        str(preset.get("anchor") or "").strip(),
        str(preset.get("visual") or "").strip(),
    )
    return "；".join(part for part in parts if part)


# Style words that get baked into old character `appearance` text by the chapter
# planner.  They are fine as prose on a card, but they must never be forwarded
# to an image model: "写实电影感皮肤质感" in a 水墨 episode pulls the model
# back to photorealism no matter what preset is appended after it.  Keep the
# list short, style-specific and ordered longest-first so stripping does not
# leave dangling fragments.
STYLE_WORD_MARKERS: tuple[str, ...] = tuple(
    sorted(
        {
            "2.5D 半写实",
            "3D 国漫喜剧",
            "沙雕 3D",
            "3D 喜剧",
            "2.5D",
            "2.5d",
            "写实电影感",
            "写实电影",
            "写实风格",
            "写实画风",
            "写实风",
            "写实",
            "真人比例",
            "真人风格",
            "真人质感",
            "真人",
            "照片写实",
            "照片",
            "摄影",
            "胶片颗粒",
            "胶片",
            "半写实",
            "拟真",
            "国漫半厚涂",
            "国漫",
            "半厚涂",
            "日系赛璐璐",
            "日漫",
            "日系",
            "赛璐璐",
            "韩漫",
            "条漫",
            "厚涂",
            "三渲二",
            "次世代",
            "3D 国漫",
            "3D",
            "三维",
            "水墨",
            "工笔",
            "宣纸",
            "墨色",
            "连环画",
            "复古",
            "Q 版",
            "Q版",
            "沙雕",
            "二头身",
            "二次元",
            "卡通",
            "动画风",
            "插画风",
            "美式",
            "素描",
            "线稿",
            "平涂",
            "磨皮",
            "塑料感",
            "电影感",
            "画风",
        },
        key=len,
        reverse=True,
    )
)

_TRAILING_SEPARATORS = " \t，,、；;：:·-—~～"


def style_words_in(text: Any) -> list[str]:
    """Return style markers found in free text, longest non-overlapping match."""
    value = str(text or "")
    found: list[str] = []
    for marker in STYLE_WORD_MARKERS:
        if marker in value and not any(marker in existing for existing in found):
            found.append(marker)
    return found


def strip_style_words(text: Any) -> str:
    """Remove style markers from a character description.

    Only the marker itself is removed, so "写实电影感皮肤质感" becomes
    "皮肤质感" instead of erasing the whole description.  Punctuation left
    stranded by the removal is collapsed.
    """
    value = str(text or "")
    if not value:
        return ""
    for marker in STYLE_WORD_MARKERS:
        value = value.replace(marker, "")
    value = re.sub(r"[ \t]+", " ", value)
    value = re.sub(r"[，,、；;：:]{2,}", "，", value)
    value = re.sub(r"^[\s，,、；;：:·-—]+", "", value)
    value = re.sub(r"[\s，,、；;：:·-—]+$", "", value)
    value = re.sub(r"([，,、；;：:])\1+", r"\1", value)
    return value.strip()


_COMPOSITION_PHRASES = (
    "半身像（腰部以上），不要全身和鞋子",
    "半身像（腰部以上）",
    "不要全身和鞋子",
    "半身像",
    "不要全身",
    # Background/light instructions belong to a text-to-image character sheet;
    # they fight the reference image in img2img.
    "干净中性灰或奶油背景",
    "干净浅灰或奶油背景",
    "干净的中性灰背景",
    "干净中性灰背景",
    "浅灰或奶油背景",
    "奶油背景",
    "柔和暖棚光加轮廓光",
    "柔和棚光加轮廓光",
    "柔和棚拍光",
    "干净背景",
)

# 共享的人体比例约束。半身像与全身像共用一套「不要大头」的硬约束：
# 没有这句话时，Seedream 对 2.5D 少女的默认输出会头大肩窄（2026-11-29 实测）。
PROPORTION_HALF = (
    "人体比例：即使是半身像，也保持正常头肩比——肩宽约为头宽的 2 倍，"
    "头部（含头发）占画面高度不超过 1/3；不要放大头部、不要缩窄肩膀或缩短脖颈。"
)
PROPORTION_FULL = (
    "人体比例：全身或七分身，成年人约 7–7.5 头身（青少年 6.5–7，儿童 5–5.5）；"
    "肩宽约为头宽的 2 倍；不要放大头部、不要缩窄肩膀或缩短躯干。"
)


def strip_composition(text: Any) -> str:
    """Remove camera-framing clauses from a style's character text.

    Style presets describe a character sheet as a half-body portrait.  A
    wardrobe variant is a full-body look study, so that clause must not
    override the variant's own composition line (it used to win and every
    variant came out cropped at the waist with an oversized head).
    """
    value = str(text or "")
    if not value:
        return ""
    for phrase in _COMPOSITION_PHRASES:
        value = value.replace(phrase, "")
    value = re.sub(r"[；;，,]{2,}", "；", value)
    value = re.sub(r"[：:]\s*[，,、；;]", "：", value)
    value = re.sub(r"[，,]\s*。", "。", value)
    value = re.sub(r"[；;]\s*。", "。", value)
    value = re.sub(r"^[\s；;，,。]+", "", value)
    value = re.sub(r"[\s；;，,]+$", "", value)
    return value.strip()


def style_conflict_words(text: Any, style_key: Any = "") -> list[str]:
    """Style markers in ``text`` that contradict the requested preset.

    A marker is allowed when the preset itself uses it (2.5D/写实 for the
    semi-real look, 厚涂 for the painterly look, Q 版 for chibi).  Generic
    words such as "画风" are never reported.
    """
    preset = resolve_style(style_key or DEFAULT_STYLE_KEY)
    allowed_text = " ".join(
        str(preset.get(part) or "") for part in ("visual", "character", "scene", "anchor")
    ).replace(" ", "")
    if not allowed_text:
        # 预设的画风提示词被清空（例如待补的 cgcine）：没有基准就没法判冲突，
        # 不要把人物卡里每个画风词都报成红灯。
        return []
    conflicts: list[str] = []
    for marker in style_words_in(text):
        if marker == "画风":
            continue
        if marker.replace(" ", "") not in allowed_text:
            conflicts.append(marker)
    return conflicts


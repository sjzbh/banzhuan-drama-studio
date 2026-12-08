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

「一个部位只有一个主人」（2026-12-03）。  同一张人物卡会被四段文字围住：人物卡
自己的外观、本文件的画风段、pipeline 的固定尾句、lab 的渲染参数。  只要两段文字
描述同一格（眼睛大小、鼻梁、下颌、腮红、皮肤纹理、背景、光、画幅），模型不会挑
一个听，它会取中间值 —— 实测里少女档在「娃娃」和「实拍」之间来回漂，就是卡上的
「眼睛大小标准、鼻梁高挺、下颌线柔和」和画风段里的「眼睛大而圆长、鼻子极小、下巴
尖而干净」在对撞（i0297–i0319）。

所以本文件的画风段只允许写三样东西：

1. **媒材**：模型据此选渲染管线（高级CG渲染 / 2.5D 半写实 / 赛璐璐 / 水墨…）。
   i0315 零画风词 = 实拍照片；只加「高级CG渲染」就变成 CG 人像 —— 定画风的是这一格。
2. **质感**：皮肤、发丝、布料（肤质细腻如瓷 / 发丝根根分明 / 接近实拍的布料）。
3. **光**：光比与气质（浅景深、柔和轮廓光、低对比、体积光）。

不允许写：五官、骨相、年龄、性别、发型、发色、服装、构图、画幅、背景、棚光。
五官与骨相归人物卡，构图与背景归 CHARACTER_SHEET_TAIL（见下），一处只说一次。
**唯一的例外是「比例」这一层**：2.5D 半写实需要一句「二次元五官比例」当媒材锚，
删掉它整档会掉回实拍（i0320）；但它只能是一句概括，不能逐项规定眼睛多大、鼻子多小
（那是 rev 7 的写法，和人物卡逐条对撞）。
`negative` 只写媒材的反面，且不写正向里已经需要的部位词（曾在 semi 的正向写
「上睫毛成束」、lab 的反向写「长睫毛」，等于同一条提示词自己打自己）。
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
    # 8 = 2026-12-03：画风段只留媒材/质感/光；rev 7 的「眼睛大而圆长、鼻子极小、
    # 下巴尖」逐项清单换成一句「二次元五官比例」，构图与背景交还固定尾句。
    # （清单与人物卡逐项对撞，模型取中间值；但整条比例锚不能删，删了会掉回实拍，
    #   见 i0320 与 i0321/i0322 的对照。）
    "semi": 8,
    # cgcine 在此之前五件套全空（只出图、不带画风词），2026-12-03 按实测配方补齐，
    # 空配方时期出的图不存在「同款」，因此从 1 起算。
    "cgcine": 1,
}


def style_revision(value: Any = "") -> int:
    key = normalize_style_key(value)
    if key in EXTRA_PRESETS:
        return int(EXTRA_PRESETS[key].get("revision") or 1)
    return int(STYLE_REVISIONS.get(key, 0))


# 从素材包导入的画风预设（vault/styles/extra_styles.json）。
# 内置预设是手工调过的，这里只做「追加」，同名不会覆盖内置。
EXTRA_PRESETS: dict[str, dict[str, Any]] = {}


def _extra_entry(preset: dict[str, Any]) -> dict[str, Any]:
    """把导入的预设补成与内置同构的字典。"""
    entry = dict(preset)
    entry.setdefault("visual", "")
    entry.setdefault("character", "")
    entry.setdefault("scene", "")
    entry.setdefault("anchor", "")
    entry.setdefault("negative", "")
    entry.setdefault("note", "")
    entry.setdefault("palette", [])
    entry.setdefault("revision", 1)
    return entry


def register_extra_presets(presets: list[dict[str, Any]], *, source: str = "") -> int:
    """登记一批外部预设，返回实际新增的数量（内置同名会被跳过）。"""
    added = 0
    for preset in presets:
        if not isinstance(preset, dict):
            continue
        key = str(preset.get("key") or "").strip()
        label = str(preset.get("label") or "").strip()
        if not key or not label or key in STYLE_PRESETS or key in EXTRA_PRESETS:
            continue
        entry = _extra_entry(preset)
        entry["source"] = source or str(preset.get("pack") or "")
        EXTRA_PRESETS[key] = entry
        added += 1
    return added


def load_user_styles(config: Any) -> int:
    """读 vault/styles/extra_styles.json 并登记；坏文件不影响内置预设。"""
    try:
        import json
        from pathlib import Path

        path = Path(config.vault_dir) / "styles" / "extra_styles.json"
        if not path.exists():
            return 0
        data = json.loads(path.read_text(encoding="utf-8"))
        presets = data.get("presets") if isinstance(data.get("presets"), list) else []
        return register_extra_presets(presets)
    except Exception:  # noqa: BLE001 - 预设加载失败不该拖垮服务
        return 0


STYLE_PRESETS: dict[str, dict[str, Any]] = {
    # semi 是历史槽位 id：2026-11-28 之前它是「2.5D 半写实（3D 国漫高模）」，
    # 现在承载对标《瞒不住了，绝世魔女竟是个纯爷们》的 2.5D 漫剧画风。
    # 换画风只改内容 + bump STYLE_REVISIONS，不要改 key：剧集、人物卡、图片里存的
    # 都是这个 key，换 key 会让旧数据掉回默认档，画风切换的「待重做」判定也会失效。
    "semi": {
        "label": "2.5D 漫剧半写实",
        "visual": (
            "2.5D 半写实的电影级 CG 渲染，二次元五官比例，"
            "肤质细腻如瓷、无毛孔，发丝根根分明且带柔光，衣料接近实拍；"
            "浅景深与柔和轮廓光、低对比、轻微空气雾"
        ),
        "character": (
            "2.5D 半写实的电影级 CG 渲染，二次元五官比例；"
            "肤质细腻如瓷、无毛孔，发丝根根分明且带柔光，衣料接近实拍；"
            "五官形状、骨相、发色、发型与服装按人物卡"
        ),
        "scene": (
            "场景：接近实拍的建筑与陈设材质，"
            "浅景深与散景、柔和轮廓光、低对比、轻微空气雾"
        ),
        "anchor": "2.5D 半写实漫剧的电影感画面，不是实拍，也不是二维插画",
        "negative": (
            "真人照片，实拍，真实毛孔，皮肤纹理，油光，"
            "2D 平涂，赛璐璐，粗线稿，插画风，色块头发，厚涂笔触，"
            "手办，盲盒，BJD 娃娃，塑料皮肤，玩具感，Q 版，二头身，夸张大头，"
            "高饱和糖果色，过曝，HDR，水印，文字，画风漂移"
        ),
        "palette": ["#f2e6d8", "#8e2f3a", "#232a3f", "#c8a04b"],
        "note": (
            "对标本剧《瞒不住了，绝世魔女竟是个纯爷们》（AI 漫剧，2026-11 首播）。"
            "rev 8（2026-12-03）把「眼睛大而圆长 / 鼻子极小 / 下巴尖而干净 / 薄腮红」"
            "逐项清单换成一句话的「二次元五官比例」：清单里那六项与人物卡上的"
            "「眼睛大小标准 / 鼻梁高挺 / 下颌线柔和」逐项对撞，模型只能取中间值；"
            "而整条锚不能删——i0320（删掉比例句）直接掉回实拍照片，i0321/i0322"
            "（加回一句「二次元五官比例」）才是 2.5D。"
            "另：i0315–i0319 的同人同题对照显示，定媒材的是「高级CG渲染 / 2.5D 半写实」"
            "这类词，不是五官清单。所以现在这一段只负责三件事：①2.5D 半写实这个媒材"
            "②瓷肌与极细发丝 ③浅景深轮廓光；脸长什么样归人物卡。"
        ),
    },
    "guoman": {
        "label": "国漫半厚涂",
        "visual": "国漫半厚涂动画风，干净线稿与半厚涂上色，低饱和国风配色，光影通透",
        "character": "国漫半厚涂，清晰线稿，半厚涂上色，皮肤有柔和渐变与高光，服饰有布料与笔触质感；五官、骨相、发色、发型与服装一律按人物卡",
        "scene": "国漫半厚涂动画质感，干净线稿与半厚涂光影，画面层次分明",
        "anchor": "国漫动画的一帧，不是实拍影像",
        "negative": "照片写实，真人皮肤纹理，写实摄影，3D 渲染，美式厚涂，五官变形，画风漂移",
        "palette": ["#1b2238", "#e4573f", "#f1d5a8", "#7f93b8"],
        "note": "修仙、玄幻、都市异能的主流选择，容错最高。",
    },
    "cel": {
        "label": "日漫赛璐璐",
        "visual": "日系赛璐璐动画风，细线勾边，平涂上色与两层阴影，明亮通透，色调清爽",
        "character": "日系赛璐璐，细线勾边，平涂加两层阴影，发丝分组清晰；五官、骨相、发色、发型与服装一律按人物卡",
        "scene": "日系赛璐璐动画质感，细线勾边，平涂阴影，色彩明快，动作利落",
        "anchor": "日系动画的一帧，不是实拍影像",
        "negative": "厚涂，照片写实，3D 渲染，笔触粗粝，阴影过脏，五官比例漂移",
        "palette": ["#f7f3e8", "#7fb3d5", "#f5b7b1", "#34495e"],
        "note": "校园、日常、轻喜剧；线条干净，快节奏不吃亏。",
    },
    "korean": {
        "label": "韩漫厚涂",
        "visual": "韩漫厚涂，柔和体积光影，都市清冷配色，质感细腻",
        "character": "韩漫厚涂，柔和体积光影，皮肤高光有层次，发丝分层；五官、骨相、发色、发型与服装一律按人物卡",
        "scene": "韩漫厚涂动画质感，柔和体积光，都市冷调，人物轮廓干净",
        "anchor": "韩漫画面的一帧，不是实拍影像",
        "negative": "平涂赛璐璐，照片写实，3D 渲染，过度磨皮，五官扭曲",
        "palette": ["#23262e", "#c8a2a8", "#e8e2d6", "#5d6d7e"],
        "note": "甜宠、都市、女性向；脸部好看，情绪戏占优。",
    },
    "gag3d": {
        "label": "3D 国漫喜剧",
        "visual": (
            "3D 国漫三渲二（卡通渲染）：次世代建模的立体人物，皮肤干净通透、保留少量质感，"
            "头发成组、有顺光光泽，服装有真实布料与硬表面细节；"
            "电影感体积光、冷蓝霓虹的环境色、浅景深"
        ),
        "character": (
            "3D 国漫三渲二，次世代模型质感与卡通渲染描边，"
            "皮肤干净通透，服装有布料与硬表面细节；"
            "五官、骨相、发色、发型与服装一律按人物卡"
        ),
        "scene": (
            "3D 国漫三渲二场景：电影感 3D 渲染的空间与陈设，"
            "冷蓝霓虹或暖金逆光，浅景深与体积光"
        ),
        "anchor": "3D 国漫动画的一帧，不是实拍，也不是整帧平涂",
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
            "2026-12-03（rev 8）：画风段不再自带「允许叠 2D 卡通符号」——那句话只在开梗时由 gag.py 追加，"
            "否则关着梗的剧也会被要求画方块头。"
        ),
    },
    "cg3d": {
        "label": "3D 国漫三渲二",
        "visual": "3D 国漫三渲二，次世代建模与卡通渲染，材质细节丰富，光影电影化",
        "character": "3D 国漫三渲二，次世代模型质感与卡通渲染描边，布料与金属细节；五官、骨相、发色、发型与服装一律按人物卡",
        "scene": "3D 国漫三渲二动画质感，卡通渲染描边，体积光与景深",
        "anchor": "3D 国漫动画的一帧，不是实拍影像",
        "negative": "纯 2D 平涂，照片写实，低模，塑料质感，面部崩坏",
        "palette": ["#101820", "#d4af37", "#7f8c8d", "#c0392b"],
        "note": "大场面修仙、战斗；观感高级，但角色一致性最难控。",
    },
    "ink": {
        "label": "水墨国风",
        "visual": "水墨国风，宣纸质感与墨色晕染，留白构图，青绿与赭石点缀，意境优先",
        "character": "国风工笔，墨线勾勒，淡彩晕染，衣纹有笔意；五官、骨相、发色、发型与服装一律按人物卡",
        "scene": "水墨动画质感，宣纸纹理，墨色晕染与留白，烟云雾气",
        "anchor": "水墨动画的一帧，不是实拍影像",
        "negative": "照片写实，厚涂，3D 渲染，高饱和大色块，线稿脏乱",
        "palette": ["#f2efe6", "#2c3e50", "#4a6b5d", "#a67c52"],
        "note": "仙侠、古风、意境向；空镜极美，动作戏偏弱。",
    },
    "retro": {
        "label": "复古连环画",
        "visual": "八十年代连环画风，钢笔线描与淡彩，纸张泛黄，构图讲究，人物造型质朴",
        "character": "复古连环画，钢笔线描，淡彩平涂，纸张质感；五官、骨相、发色、发型与服装一律按人物卡",
        "scene": "复古连环画动画质感，线描与淡彩，纸纹颗粒，色调偏暖旧",
        "anchor": "连环画的一帧，不是实拍影像",
        "negative": "现代赛璐璐，照片写实，3D 渲染，荧光色，过度锐化",
        "palette": ["#e8dcc0", "#5b4636", "#8c6a4a", "#3b3b3b"],
        "note": "年代、武侠、志怪；风格强，受众偏窄但记忆点足。",
    },
    "chibi": {
        "label": "Q 版沙雕",
        "visual": "Q 版沙雕动画风，二头身比例，圆润线条，色块明快",
        "character": "Q 版，二头身，圆润线条，简化五官，明快配色",
        "scene": "Q 版动画质感，二头身角色，圆润线条，明快色块",
        "anchor": "Q 版动画的一帧，不是实拍影像",
        "negative": "写实比例，照片写实，3D 渲染，阴郁色调，五官复杂",
        "palette": ["#fff4d6", "#ff9f68", "#6ec6ff", "#3d3d3d"],
        "note": "搞笑、日常、泡面番；成本最低，情感戏撑不住。",
    },
    "realistic": {
        "label": "写实电影感",
        "visual": "写实电影感，自然皮肤纹理，浅景深，胶片颗粒",
        "character": "写实电影感，自然皮肤纹理与毛孔，真实肤色层次；五官、骨相、发色、发型与服装一律按人物卡",
        "scene": "电影级写实质感，自然光影，浅景深，胶片颗粒",
        "negative": "卡通，赛璐璐，厚涂，3D 渲染，塑料皮肤，五官失真",
        "palette": ["#1c1c1c", "#8d7b68", "#d9cbb3", "#4b5d67"],
        "note": "AI 短剧常用；漫剧里容易撞脸、恐怖谷。",
    },
    "photo": {
        "label": "真人写真",
        "visual": "真人感写真风，真实光影与肤色层次，侧逆光，浅景深",
        "character": (
            "真人感写真，皮肤干净细腻，保留真实肤色层次与质感，"
            "侧逆光发丝透光；五官、骨相、发色、发型与服装一律按人物卡"
        ),
        "scene": "真人感写真质感，真实光影层次，侧逆光，浅景深",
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
        # 2026-11-28 曾按要求清空待补；2026-12-03 用实测配方补齐（见 note）。
        "visual": (
            "高级CG渲染，极繁主义的美术密度，梦幻且神秘；"
            "肤质细腻如瓷，发丝根根分明且带有迷人光泽；8K 超高清，大师级光影刻画"
        ),
        "character": (
            "高级CG渲染，肤质细腻如瓷，发丝根根分明且带有迷人光泽，"
            "8K 超高清，大师级光影；五官、骨相、发色、发型与服装一律按人物卡"
        ),
        "scene": "极繁主义的美术密度，梦幻且神秘；8K 超高清，大师级光影刻画",
        "anchor": "高级CG渲染的一帧，不是实拍",
        "negative": "实拍照片，真人皮肤纹理，塑料手办感，2D 平涂，赛璐璐，低模，水印，文字，画风漂移",
        "palette": ["#e8c9a0", "#b0703c", "#3a2a1c", "#f2e6d6"],
        "note": (
            "配方来自用户给的稳定样张（2026-11 的「18岁少女·异域服饰」那条），"
            "并由 i0315–i0319 的消融实验确认分工：同一段人物内容，零画风词出的是实拍照片；"
            "只加「高级CG渲染」就回到 CG 人像；只加「肤质细腻如瓷、发丝根根分明」"
            "只是柔光写真，拉不出 CG —— 所以媒材词是闸，质感词是皮。"
            "「极繁主义 / 梦幻且神秘」是美术取向；哪部剧不想要这么满的装饰密度，"
            "把这两句挪到项目风格（style_bible.promptSuffix）里，画风档本身可以不动。"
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
    options = [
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
            "source": "",
        }
        for key, preset in STYLE_PRESETS.items()
        if not preset.get("hidden")
    ]
    options.extend(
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
            "source": preset.get("source", ""),
        }
        for key, preset in EXTRA_PRESETS.items()
    )
    return options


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
    if text in STYLE_PRESETS or text in EXTRA_PRESETS:
        return text
    for key, preset in {**STYLE_PRESETS, **EXTRA_PRESETS}.items():
        if text == preset["label"]:
            return key
    return infer_style_key(text)


def infer_style_key(text: Any) -> str:
    """Guess a preset from free-text style words (old projects have no key)."""
    value = str(text or "")
    rules = (
        ("gag3d", ("3D 国漫喜剧", "沙雕 3D", "3D 喜剧", "救世小队", "肘击")),
        ("semi", ("2.5D", "2.5d", "半写实", "拟真", "真人比例")),
        ("cgcine", ("CG 电影感", "高级CG", "CG 渲染", "CG 角色", "3D CG", "PBR")),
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
    preset = dict(EXTRA_PRESETS.get(key) or STYLE_PRESETS[key])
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
            "写实电影感皮肤质感",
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
            "皮肤质感",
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
#
# 人物定妆图的固定尾句：画幅、背景、棚光、去水印只在这一处说一次。
# 2026-12-03 之前 pipeline / http_api / web 各写一份，三份还不一样
# （「三分之四侧身」「干净的中性灰背景」「电影级角色设定图」），
# 于是同一条提示词里出现三个背景、两次「半身像」。改这里，三处一起改。
CHARACTER_SHEET_TAIL = (
    "半身像（腰部以上），不要全身和鞋子；干净中性灰背景，柔和棚拍光，"
    "统一面部特征与发型，无文字、无水印。"
)

# 表情与脸朝向是「这一张怎么拍」，不是「这个人长什么样」。
# 参数工坊把它们写进了卡片的 `face`（表情/脸朝向两个滑块），于是分镜和关键帧的
# 「角色视觉锁定」里会带上一句「表情平静，嘴角自然不笑，正面，头部正对镜头」，
# 和镜头自己的「回头看向门口」「收着演」直接顶牛。动作提示词在拼 cast 行时用这个
# 函数剥掉它们；定妆图不剥（那张确实要正面、要中性表情）。
_ACTION_POSE_PHRASES: tuple[str, ...] = (
    "表情平静，嘴角自然不笑",
    "嘴角自然不笑",
    "嘴角微微上扬，浅笑",
    "表情冷淡，嘴唇放松",
    "轻微惊讶，眼睛睁大",
    "正面，头部正对镜头",
    "头部正对镜头",
    "四分之三侧脸",
    "头部微侧，眼睛看镜头",
    "表情平静",
)


def strip_pose(text: Any) -> str:
    """Drop staging instructions (expression / facing) from an action prompt's cast line."""
    value = str(text or "")
    if not value:
        return ""
    for phrase in _ACTION_POSE_PHRASES:
        value = value.replace(phrase, "")
    value = re.sub(r"[；;，,]{2,}", "，", value)
    value = re.sub(r"[，,]\s*。", "。", value)
    value = re.sub(r"^[\s；;，,。]+", "", value)
    value = re.sub(r"[\s；;，,]+$", "", value)
    return value.strip()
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


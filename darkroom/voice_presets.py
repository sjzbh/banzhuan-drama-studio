"""声音原型 / 音色卡库。

一张「音色卡」= 可直接套进声音卡的一组声线设定：
- fields：voiceType / pitch / texture / energy / accent / defaultEmotion
- baseRate：语速基线（老年 0.9、帝王 0.9、市井 1.05…）
- designPrompt：喂给 Seed-Audio 文生语音的整段配方（含反例）
- styleHint：每句合成时追加的短提示（≤90 字，不能含引号台词/倍率）
- keywords：名字/类型/标签里出现就自动套用（只覆盖 AI 推断补过的字段）
- summary：给 UI 显示的一句话（不参与生成）

分类依据（创作向，非声学标准）：
- FlowPix《道长配音音色》/《仙风道骨声线》：气声、慢速 0.82–0.92、calm、句尾收住；
- 道教文化中心《声乐》：念唱式起伏不大、吟诵式音域窄、一字一音、句末落音规范；
- B 站声线分类合集（萝莉/御姐/少御/病娇/女王/少女/中老年…）与枫原万叶少年音教学
  （喉腔为主、胸腔共鸣少、少量气息、语速稍快）。
详见 docs/VOICE-CARDS-LIBRARY.md。
"""

from __future__ import annotations

from typing import Any

VOICE_PRESETS: dict[str, dict[str, Any]] = {
    "xianfeng": {
        "label": "仙风道骨",
        "category": "男·老年",
        "gender": "male",
        "ageBand": "elder",
        "keywords": ("老仙", "仙人", "道长", "道人", "真人", "道门", "方士", "天师", "老祖", "世外"),
        "fields": {
            "voiceType": "道门长者",
            "voiceProfile.pitch": "中低",
            "voiceProfile.texture": "气声虚化，略带沙哑",
            "voiceProfile.energy": "收着说，不疾不徐",
            "voiceProfile.accent": "文白夹杂，字尾收住",
            "defaultEmotion": "超脱，不骄不躁，慈悲中带告诫",
        },
        "baseRate": 0.88,
        "designPrompt": (
            "老年男性，中低音，气声虚化、略带沙哑，胸腔共鸣，音量不大但字字清楚；"
            "音域窄、起伏小，语速慢，句间停顿长，句尾下沉收住、余音渐弱；"
            "念白腔，像念经与吟白之间，不要唱；情绪克制，超脱、不骄不躁、慈悲中带告诫。"
            "不要播音腔、不要洪亮、不要上扬尾音、不要大侠豪迈、不要阴森。"
        ),
        "styleHint": "气声、收着说、句尾下沉、停顿留白",
        "summary": "窄音域、气声、句尾下沉；出世的仙，不是入世的侠。",
    },
    "emperor": {
        "label": "帝王威压",
        "category": "男·中年",
        "gender": "male",
        "ageBand": "middle",
        "keywords": ("帝王", "皇帝", "陛下", "主公", "枭雄", "权臣", "王上", "霸主"),
        "fields": {
            "voiceType": "帝王",
            "voiceProfile.pitch": "低",
            "voiceProfile.texture": "胸腔共鸣厚，字字有重量",
            "voiceProfile.energy": "压着说，不怒自威",
            "voiceProfile.accent": "官腔，字正腔圆",
            "defaultEmotion": "威严内敛，喜怒不形于色",
        },
        "baseRate": 0.9,
        "designPrompt": (
            "中年男性，低音，胸腔共鸣厚，音量不大但压迫感强；音域窄，语速慢，"
            "停顿有分量，句尾下压收住，不拖尾音；情绪内敛，喜怒不形于色。"
            "不要吼、不要播音腔、不要江湖气、不要阴森。"
        ),
        "styleHint": "胸腔共鸣、压着说、句尾下压",
        "summary": "低音厚共鸣、字字有重量；威严靠停顿，不靠吼。",
    },
    "strategist": {
        "label": "军师谋士",
        "category": "男·青中年",
        "gender": "male",
        "ageBand": "middle",
        "keywords": ("军师", "谋士", "丞相", "尚书", "太傅", "幕僚", "谋臣"),
        "fields": {
            "voiceType": "谋士",
            "voiceProfile.pitch": "中",
            "voiceProfile.texture": "清朗偏薄，气息稳",
            "voiceProfile.energy": "娓娓道来，收着说",
            "voiceProfile.accent": "文白夹杂，逻辑重音清楚",
            "defaultEmotion": "冷静克制，成竹在胸",
        },
        "baseRate": 0.96,
        "designPrompt": (
            "中年男性，中等音高，清朗偏薄，气息稳，口腔共鸣为主；语速中等偏慢，"
            "逻辑重音清楚，句间有短停顿，尾音轻收不拖；情绪冷静克制、成竹在胸。"
            "不要武将的洪亮、不要播音腔、不要阴柔。"
        ),
        "styleHint": "清朗、稳住、逻辑重音",
        "summary": "清朗偏薄、娓娓道来；重音落在判断上，不靠音量。",
    },
    "general": {
        "label": "武将猛将",
        "category": "男·青中年",
        "gender": "male",
        "ageBand": "adult",
        "keywords": ("武将", "将军", "统帅", "猛将", "校尉", "先锋", "中郎将"),
        "fields": {
            "voiceType": "武将",
            "voiceProfile.pitch": "中低",
            "voiceProfile.texture": "胸腔厚，略带沙哑",
            "voiceProfile.energy": "外放有力，爆发收得住",
            "voiceProfile.accent": "直白，字头重",
            "defaultEmotion": "血性、果决",
        },
        "baseRate": 1.02,
        "designPrompt": (
            "成年男性，中低音，胸腔共鸣厚，略带沙哑；语速中等偏快，字头重、爆发力强，"
            "但句尾收得住不飘；情绪血性果决。不要奶油、不要书生气、不要一味吼叫。"
        ),
        "styleHint": "字头重、爆发、句尾收住",
        "summary": "胸腔厚、字头重；能炸也能收，不是一路吼。",
    },
    "scholar": {
        "label": "书生文士",
        "category": "男·青年",
        "gender": "male",
        "ageBand": "adult",
        "keywords": ("书生", "文士", "秀才", "公子", "学子", "儒生", "郎君"),
        "fields": {
            "voiceType": "文士",
            "voiceProfile.pitch": "中高",
            "voiceProfile.texture": "清亮偏薄，气息轻",
            "voiceProfile.energy": "温和、略拘谨",
            "voiceProfile.accent": "文雅，尾音轻收",
            "defaultEmotion": "温润、克制",
        },
        "baseRate": 0.97,
        "designPrompt": (
            "青年男性，中高音，清亮偏薄，气息轻，头腔与口腔共鸣；语速中等偏慢，"
            "咬字文雅，尾音轻收，句间留一点气口；情绪温润克制、略带拘谨。"
            "不要粗、不要油、不要端庄成播音。"
        ),
        "styleHint": "清亮、文雅、尾音轻收",
        "summary": "清亮偏薄、文雅轻收；书卷气，不是奶油小生。",
    },
    "rogue": {
        "label": "市井痞气",
        "category": "男·青年",
        "gender": "male",
        "ageBand": "adult",
        "keywords": ("市井", "泼皮", "流氓", "痞", "小贩", "混混", "地痞"),
        "fields": {
            "voiceType": "市井",
            "voiceProfile.pitch": "中",
            "voiceProfile.texture": "略糙，带一点鼻音",
            "voiceProfile.energy": "松、油滑",
            "voiceProfile.accent": "口语，尾音上挑",
            "defaultEmotion": "嬉皮笑脸，见风使舵",
        },
        "baseRate": 1.05,
        "designPrompt": (
            "青年男性，中等音高，音色略糙、带一点鼻音；语速偏快，口语化，尾音上挑带滑，"
            "句间有笑气；情绪嬉皮笑脸、见风使舵。不要字正腔圆、不要播音腔、不要凶。"
        ),
        "styleHint": "口语、尾音上挑、带笑气",
        "summary": "糙、油、尾音上挑；一开口就是街面上的。",
    },
    "villain": {
        "label": "阴鸷反派",
        "category": "男·中青年",
        "gender": "male",
        "ageBand": "middle",
        "keywords": ("反派", "奸臣", "妖道", "魔头", "刺客", "阴鸷", "权奸", "邪"),
        "fields": {
            "voiceType": "反派",
            "voiceProfile.pitch": "中低",
            "voiceProfile.texture": "气声偏冷，略带沙哑",
            "voiceProfile.energy": "收着说，慢",
            "voiceProfile.accent": "字尾拖，气声收",
            "defaultEmotion": "阴冷、算计",
        },
        "baseRate": 0.92,
        "designPrompt": (
            "中年男性，中低音，气声偏冷、略带沙哑；音量不大，语速慢，字尾轻轻拖住再用气声收，"
            "停顿里有笑意；情绪阴冷、算计。不要吼、不要妖里妖气、不要动漫腔。"
        ),
        "styleHint": "气声冷、字尾拖、慢",
        "summary": "气声冷、字尾拖；越轻越狠，不靠张牙舞爪。",
    },
    "madman": {
        "label": "疯批病娇",
        "category": "男/女·青年",
        "gender": "",
        "ageBand": "adult",
        "keywords": ("疯批", "病娇", "癫", "狂", "妖孽"),
        "fields": {
            "voiceType": "疯批",
            "voiceProfile.pitch": "中高",
            "voiceProfile.texture": "气声多，忽明忽暗",
            "voiceProfile.energy": "起伏大，忽快忽慢",
            "voiceProfile.accent": "尾音上扬带笑",
            "defaultEmotion": "兴奋压着疯",
        },
        "baseRate": 1.0,
        "designPrompt": (
            "青年，中高音，气声多、音色忽明忽暗；语速忽快忽慢，句尾偶尔上扬带笑，"
            "情绪在兴奋与冷静之间切换；像压着疯。不要单纯大喊、不要可爱、不要播音腔。"
        ),
        "styleHint": "气声、忽快忽慢、尾音带笑",
        "summary": "气声忽明忽暗、节奏不稳；疯是压出来的。",
    },
    "narrator": {
        "label": "旁白叙述",
        "category": "中性",
        "gender": "neutral",
        "ageBand": "middle",
        "keywords": ("旁白", "画外音", "解说", "叙述者"),
        "fields": {
            "voiceType": "旁白",
            "voiceProfile.pitch": "中低",
            "voiceProfile.texture": "干净，少气声",
            "voiceProfile.energy": "平稳、克制",
            "voiceProfile.accent": "标准普通话，尾音收",
            "defaultEmotion": "客观、留白",
        },
        "baseRate": 0.96,
        "designPrompt": (
            "中年，中低音，干净、少气声，胸腔与口腔共鸣均衡；语速中等，句子完整，"
            "句尾收住不拖，段落之间留白；情绪客观克制，不代入角色。"
            "不要播音腔的夸张起伏、不要评书味、不要煽情。"
        ),
        "styleHint": "平稳、客观、句间留白",
        "summary": "干净、平稳、留白；讲故事的人，不进戏。",
    },
    "girl": {
        "label": "少女清亮",
        "category": "女·青年",
        "gender": "female",
        "ageBand": "teen",
        "keywords": ("少女", "姑娘", "妹子", "丫头", "小姐", "女侠"),
        "fields": {
            "voiceType": "少女",
            "voiceProfile.pitch": "中高",
            "voiceProfile.texture": "清亮，气息浅",
            "voiceProfile.energy": "轻快",
            "voiceProfile.accent": "口语，尾音轻扬",
            "defaultEmotion": "明快、天真",
        },
        "baseRate": 1.03,
        "designPrompt": (
            "少女，中高音，清亮、气息浅，头腔与口腔共鸣；语速偏快，尾音轻扬但不飘，"
            "句间有笑气；情绪明快天真。不要夹子音、不要甜腻、不要御姐的低沉。"
        ),
        "styleHint": "清亮、轻快、尾音轻扬",
        "summary": "清亮轻快、尾音轻扬；甜而不夹。",
    },
    "queen": {
        "label": "御姐气场",
        "category": "女·中青年",
        "gender": "female",
        "ageBand": "adult",
        "keywords": ("御姐", "女王", "女将", "女官", "掌门", "夫人", "女帝"),
        "fields": {
            "voiceType": "御姐",
            "voiceProfile.pitch": "中低",
            "voiceProfile.texture": "胸腔共鸣，略带气声",
            "voiceProfile.energy": "稳、压得住",
            "voiceProfile.accent": "字尾收",
            "defaultEmotion": "从容、掌控",
        },
        "baseRate": 0.95,
        "designPrompt": (
            "成年女性，中低音，胸腔共鸣、略带气声；语速中等偏慢，字尾收住，"
            "停顿从容，不拖腔；情绪从容、掌控感强。不要甜、不要高亮、不要撒娇。"
        ),
        "styleHint": "胸腔、稳住、字尾收",
        "summary": "中低胸腔、稳而收；气场不是靠喊。",
    },
    "youth": {
        "label": "少年阳光",
        "category": "男·少年",
        "gender": "male",
        "ageBand": "teen",
        "keywords": ("少年", "少侠", "小将", "少年郎"),
        "fields": {
            "voiceType": "少年",
            "voiceProfile.pitch": "中高",
            "voiceProfile.texture": "喉腔为主，胸腔共鸣少，少量气息",
            "voiceProfile.energy": "明亮、语速稍快",
            "voiceProfile.accent": "口语，尾音干净",
            "defaultEmotion": "阳光、直率",
        },
        "baseRate": 1.02,
        "designPrompt": (
            "少年男性，中高音，喉腔共鸣为主、胸腔共鸣少，少量气息；语速稍快，"
            "声音明亮、尾音干净，带一点笑意；情绪阳光直率。不要大叔的低沉、不要奶油。"
        ),
        "styleHint": "喉腔、明亮、尾音干净",
        "summary": "喉腔为主、明亮稍快；阳光但不奶。",
    },
    "child": {
        "label": "正太稚气",
        "category": "男·儿童",
        "gender": "male",
        "ageBand": "child",
        "keywords": ("正太", "孩童", "小童", "童子", "幼童"),
        "fields": {
            "voiceType": "孩童",
            "voiceProfile.pitch": "高",
            "voiceProfile.texture": "头腔共鸣，清亮",
            "voiceProfile.energy": "短促、语速快",
            "voiceProfile.accent": "童声，咬字略松",
            "defaultEmotion": "好奇、稚气",
        },
        "baseRate": 1.06,
        "designPrompt": (
            "男童，音高偏高，头腔共鸣、清亮；语速快，句子短促，咬字略松，"
            "句尾偶尔上扬；情绪好奇稚气。不要成人压低装小孩、不要尖利。"
        ),
        "styleHint": "头腔、短促、略上扬",
        "summary": "头腔清亮、句子短促；真稚气，不是捏嗓子。",
    },
    "uncle": {
        "label": "大叔沧桑",
        "category": "男·中年",
        "gender": "male",
        "ageBand": "middle",
        "keywords": ("大叔", "掌柜", "老兵", "教头", "老爹", "父亲", "师傅"),
        "fields": {
            "voiceType": "大叔",
            "voiceProfile.pitch": "低",
            "voiceProfile.texture": "沙哑，胸腔厚",
            "voiceProfile.energy": "慢、疲惫或稳",
            "voiceProfile.accent": "口语，尾音沉",
            "defaultEmotion": "沧桑、克制",
        },
        "baseRate": 0.93,
        "designPrompt": (
            "中年男性，低音，沙哑、胸腔共鸣厚；语速偏慢，尾音沉下去，句间有叹息感；"
            "情绪沧桑克制。不要播音腔、不要江湖腔、不要阴森。"
        ),
        "styleHint": "沙哑、尾音沉、叹气感",
        "summary": "沙哑胸腔、尾音沉；有故事，不卖惨。",
    },
    "granny": {
        "label": "老妪慈声",
        "category": "女·老年",
        "gender": "female",
        "ageBand": "elder",
        "keywords": ("老妪", "老妇", "婆婆", "奶奶", "姥姥", "老身"),
        "fields": {
            "voiceType": "老妪",
            "voiceProfile.pitch": "中低",
            "voiceProfile.texture": "气声多，沙哑",
            "voiceProfile.energy": "慢、略颤",
            "voiceProfile.accent": "口语，字尾轻",
            "defaultEmotion": "慈祥、念叨",
        },
        "baseRate": 0.9,
        "designPrompt": (
            "老年女性，中低音，气声多、沙哑；语速慢，气息略颤，句间停顿长，"
            "字尾轻收；情绪慈祥、带念叨感。不要尖、不要装可爱、不要播音腔。"
        ),
        "styleHint": "气声、慢、字尾轻",
        "summary": "气声沙哑、慢而颤；慈祥不是装出来的。",
    },
}

# 卡片 UI 的展示顺序（先男后女再中性）
PRESET_ORDER = [
    "emperor",
    "strategist",
    "general",
    "scholar",
    "rogue",
    "villain",
    "madman",
    "uncle",
    "xianfeng",
    "queen",
    "girl",
    "granny",
    "youth",
    "child",
    "narrator",
]


def preset_list() -> list[dict[str, Any]]:
    """给 API/UI 的公开列表（不含设计提示词里的长文也照给，方便人工改提示词）。"""
    rows: list[dict[str, Any]] = []
    for key in PRESET_ORDER:
        preset = VOICE_PRESETS.get(key)
        if not preset:
            continue
        rows.append(
            {
                "id": key,
                "label": preset["label"],
                "category": preset.get("category") or "",
                "gender": preset.get("gender") or "",
                "ageBand": preset.get("ageBand") or "",
                "summary": preset.get("summary") or "",
                "fields": dict(preset.get("fields") or {}),
                "baseRate": preset.get("baseRate"),
                "styleHint": preset.get("styleHint") or "",
            }
        )
    return rows

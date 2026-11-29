import json
import urllib.request

BASE = "http://127.0.0.1:8765"

# 基线提示词（template 版，无重复）
BASE_PROMPT = (
    "深棕色头发，长发及腰，空气刘海，低双丸子头，微卷发，发尾自然内扣，粉色缎带发饰，"
    "粉色针织开衫，内搭白色衬衫，粉色蝴蝶结，左胸学院校徽，灰色双肩包带，"
    "表情平静，嘴角自然不笑，正面，头部正对镜头，标准脸宽，标准脸长，下颌收窄，下巴偏尖，"
    "脸颊微圆，软组织饱满，眉毛纤细，眉形平直，眼睛偏大，眼裂仍偏长，圆眼，虹膜露出多，"
    "深棕色虹膜，鼻梁高度适中，鼻头小巧，唇形适中，裸粉色唇，冷白皮，淡腮红。"
    "年龄与体型按卡片：青少年，保持青少年比例，不要幼儿化，也不要成年化。"
    "性别按卡片：女性。女性面部与身体结构，不要男性化。"
    "3D 国漫 2.5D 二次元写实角色设定图，次世代 CG 高模，半身像（腰部以上），正面微侧，"
    "白色/浅灰干净背景，柔和棚拍光；比例按卡片年龄与形态：成年角色 7.5–8 头身、长椭圆脸、下颌线清晰；"
    "少女/萝莉形态保持少女比例、小巧 V 脸；大而清澈的杏眼、眼裂偏长、眼白比例自然、虹膜精细、双高光、睫毛分明；"
    "鼻梁挺直或小巧、唇形自然有唇纹；皮肤冷白细腻、次表面散射、轻微毛孔与腮红；发丝根根分明；"
    "服装布料/针织纹理清晰；高精度 3D 渲染；按卡片年龄、身高、形态与人群出图；画面只到腰部以上，不画全身和鞋子。"
    "项目风格：主风格；主色板：#f4e9e4、#d8a7b0、#6b4a3f、#c9b8a8。"
    "半身像，干净中性灰背景，柔和棚拍光，统一面部特征与发型，无文字、无水印。"
    "反向约束（画面不要出现）：2D 平涂，赛璐璐，粗线稿，Pixar，Disney，3D 动画电影，盲盒，手办，"
    "BJD 娃娃，玩具感，Q 版，二头身，夸张大头，玩具比例，塑料皮肤，油光，过度磨皮，恐怖谷，"
    "真人照片，高饱和，糖果色，全身，鞋子，复杂背景，多余人物，文字，水印，画风漂移。"
    "渲染参数：纯白色无缝背景；柔和棚拍光，低对比；皮肤细腻，轻微纹理；眼睛有明亮双高光，虹膜通透。"
)

# 加固：只动装饰层，脸/画风一个字不改
ANCHORS = [
    ("低双丸子头", "低双丸子头（两个丸子分别固定在耳后两侧，明显低于头顶，不发髻高耸）"),
    ("粉色缎带发饰", "粉色缎带发饰绑在两个丸子的根部"),
    ("粉色针织开衫", "粉色针织开衫（平滑细针织，表面平整，看不到麻花纹、绞花纹或编织凸纹）"),
    ("左胸学院校徽", "左胸单枚银色盾形校徽（盾牌轮廓内含十字与星，无金边、无花形、无复杂纹章）"),
    ("灰色双肩包带", "灰色双肩包带（两条，从双肩垂到胸前）"),
]

HARD_NEG = (
    "额外禁止：高扎丸子头，丸子位于头顶，发髻高耸，麻花编织，绞花纹针织，凸起编织纹，"
    "金色徽章，花形徽章，复杂纹章，荷叶领，蕾丝领，大翻领。"
)


def build():
    p = BASE_PROMPT
    for old, new in ANCHORS:
        if old not in p:
            raise SystemExit("锚点未命中：" + old)
        p = p.replace(old, new, 1)
    return p + HARD_NEG


def post(path, data, timeout=600):
    body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=body, method="POST")
    req.add_header("Content-Type", "application/json; charset=utf-8")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


prompt = build()
print("加固后长度：%d" % len(prompt))
print(prompt[:260])
print("...")

for tag in ("G1", "G2"):
    r = post("/api/generate/image", {
        "prompt": prompt,
        "model": "doubao-seedream-5-5-261028",
        "size": "1728x2304",
        "watermark": False,
        "titleSuffix": "加固版",
    })
    images = r.get("images") or []
    img = images[-1] if images else {}
    print("%s -> %s" % (tag, img.get("id")))

import json
import urllib.request

BASE = "http://127.0.0.1:8765"

# ==== semi 风格层 · 去角色化版 ====
STYLE = (
    "3D 国漫 2.5D 二次元写实角色设定图，次世代 CG 高模，高精度 3D 渲染。"
    "半身像（腰部以上），正面微侧，画面只到腰部以上，不画全身和鞋子。"
    "纯白色无缝背景，柔和棚拍光，低对比。"
    "头身比按年龄：成年角色 7.5–8 头身，少年/儿童按各自年龄比例，不做二头身。"
    "五官比例、眼型、鼻型、唇形、脸型、肤色完全按角色描述，"
    "不额外放大眼睛、不改变脸型、不统一肤色。"
    "皮肤细腻、次表面散射，保留角色自身肤色。"
    "发丝根根分明；服装布料与针织纹理清晰。"
    "无文字，无水印。"
)

NEG = (
    "反向约束（画面不要出现）：2D 平涂，赛璐璐，粗线稿，Pixar，Disney，3D 动画电影，"
    "盲盒，手办，BJD 娃娃，玩具感，Q 版，二头身，夸张大头，玩具比例，塑料皮肤，油光，"
    "过度磨皮，恐怖谷，真人照片，高饱和，糖果色，全身，鞋子，复杂背景，多余人物，"
    "文字，水印，画风漂移，放大眼睛，大眼萌，统一脸型，削尖下巴，幼态化，年轻化，"
    "抹平年龄特征。"
)

RENDER = (
    "渲染参数：纯白色无缝背景；柔和棚拍光，低对比；皮肤细腻，轻微纹理；"
    "眼睛有双高光，虹膜通透。"
)

CASTS = {
    "T_A_男28": (
        "二十八岁男性，方脸，下颌线清晰，下巴方正，剑眉，眉毛浓黑，单眼皮，细长眼，"
        "眼裂偏窄，鼻梁高挺，薄唇，肤色偏麦色。短发，两侧推短。深灰色高领毛衣，黑色外套。"
        "面无表情，直视镜头。"
    ),
    "T_B_女40": (
        "四十岁女性，圆脸，脸颊饱满，下颌线柔和，弯眉，双眼皮，眼角与法令处有细纹，"
        "鼻梁适中，唇形适中，豆沙色唇，肤色白皙偏暖。低盘发，驼色高领毛衣。微笑，眼神平和。"
    ),
    "T_C_少年15": (
        "十五岁少年，圆脸，婴儿肥，短眉，圆眼，眼白比例多，眼距略宽，鼻梁低，鼻头小巧，"
        "唇形饱满，粉色唇，肤色白皙透红。短发，碎刘海，白色圆领 T 恤。侧头看向镜头，表情好奇。"
    ),
}


def post(path, data, timeout=600):
    body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=body, method="POST")
    req.add_header("Content-Type", "application/json; charset=utf-8")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


for tag, body in CASTS.items():
    prompt = body + STYLE + NEG + RENDER
    r = post("/api/generate/image", {
        "prompt": prompt,
        "model": "doubao-seedream-5-5-261028",
        "size": "2048x2048",
        "watermark": False,
        "titleSuffix": "semi去角色化-" + tag,
    })
    img = (r.get("images") or [{}])[-1]
    print("%-12s %s" % (tag, img.get("id")))

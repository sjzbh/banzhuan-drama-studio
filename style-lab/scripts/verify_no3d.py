import json
import urllib.request

BASE = "http://127.0.0.1:8765"

# ==== 去建模版：只留摄影 + 白底 + 材质，不出现任何 3D/CG/高模/渲染 词 ====
STYLE = (
    "人像摄影，角色设定图，半身像（腰部以上），正面微侧，画面只到腰部以上，不画全身和鞋子。"
    "纯白色无缝背景，柔和棚拍光，低对比。"
    "头身比按年龄：成年角色 7.5–8 头身，少年/儿童按各自年龄比例。"
    "五官比例、眼型、鼻型、唇形、脸型、肤色完全按角色描述。"
    "皮肤干净细腻，保留真实肤色层次与质感。"
    "发丝根根分明；服装布料与针织纹理清晰。"
    "无文字，无水印。"
)

NEG = (
    "反向约束（画面不要出现）：2D 平涂，赛璐璐，粗线稿，卡通，Q 版，盲盒，手办，"
    "BJD 娃娃，玩具感，二头身，夸张大头，塑料皮肤，硅胶感，油光，过度磨皮，恐怖谷，"
    "高饱和，糖果色，全身，鞋子，复杂背景，多余人物，文字，水印，画风漂移，"
    "放大眼睛，大眼萌，统一脸型，削尖下巴，幼态化，年轻化，抹平年龄特征，"
    "3D 建模感，CG 感，游戏建模，次世代高模，塑料发丝。"
)

CASTS = {
    "P_A_男28": (
        "二十八岁男性，方脸，下颌线清晰，下巴方正，剑眉，眉毛浓黑，单眼皮，细长眼，"
        "眼裂偏窄，鼻梁高挺，薄唇，肤色偏麦色。短发，两侧推短。深灰色高领毛衣，黑色外套。"
        "面无表情，直视镜头。"
    ),
    "P_B_女40": (
        "四十岁女性，圆脸，脸颊饱满，下颌线柔和，弯眉，双眼皮，眼角与法令处有细纹，"
        "鼻梁适中，唇形适中，豆沙色唇，肤色白皙偏暖。低盘发，驼色高领毛衣。微笑，眼神平和。"
    ),
    "P_C_少年15": (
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
    prompt = body + STYLE + NEG
    r = post("/api/generate/image", {
        "prompt": prompt,
        "model": "doubao-seedream-5-5-261028",
        "size": "2048x2048",
        "watermark": False,
        "titleSuffix": "去建模-" + tag,
    })
    img = (r.get("images") or [{}])[-1]
    print("%-12s %s" % (tag, img.get("id")))

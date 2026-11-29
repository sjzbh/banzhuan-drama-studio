import json
import urllib.request

BASE = "http://127.0.0.1:8765"

# L1 风格层（修正版：去掉角色化的肤色描述）
L1 = (
    "2.5D 二次元半写实渲染，次世代 CG，半身像，腰部以上。"
    "皮肤干净细腻，保留真实肤色层次与质感。"
    "侧逆光，发丝边缘透光亮起，柔和棚拍补光。"
    "无文字，无水印。"
)

# L4 场景层（统一，避免背景干扰判断）
L4 = "背景：浅灰到暖调的中性虚化，柔和散景，不抢人物。"

# L5 负向层（固定）
L5 = (
    "反向约束（画面不要出现）：放大眼睛，大眼萌，锥子脸，削尖下巴，整容感，网红脸，"
    "脸型改变，五官比例改变，2D 平涂，卡通，Q 版，盲盒感，手办感，中等建模，低模，"
    "塑料皮肤，硅胶感，国产 3D 动画角色，水印，文字，多手，面部变形。"
)

CASTS = {
    "A_男28": (
        "二十七八岁亚洲男性，严格保留原始五官比例与骨相，不做美化调整："
        "方脸，颧骨明显，下颌线清晰，下巴方正；"
        "剑眉，眉毛浓黑；"
        "单眼皮，细长眼，眼尾平，不放大眼睛；"
        "鼻梁高挺，鼻头方正；"
        "薄唇，唇色偏深。"
        "肤色偏麦色，干净细腻但保留真实肤色层次。"
        "短发，两侧推短，顶部略长。"
        "深灰色高领毛衣，黑色外套。"
        "面无表情，直视镜头，站姿挺直。"
    ),
    "B_女40": (
        "四十岁上下亚洲女性，严格保留原始五官比例与骨相，不做美化调整："
        "圆脸，脸颊饱满，下颌线柔和，下巴圆；"
        "弯眉，眉毛自然偏淡；"
        "双眼皮，眼睛温和，眼角有细微纹路；"
        "鼻梁适中，鼻头圆润；"
        "唇形适中，豆沙色唇。"
        "肤色白皙，干净细腻但保留真实肤色层次。"
        "低盘发，几缕碎发垂在耳侧。"
        "驼色高领毛衣。"
        "微笑，眼神平和。"
    ),
    "C_少年15": (
        "十五岁亚洲少年，严格保留原始五官比例与骨相，不做美化调整："
        "圆脸，脸颊带婴儿肥，下颌线柔和；"
        "短眉，眉毛偏淡；"
        "圆眼，眼白比例多，眼神好奇，不放大眼睛；"
        "鼻梁低，鼻头小巧；"
        "唇形饱满，粉色唇。"
        "肤色白皙透红，干净细腻但保留真实肤色层次。"
        "短发，碎刘海。"
        "白色圆领 T 恤。"
        "侧头看向镜头，表情好奇。"
    ),
}


def post(path, data, timeout=600):
    body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=body, method="POST")
    req.add_header("Content-Type", "application/json; charset=utf-8")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


for tag, body in CASTS.items():
    prompt = L1 + body + L4 + L5
    r = post("/api/generate/image", {
        "prompt": prompt,
        "model": "doubao-seedream-5-5-261028",
        "size": "1728x2304",
        "watermark": False,
        "titleSuffix": "风格验证-" + tag,
    })
    img = (r.get("images") or [{}])[-1]
    print("%-10s %s" % (tag, img.get("id")))

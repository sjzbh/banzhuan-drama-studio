import json
import urllib.request

BASE = "http://127.0.0.1:8765"

PROMPT = (
    "3D 国漫 2.5D 二次元半写实渲染，次世代 CG，半身像，腰部以上。"
    "十七八岁亚洲少女，严格保留原始人物的五官比例与骨相，不做美化调整："
    "小鹅蛋脸，颧骨平缓，下颌线柔和，下巴小巧但不尖；"
    "自然平眉，眉毛偏粗、颜色偏浅；"
    "眼睛中等大小，眼裂长度适中，眼尾微垂，内双，不放大眼睛；"
    "鼻梁低平，鼻头小巧圆润；"
    "唇偏薄，自然裸粉色，唇形平；"
    "皮肤白皙偏暖，干净细腻但保留真实肤色层次。"
    "中分中长发，深棕近黑，发尾微卷，柔顺服帖，几缕发丝垂在颊边，戴小耳钉。"
    "低头，视线向下看，表情安静，嘴角平。"
    "身穿米白色长款泰迪绒大衣，大翻领，蓬松毛感；"
    "内搭白色细针织高领毛衣；"
    "双手在身前较低处绞着毛衣下摆，手指自然交握。深色下装。"
    "背景：暖金色调的校园虚化，远处树影与建筑轮廓，人影剪影，柔和散景，不抢人物。"
    "侧逆光，发丝边缘透光亮起，柔和棚拍补光。"
    "无文字，无水印。"
    "反向约束（画面不要出现）：放大眼睛，大眼萌，锥子脸，削尖下巴，整容感，网红脸，"
    "脸型改变，五官比例改变，大波浪卷发，夸张腮红，细弯眉，写实照片，毛孔，皮肤纹理，"
    "2D 平涂，卡通，Q 版，水印，文字，多手，面部变形。"
)


def post(path, data, timeout=600):
    body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=body, method="POST")
    req.add_header("Content-Type", "application/json; charset=utf-8")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


r = post("/api/generate/image", {
    "prompt": PROMPT,
    "model": "doubao-seedream-5-5-261028",
    "size": "1728x2304",
    "watermark": False,
    "titleSuffix": "复刻-人物-保骨相",
})
img = (r.get("images") or [{}])[-1]
print("id=%s" % img.get("id"))

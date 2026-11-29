import json
import urllib.request

BASE = "http://127.0.0.1:8765"

PROMPT = (
    "时尚人像摄影，明星肖像大片，杂志封面质感，角色设定图。"
    "半身像（腰部以上），正面微侧，纯白色无缝背景。"
    "柔和轮廓光与柔光镜效果，低对比，浅景深，高级感。"
    "四十岁女性，圆脸，脸颊饱满，下颌线柔和，弯眉，双眼皮，眼角与法令处有细纹，"
    "鼻梁适中，唇形适中，豆沙色唇，肤色白皙偏暖。"
    "皮肤干净但保留真实质感与肤色层次，细腻可见。"
    "五官精致立体，骨相清晰，眼神有神。"
    "低盘发，驼色高领毛衣。微笑，眼神平和。"
    "无文字，无水印。"
    "反向约束（画面不要出现）：建模感，CG 感，3D 渲染，游戏建模，塑料皮肤，硅胶感，"
    "手办，盲盒，BJD 娃娃，玩具感，证件照，呆板，平光，过度磨皮，恐怖谷，"
    "卡通，Q 版，2D 平涂，赛璐璐，水印，文字，多手，面部变形。"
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
    "size": "2048x2048",
    "watermark": False,
    "titleSuffix": "摄影美化-女40",
})
img = (r.get("images") or [{}])[-1]
print("id=%s" % img.get("id"))

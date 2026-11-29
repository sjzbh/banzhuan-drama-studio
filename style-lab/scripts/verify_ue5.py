import json
import urllib.request

BASE = "http://127.0.0.1:8765"

PROMPT = (
    "Unreal Engine 5 实时渲染，影视级数字角色，MetaHuman 级面部精度，"
    "2.5D 二次元写实风格，游戏角色设定图。"
    "半身像（腰部以上），正面微侧，纯白色无缝背景，柔和棚拍光，轮廓光。"
    "四十岁女性，圆脸，脸颊饱满，下颌线柔和，弯眉，双眼皮，眼角与法令处有细纹，"
    "鼻梁适中，唇形适中，豆沙色唇，肤色白皙偏暖。低盘发，驼色高领毛衣。微笑，眼神平和。"
    "无文字，无水印。"
    "反向约束（画面不要出现）：真人照片，实拍，摄影，低模，手游宣传图，塑料皮肤，硅胶感，"
    "玩具感，盲盒，手办，Pixar，Disney，3D 动画电影，过度磨皮，平光，卡通，Q 版，"
    "2D 平涂，水印，文字，多手，面部变形。"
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
    "titleSuffix": "UE5-女40",
})
img = (r.get("images") or [{}])[-1]
print("id=%s" % img.get("id"))

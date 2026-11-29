import json
import urllib.request

BASE = "http://127.0.0.1:8765"

POSITIVE = (
    "日系清新漫剧画风，平涂上色，清晰轮廓线，超高细节。"
    "年轻女生，22岁，浅棕色长卷发，杏眼，浅豆沙唇色，米色针织长裙，温柔气质，"
    "半身立绘，纯色浅背景，自然站姿。"
    "柔和漫射光，色彩柔和低饱和。"
)

NEGATIVE = "脸部变形，五官错位，肢体畸形，杂乱装饰，画面模糊，阴影过重"

PROMPT = POSITIVE + "反向约束（画面不要出现）：" + NEGATIVE + "。"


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
    "titleSuffix": "用户提示词-日系清新",
})
img = (r.get("images") or [{}])[-1]
print("id=%s" % img.get("id"))

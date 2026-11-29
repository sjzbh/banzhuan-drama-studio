import json
import urllib.request

BASE = "http://127.0.0.1:8765"

PROMPT = (
    "电影级人像，浅景深，暖金色调，柔和逆光。"
    "年轻亚洲女生，22岁，浅棕色长卷发，杏眼，浅豆沙唇色，米色针织长裙，温柔气质，"
    "半身像，自然站姿。"
    "皮肤细腻通透有光泽，五官精致，发丝根根分明，服装材质清晰。"
    "背景柔和虚化，大颗散景光斑，暖金色调，色彩柔和低饱和，亮部通透。"
    "超高清，电影感，无文字，无水印。"
    "反向约束（画面不要出现）：脸部变形，五官错位，肢体畸形，杂乱装饰，画面模糊，"
    "阴影过重，塑料皮肤，硅胶感，手办感，3D 建模感，卡通，Q 版，2D 平涂，水印，文字。"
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
    "titleSuffix": "电影级人像-测试",
})
img = (r.get("images") or [{}])[-1]
print("id=%s" % img.get("id"))

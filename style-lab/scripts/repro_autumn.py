import json
import urllib.request

BASE = "http://127.0.0.1:8765"

PROMPT = (
    "秋季大学校园，午后侧逆光，金色阳光穿过树叶形成丁达尔光束，从画面左上方斜射下来。"
    "十七八岁亚洲少女，中长深棕色头发微卷，被风吹起几缕发丝飘在脸侧，戴小耳钉，"
    "低头，视线向下看，表情安静，嘴角平。"
    "身穿米白色长款毛绒大衣，泰迪绒质地，翻领，蓬松毛感；"
    "内搭白色麻花针织高领毛衣，麻花纹理清晰；"
    "双手在身前绞着毛衣下摆，手指自然交握。深色下装。"
    "背景：红砖教学楼，秋季树木，铺装路面与落叶，几个行人背影剪影，全部虚化。"
    "浅景深，人物清晰锐利，背景散景。暖金色调，高对比，逆光边缘光，发丝透光。"
    "画面上叠加金色裂纹与剥落纹理，像干裂金箔贴在画面表层，金色碎屑与光斑漂浮；"
    "裂纹只作为画面叠加层，不覆盖面部五官，不遮挡眼睛。"
    "写实摄影感，电影级调色，竖构图，半身到膝盖。无文字，无水印。"
    "反向约束（画面不要出现）：卡通，插画，3D 渲染，塑料皮肤，过度磨皮，水印，文字，"
    "正面路人，面部变形，多手，模糊人影，金箔糊脸。"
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
    "titleSuffix": "复刻-秋日校园",
})
images = r.get("images") or []
img = images[-1] if images else {}
print("id=%s" % img.get("id"))
print("url=%s" % img.get("imageUrl"))

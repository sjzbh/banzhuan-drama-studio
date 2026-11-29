import json
import urllib.request

BASE = "http://127.0.0.1:8765"

PROMPT = (
    "3D 国漫 2.5D 二次元半写实角色设定图，次世代 CG 高模，高精度 3D 渲染，半身像，腰部以上。"
    "十七八岁亚洲少女：中长深棕色头发，发丝柔顺服帖，几缕碎发垂在颊边，戴小耳钉；"
    "低头，视线向下看，表情安静，嘴角平。"
    "五官精致：小 V 脸，下颌收窄，下巴偏尖，脸颊微圆；"
    "大而清澈的杏眼，眼裂偏长，双眼皮，卧蚕明显，深棕色虹膜，双高光，睫毛分明；"
    "鼻梁细挺，鼻头小巧；唇形饱满，裸粉色唇；"
    "皮肤冷白细腻，次表面散射，淡腮红，无毛孔无瑕疵。"
    "身穿米白色长款毛绒大衣，泰迪绒质地，大翻领，蓬松柔软；"
    "内搭白色粗麻花针织高领毛衣，麻花纹理清晰；"
    "双手在身前绞着毛衣下摆，手指纤细自然。深色下装。"
    "背景浅灰干净，柔和棚拍光，浅景深虚化；暖金色逆光从后方轻扫发丝边缘。"
    "无文字，无水印。"
    "反向约束（画面不要出现）：写实照片，真人摄影，毛孔，皮肤纹理，油光，塑料感，"
    "2D 平涂，赛璐璐，卡通，Q 版，盲盒感，过度磨皮，恐怖谷，水印，文字，多手，面部变形。"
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
    "titleSuffix": "复刻-人物-半写实",
})
img = (r.get("images") or [{}])[-1]
print("id=%s" % img.get("id"))

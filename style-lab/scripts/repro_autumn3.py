import json
import urllib.request

BASE = "http://127.0.0.1:8765"

PROMPT = (
    "秋季大学校园，午后侧逆光，浓郁暖金色调，琥珀色与橙金色，高对比，暗部压深。"
    "金黄色阳光从人物正后方穿过来，形成强烈丁达尔光束与轮廓光，发丝边缘透光发亮，镜头轻微眩光。"
    "十七八岁亚洲少女，位于画面正中央；中长深棕色头发柔顺服帖，被风轻轻吹起几缕碎发飘在脸侧，戴小耳钉；"
    "低头，视线向下看，表情安静，嘴角平。"
    "身穿米白色长款毛绒大衣，泰迪绒质地，大翻领，蓬松毛感；"
    "内搭白色麻花针织高领毛衣，粗麻花纹理清晰；"
    "双手在身前绞着毛衣下摆，手指交握，肩膀微收。深色长裤。"
    "背景紧贴人物：近距离红砖教学楼墙面，秋季树影，铺装路面散落黄色落叶，"
    "两侧分布多个行人背影剪影，全部虚化。浅景深，人物清晰，背景强散景。"
    "画面上叠加金色裂纹与剥落纹理，像干裂金箔覆盖画面四角与背景，"
    "裂纹集中在画面边缘、天空、建筑与地面上，边缘处有较粗的金色裂口与翘起碎片；"
    "金色碎屑与光斑漂浮在人物周围的空气中。"
    "人物面部、颈部与大衣正面保持完全干净：没有任何金色裂纹、金线、碎片或光斑落在人脸和衣服上。"
    "写实摄影感，电影级调色，轻微胶片颗粒与柔焦，半身像，腰部以上到膝盖。无文字，无水印。"
    "反向约束（画面不要出现）：金色裂纹穿过脸部，脸上有金线，面部有金色碎片，面部被金箔覆盖，"
    "人物偏位，卡通，插画，3D 渲染，塑料皮肤，过度磨皮，水印，文字，正面路人，面部变形，多手，"
    "清晨冷白光，低对比，过曝。"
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
    "titleSuffix": "复刻-秋日校园-v3",
})
img = (r.get("images") or [{}])[-1]
print("id=%s" % img.get("id"))

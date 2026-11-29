import json
import urllib.request

BASE = "http://127.0.0.1:8765"

PROMPT = (
    "秋季大学校园，午后侧逆光，浓郁暖金色调，琥珀金与橙红，高对比，暗部压深，暖色温。"
    "金黄色阳光从人物后方穿过来，强烈丁达尔光束，发丝边缘透光亮起，镜头轻微眩光。"
    "十七八岁亚洲少女，位于画面中央略偏下，占画面约二分之一；"
    "中长深棕色头发柔顺服帖，几缕碎发被风轻轻吹起，戴小耳钉；"
    "低头，视线向下看，表情安静，嘴角平。"
    "身穿米白色长款毛绒大衣，泰迪绒质地，大翻领，蓬松毛感；"
    "内搭白色粗麻花针织高领毛衣；"
    "双手在身前绞着毛衣下摆，手指交握。深色长裤。"
    "背景开阔：中远景是红砖教学楼立面与成排秋季树木，红黄树叶层叠，"
    "铺装路面与散落的黄色落叶，两侧和远处分布多个行人背影剪影，全部虚化。"
    "浅景深，人物清晰，背景强散景。"
    "画面上叠加密集的金色裂纹与剥落纹理，像干裂金箔覆盖画面四角、天空与地面，"
    "画面边缘有较粗的金色裂口与翘起的金箔碎片；金色碎屑与光斑大量漂浮在空气中。"
    "人物面部、颈部与大衣正面保持完全干净：没有任何金色裂纹、金线、碎片或光斑落在人脸和衣服上。"
    "写实摄影感，电影级调色，轻微胶片颗粒与柔焦。无文字，无水印。"
    "反向约束（画面不要出现）：金色裂纹穿过脸部，脸上有金线，面部有金色碎片，"
    "狭窄巷道，两侧砖墙夹道，黄绿色调，橄榄绿，冷白光，清晨光，过曝，低对比，"
    "卡通，插画，3D 渲染，塑料皮肤，过度磨皮，水印，文字，正面路人，面部变形，多手。"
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
    "titleSuffix": "复刻-秋日校园-v4",
})
img = (r.get("images") or [{}])[-1]
print("id=%s" % img.get("id"))

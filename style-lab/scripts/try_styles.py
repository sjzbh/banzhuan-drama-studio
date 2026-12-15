import json
import sys
import urllib.request

sys.path.insert(0, r"<workspace>\banzhuan-drama-studio")
from darkroom.styles import STYLE_PRESETS  # noqa: E402

BASE = "http://127.0.0.1:8765"

# 中性角色描述：不写任何偏向某种画风的词
SUBJECT = (
    "十七八岁少女，小鹅蛋脸，下颌收窄，下巴小巧；自然平眉；眼睛偏大，眼裂偏长，圆眼，"
    "深棕色虹膜；鼻梁适中，鼻头小巧；唇形适中，裸粉色唇；肤色白皙。"
    "中分中长深棕色直发，发尾自然内扣，几缕碎发垂在颊边。"
    "深蓝色校服外套，白色衬衫，深色领结。表情清冷，正面看镜头。"
)

# 模拟 _character_image_prompt 的收尾（构图/背景/光/统一，不含画风）
TAIL = "半身像，干净中性灰背景，柔和棚拍光，统一面部特征与发型，无文字、无水印。"


def post(path, data, timeout=600):
    body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=body, method="POST")
    req.add_header("Content-Type", "application/json; charset=utf-8")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


for key in ("korean", "guoman"):
    p = STYLE_PRESETS[key]
    prompt = (
        SUBJECT
        + p["character"]
        + "。"
        + TAIL
        + "反向约束（画面不要出现）："
        + p["negative"]
        + "。"
    )
    r = post("/api/generate/image", {
        "prompt": prompt,
        "model": "doubao-seedream-5-5-261028",
        "size": "1728x2304",
        "watermark": False,
        "titleSuffix": "风格试验-" + key,
    })
    img = (r.get("images") or [{}])[-1]
    print("%-8s %-6s %s" % (key, p["label"], img.get("id")))

import json
import urllib.request

BASE = "http://127.0.0.1:8765"

LAB = {
    "background": 1, "bangs": 3, "blush": 2, "browShape": 1, "browThickness": 1,
    "cheek": 3, "eyeColor": 1, "eyeHighlight": 2, "eyeShape": 2, "eyeSize": 3,
    "faceLength": 2, "faceWidth": 2, "hairAccessory": 2, "hairColor": 2,
    "hairLength": 4, "hairStyle": 2, "hairTexture": 2, "jaw": 1, "light": 1,
    "lipColor": 1, "lipFullness": 2, "noseBridge": 2, "noseTip": 1,
    "outfitPreset": 1, "skinDetail": 1, "skinTone": 1,
}


def post(path, data, timeout=600):
    body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=body, method="POST")
    req.add_header("Content-Type", "application/json; charset=utf-8")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def run(tag, **over):
    p = dict(LAB)
    p.update(over)
    r = post("/api/lab/generate", {
        "template": True,
        "name": "LAB-" + tag,
        "people": ["少女"],
        "tags": ["女主", "LAB实验"],
        "styleKey": "semi",
        "params": p,
        "size": "1728x2304",
    })
    img = r["image"]
    print("%-14s %s  %s" % (tag, img.get("id"), (img.get("imageUrl") or "")[:90]))
    return img


# 只改眼睛大小：3(大) -> 1(小)
run("E1-eyeSize1", eyeSize=1)
# 只改眼型：2(圆眼) -> 3(丹凤眼)
run("E2-eyeShape3", eyeShape=3)

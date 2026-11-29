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


r = post("/api/lab/generate", {
    "template": True,
    "name": "LAB-B0b",
    "people": ["少女"],
    "tags": ["女主", "LAB实验"],
    "styleKey": "semi",
    "params": LAB,
    "size": "1728x2304",
})
img = r["image"]
print("id=%s" % img.get("id"))
print("url=%s" % img.get("imageUrl"))
print("file=%s" % (img.get("file") or img.get("filename") or ""))

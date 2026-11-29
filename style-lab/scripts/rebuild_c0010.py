import json
import urllib.request

BASE = "http://127.0.0.1:8765"

# c0010 的 29 维 LAB 参数
P = {
    "background": 1, "bangs": 3, "blush": 2, "browShape": 1, "browThickness": 1,
    "cheek": 3, "expression": 1, "eyeColor": 1, "eyeHighlight": 2, "eyeShape": 2,
    "eyeSize": 3, "faceAngle": 1, "faceLength": 2, "faceWidth": 2, "hairAccessory": 2,
    "hairColor": 2, "hairLength": 4, "hairStyle": 2, "hairTexture": 2, "jaw": 1,
    "light": 1, "lipColor": 1, "lipFullness": 2, "noseBridge": 2, "noseTip": 1,
    "outfitPreset": 1, "skinDetail": 1, "skinTone": 1,
}


def post(path, data, timeout=120):
    body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=body, method="POST")
    req.add_header("Content-Type", "application/json; charset=utf-8")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


print("=" * 30, "A. 当年实际用的（base=c0009，含参考图）", "=" * 30)
a = post("/api/lab/preview", {
    "baseCharacterId": "c0009",
    "params": P,
    "referenceImageIds": ["i0029"],
})
print("FACE:", a["fields"].get("face"))
print()
print("RENDER:", a.get("render"))
print()
print("PROMPT:", a["prompt"])

print()
print("=" * 30, "B. 干净重拼（template，无重复）", "=" * 30)
b = post("/api/lab/preview", {
    "template": True,
    "name": "织雪-织雪原剧参考-平静",
    "people": ["少女"],
    "tags": ["女主"],
    "styleKey": "semi",
    "params": P,
})
print("FACE:", b["fields"].get("face"))
print()
print("PROMPT:", b["prompt"])

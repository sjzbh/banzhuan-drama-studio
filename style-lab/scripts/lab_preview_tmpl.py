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


def post(path, data, timeout=120):
    body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=body, method="POST")
    req.add_header("Content-Type", "application/json; charset=utf-8")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


payload = {
    "template": True,
    "name": "LAB-基线",
    "people": ["少女"],
    "tags": ["女主"],
    "styleKey": "semi",
    "params": LAB,
}
r = post("/api/lab/preview", payload)
print("-- FACE --")
print(r["fields"].get("face"))
print()
print("-- 是否重复（脸宽出现次数） --")
print("标准脸宽 x", r["fields"].get("face", "").count("标准脸宽"))
print()
print("-- 完整 PROMPT --")
print(r["prompt"])

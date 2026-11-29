import json
import urllib.request

BASE = "http://127.0.0.1:8765"

# c0009「织雪·原剧参考」的 27 维 LAB 参数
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


def preview(params, base="c0009", label=""):
    r = post("/api/lab/preview", {"baseCharacterId": base, "params": params})
    print("=" * 70)
    if label:
        print("##", label)
    print("-- FACE --")
    print(r["fields"].get("face"))
    print("-- HAIR --")
    print(r["fields"].get("hair"))
    print("-- OUTFIT --")
    print(r["fields"].get("outfit"))
    print("-- PROMPT --")
    print(r["prompt"])
    return r


preview(dict(LAB), label="基线（c0009 原参数）")

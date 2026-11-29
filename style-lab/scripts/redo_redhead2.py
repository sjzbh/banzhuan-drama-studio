import json
import urllib.request

BASE = "http://127.0.0.1:8765"


def api(path, data=None, method=None, timeout=600):
    body = json.dumps(data, ensure_ascii=False).encode("utf-8") if data is not None else None
    req = urllib.request.Request(
        BASE + path, data=body, method=method or ("POST" if body is not None else "GET")
    )
    if body is not None:
        req.add_header("Content-Type", "application/json; charset=utf-8")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


patch = {
    "outfit": "黑色立领学院制服、深红衬里短斗篷、胸前单枚金色星形招生徽章，无肩章、无金穗",
    "face": "二十八九岁，成熟明艳，眉骨高，眼尾上挑，眼神有压迫感，唇色偏深",
    "hair": "酒红色长发高扎成马尾",
    "body": "身形高挑，肩背挺直，气场强",
}
r = api("/api/characters/c0017", patch, method="PUT")
ch = r.get("character") or r
print("outfit=%s" % ch.get("outfit"))

r = api("/api/episodes/ep0002/cast/3/prepare", {"force": True})
m = r["episode"]["cast"][3]
print("ref=%s" % m.get("referenceImageId"))
print("url=%s" % (m.get("referenceImageUrl") or ""))

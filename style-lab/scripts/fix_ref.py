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


# 只留定稿图，过程稿解除关联（图仍在 vault/images 里，不删）
r = api("/api/characters/c0017", {"imageIds": ["i0055"], "baseImageId": "i0055"}, method="PUT")
ch = r.get("character") or r
print("c0017 imageIds=%s base=%s" % (ch.get("imageIds"), ch.get("baseImageId")))

# 重新挂 ep0001 红发老师的参考图
r = api("/api/episodes/ep0001/cast/2/prepare", {"force": False}, timeout=600)
m = r["episode"]["cast"][2]
print("ep0001 红发老师 ref=%s status=%s" % (m.get("referenceImageId"), m.get("status")))

# 复核两集
for ep in ("ep0001", "ep0002"):
    d = api("/api/episodes/%s" % ep)
    print("== %s status=%s" % (ep, d["episode"].get("status")))
    for m in d["episode"].get("cast", []):
        print("   [%s] %-16s cid=%-6s ref=%-6s %s"
              % (m.get("index"), m.get("name"), m.get("characterId"), m.get("referenceImageId"), m.get("status")))

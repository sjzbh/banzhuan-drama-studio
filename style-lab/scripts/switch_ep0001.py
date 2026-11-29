import os
import json
import shutil
import datetime
import urllib.request

BASE = "http://127.0.0.1:8765"
P = os.path.expandvars(r"%LOCALAPPDATA%\BanzhuanStudio\vault\episodes\ep0001.json")
MAP = {"织雪": "c0016", "红发老师": "c0017"}


def api(path, data=None, method=None, timeout=600):
    body = json.dumps(data, ensure_ascii=False).encode("utf-8") if data is not None else None
    req = urllib.request.Request(
        BASE + path, data=body, method=method or ("POST" if body is not None else "GET")
    )
    if body is not None:
        req.add_header("Content-Type", "application/json; charset=utf-8")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
bak = P + ".bak-newlook-" + stamp
shutil.copy2(P, bak)

with open(P, encoding="utf-8") as f:
    ep = json.load(f)

touched = []
for m in ep.get("cast", []):
    cid = MAP.get(str(m.get("name") or ""))
    if cid:
        m["characterId"] = cid
        m["existingCharacterId"] = cid
        m["referenceImageId"] = ""
        m["referenceImageUrl"] = ""
        m["referenceThumbUrl"] = ""
        m["status"] = "draft"
        m["error"] = ""
        touched.append((m.get("index"), m.get("name"), cid))

with open(P, "w", encoding="utf-8") as f:
    json.dump(ep, f, ensure_ascii=False, indent=2)

print("backup:", bak)
print("pre-link:", touched)

for idx, name, cid in touched:
    r = api("/api/episodes/ep0001/cast/%d/prepare" % idx, {"force": False}, timeout=600)
    m = r["episode"]["cast"][idx]
    print(
        "index=%d %s -> cid=%s status=%s ref=%s"
        % (idx, name, m.get("characterId"), m.get("status"), m.get("referenceImageId"))
    )

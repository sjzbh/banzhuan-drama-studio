import os
import json
import shutil
import datetime
import urllib.request

P = os.path.expandvars(r"%LOCALAPPDATA%\PromptDarkroom\vault\episodes\ep0002.json")
BASE = "http://127.0.0.1:8765"
MAP = {"织雪": "c0016", "红发老师": "c0017"}

stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
bak = P + ".bak-trynew-" + stamp
shutil.copy2(P, bak)

with open(P, encoding="utf-8") as f:
    ep = json.load(f)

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

with open(P, "w", encoding="utf-8") as f:
    json.dump(ep, f, ensure_ascii=False, indent=2)

print("backup:", bak)


def post(path, data, timeout=600):
    body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=body, method="POST")
    req.add_header("Content-Type", "application/json; charset=utf-8")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


for i in (2, 3):
    r = post("/api/episodes/ep0002/cast/%d/prepare" % i, {"force": True})
    m = r["episode"]["cast"][i]
    print(
        "index=%d name=%s status=%s cid=%s ref=%s"
        % (i, m.get("name"), m.get("status"), m.get("characterId"), m.get("referenceImageId"))
    )
    print("   url=%s" % (m.get("referenceImageUrl") or ""))

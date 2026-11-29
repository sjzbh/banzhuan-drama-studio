import os
import json
import shutil
import datetime
import urllib.request

P = os.path.expandvars(r"%LOCALAPPDATA%\PromptDarkroom\vault\episodes\ep0002.json")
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


# 1) 改描述 + 解除旧图关联，回到"空卡"状态
patch = {
    "face": "二十八九岁，成熟明艳，眉骨高，眼尾上挑，眼神有压迫感，唇色偏深",
    "hair": "酒红色长发高扎成马尾",
    "body": "身形高挑，肩背挺直，气场强",
    "outfit": "黑色魔女学院制服、深红衬里短斗篷、金色招生徽章、及膝长靴",
    "oneLiner": "魔女学院招生老师，笑容爽朗的女悍匪",
    "personality": "爽朗、强势、玩味，行动力惊人",
    "imageIds": [],
    "baseImageId": "",
}
r = api("/api/characters/c0017", patch, method="PUT")
ch = r.get("character") or r
print("card updated: %s images=%s base=%s" % (ch.get("id"), ch.get("imageIds"), ch.get("baseImageId")))
print("   face=%s" % ch.get("face"))
print("   hair=%s" % ch.get("hair"))
print("   body=%s" % ch.get("body"))

# 2) 把 ep0002 cast[3] 的旧参考图清掉，确保走无参考生成
stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
bak = P + ".bak-redhead-" + stamp
shutil.copy2(P, bak)
with open(P, encoding="utf-8") as f:
    ep = json.load(f)
for m in ep.get("cast", []):
    if str(m.get("name") or "") == "红发老师":
        m["characterId"] = "c0017"
        m["existingCharacterId"] = "c0017"
        m["referenceImageId"] = ""
        m["referenceImageUrl"] = ""
        m["referenceThumbUrl"] = ""
        m["status"] = "draft"
with open(P, "w", encoding="utf-8") as f:
    json.dump(ep, f, ensure_ascii=False, indent=2)
print("backup:", bak)

# 3) 重出
r = api("/api/episodes/ep0002/cast/3/prepare", {"force": True})
m = r["episode"]["cast"][3]
print("index=3 name=%s status=%s cid=%s ref=%s" % (m.get("name"), m.get("status"), m.get("characterId"), m.get("referenceImageId")))
print("   url=%s" % (m.get("referenceImageUrl") or ""))

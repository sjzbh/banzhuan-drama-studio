import os
import json
import shutil
import datetime

P = os.path.expandvars(r"%LOCALAPPDATA%\BanzhuanStudio\vault\episodes\ep0002.json")
stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
bak = P + ".bak-castfix-" + stamp
shutil.copy2(P, bak)

with open(P, encoding="utf-8") as f:
    ep = json.load(f)

mapping = {"织雪": "c0007", "红发老师": "c0008"}
changed = []
for m in ep.get("cast", []):
    name = str(m.get("name") or "")
    cid = mapping.get(name)
    if cid and not m.get("characterId"):
        m["characterId"] = cid
        m["existingCharacterId"] = cid
        changed.append(name)

with open(P, "w", encoding="utf-8") as f:
    json.dump(ep, f, ensure_ascii=False, indent=2)

print("backup:", bak)
print("changed:", changed)
for m in ep.get("cast", []):
    print(f'  [{m.get("index")}] {m.get("name")} -> characterId={m.get("characterId")} status={m.get("status")}')

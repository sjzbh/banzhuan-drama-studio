import json
from pathlib import Path

p = Path(r"G:\harness\banzhuan-drama-studio\产线\manju_v2\config.json")
new_root = r"G:\harness\banzhuan-drama-studio\产线\manju_v2"

j = json.loads(p.read_text(encoding="utf-8"))
old = dict(j.get("paths") or {})

j["paths"] = {
    "root": new_root,
    "assets": new_root + r"\assets",
    "shots": new_root + r"\shots",
    "work": new_root + r"\work",
    "out": new_root + r"\out",
}

p.write_text(json.dumps(j, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

print("old root:", old.get("root"))
print("new root:", j["paths"]["root"])
for k, v in j["paths"].items():
    print(" ", k, "->", v, "exists" if Path(v).exists() else "MISSING")

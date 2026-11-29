import json
from pathlib import Path

BASE = Path(r"G:\harness\banzhuan-drama-studio\产线")
OLD_V2 = r"G:\harness\manju_v2"
NEW_V2 = r"G:\harness\banzhuan-drama-studio\产线\manju_v2"
OLD_V1 = r"G:\harness\manju"
NEW_V1 = r"G:\harness\banzhuan-drama-studio\产线\manju"

changed = []
skipped = 0

for p in BASE.rglob("*"):
    if not p.is_file() or p.suffix.lower() not in {".py", ".json", ".md", ".ps1", ".bat"}:
        continue
    if "__pycache__" in p.parts:
        continue
    try:
        text = p.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        skipped += 1
        continue
    original = text
    # 先替换更长的 manju_v2，避免被 manju 抢先匹配
    text = text.replace(OLD_V2, NEW_V2)
    text = text.replace(OLD_V1, NEW_V1)
    if text != original:
        p.write_text(text, encoding="utf-8")
        changed.append(str(p.relative_to(BASE)))

print("changed files:", len(changed))
for c in changed[:60]:
    print("  ", c)
if len(changed) > 60:
    print("   ... 还有", len(changed) - 60, "个")
print("skipped(non-utf8):", skipped)

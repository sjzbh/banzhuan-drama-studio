"""列出账号可见的 Seedance / 视频类模型及其状态。"""
import sys, json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from minimax_api import load_env
import requests

env = load_env()
KEY = env.get("ARK_API_KEY", "")
H = {"Authorization": "Bearer " + KEY}
BASE = "https://ark.cn-beijing.volces.com/api/v3/models"

allm = []
page = 1
while page <= 20:
    r = requests.get(BASE, headers=H, params={"PageNumber": page, "PageSize": 100}, timeout=60)
    if r.status_code != 200:
        print("HTTP", r.status_code, r.text[:200]); break
    d = r.json()
    data = d.get("data") or []
    if not data:
        break
    allm += data
    if len(data) < 100:
        break
    page += 1

print("总模型数:", len(allm))
print("\n=== 含 seedance / video 的 ===")
hits = [m for m in allm if any(k in (m.get("id", "") + m.get("name", "")).lower()
                               for k in ("seedance", "video", "seed"))]
for m in hits:
    print(f"  id={m.get('id'):<40} name={m.get('name',''):<28} status={m.get('status')}")

if not hits:
    print("  没有找到。按名字前缀聚合一下：")
    from collections import Counter
    c = Counter((m.get("id") or "").split("-")[0] for m in allm)
    for k, v in c.most_common(15):
        print(f"   {k}: {v}")

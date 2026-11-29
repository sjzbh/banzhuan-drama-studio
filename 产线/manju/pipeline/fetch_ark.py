"""取 Ark 视频任务结果并下载。python fetch_ark.py <task_id> <输出名>"""
import sys, json, time
from pathlib import Path
from _paths import MANJU_ROOT
sys.path.insert(0, str(Path(__file__).resolve().parent))
from minimax_api import load_env
import requests

env = load_env()
H = {"Authorization": "Bearer " + env.get("ARK_API_KEY", "")}
BASE = "https://ark.cn-beijing.volces.com/api/v3"
OUT = MANJU_ROOT / "work/pipeline_out/artifacts/_h3_raw"
OUT.mkdir(parents=True, exist_ok=True)

tid = sys.argv[1]
name = sys.argv[2] if len(sys.argv) > 2 else f"ark_{tid[-6:]}.mp4"

t0 = time.time()
while time.time() - t0 < 1200:
    r = requests.get(f"{BASE}/contents/generations/tasks/{tid}", headers=H, timeout=60)
    if r.status_code != 200:
        print("查询失败", r.status_code, r.text[:300]); time.sleep(8); continue
    q = r.json()
    st = q.get("status", "")
    print(f"  [{time.time()-t0:.0f}s] {st}", flush=True)
    if st.lower() in ("succeeded", "success", "completed"):
        print(json.dumps(q, ensure_ascii=False)[:900])
        url = None
        c = q.get("content")
        if isinstance(c, dict):
            url = c.get("video_url") or c.get("url")
        if not url:
            d = q.get("data") or {}
            url = d.get("video_url") or d.get("url")
        if not url:
            s = json.dumps(q)
            import re
            m = re.search(r'https?://[^"\s]+\.mp4[^"\s]*', s)
            url = m.group(0) if m else None
        if url:
            out = OUT / name
            out.write_bytes(requests.get(url, timeout=300).content)
            print("保存:", out, round(out.stat().st_size/1e6, 2), "MB")
        else:
            print("没找到视频 URL")
        break
    if st.lower() in ("failed", "error", "cancelled"):
        print("失败:", json.dumps(q, ensure_ascii=False)[:600]); break
    time.sleep(8)

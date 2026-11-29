"""按 task_id 取视频：python fetch_task.py <task_id> <输出名>"""
import sys, json, time
from pathlib import Path
from _paths import MANJU_ROOT
sys.path.insert(0, str(Path(__file__).resolve().parent))
from minimax_api import MiniMaxClient
import requests

env_out = MANJU_ROOT / "work/pipeline_out/artifacts/_h3_raw"
env_out.mkdir(parents=True, exist_ok=True)

pairs = []
args = sys.argv[1:]
for i in range(0, len(args), 2):
    pairs.append((args[i], args[i + 1] if i + 1 < len(args) else f"{args[i]}.mp4"))

c = MiniMaxClient()
for tid, name in pairs:
    print(f"\n=== {tid} -> {name}")
    t0 = time.time()
    done = False
    while time.time() - t0 < 1200:
        q = c.query_task(tid) or {}
        st = q.get("status", "")
        print(f"  [{time.time()-t0:.0f}s] {st}", flush=True)
        if st.lower() in ("success", "succeeded", "finished"):
            f = c.fetch_file(q["file_id"])
            u = ((f or {}).get("file") or {}).get("download_url")
            out = env_out / name
            out.write_bytes(requests.get(u, timeout=300).content)
            print(f"  ✔ {out}  {out.stat().st_size/1e6:.2f}MB  {q.get('video_width')}x{q.get('video_height')}")
            done = True
            break
        if st.lower() in ("fail", "failed"):
            print("  失败:", json.dumps(q, ensure_ascii=False)[:300]); break
        time.sleep(10)
    if not done:
        print("  未完成")

"""轮询已有 task_id，成功后下载到 s4_motion/S05.mp4。"""
import sys, json, time
from pathlib import Path
from _paths import MANJU_ROOT

sys.path.insert(0, str(Path(__file__).resolve().parent))
from minimax_api import MiniMaxClient
import requests

TID = sys.argv[1] if len(sys.argv) > 1 else "457550684934390"
OUT = MANJU_ROOT / "work/pipeline_out/artifacts/s4_motion/S05.mp4"

c = MiniMaxClient()
t0 = time.time()
last = None
while time.time() - t0 < 1800:
    d = c.query_task(TID)
    st = (d or {}).get("status", "")
    if st != last:
        print(f"  [{time.time()-t0:.0f}s] status={st}", flush=True)
        last = st
    if st.lower() in ("success", "succeeded", "finished"):
        fid = d.get("file_id")
        print(f"  file_id = {fid}  {d.get('video_width')}x{d.get('video_height')}")
        f = c.fetch_file(fid)
        print("  file resp:", json.dumps(f, ensure_ascii=False)[:500])
        url = ((f or {}).get("file") or {}).get("download_url") or (f or {}).get("download_url")
        if url:
            c.download(url, OUT)
            print("  DONE:", OUT)
        else:
            print("  没找到 download_url")
        break
    if st.lower() in ("fail", "failed", "error"):
        print("  失败:", json.dumps(d, ensure_ascii=False)[:800])
        break
    time.sleep(10)
else:
    print("超时")

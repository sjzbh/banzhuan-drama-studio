"""查 H3 任务状态：试 v1/v2 两种查询端点。"""
import sys, json, time
from pathlib import Path
from _paths import MANJU_ROOT
sys.path.insert(0, str(Path(__file__).resolve().parent))
from minimax_api import load_env
import requests

env = load_env()
H = {"Authorization": f"Bearer {env['MINIMAX_API_KEY']}", "Content-Type": "application/json"}
HOST = (env.get("MINIMAX_API_HOST") or "https://api.minimax.chat").rstrip("/")
TID = sys.argv[1] if len(sys.argv) > 1 else "457550684934390"

tries = [
    ("GET", f"{HOST}/v1/query/video_generation", {"task_id": TID}),
    ("GET", f"{HOST}/v2/query/video_generation", {"task_id": TID}),
    ("GET", f"{HOST}/v2/video_generation/{TID}", None),
    ("GET", f"{HOST}/v2/video_generation", {"task_id": TID}),
]

for method, url, params in tries:
    r = requests.request(method, url, headers=H, params=params, timeout=30)
    print(f"\n=== {url}  -> {r.status_code}")
    print(" ", r.text.replace("\n", " ")[:500])
    if r.status_code == 200:
        try:
            d = r.json()
        except Exception:
            continue
        if d.get("status") or d.get("file_id") or (d.get("data") or {}).get("status"):
            print("  ↑ 看起来是这个端点")
            MANJU_ROOT / "work/_probe/query_hit.json".write_text(
                json.dumps({"url": url, "resp": d}, ensure_ascii=False, indent=2), encoding="utf-8")
            break

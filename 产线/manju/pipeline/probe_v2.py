"""v2 参数续探：content 数组已确认，补 ratio / duration。"""
import sys, json, requests
from pathlib import Path
from _paths import MANJU_ROOT

sys.path.insert(0, str(Path(__file__).resolve().parent))
from minimax_api import load_env

env = load_env()
H = {"Authorization": f"Bearer {env['MINIMAX_API_KEY']}", "Content-Type": "application/json"}
URL = f"{(env.get('MINIMAX_API_HOST') or 'https://api.minimax.chat').rstrip('/')}/v2/video_generation"
PROMPT = "特写，一个22岁清瘦年轻男子躺在泥地上睁开眼，湿黑短发贴额，雨夜牢房，国风写实漫画，电影级光影"

base = {"model": "MiniMax-H3", "content": [{"type": "text", "text": PROMPT}], "ratio": "9:16"}

CANDS = [
    ("+duration=4", {**base, "duration": 4}),
    ("+duration=4 resolution", {**base, "duration": 4, "resolution": "768P"}),
    ("+duration=6 resolution", {**base, "duration": 6, "resolution": "768P"}),
    ("仅 ratio", base),
]

for tag, body in CANDS:
    r = requests.post(URL, headers=H, json=body, timeout=60)
    print(f"\n=== {tag}  -> HTTP {r.status_code}")
    print(" ", r.text.replace("\n", " ")[:600])
    try:
        d = r.json()
    except Exception:
        d = {}
    tid = d.get("task_id") or (d.get("data") or {}).get("task_id")
    if r.status_code == 200 and tid:
        print(f"  ✅ 命中 task_id={tid}")
        MANJU_ROOT / "work/_probe/v2_hit.json".write_text(
            json.dumps({"request": body, "response": d}, ensure_ascii=False, indent=2), encoding="utf-8")
        print("  已存 v2_hit.json；用 task_id 去查询")
        break

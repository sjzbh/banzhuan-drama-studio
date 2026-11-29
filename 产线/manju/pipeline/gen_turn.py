"""生成「原地转身一周」视频，用于截取多视角参考帧。"""
import sys, base64, json, time
from pathlib import Path
from _paths import MANJU_ROOT
sys.path.insert(0, str(Path(__file__).resolve().parent))
from minimax_api import load_env
import requests

env = load_env()
KEY = env["MINIMAX_API_KEY"]
HOST = (env.get("MINIMAX_API_HOST") or "https://api.minimax.chat").rstrip("/")
H = {"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"}

img = MANJU_ROOT / "work/pipeline_out/artifacts/_chars/沈砚_portrait.jpg"
data_uri = "data:image/jpeg;base64," + base64.b64encode(img.read_bytes()).decode()

PROMPT = ("古风线描漫画，墨线勾边，淡彩设色，纯浅灰背景。画面：这个古代男性角色站在画面中央，"
          "原地缓慢转身一整周——从正面开始，逐渐转向右侧面、背面、左侧面，最后回到正面。"
          "全身入镜，转身过程中始终保持同一张脸、同一发型、同一套深灰粗布衣，不改变长相与服装。")

body = {"model": "MiniMax-H3",
        "content": [{"type": "text", "text": PROMPT},
                    {"type": "image_url", "image_url": {"url": data_uri}}],
        "ratio": "9:16", "duration": 6, "resolution": "768P"}

r = requests.post(f"{HOST}/v2/video_generation", headers=H, json=body, timeout=120)
print("submit:", r.status_code, r.text[:200])
tid = r.json().get("task_id")
if not tid:
    sys.exit(1)

t0 = time.time()
while time.time() - t0 < 900:
    q = requests.get(f"{HOST}/v1/query/video_generation", headers=H,
                     params={"task_id": tid}, timeout=30).json()
    st = q.get("status", "")
    print(f"  [{time.time()-t0:.0f}s] {st}", flush=True)
    if st.lower() in ("success", "succeeded", "finished"):
        print("  尺寸", q.get("video_width"), "x", q.get("video_height"))
        f = requests.get(f"{HOST}/v1/files/retrieve", headers=H,
                         params={"file_id": q["file_id"]}, timeout=30).json()
        u = (f.get("file") or {}).get("download_url")
        out = MANJU_ROOT / "work/pipeline_out/artifacts/_chars/沈砚_turn.mp4"
        out.write_bytes(requests.get(u, timeout=300).content)
        print("  已保存", out, round(out.stat().st_size/1e6, 2), "MB")
        break
    if st.lower() in ("fail", "failed"):
        print("  失败:", json.dumps(q, ensure_ascii=False)[:400]); break
    time.sleep(10)

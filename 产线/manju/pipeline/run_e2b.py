"""E2 组 B：4 视角参考 vs 单图。提示词与组 A 完全一致，保证公平对比。"""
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
CH = MANJU_ROOT / "work/pipeline_out/artifacts/_chars"

PROMPT = ("古风线描漫画，墨线勾边，淡彩。画面：近景，一个中国古代男性囚犯躺在牢房泥地上，"
          "完整头部与肩膀在画面内，湿黑发贴额，脸颊泥痕，冷青色天光从铁栅栏斜射。"
          "严格保持参考图人物的脸型、五官与发型。")

views = ["front", "right", "back", "left"]
content = [{"type": "text", "text": PROMPT}]
for v in views:
    p = CH / f"沈砚_{v}.jpg"
    uri = "data:image/jpeg;base64," + base64.b64encode(p.read_bytes()).decode()
    content.append({"type": "image_url", "role": "reference_image", "image_url": {"url": uri}})
    print(f"  附加 {v}  {p.stat().st_size/1024:.0f}KB")

body = {"model": "MiniMax-H3", "content": content,
        "ratio": "9:16", "duration": 4, "resolution": "768P"}
print("请求体约", len(json.dumps(body)) / 1024, "KB")

r = requests.post(f"{HOST}/v2/video_generation", headers=H, json=body, timeout=180)
print("submit:", r.status_code, r.text[:250])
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
        out = MANJU_ROOT / "work/pipeline_out/artifacts/_h3_raw/E2B_4refs.mp4"
        out.write_bytes(requests.get(u, timeout=300).content)
        print("  已保存", out, round(out.stat().st_size/1e6, 2), "MB")
        break
    if st.lower() in ("fail", "failed"):
        print("  失败:", json.dumps(q, ensure_ascii=False)[:400]); break
    time.sleep(10)


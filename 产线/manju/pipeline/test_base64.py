"""测试 H3 的 image_url 是否接受 base64 data URI（免上传）。"""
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
b64 = base64.b64encode(img.read_bytes()).decode()
data_uri = f"data:image/jpeg;base64,{b64}"
print(f"图片 {img.stat().st_size/1024:.0f}KB -> base64 {len(b64)/1024:.0f}KB")

PROMPT = ("古风线描漫画，墨线勾边，淡彩。画面：近景，一个中国古代男性囚犯躺在牢房泥地上，"
          "完整头部与肩膀在画面内，湿黑发贴额，脸颊泥痕，冷青色天光从铁栅栏斜射。"
          "严格保持参考图人物的脸型、五官与发型。")

body = {"model": "MiniMax-H3",
        "content": [{"type": "text", "text": PROMPT},
                    {"type": "image_url", "image_url": {"url": data_uri}}],
        "ratio": "9:16", "duration": 4, "resolution": "768P"}

r = requests.post(f"{HOST}/v2/video_generation", headers=H, json=body, timeout=120)
print("submit:", r.status_code)
print(" ", r.text.replace("\n", " ")[:400])
d = r.json()
tid = d.get("task_id")
if tid:
    print("✅ data URI 被接受，task_id =", tid)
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
            out = MANJU_ROOT / "work/pipeline_out/artifacts/_h3_raw/E2_base64.mp4"
            out.write_bytes(requests.get(u, timeout=300).content)
            print("  已保存", out, round(out.stat().st_size/1e6, 2), "MB")
            break
        if st.lower() in ("fail", "failed"):
            print("  失败:", json.dumps(q, ensure_ascii=False)[:400]); break
        time.sleep(10)

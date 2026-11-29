"""ref2va 测试：用沈砚的参考图锁脸，生成 S03（躺地昏迷）。"""
import sys, json, time
from pathlib import Path
from _paths import MANJU_ROOT
sys.path.insert(0, str(Path(__file__).resolve().parent))
from minimax_api import load_env
import requests

env = load_env()
KEY = env["MINIMAX_API_KEY"]
HOST = (env.get("MINIMAX_API_HOST") or "https://api.minimax.chat").rstrip("/")
H = {"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"}

urls = json.loads((MANJU_ROOT / "work/pipeline_out/artifacts/_chars" / "_urls_portrait.json")
                  .read_text(encoding="utf-8"))
ref = urls["沈砚"]
print("参考图:", ref[:100], "…")

PROMPT = ("中国武侠线描漫画，墨线勾边，淡彩设色。画面：一个22岁清瘦的中国古代男性囚犯，"
          "侧躺在牢房泥地上昏迷，穿着破旧的深灰粗布交领囚衣，脚踝锁着生锈铁链，"
          "高处小窗漏下一束冷光，地面泥水反光。保持参考图中人物的脸型、发型与服装。")

body = {
    "model": "MiniMax-H3",
    "content": [
        {"type": "text", "text": PROMPT},
        {"type": "image_url", "image_url": {"url": ref}},
    ],
    "ratio": "9:16", "duration": 4, "resolution": "768P",
}

r = requests.post(f"{HOST}/v2/video_generation", headers=H, json=body, timeout=60)
print("submit:", r.status_code)
print(" ", r.text.replace("\n", " ")[:500])
d = r.json()
tid = d.get("task_id")
if not tid:
    print("提交失败，試其他 image_url 格式")
    body["content"][1] = {"type": "image_url", "url": ref}
    r = requests.post(f"{HOST}/v2/video_generation", headers=H, json=body, timeout=60)
    print("retry:", r.status_code, r.text[:400])
    d = r.json(); tid = d.get("task_id")

if tid:
    print("task_id =", tid)
    t0 = time.time()
    while time.time() - t0 < 900:
        q = requests.get(f"{HOST}/v1/query/video_generation", headers=H,
                         params={"task_id": tid}, timeout=30).json()
        st = q.get("status", "")
        print(f"  [{time.time()-t0:.0f}s] {st}", flush=True)
        if st.lower() in ("success", "succeeded", "finished"):
            f = requests.get(f"{HOST}/v1/files/retrieve", headers=H,
                             params={"file_id": q["file_id"]}, timeout=30).json()
            u = ((f.get("file") or {}) or {}).get("download_url")
            out = MANJU_ROOT / "work/pipeline_out/artifacts/_h3_raw/S03_ref.mp4"
            out.write_bytes(requests.get(u, timeout=300).content)
            print("已保存", out, out.stat().st_size/1e6, "MB")
            break
        if st.lower() in ("fail", "failed"):
            print(json.dumps(q, ensure_ascii=False)[:400]); break
        time.sleep(10)

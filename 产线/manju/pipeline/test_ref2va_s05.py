"""ref2va + 竖屏参考图：S05 近景，验证锁脸与画幅。"""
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

PROMPT = ("中国武侠线描漫画，墨线勾边，淡彩设色。画面：近景，一个22岁清瘦的中国古代男性囚犯躺在牢房泥地上，"
          "头部和肩膀完整在画面内，湿黑发贴在额前，脸颊有泥痕，单眼皮细长眼，眼神从涣散转为锐利，"
          "冷青色天光从上方铁栅栏斜射在脸上。严格保持参考图中这个人物的脸型、五官、发型与服装。")

body = {"model": "MiniMax-H3",
        "content": [{"type": "text", "text": PROMPT},
                    {"type": "image_url", "image_url": {"url": ref}}],
        "ratio": "9:16", "duration": 4, "resolution": "768P"}
r = requests.post(f"{HOST}/v2/video_generation", headers=H, json=body, timeout=60)
print("submit:", r.status_code, r.text[:300])
tid = r.json().get("task_id")
if tid:
    t0 = time.time()
    while time.time() - t0 < 900:
        q = requests.get(f"{HOST}/v1/query/video_generation", headers=H,
                         params={"task_id": tid}, timeout=30).json()
        st = q.get("status", "")
        print(f"  [{time.time()-t0:.0f}s] {st}", flush=True)
        if st.lower() in ("success", "succeeded", "finished"):
            print(f"  尺寸 {q.get('video_width')}x{q.get('video_height')}")
            f = requests.get(f"{HOST}/v1/files/retrieve", headers=H,
                             params={"file_id": q["file_id"]}, timeout=30).json()
            u = (f.get("file") or {}).get("download_url")
            out = MANJU_ROOT / "work/pipeline_out/artifacts/_h3_raw/S05_refv.mp4"
            out.write_bytes(requests.get(u, timeout=300).content)
            print("已保存", out, round(out.stat().st_size/1e6, 2), "MB")
            break
        if st.lower() in ("fail", "failed"):
            print(json.dumps(q, ensure_ascii=False)[:400]); break
        time.sleep(10)

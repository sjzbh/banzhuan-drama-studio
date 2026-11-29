"""用 Doubao-Seedance-2.5 提交一个最小任务，验证接口。"""
import sys, json, time
from pathlib import Path
from _paths import MANJU_ROOT
sys.path.insert(0, str(Path(__file__).resolve().parent))
from minimax_api import load_env
import requests

env = load_env()
KEY = env.get("ARK_API_KEY", "")
H = {"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"}
BASE = "https://ark.cn-beijing.volces.com/api/v3"
MODEL = "doubao-seedance-2-5-260628"

PROMPT = ("3D国漫写实，电影级光影。一个22岁中国古代男性囚犯侧躺在牢房泥地上，"
          "穿着破旧的深灰粗布囚衣，脚踝锁着铁链，高处小窗漏下一束冷光。")

body = {"model": MODEL,
        "content": [{"type": "text", "text": PROMPT}],
        "ratio": "9:16", "duration": 3, "resolution": "720p"}

r = requests.post(f"{BASE}/contents/generations/tasks", headers=H, json=body, timeout=120)
print("submit:", r.status_code)
print(" ", r.text[:600])
d = r.json()
tid = d.get("id") or d.get("task_id") or (d.get("data") or {}).get("id")
if not tid:
    print("没拿到 task_id，停止"); sys.exit(1)

print("task_id =", tid)
t0 = time.time()
while time.time() - t0 < 900:
    q = requests.get(f"{BASE}/contents/generations/tasks/{tid}", headers=H, timeout=60).json()
    st = q.get("status") or q.get("state") or ""
    print(f"  [{time.time()-t0:.0f}s] {st}", flush=True)
    if str(st).lower() in ("succeeded", "success", "completed"):
        print(json.dumps(q, ensure_ascii=False)[:800])
        out_dir = MANJU_ROOT / "work/pipeline_out/artifacts/_h3_raw"
        out_dir.mkdir(parents=True, exist_ok=True)
        # 找视频 URL
        content = (q.get("content") or {})
        url = content.get("video_url") or (q.get("data") or {}).get("video_url")
        if not url and isinstance(content, dict):
            for k, v in content.items():
                if isinstance(v, str) and v.startswith("http"):
                    url = v; break
        if url:
            out = out_dir / "ARK_test.mp4"
            out.write_bytes(requests.get(url, timeout=300).content)
            print("已保存", out, round(out.stat().st_size/1e6, 2), "MB")
        else:
            print("响应里没找到视频 URL：", json.dumps(q, ensure_ascii=False)[:600])
        break
    if str(st).lower() in ("failed", "error", "cancelled"):
        print("失败:", json.dumps(q, ensure_ascii=False)[:600]); break
    time.sleep(8)


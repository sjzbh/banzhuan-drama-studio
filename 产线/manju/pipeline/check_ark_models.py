"""检查哪些模型已开通（ModelNotOpen 不扣费）。"""
import sys, json, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from minimax_api import load_env
import requests

env = load_env()
KEY = env.get("ARK_API_KEY", "")
H = {"Authorization": "Bearer " + KEY, "Content-Type": "application/json"}
BASE = "https://ark.cn-beijing.volces.com/api/v3"

CANDS = [
    ("doubao-seedance-2-0-mini-260615", {"duration": 3, "resolution": "720p"}),
    ("doubao-seedance-2-0-260128", {"duration": 3, "resolution": "720p"}),
    ("doubao-seedance-2-5-260628", {"duration": 3, "resolution": "720p"}),
]

for model, extra in CANDS:
    body = {"model": model, "content": [{"type": "text", "text": "测试画面：雨夜"}],
            "ratio": "9:16"}
    body.update(extra)
    r = requests.post(f"{BASE}/contents/generations/tasks", headers=H, json=body, timeout=60)
    t = r.text.replace("\n", " ")[:200]
    if r.status_code == 200:
        tid = r.json().get("id") or r.json().get("task_id")
        print(f"{model:<34} 已开通 ✅  task={tid}")
    else:
        code = ""
        try:
            code = r.json().get("error", {}).get("code", "")
        except Exception:
            pass
        flag = "未开通" if code == "ModelNotOpen" else "其他错误"
        print(f"{model:<34} {flag}  {code}  {t[:120]}")

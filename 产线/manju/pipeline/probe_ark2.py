"""探测 Ark Seedance 模型 ID 与调用条件。参数错不扣费。"""
import sys, json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from minimax_api import load_env
import requests

env = load_env()
KEY = env.get("ARK_API_KEY", "")
H = {"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"}
URL = "https://ark.cn-beijing.volces.com/api/v3/contents/generations/tasks"

CANDIDATES = [
    "doubao-seedance-2-5",
    "doubao-seedance-2-5-pro",
    "doubao-seedance-2-0",
    "doubao-seedance-2-0-mini",
    "doubao-seedance-1-5",
    "seedance-2-5",
]

for model in CANDIDATES:
    body = {"model": model,
            "content": [{"type": "text", "text": "测试"}],
            "ratio": "9:16", "duration": 3, "resolution": "720p"}
    try:
        r = requests.post(URL, headers=H, json=body, timeout=60)
    except Exception as e:
        print(f"{model:<26} EXC {type(e).__name__}"); continue
    txt = r.text.replace("\n", " ")[:220]
    print(f"{model:<26} {r.status_code}  {txt}")
    if r.status_code == 200:
        print("  ✅ 这个模型 ID 可用")
        break

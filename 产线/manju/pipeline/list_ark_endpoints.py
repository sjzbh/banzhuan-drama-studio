"""列出 Ark 账号下的接入点 / 模型，拿到可用的 ID。"""
import sys, json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from minimax_api import load_env
import requests

env = load_env()
KEY = env.get("ARK_API_KEY", "")
H = {"Authorization": "Bearer " + KEY}
BASE = "https://ark.cn-beijing.volces.com/api/v3"

tries = [
    ("GET", f"{BASE}/endpoints?PageNumber=1&PageSize=50", None),
    ("GET", f"{BASE}/models", None),
    ("GET", f"{BASE}/endpoints", None),
]

for method, url, body in tries:
    try:
        r = requests.request(method, url, headers=H, json=body, timeout=40)
    except Exception as e:
        print(url, "EXC", type(e).__name__); continue
    print(f"\n=== {url} -> {r.status_code}")
    print(r.text[:1500].replace("\n", " "))

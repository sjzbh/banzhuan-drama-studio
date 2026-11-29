"""探测火山方舟视频 API：端点、模型 ID、参数形态。参数错误不扣费。"""
import sys, json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from minimax_api import load_env
import requests

env = load_env()
KEY = env.get("ARK_API_KEY", "")
if not KEY:
    print("ARK_API_KEY 为空"); sys.exit(1)

H = {"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"}
BASE = "https://ark.cn-beijing.volces.com/api/v3"

# 1) 先发一个明显错误的模型名，看是否返回可用模型列表
body = {"model": "__invalid__", "content": [{"type": "text", "text": "test"}]}
r = requests.post(f"{BASE}/contents/generations/tasks", headers=H, json=body, timeout=60)
print("=== invalid model ->", r.status_code)
print(r.text[:1200])

"""探测 MiniMax 是否有图像生成接口（做角色三视图用）。"""
import sys, json, requests
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from minimax_api import load_env

env = load_env()
H = {"Authorization": f"Bearer {env['MINIMAX_API_KEY']}", "Content-Type": "application/json"}
HOST = (env.get("MINIMAX_API_HOST") or "https://api.minimax.chat").rstrip("/")

cands = [
    ("POST", "/v1/image_generation", {"model": "image-01", "prompt": "test"}),
    ("POST", "/v2/image_generation", {"model": "MiniMax-Image", "prompt": "test"}),
    ("POST", "/v1/images/generations", {"prompt": "test"}),
]

for method, path, body in cands:
    try:
        r = requests.request(method, HOST + path, headers=H, json=body, timeout=30)
        print(f"\n=== {method} {path} -> {r.status_code}")
        print(" ", r.text.replace("\n", " ")[:400])
    except Exception as e:
        print(f"\n=== {path} EXC {type(e).__name__}")

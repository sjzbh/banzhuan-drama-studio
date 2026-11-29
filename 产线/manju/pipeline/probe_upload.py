"""探测 MiniMax 是否有文件上传接口（把本地帧变成公网 URL）。"""
import sys, json
from pathlib import Path
from _paths import MANJU_ROOT
sys.path.insert(0, str(Path(__file__).resolve().parent))
from minimax_api import load_env
import requests

env = load_env()
KEY = env["MINIMAX_API_KEY"]
HOST = (env.get("MINIMAX_API_HOST") or "https://api.minimax.chat").rstrip("/")
H = {"Authorization": f"Bearer {KEY}"}

img = MANJU_ROOT / "work/pipeline_out/artifacts/_chars/沈砚_portrait.jpg"
print("测试图:", img, img.stat().st_size, "bytes")

cands = [
    ("POST", "/v1/files/upload", "file"),
    ("POST", "/v1/file/upload", "file"),
    ("POST", "/v2/files/upload", "file"),
    ("POST", "/v1/files", "file"),
]

for method, path, field in cands:
    try:
        with open(img, "rb") as f:
            r = requests.post(HOST + path, headers=H,
                              files={field: ("test.jpg", f, "image/jpeg")},
                              data={"purpose": "video_generation"},
                              timeout=90)
        print(f"\n=== {method} {path} -> {r.status_code}")
        print(" ", r.text.replace("\n", " ")[:400])
        if r.status_code == 200:
            break
    except Exception as e:
        print(f"\n=== {path} EXC {type(e).__name__}: {e}")

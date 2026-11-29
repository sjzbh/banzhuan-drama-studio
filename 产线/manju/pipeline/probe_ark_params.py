"""打印 Seedance 2.5 的完整参数错误，定位问题。"""
import sys, json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from minimax_api import load_env
import requests

env = load_env()
H = {"Authorization": "Bearer " + env.get("ARK_API_KEY", ""),
     "Content-Type": "application/json"}
URL = "https://ark.cn-beijing.volces.com/api/v3/contents/generations/tasks"
MODEL = "doubao-seedance-2-5-260628"

VARIANTS = [
    ("d5/720p", {"duration": 5, "resolution": "720p", "ratio": "9:16"}),
    ("d4/720p", {"duration": 4, "resolution": "720p", "ratio": "9:16"}),
    ("d5/720P", {"duration": 5, "resolution": "720P", "ratio": "9:16"}),
    ("d5/1080p", {"duration": 5, "resolution": "1080p", "ratio": "9:16"}),
    ("d5/无resolution", {"duration": 5, "ratio": "9:16"}),
    ("d5/仅ratio", {"duration": 5, "ratio": "9:16", "resolution": "720p", "mode": "text2video"}),
]

for tag, extra in VARIANTS:
    body = {"model": MODEL, "content": [{"type": "text", "text": "雨夜牢房，一个囚犯躺在泥地上"}]}
    body.update(extra)
    r = requests.post(URL, headers=H, json=body, timeout=60)
    print(f"\n=== {tag} -> {r.status_code}")
    print("  ", r.text.replace("\n", " ")[:500])
    if r.status_code == 200:
        print("  ✅ 参数组合可用")
        break

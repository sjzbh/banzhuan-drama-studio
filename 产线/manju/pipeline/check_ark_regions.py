"""跨 region + 多模型检测开通状态。"""
import sys, json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from minimax_api import load_env
import requests

env = load_env()
KEY = env.get("ARK_API_KEY", "")
H = {"Authorization": "Bearer " + KEY, "Content-Type": "application/json"}

REGIONS = ["cn-beijing", "cn-shanghai"]
MODELS = [
    "doubao-seedance-2-5-260628",
    "doubao-seedance-2-0-260128",
    "doubao-seedance-2-0-mini-260615",
    "doubao-seedance-1-0-pro-fast-251015",
]
BODY_TMPL = {"content": [{"type": "text", "text": "测试"}], "ratio": "9:16",
             "duration": 3, "resolution": "720p"}

for region in REGIONS:
    url = f"https://ark.{region}.volces.com/api/v3/contents/generations/tasks"
    print(f"\n### region={region}")
    for m in MODELS:
        body = dict(BODY_TMPL); body["model"] = m
        try:
            r = requests.post(url, headers=H, json=body, timeout=40)
        except Exception as e:
            print(f"  {m:<34} EXC {type(e).__name__}"); continue
        if r.status_code == 200:
            tid = r.json().get("id") or r.json().get("task_id")
            print(f"  {m:<34} ✅ 已开通 task={tid}")
        else:
            try:
                code = r.json().get("error", {}).get("code", "")
            except Exception:
                code = f"HTTP{r.status_code}"
            print(f"  {m:<34} {code}")

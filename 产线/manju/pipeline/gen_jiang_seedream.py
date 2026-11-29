"""用 Ark Seedream 生成姜月初（教程原提示词），并测可用模型。"""
import sys, json
from pathlib import Path
from _paths import MANJU_ROOT
sys.path.insert(0, str(Path(__file__).resolve().parent))
from minimax_api import load_env
import requests

env = load_env()
H = {"Authorization": "Bearer " + env.get("ARK_API_KEY", ""),
     "Content-Type": "application/json"}
BASE = "https://ark.cn-beijing.volces.com/api/v3"
OUT = MANJU_ROOT / "work/pipeline_out/artifacts/_refs"
OUT.mkdir(parents=True, exist_ok=True)

# 教程原文提示词 + 教程要求的前置风格约束
PROMPT = ("3D国漫渲染，清晰材质，非真人，非二次元扁平。纯白背景，人物设定图，正面全身照。"
          "3D国漫女性角色，玄色古装战袍，银线云纹，高马尾，冷白肤，狭长眼，"
          "持卷轴与长刀，材质哑光布料加金属配饰，侧光硬朗。")

MODELS = [
    "doubao-seedream-5-0-260128",
    "doubao-seedream-4-5-251128",
    "doubao-seedream-4-0-20260415",
    "doubao-seedream-4-0-250828",
]

for model in MODELS:
    body = {"model": model, "prompt": PROMPT, "size": "1152x2048",
            "response_format": "url", "watermark": False}
    r = requests.post(f"{BASE}/images/generations", headers=H, json=body, timeout=180)
    print(f"\n=== {model} -> {r.status_code}")
    print("  ", r.text.replace("\n", " ")[:400])
    if r.status_code == 200:
        d = r.json()
        url = None
        data = d.get("data") or []
        if data:
            url = data[0].get("url")
        if url:
            p = OUT / "姜月初_Seedream_三视图.png"
            p.write_bytes(requests.get(url, timeout=180).content)
            print("  ✅ 保存:", p, round(p.stat().st_size/1024), "KB")
            break

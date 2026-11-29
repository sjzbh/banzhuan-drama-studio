"""用教程原文的姜月初提示词跑一张，验证「同提示词能差多少」。"""
import sys, json
from pathlib import Path
from _paths import MANJU_ROOT
sys.path.insert(0, str(Path(__file__).resolve().parent))
from minimax_api import load_env
import requests

env = load_env()
KEY = env["MINIMAX_API_KEY"]
HOST = (env.get("MINIMAX_API_HOST") or "https://api.minimax.chat").rstrip("/")
OUT = MANJU_ROOT / "work/pipeline_out/artifacts/_refs"

# 教程原文提示词 + 前置风格约束（教程明确要求）
PROMPT = ("3D国漫渲染，清晰材质，非真人，非二次元扁平，纯白背景，单人全身立绘。"
          "3D国漫女性角色，玄色古装战袍，银线云纹，高马尾，冷白肤，狭长眼，"
          "持卷轴与长刀，材质哑光布料加金属配饰，侧光硬朗。")

H = {"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"}
body = {"model": "image-01", "prompt": PROMPT, "aspect_ratio": "9:16", "n": 1}
r = requests.post(f"{HOST}/v1/image_generation", headers=H, json=body, timeout=200)
print("HTTP", r.status_code)
us = (r.json().get("data") or {}).get("image_urls") or []
if us:
    p = OUT / "姜月初_教程提示词产出.png"
    p.write_bytes(requests.get(us[0], timeout=200).content)
    print("saved", p, f"{p.stat().st_size/1024:.0f}KB")
else:
    print(r.text[:400])

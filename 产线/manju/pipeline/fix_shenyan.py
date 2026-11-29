"""修正沈砚定妆：强漫画感（勾线+平涂），避免跑成写实照片。"""
import sys, json
from pathlib import Path
from _paths import MANJU_ROOT
sys.path.insert(0, str(Path(__file__).resolve().parent))
from minimax_api import load_env
import requests

env = load_env()
KEY = env["MINIMAX_API_KEY"]
HOST = (env.get("MINIMAX_API_HOST") or "https://api.minimax.chat").rstrip("/")
OUT = MANJU_ROOT / "work/pipeline_out/artifacts/_chars"

PROMPT = ("中国古风彩色漫画人物立绘，动漫插画风格，清晰的黑色墨线勾边，平涂上色，赛璐璐上色，"
          "非真人照片，非写实摄影，非3D渲染，纯白背景。"
          "肤色为自然的暖肤色（偏黄的白皙皮肤），脸颊微有血色，唇色淡红，眼睛黑色带高光。"
          "22岁中国古代男性，清瘦削瘦，脸型偏长，颧骨明显，剑眉，单眼皮细长眼，眼神冷峻，"
          "黑色长发束成顶髻，深灰色粗布交领囚衣，袖口磨破，赤足布鞋，全身，正面站姿。")

H = {"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"}
body = {"model": "image-01", "prompt": PROMPT, "aspect_ratio": "9:16", "n": 1}
r = requests.post(f"{HOST}/v1/image_generation", headers=H, json=body, timeout=200)
print("HTTP", r.status_code)
us = (r.json().get("data") or {}).get("image_urls") or []
if us:
    p = OUT / "沈砚_color_v2.jpg"
    p.write_bytes(requests.get(us[0], timeout=200).content)
    print("saved", p, f"{p.stat().st_size/1024:.0f}KB")
else:
    print(r.text[:400])

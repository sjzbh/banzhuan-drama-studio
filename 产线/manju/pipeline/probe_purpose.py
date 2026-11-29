"""试 MiniMax 上传的 purpose 取值。"""
import sys
from pathlib import Path
from _paths import MANJU_ROOT
sys.path.insert(0, str(Path(__file__).resolve().parent))
from minimax_api import load_env
import requests

env = load_env()
KEY = env["MINIMAX_API_KEY"]
HOST = (env.get("MINIMAX_API_HOST") or "https://api.minimax.chat").rstrip("/")
img = MANJU_ROOT / "work/pipeline_out/artifacts/_chars/沈砚_portrait.jpg"

for purpose in ["image", "file-extract", "video_generation", "reference", "image_generation",
                "video", "user_data", "retrieval", ""]:
    with open(img, "rb") as f:
        data = {"purpose": purpose} if purpose else {}
        r = requests.post(HOST + "/v1/files/upload",
                          headers={"Authorization": f"Bearer {KEY}"},
                          files={"file": ("ref.jpg", f, "image/jpeg")},
                          data=data, timeout=90)
    t = r.text.replace("\n", " ")[:260]
    print(f"purpose={purpose!r:<22} -> {r.status_code}  {t}")
    if r.status_code == 200 and '"file":{"' in r.text.replace(" ", ""):
        print("  ^^^ 成功")
        break

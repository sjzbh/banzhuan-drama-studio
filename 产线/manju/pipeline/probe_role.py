"""探测 content 里 image_url 的 role 合法值。成功即停（会扣费）。"""
import sys, base64, json
from pathlib import Path
from _paths import MANJU_ROOT
sys.path.insert(0, str(Path(__file__).resolve().parent))
from minimax_api import load_env
import requests

env = load_env()
KEY = env["MINIMAX_API_KEY"]
HOST = (env.get("MINIMAX_API_HOST") or "https://api.minimax.chat").rstrip("/")
H = {"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"}
CH = MANJU_ROOT / "work/pipeline_out/artifacts/_chars"

u1 = "data:image/jpeg;base64," + base64.b64encode((CH / "沈砚_front.jpg").read_bytes()).decode()
u2 = "data:image/jpeg;base64," + base64.b64encode((CH / "沈砚_right.jpg").read_bytes()).decode()
PROMPT = "古风线描漫画，画面：一个古代男性囚犯躺在牢房泥地上，近景。"

for role in ["first_frame", "reference_image", "subject", "image", "source",
             "context", "reference_frame", "input"]:
    body = {"model": "MiniMax-H3",
            "content": [{"type": "text", "text": PROMPT},
                        {"type": "image_url", "role": role, "image_url": {"url": u1}},
                        {"type": "image_url", "role": role, "image_url": {"url": u2}}],
            "ratio": "9:16", "duration": 4, "resolution": "768P"}
    r = requests.post(f"{HOST}/v2/video_generation", headers=H, json=body, timeout=120)
    msg = r.text.replace("\n", " ")[:300]
    print(f"role={role!r:<18} -> {r.status_code}  {msg}")
    if r.status_code == 200 and r.json().get("task_id"):
        print(f"\n✅ 有效 role = {role}  task_id={r.json()['task_id']}")
        break

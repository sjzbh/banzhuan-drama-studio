"""重做彩色定妆图：明确肤色与唇色，去掉导致单色的「线描/单色」措辞。"""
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

STYLE = ("中国古风彩色漫画人物立绘，明清小说插图风格，工笔淡彩上色，彩色画面，纯白背景。")
SKIN = ("肤色为自然的暖肤色（偏黄的白皙皮肤），脸颊有血色，唇色淡红，眼睛黑色带高光。")

CHARS = {
    "沈砚": SKIN + ("22岁中国古代男性，清瘦，脸型偏长，颧骨明显，单眼皮细长眼，"
                    "黑色长发束成顶髻，深灰色粗布交领囚衣，袖口磨破，赤足布鞋，全身，正面站姿，神情沉静。"),
    "沈禾": SKIN + ("15岁中国古代少女，女性，女孩，身形单薄，圆脸尖下巴，大眼睛，"
                    "黑色长发挽双髻，浅灰色粗布襦裙外罩深色短袄，全身，正面站姿。"),
    "周通判": SKIN + ("45岁中国古代男性官员，清瘦长脸，三绺短须，法令纹深，"
                      "深青色官袍，乌纱帽，腰系革带，站姿笔直。"),
    "钱惟善": SKIN + ("42岁中国古代男性官员，微胖，圆脸双下巴，小眼睛，薄唇，"
                      "深褐色官袍，袖口宽大，手持簿册，面带笑意。"),
}

H = {"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"}
urls = {}
for name, desc in CHARS.items():
    body = {"model": "image-01", "prompt": STYLE + desc, "aspect_ratio": "9:16", "n": 1}
    r = requests.post(f"{HOST}/v1/image_generation", headers=H, json=body, timeout=200)
    if r.status_code != 200:
        print(name, "HTTP", r.status_code, r.text[:200]); continue
    us = (r.json().get("data") or {}).get("image_urls") or []
    if not us:
        print(name, "无图"); continue
    p = OUT / f"{name}_color.jpg"
    p.write_bytes(requests.get(us[0], timeout=200).content)
    urls[name] = us[0]
    print(f"{name}: {p.stat().st_size/1024:.0f}KB -> {p.name}")

(OUT / "_urls_color.json").write_text(json.dumps(urls, ensure_ascii=False, indent=2), encoding="utf-8")

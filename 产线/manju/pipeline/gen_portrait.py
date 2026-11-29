"""角色正面立绘（ref2va 参考图）。不用三视图，单张最稳。"""
import sys, json, requests
from pathlib import Path
from _paths import MANJU_ROOT
sys.path.insert(0, str(Path(__file__).resolve().parent))
from minimax_api import load_env

env = load_env()
KEY = env["MINIMAX_API_KEY"]
HOST = (env.get("MINIMAX_API_HOST") or "https://api.minimax.chat").rstrip("/")
OUT = MANJU_ROOT / "work/pipeline_out/artifacts/_chars"
OUT.mkdir(parents=True, exist_ok=True)

STYLE = "中国武侠线描漫画人物立绘，正面，全身，纯白背景，干净单色背景，"

# 女性角色把性别词重复三遍，避免被模板带成男性
CHARS = {
    "沈砚": STYLE + ("22岁中国明代男性，清瘦削瘦，脸型偏长，颧骨明显，单眼皮细长眼，"
                     "黑色长发束成顶髻，深灰色粗布交领囚衣，袖口磨破，赤足布鞋，站立，神情沉静。"),
    "沈禾": STYLE + ("15岁中国古代少女，女性，女孩，身材瘦小未婚少女，圆脸尖下巴，大眼睛，"
                     "黑色长发挽成双髻，浅灰色粗布襦裙外罩深色短袄，身形单薄，女性体态，站立，眼眶泛红。"),
    "周通判": STYLE + ("45岁中国明代男性官员，清瘦长脸，三绺短须，法令纹深，"
                       "深青色官袍，乌纱帽，腰系革带，站姿笔直，神情冷峻。"),
    "钱惟善": STYLE + ("42岁中国明代男性官员，微胖，圆脸双下巴，小眼睛，薄唇，"
                       "深褐色官袍，袖口宽大，手持一卷簿册，面带笑意。"),
}

H = {"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"}
got = {}
for name, prompt in CHARS.items():
    body = {"model": "image-01", "prompt": prompt, "aspect_ratio": "9:16", "n": 1}
    r = requests.post(f"{HOST}/v1/image_generation", headers=H, json=body, timeout=200)
    if r.status_code != 200:
        print(f"{name}: HTTP {r.status_code} {r.text[:200]}"); continue
    urls = (r.json().get("data") or {}).get("image_urls") or []
    if not urls:
        print(f"{name}: 无图"); continue
    img = requests.get(urls[0], timeout=200)
    p = OUT / f"{name}_portrait.jpg"
    p.write_bytes(img.content)
    got[name] = urls[0]
    print(f"{name}: {len(img.content)/1024:.0f}KB -> {p}")

(OUT / "_urls_portrait.json").write_text(json.dumps(got, ensure_ascii=False, indent=2), encoding="utf-8")
print("\n保存 _urls_portrait.json")



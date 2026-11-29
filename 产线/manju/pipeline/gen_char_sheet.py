"""生成角色三视图（设定稿）。用 /v1/image_generation，成本几分钱。"""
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

STYLE = ("中国武侠漫画角色设定稿，水墨线描，淡彩设色，纯白背景，"
         "同一人物的三视图并排：正面全身、侧面全身、背面全身。")

CHARS = {
    "沈砚": ("22岁中国古装男性，清瘦，脸型偏长，颧骨略高，眉骨突出，单眼皮细长眼，"
             "鼻梁挺直，薄唇，黑色长发用布巾束起（明代发式），"
             "深灰色粗布囚衣，交领右衽，袖口磨破，布鞋。神情沉静。"),
    "沈禾": ("15岁中国古装少女，瘦小，圆脸尖下巴，眼睛大而圆，"
             "黑色长发挽成双髻（明代少女发式），粗布浅灰襦裙，外罩深色短袄，布鞋。"),
    "周通判": ("45岁中国古装男性官员，清瘦长脸，三绺短须，法令纹深，"
               "深青色官袍，乌纱帽，腰系革带，站姿笔直，神情冷峻。"),
    "钱惟善": ("42岁中国古装男性官员，微胖，圆脸双下巴，小眼睛，薄唇，"
               "深褐色官袍，袖口宽大，手持一卷簿册，面带笑意。"),
}

H = {"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"}
got = {}
for name, desc in CHARS.items():
    body = {"model": "image-01", "prompt": STYLE + desc, "aspect_ratio": "3:4", "n": 1}
    r = requests.post(f"{HOST}/v1/image_generation", headers=H, json=body, timeout=120)
    print(f"\n{name}: HTTP {r.status_code}")
    if r.status_code != 200:
        print(" ", r.text[:300]); continue
    d = r.json()
    urls = (d.get("data") or {}).get("image_urls") or []
    if not urls:
        print("  无图片:", json.dumps(d, ensure_ascii=False)[:300]); continue
    url = urls[0]
    img = requests.get(url, timeout=120)
    p = OUT / f"{name}_sheet.jpg"
    p.write_bytes(img.content)
    got[name] = url
    print(f"  已保存 {p}  {len(img.content)/1024:.0f}KB")

(OUT / "_urls.json").write_text(json.dumps(got, ensure_ascii=False, indent=2), encoding="utf-8")
print("\nURL 已存 _urls.json（ref2va 要直接用这个公网地址）")

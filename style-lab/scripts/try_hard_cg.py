import json
import urllib.request

BASE = "http://127.0.0.1:8765"

PROMPT = (
    "电影级 3D CG 渲染，高精度角色资产，PBR 材质，次表面散射，Octane 渲染，8K。"
    "年轻亚洲女生，22岁，脸型小巧精致，眼睛大而明亮，双眼皮清晰，卧蚕明显，"
    "鼻梁细挺，鼻头小巧，唇形饱满，浅豆沙唇色。"
    "浅棕色长卷发，发丝根根分明。"
    "米色针织长裙，温柔气质，半身像，自然站姿。"
    "皮肤哑光均匀，无油光，CG 精修质感，肤色均匀。"
    "电影级光影，柔和逆光，背景柔和虚化，大颗散景光斑，浓郁暖金色调，高对比。"
    "无文字，无水印。"
    "反向约束（画面不要出现）：真人照片，实拍，摄影，人像照片，油光，真实毛孔，"
    "皮肤纹理，低模，手游宣传图，手办，盲盒，BJD，塑料皮肤，卡通，Q 版，2D 平涂，"
    "水印，文字，脸部变形，五官错位。"
)


def post(path, data, timeout=600):
    body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=body, method="POST")
    req.add_header("Content-Type", "application/json; charset=utf-8")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


r = post("/api/generate/image", {
    "prompt": PROMPT,
    "model": "doubao-seedream-5-5-261028",
    "size": "1728x2304",
    "watermark": False,
    "titleSuffix": "强CG-测试",
})
img = (r.get("images") or [{}])[-1]
print("id=%s" % img.get("id"))

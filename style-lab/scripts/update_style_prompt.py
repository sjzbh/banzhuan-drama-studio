import json
import urllib.request

BASE = "http://127.0.0.1:8765"


def api(path, data=None, method=None, timeout=120):
    body = json.dumps(data, ensure_ascii=False).encode("utf-8") if data is not None else None
    req = urllib.request.Request(
        BASE + path, data=body, method=method or ("POST" if body is not None else "GET")
    )
    if body is not None:
        req.add_header("Content-Type", "application/json; charset=utf-8")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


NOTES = """真人感写真风模板，锚图 i0071。
【已验证 2026-11-27】L1+L5 固定、只换 L2/L3，生成 28岁男性 / 40岁女性 / 15岁少年三张，
质感、光位、背景处理全部一致，无一张滑向手办。

【命名修正】L1 虽写「2.5D 半写实」，实际产出是真人写真风。
"半写实"是渲染手段的描述，不是产出形态。本模板准确名称：真人感写真风。

【核心】留住质感，做好脸。
别写：国产 3D 动画角色渲染 / 无毛孔无皮肤纹理 / 头发成束分明丝缎高光 / 干净的次表面散射。
以上任一条都会把图拖回"中等建模的玩偶感"。

【修正】肤色属 L2（每个角色自己写），不要写进 L1，否则换年龄性别会冲突。
换角色只改 L2 骨相层与 L3 造型层。"""

r = api("/api/prompts/p0043", {
    "title": "风格模板·真人感写真风（锚 i0071）",
    "notes": NOTES,
}, method="PUT")
p = r.get("prompt") or {}
print("updated:", p.get("id"), p.get("title"))

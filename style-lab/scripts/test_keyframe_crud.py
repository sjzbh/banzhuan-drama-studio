import json
import urllib.request

BASE = "http://127.0.0.1:8765"
EP = "ep0001"
SCENE = "s1"


def call(path, data=None, method=None, timeout=60):
    body = json.dumps(data, ensure_ascii=False).encode("utf-8") if data is not None else None
    req = urllib.request.Request(
        BASE + path, data=body, method=method or ("POST" if body is not None else "GET")
    )
    if body is not None:
        req.add_header("Content-Type", "application/json; charset=utf-8")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


print("1) 新增首帧")
r1 = call(f"/api/episodes/{EP}/scenes/{SCENE}/keyframes", {
    "imageId": "i0027", "role": "first", "event": "星瑕坐在舱内",
})
kf1 = r1["keyframe"]
print("   ", kf1["keyframeId"], kf1["role"], kf1["event"])

print("2) 新增事件帧")
r2 = call(f"/api/episodes/{EP}/scenes/{SCENE}/keyframes", {
    "imageId": "i0026", "role": "event", "event": "老师把气泡水推过来",
})
kf2 = r2["keyframe"]
print("   ", kf2["keyframeId"], kf2["role"], kf2["event"])

print("3) 读取整集关键帧")
listing = call(f"/api/episodes/{EP}/keyframes")
print("   total:", len(listing["keyframes"]))
for item in listing["keyframes"]:
    print(f"    {item['keyframeId']:12} role={item['role']:6} order={item['order']} scene={item['sceneId']} event={item['event']}")

print("4) 修改事件描述 + 提权为 first")
r4 = call(f"/api/episodes/{EP}/keyframes/{kf2['keyframeId']}", {
    "event": "老师把气泡水推到星瑕面前，语气随意",
    "role": "first",
}, method="PUT")
print("   ", r4["keyframe"]["role"], r4["keyframe"]["event"])
listing = call(f"/api/episodes/{EP}/keyframes")
for item in listing["keyframes"]:
    print(f"    {item['keyframeId']:12} role={item['role']:6} order={item['order']}")

print("5) 重排（把第二个排到前面）")
call(f"/api/episodes/{EP}/scenes/{SCENE}/keyframes/reorder", {
    "keyframeIds": [kf2["keyframeId"], kf1["keyframeId"]],
})
listing = call(f"/api/episodes/{EP}/keyframes")
for item in listing["keyframes"]:
    print(f"    {item['keyframeId']:12} order={item['order']}")

print("6) 清理")
for kf in (kf1, kf2):
    call(f"/api/episodes/{EP}/keyframes/{kf['keyframeId']}", method="DELETE")
listing = call(f"/api/episodes/{EP}/keyframes")
print("   剩余:", len(listing["keyframes"]))

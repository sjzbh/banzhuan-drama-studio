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


cards = [
    {
        "name": "织雪·新",
        "people": ["少女"],
        "tags": ["女主", "天才", "青梅竹马", "强势"],
        "styleKey": "semi",
        "face": "十七八岁，漂亮清冷，眼神锐利，肤色白皙",
        "hair": "黑色长直发",
        "body": "身形纤细",
        "outfit": "深蓝色校服外套、白衬衫、深色长裤，简洁发夹",
        "oneLiner": "强势行动派天才少女，星瑕的对门青梅",
        "personality": "嘴硬强势、效率极高、嫌弃式关心，习惯替人做决定",
        "background": "星瑕对门邻居，学校校花，成绩顶尖；强行为星瑕报名魔女学院",
        "notes": "无参考图重测（不挂旧资产）",
    },
    {
        "name": "红发老师·新",
        "people": ["女性青年"],
        "tags": ["招生老师", "魔女学院", "红发", "强势"],
        "styleKey": "semi",
        "face": "二十多岁，五官明艳",
        "hair": "红色长发高扎",
        "body": "身形高挑有力",
        "outfit": "魔女学院深色制服、短披风、招生徽章，袖口有学院纹样",
        "oneLiner": "魔女学院招生老师，笑容爽朗的女悍匪",
        "personality": "爽朗、强势、玩味，行动力惊人",
        "background": "自称魔女学院招生老师，能扛两人健步如飞，驾驶魔幻飞行器",
        "notes": "无参考图重测（不挂旧资产）",
    },
]

for c in cards:
    r = api("/api/characters", c)
    ch = r.get("character") or r
    print(
        "id=%s  name=%s  styleKey=%s  images=%s"
        % (ch.get("id"), ch.get("name"), ch.get("styleKey"), len(ch.get("imageIds") or []))
    )
    print("   face=%s | hair=%s | body=%s | outfit=%s"
          % (ch.get("face"), ch.get("hair"), ch.get("body"), ch.get("outfit")))
    print("   appearance=%s" % ch.get("appearance"))

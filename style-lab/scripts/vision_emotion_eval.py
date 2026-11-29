# -*- coding: utf-8 -*-
"""评测工坊的视觉模型能不能读对表情图鉴里的情绪。

- 走工坊同一条路径：DeepSeek flash + image_url（默认缩到 512，和 darkroom/vision.py 一致）；
- 每张图让模型从固定情绪表里选一个，并说出表现手法（白眼/圈圈眼/符号/Q版/纸片头/无）；
- 结果落 _work/emotion_eval/results_<size>.json，然后按人工标注对分。
"""
from __future__ import annotations

import base64
import io
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

from PIL import Image

sys.path.insert(0, r"G:\harness\banzhuan-drama-studio")
from darkroom.config import Config  # noqa: E402

ROOT = Path(r"G:\harness\banzhuan-drama-studio\style-lab\anchors\gag3d\catalog")
OUT = Path(r"G:\harness\_work\emotion_eval")
VAULT = Path(os.environ["LOCALAPPDATA"]) / "BanzhuanStudio" / "vault"
config = Config(VAULT)
settings = config.load_settings()
KEY, KEY_SOURCE = config.deepseek_api_key()
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

EMOTIONS = ["开心", "愤怒", "悲伤", "惊讶", "恐惧", "疑惑", "无语", "尴尬", "得意", "呆滞", "晕眩", "平静"]
DEVICES = ["白眼", "圈圈眼", "星星眼", "汗滴问号等符号", "Q版二头身", "纸片表情", "无"]

# (相对路径, 主情绪, 可接受情绪, 表现手法, 说明)
CASES = [
    ("01_白眼/01_集体白眼.jpg", "无语", {"无语", "呆滞", "平静"}, "白眼", "12 人集体白洞眼"),
    ("01_白眼/02_Q版双白眼.jpg", "惊讶", {"惊讶", "恐惧"}, "白眼,Q版二头身", "Q 版 + 双白眼 + 张嘴"),
    ("01_白眼/03_窗边Q版白眼.jpg", "惊讶", {"惊讶", "呆滞", "疑惑"}, "白眼,Q版二头身", "窗边 Q 版"),
    ("02_Q版化/01_Q版怒.jpg", "愤怒", {"愤怒"}, "Q版二头身", "炸毛 Q 版"),
    ("02_Q版化/02_Q版持枪哭.jpg", "悲伤", {"悲伤", "恐惧"}, "Q版二头身", "Q 版持枪大哭"),
    ("02_Q版化/03_三只Q版.jpg", "呆滞", {"呆滞", "平静", "无语"}, "Q版二头身", "三只 Q 版并排"),
    ("02_Q版化/04_Q版呆住.jpg", "呆滞", {"呆滞", "无语", "尴尬"}, "Q版二头身", "Q 版呆住"),
    ("02_Q版化/05_Q版怒火.jpg", "愤怒", {"愤怒"}, "Q版二头身", "火焰头 Q 版"),
    ("02_Q版化/06_Q版红发哭.jpg", "悲伤", {"悲伤", "尴尬"}, "Q版二头身", "红发 Q 版掉泪"),
    ("02_Q版化/07_Q版婴儿哭.jpg", "悲伤", {"悲伤", "尴尬"}, "Q版二头身", "婴儿 Q 版抹泪"),
    ("03_圈圈眼/01_3D蚊香眼.jpg", "晕眩", {"晕眩", "呆滞", "疑惑"}, "圈圈眼", "3D 蚊香眼"),
    ("03_圈圈眼/02_集体蚊香眼.jpg", "晕眩", {"晕眩", "呆滞"}, "圈圈眼", "四人蚊香眼"),
    ("04_星星金钱眼/01_星星眼.jpg", "开心", {"开心", "得意"}, "星星眼", "金色星芒眼"),
    ("05_符号/01_无语四连.jpg", "无语", {"无语", "尴尬"}, "汗滴问号等符号", "汗滴+黑线+无语字卡"),
    ("05_符号/02_汗滴.jpg", "尴尬", {"尴尬", "无语", "紧张"}, "汗滴问号等符号", "一颗大汗滴"),
    ("05_符号/03_问号环绕.jpg", "疑惑", {"疑惑", "无语"}, "汗滴问号等符号", "一圈问号"),
    ("05_符号/04_双汗滴.jpg", "尴尬", {"尴尬", "无语"}, "汗滴问号等符号", "两颗汗滴"),
    ("06_颜艺/01_大头表情包.jpg", "开心", {"开心", "得意", "平静"}, "纸片表情", "纸片笑脸盖 3D 身体"),
    ("06_颜艺/02_失神白眼.jpg", "恐惧", {"恐惧", "惊讶", "呆滞"}, "白眼", "3D 脸翻白"),
    ("06_颜艺/03_怪脸.jpg", "惊讶", {"惊讶", "恐惧"}, "无", "3D 怪脸"),
    ("06_颜艺/04_怒吼.jpg", "愤怒", {"愤怒"}, "无", "3D 怒吼"),
]

PROMPT = """看这张影视截图，只回答画面里**最明显的那个人物**的状态。

情绪只能从下面选一个：{emotions}
表现手法可多选：{devices}

注意：这是 3D 国漫，人物可能是 3D 的，也可能被换成了 Q 版二头身、纸片表情、或眼睛被换成 2D 符号。
不要靠字幕判断情绪，只看脸和身上的符号。

只输出一个 JSON：
{{"emotion": "从情绪表里选一个", "intensity": 1-5, "devices": ["从表现手法里选"], "evidence": "一句话，指出眼睛/嘴/符号", "confidence": 0-1}}
"""


def encode(path: Path, max_side: int) -> str:
    image = Image.open(path).convert("RGB")
    image.thumbnail((max_side, max_side))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=82)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode()


def ask(path: Path, max_side: int) -> dict:
    prompt = PROMPT.format(emotions="、".join(EMOTIONS), devices="、".join(DEVICES))
    payload = {
        "model": settings["deepseek_model"],
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": encode(path, max_side)}},
            ],
        }],
        "temperature": 0,
        "max_tokens": 2600,
    }
    request = urllib.request.Request(
        settings["deepseek_base_url"].rstrip("/") + "/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {KEY}"},
    )
    try:
        with OPENER.open(request, timeout=180) as response:
            body = json.loads(response.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}"}
    content = str(body["choices"][0]["message"].get("content") or "").strip()
    usage = body.get("usage") or {}
    start, end = content.find("{"), content.rfind("}")
    if start < 0 or end <= start:
        return {"error": "no json", "raw": content[:300], "usage": usage}
    try:
        data = json.loads(content[start:end + 1])
    except json.JSONDecodeError as exc:
        return {"error": f"bad json: {exc}", "raw": content[:300], "usage": usage}
    data["usage"] = usage
    return data


def run(size: int):
    OUT.mkdir(parents=True, exist_ok=True)
    results = []
    for index, (rel, primary, acceptable, device, note) in enumerate(CASES, start=1):
        path = ROOT / rel
        started = time.time()
        data = ask(path, size)
        elapsed = round(time.time() - started, 1)
        item = {
            "file": rel,
            "expected": primary,
            "acceptable": sorted(acceptable),
            "expected_device": device,
            "note": note,
            "seconds": elapsed,
            "reply": data,
        }
        results.append(item)
        print(f"[{index}/{len(CASES)}] {rel} -> {data.get('emotion') or data.get('error')} ({elapsed}s)", flush=True)
    (OUT / f"results_{size}.json").write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    run(int(sys.argv[1]) if len(sys.argv) > 1 else 512)

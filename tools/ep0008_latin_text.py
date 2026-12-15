# -*- coding: utf-8 -*-
"""ep0008：把画面内中文文字改成拉丁/构造文字（世界文化锁）。

只改场景里会被 Seedance 当成「画面内实景文字」的字段
（readableText / prompt / entryState / exitState / action），
不动剧情、不动 cast/locations/props、不动节拍时长。

用法：python tools_ep0008_latin_text.py [--dry]
"""

from __future__ import annotations

import io
import json
import shutil
import sys
import time
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

EP = Path(r"C:\Users\30244\AppData\Local\BanzhuanStudio\vault\episodes\ep0008.json")

# scene id -> {字段: [(原文, 新文), ...]}；readableText 用整表替换
REPLACEMENTS: dict[str, dict[str, list[tuple[str, str]]]] = {
    "s1": {
        "prompt": [
            (
                "一块手写价牌立在面包堆前",
                "一块粉笔手写价牌立在面包堆前，牌上是拉丁字母 PANIS 与罗马数字 Ⅱ",
            )
        ],
        "readableText": [("", "PANIS Ⅱ")],
    },
    "s6": {
        "prompt": [("可辨认的“余火”残字", "可辨认的 EMBER 残字")],
        "readableText": [("", "EMBER")],
    },
    "s9": {
        "prompt": [
            ("最上一份露出粗黑的报头“奥斯尔洛晨报”", "最上一份露出粗黑的拉丁字母报头 OSLLO HERALD"),
            ("箱前立着一块写有晨报字样的小木牌", "箱前立着一块写有 OSLLO HERALD 的小木牌"),
        ],
        "readableText": [("", "OSLLO HERALD")],
    },
    "s10": {
        "prompt": [
            (
                "其中能认出“战败”与“央行降息”的字样",
                "粗黑标题都是拉丁字母版式，笔画在翻页里糊成纹理（具体字由后期图形层叠加，不在画面里写中文）",
            )
        ],
        "performance": [("呼吸在“战败”那一行停了半拍", "呼吸在头条那一行停了半拍")],
        "readableText": [("__EMPTY__", "")],
    },
    "s11": {
        "prompt": [("套印的“世界博览会”字样", "套印的 WORLD EXPO 拉丁字样")],
        "readableText": [("", "WORLD EXPO")],
    },
    "s12": {
        "prompt": [
            (
                "停在“认证装备”四字下方，指腹轻点两下",
                "停在通告栏中部加粗的两行拉丁字下方，指腹轻点两下",
            ),
            ("背景报摊木架、竹筐与虚焦人流", "背景报摊木架、柳条筐与虚焦人流"),
        ],
        "action": [("停在“认证装备”四字下方轻点两下", "停在通告栏中段加粗的字行下方轻点两下")],
        "exitState": [("停在“认证装备”四字下方", "停在通告栏中部加粗的字行下方")],
        "entryState": [],
        "readableText": [("", "EXAM · EQUIPMENT")],
    },
    "s13": {
        "entryState": [("停在“认证装备”下方", "停在通告栏中部加粗的字行下方")],
    },
}


def main() -> int:
    dry = "--dry" in sys.argv
    data = json.loads(EP.read_text(encoding="utf-8"))
    scenes = {scene["id"]: scene for scene in data.get("scenes") or []}

    changes: list[str] = []
    problems: list[str] = []
    for scene_id, fields in REPLACEMENTS.items():
        scene = scenes.get(scene_id)
        if not scene:
            problems.append(f"{scene_id} 不存在")
            continue
        for field, pairs in fields.items():
            if field == "readableText":
                old = list(scene.get("readableText") or [])
                if pairs and pairs[0][0] == "__EMPTY__":
                    new: list[str] = []
                else:
                    new = [pairs[0][1]]
                if old != new:
                    changes.append(f"{scene_id}.readableText {old} -> {new}")
                    scene["readableText"] = new
                continue
            text = str(scene.get(field) or "")
            for before, after in pairs:
                if before not in text:
                    problems.append(f"{scene_id}.{field} 找不到：{before[:30]}")
                    continue
                text = text.replace(before, after, 1)
                changes.append(f"{scene_id}.{field}: {before[:24]} -> {after[:24]}")
            scene[field] = text

    print(f"计划改动 {len(changes)} 处：")
    for item in changes:
        print("  -", item)
    if problems:
        print("\n未命中的替换（需人工确认，未写入）：")
        for item in problems:
            print("  !", item)
        if not dry:
            print("\n有未命中项，中止，不写盘。")
            return 1
    if dry:
        return 0
    if not changes:
        print("没有需要改的。")
        return 0

    backup = EP.with_name(EP.name + f".bak-latin-{time.strftime('%Y%m%d-%H%M%S')}")
    shutil.copy2(EP, backup)
    if not backup.exists():
        print("备份失败，中止")
        return 2
    sys.path.insert(0, r"<workspace>\prompt-darkroom")
    from darkroom.utils import atomic_write_json

    atomic_write_json(EP, data)
    print(f"\n备份 {backup}\n已写回 {EP}")

    # 复查：还有没有画面内中文
    import re

    pat = re.compile(r"[“\"]([^”\"]*[\u4e00-\u9fff][^”\"]*)[”\"]")
    left = []
    for scene in data.get("scenes") or []:
        for field in ("prompt", "entryState", "exitState"):
            for match in pat.finditer(str(scene.get(field) or "")):
                left.append(f"{scene['id']}.{field}: «{match.group(1)}»")
        for value in scene.get("readableText") or []:
            if re.search(r"[\u4e00-\u9fff]", str(value)):
                left.append(f"{scene['id']}.readableText: {value}")
    print("残留画面内中文：", left or "无")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

# -*- coding: utf-8 -*-
"""ep0008 验收（只读）：时长按语速、镜数、纯描写、台词落镜、引用完整、画面内文字。

用法：python tools/ep0008_verify.py
"""

from __future__ import annotations

import io
import json
import re
import sys
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(r"<workspace>\prompt-darkroom")))

from darkroom import speech  # noqa: E402
from darkroom.pipeline import beat_speech_seconds, effective_beat_budget, shot_cap_for_budget  # noqa: E402

EP = Path(r"C:\Users\30244\AppData\Local\BanzhuanStudio\vault\episodes\ep0008.json")
d = json.loads(EP.read_text(encoding="utf-8"))

beats = d["beats"]
scenes = [s for s in d.get("scenes") or [] if not s.get("trashed")]
cast_names = {c.get("name") for c in d.get("cast") or []}
loc_ids = {l.get("id") for l in (d.get("locations") or []) if isinstance(l, dict)}
prop_ids = {p.get("id") for p in (d.get("props") or []) if isinstance(p, dict)}

planned = sum(int(b.get("targetDuration") or 0) for b in beats)
actual = sum(int(s.get("duration") or 0) for s in scenes)
print(f"episode: {d.get('title')} | status: {d.get('status')} | target: {d.get('targetSeconds')}s")
print(f"beats={len(beats)} scenes={len(scenes)} takes={len(d.get('takes') or [])}")
print(f"计划 {planned}s / 实拆 {actual}s / measured={d.get('measuredSeconds')}s "
      f"/ 台词 {d.get('measuredSpeechSeconds')}s / speechPlan={d.get('speechPlan')}")

problems: list[str] = []
print("\n--- 每拍：时长 = 台词 + 画面 ---")
for index, beat in enumerate(beats, start=1):
    rows = [s for s in scenes if str(s.get("beatId")) == str(beat.get("id"))]
    total = sum(int(s.get("duration") or 0) for s in rows)
    target = int(beat.get("targetDuration") or 0)
    speech_seconds = beat_speech_seconds(beat)
    budget, _ = effective_beat_budget(beat)
    mark = "OK" if total == target else "DRIFT"
    if total != target:
        problems.append(f"B{index} 实拆 {total}s ≠ 目标 {target}s")
    print(f"\nB{index} {beat.get('title')}  {target}s（台词 {speech_seconds}s，"
          f"按语速预算 {budget}s）镜头 {len(rows)}/{shot_cap_for_budget(target)} [{mark}]")
    for s in rows:
        need = round(sum(speech.line_seconds(l.get("line"), l.get("delivery"))
                         for l in (s.get("dialogue") or []) if isinstance(l, dict)), 2)
        fit = "装得下" if float(s.get("duration") or 0) >= need else "不够！"
        if float(s.get("duration") or 0) < need:
            problems.append(f"{s['id']} 镜头 {s['duration']}s 短于台词 {need}s")
        lines = "".join(f"[{l.get('speaker')}{'·群像' if l.get('uncast') else ''}]" for l in (s.get("dialogue") or []))
        print(f"   {s['id']:<4} {s['duration']:>2}s 台词{need:5.2f}s {fit:<4} "
              f"{str(s.get('function')):<11} {lines:<16} {s.get('title')}")

print("\n--- 纯描写检查 ---")
empty = [s["id"] for s in scenes if not (s.get("characters") or []) and not (s.get("dialogue") or [])]
print("  无角色又无台词：", empty or "无")

print("\n--- 台词落镜（beat.dialogue → scene.dialogue） ---")
scene_lines = [
    (s["id"], str(l.get("speaker") or ""), str(l.get("line") or ""))
    for s in scenes for l in (s.get("dialogue") or []) if isinstance(l, dict)
]
for beat in beats:
    for line in beat.get("dialogue") or []:
        if not isinstance(line, dict) or not str(line.get("speaker") or "").strip():
            continue
        text, speaker = str(line.get("line") or ""), str(line.get("speaker") or "")
        hit = next((sid for sid, _, sline in scene_lines
                    if sline and (text in sline or sline in text)), None)
        if not hit:
            problems.append(f"{beat.get('id')} 台词没落镜：{speaker}：{text[:24]}")
            print(f"  ✗ {speaker}：{text[:34]}")
        else:
            uncast = "（群像/画外）" if speaker not in cast_names else ""
            print(f"  ✓ {hit} {speaker}{uncast}：{text[:34]}")

print("\n--- 引用完整性 ---")
bad = []
for s in scenes:
    scene_ref = (s.get("assetRefs") or {}).get("scene") or {}
    if scene_ref.get("id") and scene_ref.get("id") not in loc_ids:
        bad.append(f"{s['id']} 场景 {scene_ref.get('id')} 不在 locations")
    for pid in s.get("propAssetIds") or []:
        if pid not in prop_ids:
            bad.append(f"{s['id']} 道具 {pid} 不在 props")
    for ref in s.get("castRefs") or []:
        if ref.get("name") not in cast_names:
            bad.append(f"{s['id']} 角色 {ref.get('name')} 不在 cast")
print("  OK" if not bad else "  " + "\n  ".join(bad))
print(f"  cast={len(d.get('cast') or [])} locations={len(loc_ids)} props={len(prop_ids)} "
      f"landmarkImageIds={d.get('landmarkImageIds')} propAssetIds={d.get('propAssetIds')}")

print("\n--- 画面内文字（世界文化锁） ---")
pat = re.compile(r"[“\"]([^”\"]*[\u4e00-\u9fff][^”\"]*)[”\"]")
found = []
for s in scenes:
    for field in ("prompt", "entryState", "exitState"):
        for match in pat.finditer(str(s.get(field) or "")):
            found.append(f"{s['id']}.{field}: «{match.group(1)}»")
    for value in s.get("readableText") or []:
        if re.search(r"[\u4e00-\u9fff]", str(value)):
            found.append(f"{s['id']}.readableText: {value}")
    if s.get("readableText"):
        print(f"  {s['id']}: {s.get('readableText')}")
if found:
    problems.extend(found)
    print("  中文残留：")
    for item in found:
        print("   ✗", item)

print("\n--- 关键帧 ---")
for s in scenes:
    kfs = [k.get("imageId") for k in (s.get("keyframes") or [])] or s.get("keyframeImageIds")
    if kfs:
        print(f"  {s['id']}: {kfs}")
print("（无输出 = 都还没有关键帧）")

print("\nwarnings:")
for item in d.get("warnings") or []:
    print("  -", item)

print("\n结果:", "全部通过" if not problems else f"{len(problems)} 项需要处理")
for item in problems:
    print("  !", item)

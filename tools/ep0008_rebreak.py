# -*- coding: utf-8 -*-
"""ep0008 重拆：逐拍 direct_beat + breakdown_beat，时长按台词语速算。

用法：
    python tools/ep0008_rebreak.py                     # 全部 5 拍
    python tools/ep0008_rebreak.py --beats 1           # 只重拆 b1
    python tools/ep0008_rebreak.py --beats 1 --set-b2  # 顺便把 b2 压到 5s

做的事（顺序固定）：
1. 备份 ep0008.json（.bak-rebreak-<ts>；失败就中止，不动数据）
2. 只清空选中节拍的分镜（cast / locations / props / 场景资产 / 地标参考全保留）
3. 逐拍重拆：镜头数按预算收口，镜头时长按台词语速算（台词装不下就加长这一拍）
4. 打印验收：每拍时长、台词秒数、镜数、预算漂移
"""

from __future__ import annotations

import argparse
import io
import json
import shutil
import sys
import time
import traceback
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

PROJECT = Path(r"<workspace>\prompt-darkroom")
VAULT = Path(r"C:\Users\30244\AppData\Local\BanzhuanStudio\vault")
EPISODE = "ep0008"

sys.path.insert(0, str(PROJECT))

from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import (  # noqa: E402
    EpisodeService,
    beat_speech_seconds,
    effective_beat_budget,
    shot_cap_for_budget,
)
from darkroom.store import Library  # noqa: E402


def hr(title: str) -> None:
    print()
    print("=" * 78)
    print(title)
    print("=" * 78)


def describe(ep: dict) -> None:
    beats = ep.get("beats") or []
    scenes = [s for s in (ep.get("scenes") or []) if not s.get("trashed")]
    planned = sum(int(b.get("targetDuration") or 0) for b in beats)
    actual = sum(int(s.get("duration") or 0) for s in scenes)
    print(f"节拍 {len(beats)} / 镜头 {len(scenes)} / 计划 {planned}s / 实拆 {actual}s "
          f"（target {ep.get('targetSeconds')}s, measured {ep.get('measuredSeconds')}s, "
          f"台词 {ep.get('measuredSpeechSeconds')}s）")
    for index, beat in enumerate(beats, start=1):
        rows = [s for s in scenes if str(s.get("beatId")) == str(beat.get("id"))]
        total = sum(int(r.get("duration") or 0) for r in rows)
        target = int(beat.get("targetDuration") or 0)
        flag = "OK" if total == target else "DRIFT"
        print(f"\nB{index} {beat.get('title')}  {target}s（台词 {beat.get('speechSeconds')}s） "
              f"镜头 {len(rows)} 上限 {shot_cap_for_budget(target)} 实拆 {total}s [{flag}]"
              f"  source={beat.get('durationSource')} planned={beat.get('durationPlanned')}")
        for scene in rows:
            print(f"     {scene.get('id')} {scene.get('duration')}s {scene.get('function')} "
                  f"{scene.get('title')}  台词{len(scene.get('dialogue') or [])}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--beats", default="", help="要重拆的节拍序号，逗号分隔；省略=全部")
    parser.add_argument("--set-b2", type=int, default=0, help="把 b2 的 targetDuration 改成这个值")
    parser.add_argument("--dry", action="store_true", help="只打印计划，不写盘不调模型")
    args = parser.parse_args()

    source = VAULT / "episodes" / f"{EPISODE}.json"
    config = Config(VAULT)
    service = EpisodeService(config, Library(config))
    episode = service._load(EPISODE)
    beats = episode.get("beats") or []
    if not beats:
        print("没有节拍")
        return 2
    picked = (
        [int(value) for value in args.beats.split(",") if value.strip()]
        if args.beats.strip()
        else list(range(1, len(beats) + 1))
    )
    print(f"要重拆的拍：{picked}")
    for index in picked:
        beat = beats[index - 1]
        budget, speech = effective_beat_budget(beat)
        print(f"  B{index} {beat.get('title')}  计划 {beat.get('targetDuration')}s "
              f"台词 {speech}s 预算(按语速) {budget}s 上限 {shot_cap_for_budget(budget)} 镜")
    if args.set_b2:
        print(f"  b2 {beats[1].get('targetDuration')}s -> {args.set_b2}s")
        beats[1]["targetDuration"] = args.set_b2
    if args.dry:
        return 0

    backup = source.with_name(source.name + f".bak-rebreak-{time.strftime('%Y%m%d-%H%M%S')}")
    shutil.copy2(source, backup)
    if not backup.exists() or backup.stat().st_size <= 0:
        print("备份失败，中止（未改动任何数据）")
        return 3
    hr(f"备份完成 {backup}  ({backup.stat().st_size} bytes)")

    # 只清选中节拍的分镜；其它拍的镜头（和它们的关键帧/引用）原样保留
    drop_ids = set()
    for index in picked:
        beat = beats[index - 1]
        drop_ids.update(str(value) for value in (beat.get("sceneIds") or []))
        beat["sceneIds"] = []
        beat["status"] = "planned"
        beat["actualSeconds"] = 0
        beat["error"] = ""
    if drop_ids:
        kept = []
        for scene in episode.get("scenes") or []:
            if str(scene.get("id")) in drop_ids:
                continue
            kept.append(scene)
        episode["scenes"] = kept
        print(f"清空 {len(drop_ids)} 个分镜：{sorted(drop_ids)}；保留 {len(kept)} 个")
    episode["takes"] = [t for t in (episode.get("takes") or [])
                        if str(t.get("sceneId") or "") not in drop_ids]
    episode["warnings"] = []
    episode["finalVideoFile"] = None
    episode["finalDuration"] = 0
    service._save(episode)

    for index in picked:
        beat = beats[index - 1]
        hr(f"B{index} {beat.get('title')}  target={beat.get('targetDuration')}s")
        started = time.time()
        try:
            service.direct_beat(EPISODE, index, force=True)
            fresh = service._load(EPISODE)
            director = fresh["beats"][index - 1].get("director") or {}
            coverage = director.get("coverage") or []
            print(f"director: {len(coverage)} coverage planned={director.get('plannedSeconds')} "
                  f"cap={director.get('shotCap')} durations={[c.get('duration') for c in coverage]}")
            service.breakdown_beat(EPISODE, index, force=False)
        except Exception as exc:  # noqa: BLE001
            print(f"B{index} 失败：{exc}")
            traceback.print_exc()
            continue
        fresh = service._load(EPISODE)
        rows = [s for s in (fresh.get("scenes") or [])
                if str(s.get("beatId")) == str(beat.get("id")) and not s.get("trashed")]
        beat_now = fresh["beats"][index - 1]
        print(f"breakdown: {len(rows)} 镜 {[s.get('duration') for s in rows]} "
              f"合计 {sum(int(s.get('duration') or 0) for s in rows)}s "
              f"台词 {beat_now.get('speechSeconds')}s source={beat_now.get('durationSource')} "
              f"({time.time() - started:.1f}s)")

    # 新镜头是追加到 scenes 末尾的，按节拍顺序把顺序摆回来（否则 b2 的镜头会排到 b1 前面）
    episode = service._load(EPISODE)
    by_id = {scene["id"]: scene for scene in (episode.get("scenes") or [])}
    ordered, seen = [], set()
    for beat in episode.get("beats") or []:
        for scene_id in beat.get("sceneIds") or []:
            if scene_id in by_id and scene_id not in seen:
                ordered.append(by_id[scene_id])
                seen.add(scene_id)
    for scene in episode.get("scenes") or []:
        if scene.get("id") not in seen:
            ordered.append(scene)
            seen.add(scene.get("id"))
    if [s.get("id") for s in ordered] != [s.get("id") for s in (episode.get("scenes") or [])]:
        for position, scene in enumerate(ordered, start=1):
            scene["index"] = position
        episode["scenes"] = ordered
        service._save(episode)
        print("\n已按节拍顺序重排镜头：" + " ".join(str(s.get("id")) for s in ordered))

    hr("验收")
    episode = service._load(EPISODE)
    describe(episode)
    print("\nwarnings:", json.dumps(episode.get("warnings") or [], ensure_ascii=False)[:900])
    print("\n保留检查："
          f"cast={len(episode.get('cast') or [])} "
          f"locations={len(episode.get('locations') or [])} "
          f"props={len(episode.get('props') or [])} "
          f"landmarkImageIds={episode.get('landmarkImageIds')} "
          f"propAssetIds={episode.get('propAssetIds')} "
          f"takes={len(episode.get('takes') or [])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

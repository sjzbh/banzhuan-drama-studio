# -*- coding: utf-8 -*-
"""重算时长：不改镜头内容，只按「台词 / 运镜 / 动作 / 特写」四件事重算每镜秒数。

用途：镜头提示词已经写好了（可能还出了关键帧），但时长是按旧的语速模型算的——
这时候不该重跑拆镜（会换镜头、白费关键帧），只该把秒数重算一遍。

    python tools/retime_episode.py --id ep0008            # 全部节拍
    python tools/retime_episode.py --id ep0008 --beats 1  # 只重算 b1
    python tools/retime_episode.py --id ep0008 --dry      # 只看，不写盘

规则：每镜下限 = max(4s, 台词/运镜/动作/特写/读图各自需要的秒数)；
一拍装不下就加长这一拍；有余量按原时长权重分给各镜；单镜不超过 15s。
"""

from __future__ import annotations

import argparse
import io
import json
import shutil
import sys
import time
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PROJECT = Path(r"<workspace>\prompt-darkroom")
VAULT = Path(r"C:\Users\30244\AppData\Local\BanzhuanStudio\vault")

sys.path.insert(0, str(PROJECT))

from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import (  # noqa: E402
    EpisodeService,
    allocate_shot_durations,
    beat_speech_seconds,
    effective_beat_budget,
    shot_cap_for_budget,
)
from darkroom import speech as speech_layer  # noqa: E402
from darkroom import timing as timing_layer  # noqa: E402
from darkroom.store import Library  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--id", default="ep0008")
    parser.add_argument("--beats", default="")
    parser.add_argument("--dry", action="store_true")
    parser.add_argument(
        "--fit",
        action="store_true",
        help="按内容重排：节拍预算取各镜下限之和，把之前多给的余量收回去",
    )
    args = parser.parse_args()

    config = Config(VAULT)
    service = EpisodeService(config, Library(config))
    episode = service._load(args.id)
    beats = episode.get("beats") or []
    picked = (
        [int(value) for value in args.beats.split(",") if value.strip()]
        if args.beats.strip()
        else list(range(1, len(beats) + 1))
    )

    changed: list[str] = []
    for index in picked:
        beat = beats[index - 1]
        scenes = [
            scene for scene in (episode.get("scenes") or [])
            if str(scene.get("beatId")) == str(beat.get("id")) and not scene.get("trashed")
        ]
        if not scenes:
            print(f"B{index} {beat.get('title')}：没有镜头，跳过")
            continue
        budget, speech_seconds = effective_beat_budget(beat)
        if args.fit:
            budget = sum(timing_layer.shot_floor(item)["floor"] for item in scenes)
        durations, total = allocate_shot_durations(scenes, budget)
        print(f"\nB{index} {beat.get('title')}  台词 {speech_seconds}s / 预算 {budget}s "
              f"/ 镜数 {len(scenes)}（上限 {shot_cap_for_budget(budget)}）")
        for scene, seconds in zip(scenes, durations):
            info = timing_layer.shot_floor(scene)
            old = int(scene.get("duration") or 0)
            reason = timing_layer.describe(info)
            old_reason = str(scene.get("durationReason") or "")
            mark = ""
            if old != seconds:
                mark = f"  {old}s -> {seconds}s"
            elif old_reason != reason:
                mark = "  （时长不变，解释更新）"
            print(f"   {scene['id']:<4} {seconds:>2}s  {reason}"
                  f"  needsLastFrame={info.get('needsLastFrame')}{mark}")
            if old != seconds or old_reason != reason:
                changed.append(f"{scene['id']} {old}->{seconds}")
            scene["duration"] = seconds
            scene["timing"] = info
            scene["durationReason"] = reason
            scene["needsLastFrame"] = bool(info.get("needsLastFrame"))
        planned = int(beat.get("targetDuration") or 0)
        beat["durationPlanned"] = planned
        beat["targetDuration"] = total
        beat["actualSeconds"] = total
        beat["speechSeconds"] = speech_seconds
        beat["budgetDrift"] = 0
        beat["budgetClamped"] = False
        if total != planned:
            beat["durationSource"] = "speech" if speech_seconds else "minimum"
        print(f"   合计 {total}s（原 {planned}s）")

    measured = sum(
        int(scene.get("duration") or 0)
        for scene in (episode.get("scenes") or [])
        if not scene.get("trashed")
    )
    episode["measuredSeconds"] = measured
    episode["measuredSpeechSeconds"] = round(
        sum(float(item.get("speechSeconds") or 0) for item in beats), 2
    )
    print(f"\n成片 {measured}s / 台词 {episode['measuredSpeechSeconds']}s / target {episode.get('targetSeconds')}s")
    print(f"改动 {len(changed)} 处：{', '.join(changed) if changed else '无'}")

    if args.dry:
        print("\n(dry-run，未写盘)")
        return 0
    if not changed:
        print("\n没有需要写的改动。")
        return 0

    path = config.episodes_dir / f"{args.id}.json"
    backup = path.with_name(path.name + f".bak-retime-{time.strftime('%Y%m%d-%H%M%S')}")
    shutil.copy2(path, backup)
    if not backup.exists():
        print("备份失败，中止")
        return 2
    service._save(episode)
    print(f"\n备份 {backup}\n已写回 {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

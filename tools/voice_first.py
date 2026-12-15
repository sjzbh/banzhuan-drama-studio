# -*- coding: utf-8 -*-
"""语音先行：先用豆包 Seed-Audio 念台词，量出真实时长，再定镜头。

    python tools/voice_first.py --id ep0008 --dry            # 只看计划与预估费用
    python tools/voice_first.py --id ep0008 --scene s2       # 只做 s2 这一条
    python tools/voice_first.py --id ep0008 --all            # 全片有台词的镜头
"""

from __future__ import annotations

import argparse
import io
import sys
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PROJECT = Path(r"<workspace>\prompt-darkroom")
VAULT = Path(r"C:\Users\30244\AppData\Local\BanzhuanStudio\vault")
sys.path.insert(0, str(PROJECT))

from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import EpisodeService  # noqa: E402
from darkroom.store import Library  # noqa: E402
from darkroom import speech  # noqa: E402

# Seed-Audio：音频生成 1 元/分钟（控制台价）
YUAN_PER_SECOND = 1.0 / 60.0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--id", default="ep0008")
    parser.add_argument("--scene", default="")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--dry", action="store_true")
    parser.add_argument("--voice", default="年轻女性声音，清亮偏哑、语速偏快，带一点笑意，不播音腔")
    args = parser.parse_args()

    config = Config(VAULT)
    service = EpisodeService(config, Library(config))
    episode = service.get(args.id)

    targets = []
    for scene in episode.get("scenes") or []:
        if scene.get("trashed"):
            continue
        if args.scene and str(scene.get("id")) != args.scene:
            continue
        for line in scene.get("dialogue") or []:
            if not isinstance(line, dict) or not str(line.get("line") or "").strip():
                continue
            if line.get("audioFile") and not args.force:
                continue
            segments = line.get("segments") or [{"text": line["line"], "rate": 1.0}]
            estimate = speech.line_seconds(line.get("line"), line.get("delivery"), segments)
            targets.append((scene, line, segments, estimate))

    if not targets:
        print("没有需要合成的台词（都已有 audioFile；要重做加 --force）")
        return 0

    total_estimate = sum(item[3] for item in targets)
    print(f"待合成：{len(targets)} 句，预估语音 {total_estimate:.1f}s，费用约 ¥{total_estimate * YUAN_PER_SECOND:.2f}")
    for scene, line, segments, estimate in targets:
        print(f"\n[{scene.get('id')}] {scene.get('duration')}s 镜头 · {line.get('speaker')}：{line.get('line')[:48]}")
        for seg in segments:
            print(f"    {float(seg.get('rate') or 1):.2f}×  {seg.get('text')}")

    if args.dry:
        print("\n(dry-run，没有调用语音)")
        return 0

    scene_ids = sorted({scene.get("id") for scene, _, _, _ in targets})
    result = service.synthesize_dialogue(
        args.id,
        scene_ids,
        force=args.force,
        voice_hint=args.voice,
    )
    info = result.get("voiceFirst") or {}
    print(f"\n合成完成 {info.get('written')} 句；失败 {len(info.get('failed') or [])}")
    for item in info.get("failed") or []:
        print("  ✗", item.get("scene"), item.get("error"))
    fresh = service.get(args.id)
    print(f"\n实测总时长 {fresh.get('measuredSeconds')}s / 语音 {fresh.get('measuredSpeechSeconds')}s")
    for scene in fresh.get("scenes") or []:
        if scene.get("id") in scene_ids:
            print(
                f"  {scene.get('id')} {scene.get('duration')}s"
                f"（原 {scene.get('durationPlanned') or '-'}）"
                f" 语音 {scene.get('audioSeconds')}s | {scene.get('title')}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

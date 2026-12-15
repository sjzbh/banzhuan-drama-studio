# -*- coding: utf-8 -*-
"""AI 给台词断句 + 配速（文本模型，不花钱出图/出视频）。

    python tools/pacing.py --id ep0008                 # 只补没有配速的台词
    python tools/pacing.py --id ep0008 --force         # 全部重算
    python tools/pacing.py --id ep0008 --scene s2 --force
"""

from __future__ import annotations

import argparse
import io
import json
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


def show(episode: dict, scene_filter: str = "") -> None:
    for scene in episode.get("scenes") or []:
        if scene_filter and str(scene.get("id")) != scene_filter:
            continue
        for line in scene.get("dialogue") or []:
            if not isinstance(line, dict) or not str(line.get("line") or "").strip():
                continue
            seconds = speech.line_seconds(line.get("line"), line.get("delivery"), line.get("segments"))
            print(f"\n[{scene.get('id')}] {line.get('speaker')}：{line.get('line')[:60]}")
            print(f"    来源={line.get('pacingSource') or '整句'} 计时={seconds}s")
            for seg in line.get("segments") or []:
                print(f"      {seg.get('rate'):.2f}×  {seg.get('text')}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--id", default="ep0008")
    parser.add_argument("--scene", default="")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    config = Config(VAULT)
    service = EpisodeService(config, Library(config))
    before = service.get(args.id)
    print("=== 配速前 ===")
    show(before, args.scene)

    episode = service.plan_line_pacing(
        args.id, [args.scene] if args.scene else None, force=args.force
    )
    print("\n=== 配速后 ===")
    show(episode, args.scene)
    warnings = [item for item in (episode.get("warnings") or []) if "分句配速" in str(item)]
    if warnings:
        print("\nwarnings:", json.dumps(warnings, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

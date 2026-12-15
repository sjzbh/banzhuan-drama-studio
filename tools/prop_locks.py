# -*- coding: utf-8 -*-
"""给某部剧的道具卡补「必画特征 + 禁画清单」（文本模型，不生成图）。

    python tools/prop_locks.py --id ep0008
    python tools/prop_locks.py --id ep0008 --force    # 全部重写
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


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--id", default="ep0008")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    config = Config(VAULT)
    service = EpisodeService(config, Library(config))
    before = service.get(args.id)
    pending = [
        prop for prop in (before.get("props") or [])
        if args.force or not str(prop.get("visualLock") or "").strip()
    ]
    print(f"待补道具：{len(pending)} 个")
    if not pending:
        return 0
    for prop in pending:
        print(f"  - {prop.get('name')}（{prop.get('id')}）")
    episode = service.autofill_prop_locks(args.id, force=args.force)
    print("\n结果：")
    for prop in episode.get("props") or []:
        print(f"\n[{prop.get('name')}] {prop.get('id')}")
        print("  必画：", prop.get("visualLock") or "（空）")
        print("  禁画：", json.dumps(prop.get("forbidden") or [], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

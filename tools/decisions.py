"""决策日志汇总：看自动化离人还有多远。

    python tools/decisions.py            # 全部项目
    python tools/decisions.py ep0002     # 单个项目
    python tools/decisions.py --tail 10  # 最近 10 条原始记录
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from darkroom.config import Config  # noqa: E402
from darkroom.decisions import read_decisions, summarize  # noqa: E402


def _vault() -> Path:
    value = os.environ.get("PROMPT_DARKROOM_VAULT")
    if value:
        return Path(value)
    return Path(os.environ.get("LOCALAPPDATA", "")) / "PromptDarkroom" / "vault"


def main() -> int:
    args = [item for item in sys.argv[1:] if item.strip()]
    tail = 0
    if "--tail" in args:
        index = args.index("--tail")
        tail = int(args[index + 1]) if index + 1 < len(args) else 10
        args = args[:index] + args[index + 2:]
    episode_id = args[0] if args else ""

    config = Config(vault_dir=_vault())
    entries = read_decisions(config)
    if tail:
        for item in entries[-tail:]:
            print(json.dumps(item, ensure_ascii=False))
        return 0

    stats = summarize(config, episode_id)
    print(f"项目：{episode_id or '全部'}  记录数：{stats['total']}")
    print(f"自动选帧：{stats['autoPicks']}  人工选帧：{stats['humanPicks']}  人工推翻自动：{stats['humanOverrides']}")
    if stats["agreementRate"] is not None:
        print(f"人工与自动一致率：{stats['agreementRate']:.0%}")
    print(f"人工确认（认可成片）：{stats['approvals']}")
    if stats["topNotes"]:
        print("常用理由：")
        for note, count in stats["topNotes"]:
            print(f"  {count}× {note}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

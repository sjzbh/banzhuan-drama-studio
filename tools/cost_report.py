"""单集成本报告：生成秒数、可用秒数、元/可用秒、每分钟成片与返工率。

    python tools/cost_report.py --vault <vault> --episode ep0001
    python tools/cost_report.py --vault <vault> --episode ep0001 --json

只读账本与 episode JSON，不生成、不花钱。单价来自 settings.costPrices
（留空用 darkroom/cost.py 内置默认价）。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from darkroom.config import Config  # noqa: E402
from darkroom.cost import format_report  # noqa: E402
from darkroom.pipeline import EpisodeService  # noqa: E402
from darkroom.store import Library  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="单集成本报告（只读，不生成）")
    parser.add_argument("--vault", required=True, help="vault 目录")
    parser.add_argument("--episode", required=True, help="剧集 ID，例如 ep0001")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(argv)
    config = Config(Path(args.vault))
    service = EpisodeService(config, Library(config))
    try:
        report = service.cost_report(args.episode)
    except KeyError as exc:
        print(f"[未找到剧集] {exc}")
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_report(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())

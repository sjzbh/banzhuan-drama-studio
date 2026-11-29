"""P5 headless entry point: audit/deliver without the UI.

Examples:
  python -m darkroom.headless --vault <vault> --episode ep0001 --mode preflight
  python -m darkroom.headless --vault <vault> --episode ep0001 --mode delivery --deliver
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .bible import CharacterBibleService
from .config import Config
from .pipeline import EpisodeService
from .quality import DeliveryService, QualityGateService
from .registry import Registry
from .store import Library
from .style_bible import StyleBibleService


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="工坊 headless：质量门禁/交付，无 UI")
    parser.add_argument("--vault", required=True, help="vault 目录")
    parser.add_argument("--episode", required=True, help="剧集 ID，例如 ep0001")
    parser.add_argument("--mode", choices=["preflight", "delivery"], default="preflight")
    parser.add_argument("--deliver", action="store_true", help="门禁通过后生成交付包")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(argv)

    config = Config(Path(args.vault))
    library = Library(config)
    bibles = CharacterBibleService(config, library)
    style = StyleBibleService(config)
    episodes = EpisodeService(config, library, bibles=bibles, style_bible=style)
    registry = Registry(config)
    quality = QualityGateService(config, library, episodes, registry, style)
    report = quality.audit(args.episode, mode=args.mode)
    result = {"report": report}
    code = 0 if report["ready"] else 2
    if args.deliver:
        if not report["ready"]:
            result["delivery"] = {"error": "quality gate failed"}
        else:
            try:
                result["delivery"] = DeliveryService(config, quality, episodes).build(args.episode)
            except Exception as exc:
                result["delivery"] = {"error": str(exc)}
                code = 2
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"{args.episode} [{args.mode}] ready={report['ready']} errors={report['errors']} warnings={report['warnings']}")
        for issue in report["issues"]:
            print(f"- {issue['level']}: [{issue['code']}] {issue['message']}")
        if args.deliver:
            delivery = result.get("delivery") or {}
            if delivery.get("zip"):
                print(f"delivery: {delivery['zip']}")
            else:
                print(f"delivery: {delivery.get('error') or 'not built'}")
    return code


if __name__ == "__main__":
    sys.exit(main())

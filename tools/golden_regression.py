"""黄金集离线回归 CLI：固定夹具 → 质量门/身份/可用窗口/成本指标。

    python3 tools/golden_regression.py
    python3 tools/golden_regression.py --json
    python3 tools/golden_regression.py --golden tests/golden --expected tests/golden/expected.json

只读仓库里的黄金数据（内部复制到临时目录再跑真实服务），不调用付费 API，
不依赖 ffmpeg / OpenCV / 视觉模型。退出码：0 通过，1 有指标回归，2 运行或读取失败。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from darkroom.golden import (  # noqa: E402
    DEFAULT_GOLDEN_DIR,
    compare_report,
    format_report,
    load_json,
    run_regression,
)


def _parse(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="离线黄金集回归（零付费 API）")
    parser.add_argument(
        "--golden",
        default=str(DEFAULT_GOLDEN_DIR),
        help="黄金集目录（含 fixture/、expected.json 与输入 JSON）",
    )
    parser.add_argument("--expected", default="", help="期望指标文件；默认 <golden>/expected.json")
    parser.add_argument("--json", action="store_true", help="stdout 只输出稳定 JSON 报告")
    parser.add_argument("--no-check", action="store_true", help="只打印报告，不与期望文件比对")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse(argv)
    golden = Path(args.golden).resolve()
    try:
        report = run_regression(golden)
    except Exception as exc:  # noqa: BLE001 - CLI 给出可读失败原因
        print(f"[黄金集回归] 运行失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(format_report(report))

    if args.no_check:
        return 0

    expected_path = Path(args.expected).resolve() if args.expected else golden / "expected.json"
    try:
        expected = load_json(expected_path)
    except Exception as exc:  # noqa: BLE001
        print(f"[黄金集回归] 无法读取期望文件 {expected_path}：{exc}", file=sys.stderr)
        return 2

    diffs = compare_report(report, expected)
    if diffs:
        print(f"结果：FAIL（{len(diffs)} 项差异）", file=sys.stderr)
        for line in diffs:
            print(f"  - {line}", file=sys.stderr)
        return 1
    if args.json:
        print("结果：PASS（与 expected.json 一致）", file=sys.stderr)
    else:
        print("结果：PASS（与 expected.json 一致）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

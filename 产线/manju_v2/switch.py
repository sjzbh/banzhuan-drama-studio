"""
新旧流程开关。

    python switch.py --show
    python switch.py --set v2_keyframe     # 默认走关键帧新流程
    python switch.py --set v1_linear       # 默认走工坊原流程
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CFG = ROOT / "config.json"


def load() -> dict:
    return json.loads(CFG.read_text(encoding="utf-8"))


def save(cfg: dict):
    CFG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def show():
    cfg = load()
    cur = cfg["flow"]["default"]
    print(f"当前默认流程: {cur}")
    for key, meta in cfg["flow"]["available"].items():
        mark = "  ← 当前" if key == cur else ""
        print(f"  {key:<14} {meta['label']}  ({meta['runner']}){mark}")


def set_flow(name: str):
    cfg = load()
    if name not in cfg["flow"]["available"]:
        raise SystemExit(f"未知流程 {name}，可选: {list(cfg['flow']['available'])}")
    cfg["flow"]["default"] = name
    save(cfg)
    print(f"已切换默认流程 -> {name}")
    show()


def main():
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--show", action="store_true")
    g.add_argument("--set", metavar="FLOW")
    a = ap.parse_args()
    show() if a.show else set_flow(a.set)


if __name__ == "__main__":
    main()

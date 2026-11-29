"""决策日志：把每一次「人选了什么」记下来，供后续校准自动化参数。

为什么先做日志而不是先训练模型：
- 一个项目几十个镜头，样本量根本不够训练；
- 但「同一个人连续几次选了更宽的构图」这种偏好，几条记录就能看出来；
- 先把决策记全，之后无论做阈值校准还是训练排序器，都有数据可用。

存储：`<vault>/decisions.jsonl`，一行一条，追加写。
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from .utils import now_iso


def log_path(config: Any) -> Path:
    return Path(config.vault_dir) / "decisions.jsonl"


def log_decision(config: Any, entry: dict[str, Any]) -> None:
    """追加一条决策记录；写失败不影响主流程。"""
    payload = {"at": now_iso()}
    payload.update({key: value for key, value in entry.items() if value is not None})
    try:
        path = log_path(config)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except OSError:
        pass


def read_decisions(config: Any) -> list[dict[str, Any]]:
    path = log_path(config)
    if not path.exists():
        return []
    entries: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entries.append(json.loads(line))
        except ValueError:
            continue
    return entries


def summarize(config: Any, episode_id: str = "") -> dict[str, Any]:
    """人工选择 vs 自动选择的统计，用来判断自动化离人有多远。"""
    entries = [item for item in read_decisions(config) if not episode_id or item.get("episode") == episode_id]
    picks = [item for item in entries if item.get("kind") == "keyframe_pick"]
    approvals = [item for item in entries if item.get("kind") == "approve"]
    auto = [item for item in picks if item.get("source") == "auto"]
    human = [item for item in picks if item.get("source") == "human"]
    overrides = [item for item in human if item.get("autoPick") and item.get("autoPick") != item.get("chosen")]
    agree = len(human) - len(overrides)
    reasons = Counter(
        str(item.get("note") or "").strip() for item in entries if str(item.get("note") or "").strip()
    )
    return {
        "total": len(entries),
        "autoPicks": len(auto),
        "humanPicks": len(human),
        "humanOverrides": len(overrides),
        "agreementRate": round(agree / len(human), 3) if human else None,
        "approvals": len(approvals),
        "topNotes": reasons.most_common(5),
    }

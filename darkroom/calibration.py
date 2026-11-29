"""评分校准：用「人推翻了自动选片」这件事，反推 composite 该给哪一维加权。

背景（2026-11-28）：自动选片按 等级 → composite 排序，
``composite = 身份×0.5 + 景别×0.2 + 色板×0.3``。
但这三个系数是拍脑袋定的。人每次改选，其实都在告诉我们：
「我选的这张，身份低一点但色板更对」——那就是色板该加权。

数据链路：

1. autopick 把当轮候选的评分报告写进 ``scene["autoPickReport"]``；
2. 人改选时，``set_keyframe`` 找到「自动选中的那张」和「人选的那张」，
   把两边的 identity / sizeFit / palette 记成一条 pair；
3. ``fit()`` 统计每一维 human - auto 的平均差，转成乘法因子（±30%），
   按默认权重归一化后写进 ``scoring_weights.json``。

保守原则：样本 < ``MIN_PAIRS`` 对不动权重。宁可慢，也不让一两票带跑。

存储：

- ``<vault>/scoring_calibration.jsonl``  原始 pair，可追溯、可删
- ``<vault>/scoring_weights.json``       当前权重，人可读可手改；删掉即回默认
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from .utils import now_iso

DEFAULT_WEIGHTS: dict[str, float] = {"identity": 0.5, "sizeFit": 0.2, "palette": 0.3}
DIMENSIONS = tuple(DEFAULT_WEIGHTS)
MIN_PAIRS = 5
# 单维权重相对默认值的浮动上限（±30%），再归一化回 1.0。
MAX_FACTOR = 0.3


def pairs_path(config: Any) -> Path:
    return Path(config.vault_dir) / "scoring_calibration.jsonl"


def weights_path(config: Any) -> Path:
    return Path(config.vault_dir) / "scoring_weights.json"


def _normalize(weights: dict[str, Any]) -> dict[str, float]:
    cleaned: dict[str, float] = {}
    for dim in DIMENSIONS:
        try:
            value = float(weights.get(dim))
        except (TypeError, ValueError):
            value = DEFAULT_WEIGHTS[dim]
        cleaned[dim] = max(0.01, min(2.0, value))
    total = sum(cleaned.values()) or 1.0
    return {dim: round(value / total, 4) for dim, value in cleaned.items()}


def load_weights(config: Any) -> dict[str, float]:
    """当前权重；没有/坏了就回默认。"""
    try:
        raw = json.loads(weights_path(config).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return dict(DEFAULT_WEIGHTS)
    weights = raw.get("weights") if isinstance(raw, dict) else None
    if not isinstance(weights, dict):
        return dict(DEFAULT_WEIGHTS)
    return _normalize(weights)


def read_pairs(config: Any) -> list[dict[str, Any]]:
    path = pairs_path(config)
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    except OSError:
        return []
    return rows


def record_pair(
    config: Any,
    *,
    episode_id: str,
    scene_id: str,
    auto: dict[str, Any],
    human: dict[str, Any],
) -> None:
    """记一对「自动选的 vs 人选的」。失败不影响主流程。"""
    def dims(row: dict[str, Any]) -> dict[str, float]:
        source = row.get("dimensions")
        if not isinstance(source, dict):
            grade = row.get("grade") if isinstance(row.get("grade"), dict) else {}
            source = grade.get("dimensions") if isinstance(grade.get("dimensions"), dict) else row
        result: dict[str, float] = {}
        for dim in DIMENSIONS:
            try:
                result[dim] = float(source.get(dim) or 0.0)
            except (TypeError, ValueError):
                result[dim] = 0.0
        return result

    entry = {
        "at": now_iso(),
        "episode": str(episode_id or ""),
        "sceneId": str(scene_id or ""),
        "autoImageId": str(auto.get("imageId") or ""),
        "humanImageId": str(human.get("imageId") or ""),
        "auto": dims(auto),
        "human": dims(human),
    }
    try:
        path = pairs_path(config)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


def fit(config: Any, *, min_pairs: int = MIN_PAIRS) -> dict[str, Any]:
    """从 pair 里拟合权重。样本不够就明说，不改权重。"""
    pairs = read_pairs(config)
    if len(pairs) < min_pairs:
        return {
            "ok": False,
            "reason": "样本不足",
            "pairs": len(pairs),
            "minPairs": min_pairs,
            "weights": load_weights(config),
        }
    deltas: dict[str, list[float]] = {dim: [] for dim in DIMENSIONS}
    for row in pairs:
        auto = row.get("auto") if isinstance(row.get("auto"), dict) else {}
        human = row.get("human") if isinstance(row.get("human"), dict) else {}
        for dim in DIMENSIONS:
            try:
                delta = float(human.get(dim) or 0.0) - float(auto.get(dim) or 0.0)
            except (TypeError, ValueError):
                continue
            deltas[dim].append(delta)
    weights: dict[str, float] = {}
    factors: dict[str, float] = {}
    means: dict[str, float] = {}
    for dim in DIMENSIONS:
        values = deltas[dim]
        mean = sum(values) / len(values) if values else 0.0
        means[dim] = round(mean, 2)
        # tanh 把「平均差」压到 ±1，再乘上限 → 最多 ±30% 的权重浮动
        factor = 1.0 + MAX_FACTOR * math.tanh(mean / 20.0)
        factors[dim] = round(factor, 3)
        weights[dim] = DEFAULT_WEIGHTS[dim] * factor
    normalized = _normalize(weights)
    try:
        weights_path(config).write_text(
            json.dumps(
                {
                    "weights": normalized,
                    "factors": factors,
                    "meanDelta": means,
                    "pairs": len(pairs),
                    "minPairs": min_pairs,
                    "updated": now_iso(),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    except OSError:
        pass
    return {
        "ok": True,
        "pairs": len(pairs),
        "weights": normalized,
        "factors": factors,
        "meanDelta": means,
    }


def adjusted_composite(row: dict[str, Any], weights: dict[str, float] | None = None) -> float:
    """按当前权重重算一张候选的综合分（rank 用）。"""
    weights = weights or DEFAULT_WEIGHTS
    grade = row.get("grade") or {}
    dims = grade.get("dimensions") if isinstance(grade.get("dimensions"), dict) else {}
    identity = float(dims.get("identity") or 0.0)
    size_fit = float(dims.get("sizeFit") or 0.0)
    palette = float(dims.get("palette") or 0.0)
    return round(
        identity * float(weights.get("identity") or 0)
        + size_fit * float(weights.get("sizeFit") or 0)
        + palette * float(weights.get("palette") or 0),
        1,
    )


def summary(config: Any) -> dict[str, Any]:
    pairs = read_pairs(config)
    weights = load_weights(config)
    return {
        "pairs": len(pairs),
        "minPairs": MIN_PAIRS,
        "weights": weights,
        "defaults": dict(DEFAULT_WEIGHTS),
        "ready": len(pairs) >= MIN_PAIRS,
        "lastPair": pairs[-1] if pairs else None,
    }

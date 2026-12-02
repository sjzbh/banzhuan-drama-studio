"""本地免费抽卡：渲到达标为止。

云端时代的工作流是「生成一条，看行不行」——因为每抽一次都在花钱，所以只能少抽。
本地反过来：废片不花钱，只花时间。于是策略从「省调用」变成「省时间」：

- **达标就停**。32 秒一张，8 张就是 4 分钟；第一条就过的话没必要渲后七条。
- **有总时限**。超时带着目前最好的那条收工，不硬等——批处理时一条卡住会拖垮整集。
- **评分挂了不硬跑**。第一次打分就抛异常，说明打分链路本身有问题，
  继续渲 8 张纯属浪费，直接带着这一张回来并说清原因。

这个模块只做编排，不碰文件、不知道图存在哪；出图和打分都是传进来的函数。
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable

LOG = logging.getLogger("darkroom")

DEFAULT_ROUNDS = 8
DEFAULT_THRESHOLD = 0.85


def run_gate(
    generate: Callable[[int], dict[str, Any]],
    score: Callable[[str], float | None] | None,
    *,
    rounds: int = DEFAULT_ROUNDS,
    threshold: float = DEFAULT_THRESHOLD,
    base_seed: int | None = None,
    max_seconds: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """渲若干条，挑最好的一条。

    ``generate(seed)`` 要返回 ``ImageGenerationService.generate()`` 那种结构
    （至少含 ``images[0]["id"]``）。``score(image_id)`` 返回 0~1 的分，
    越高越好；返回 ``None`` 表示这一张没法评。

    没有打分函数时只渲一条——抽卡没意义，别浪费时间。
    """
    total = 1 if score is None else max(1, int(rounds))
    limit = float(max_seconds) if max_seconds else None
    started = clock()

    candidates: list[dict[str, Any]] = []
    chosen: dict[str, Any] | None = None
    stopped = "rounds"
    errors: list[str] = []

    for index in range(total):
        if limit is not None and index > 0 and (clock() - started) >= limit:
            stopped = "timeout"
            break
        seed = (int(base_seed) + index) if base_seed is not None else None
        try:
            result = generate(seed) if seed is not None else generate(0)
        except Exception as exc:  # noqa: BLE001
            if candidates:
                # 已经有货了就别把整轮作废，带着最好的那条回去
                stopped = "generate-error"
                errors.append(f"{type(exc).__name__}: {exc}")
                LOG.warning("抽卡第 %d 轮出图失败，保留已有候选：%s", index + 1, exc)
                break
            raise

        images = result.get("images") or []
        if not images:
            stopped = "empty"
            errors.append(f"第 {index + 1} 轮没有返回图片")
            continue
        image = images[0]
        image_id = str(image.get("id") or "")
        record = {"imageId": image_id, "seed": seed, "round": index + 1, "score": None}

        if score is None:
            candidates.append(record)
            chosen = record
            stopped = "no-scorer"
            break

        try:
            value = score(image_id)
        except Exception as exc:  # noqa: BLE001
            # 打分链路本身坏了：继续渲没有意义
            errors.append(f"{type(exc).__name__}: {exc}")
            candidates.append(record)
            chosen = record
            stopped = "scorer-error"
            LOG.warning("抽卡打分失败，不再继续渲：%s", exc)
            break

        if value is not None:
            record["score"] = round(float(value), 4)
        candidates.append(record)
        if chosen is None or (record["score"] or -1) > (chosen.get("score") or -1):
            chosen = record
        if record["score"] is not None and record["score"] >= float(threshold):
            stopped = "threshold"
            break

    if chosen is None and candidates:
        chosen = candidates[0]

    return {
        "chosen": chosen,
        "candidates": candidates,
        "rounds": len(candidates),
        "requestedRounds": total,
        "metThreshold": bool(
            chosen
            and chosen.get("score") is not None
            and chosen["score"] >= float(threshold)
        ),
        "stopped": stopped,
        "threshold": float(threshold),
        "elapsedSeconds": round(clock() - started, 1),
        "errors": errors,
    }

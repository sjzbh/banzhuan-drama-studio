"""按评分结果重跑单镜：只动不合格的那一镜，不重拆整拍。

设计原则：
- **默认只重跑 fail**。warn 不自动重跑（要跑加 --include-warn），因为 warn
  大多只是「勉强认对」，重跑一次的成本往往换不回确定性。
- **跨画风的镜头不重跑**。实测跨画风时所有人脸余弦都掉到 0.25 以下，
  这时候重跑是在给一个数据对齐问题交学费；先统一画风/重做参考图。
- 有重跑上限（scene["qualityRetries"]），避免死循环烧钱。
"""

from __future__ import annotations

DEFAULT_PRICE_PER_SECOND = 1.5


def plan_retries(
    rows: list[dict],
    *,
    include_warn: bool = False,
    max_retries: int = 1,
    price_per_second: float = DEFAULT_PRICE_PER_SECOND,
) -> dict:
    """把评分行变成「该重跑谁 / 为什么不重跑谁」。

    ``rows`` 用 ``ShotScorer.score_episode()["rows"]``。纯函数，不碰文件。
    """
    targets: list[dict] = []
    skipped: list[dict] = []
    for row in rows:
        scene_id = str(row.get("sceneId") or "")
        verdict = str(row.get("verdict") or "")
        grade_block = row.get("grade")
        grade = str(grade_block.get("grade") or "") if isinstance(grade_block, dict) else str(grade_block or "")
        identity = (row.get("identity") or {}).get("avg")
        if verdict in {"", "no-material", "unknown"}:
            skipped.append({"sceneId": scene_id, "reason": "没有可评素材"})
            continue
        # 人工确认过的镜头一律不动：人是标准，算法只做参考。
        if row.get("humanApproved") or (isinstance(grade_block, dict) and grade_block.get("approved")):
            skipped.append({"sceneId": scene_id, "reason": "人工已确认，不重跑"})
            continue
        # 有等级就按等级走：A/B 都不用动，C 是「人物勉强」，F 才是真的不能用。
        if grade in {"A", "B"}:
            continue
        if grade == "C" and not include_warn:
            skipped.append({"sceneId": scene_id, "reason": "等级 C（人物勉强），未开 --include-warn"})
            continue
        if not grade and verdict == "ok":
            continue
        # 先判画风：warn 且跨画风时，真正该做的是对齐画风，而不是重跑。
        if row.get("styleHint"):
            skipped.append(
                {
                    "sceneId": scene_id,
                    "reason": "跨画风：所有人脸余弦 < 0.25，先统一画风/重做参考图，重跑无效",
                }
            )
            continue
        if not grade and verdict == "warn" and not include_warn:
            skipped.append({"sceneId": scene_id, "reason": "只是 warn，未开 --include-warn"})
            continue
        retries = int(row.get("retries") or 0)
        if retries >= max_retries:
            skipped.append(
                {"sceneId": scene_id, "reason": f"已重跑 {retries} 次，达到上限 {max_retries}"}
            )
            continue
        seconds = int(row.get("seconds") or 5)
        targets.append(
            {
                "sceneId": scene_id,
                "beatIndex": row.get("beatIndex"),
                "verdict": verdict,
                "grade": grade,
                "identity": identity,
                "palette": (row.get("palette") or {}).get("avg"),
                "seconds": seconds,
                "costYuan": round(seconds * price_per_second, 2),
                "retries": retries,
                "notes": list(row.get("notes") or []),
            }
        )
    return {
        "targets": targets,
        "skipped": skipped,
        "totalSeconds": sum(item["seconds"] for item in targets),
        "estimatedCostYuan": round(sum(item["costYuan"] for item in targets), 2),
    }

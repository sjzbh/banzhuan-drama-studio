"""自动选帧：按「等级 + 综合分」给关键帧候选排序，默认选一张设为首帧。

原则：
- **等级优先**：A 一定排在 B 前面，B 排在 C 前面；综合分只在同级内排序。
  这样「脸 99 分但景别不对」的图不会被选中（它最多是 B）。
- **人工可干预**：只在这一镜还没有首帧时自动选；你手动点过任何一张，
  这里就不再覆盖。想重选就在 UI 里点。
- **跑不动就跳过**：评分要加载人脸模型，内存不够时安静跳过，不阻塞出图。
"""

from __future__ import annotations

from typing import Any

from .staging import staging_from_scene
from .looks import look_text
from .vision import judge as judge_vision

GRADE_ORDER = {"A": 0, "B": 1, "C": 2, "F": 3, "": 4}


def adjusted_score(row: dict[str, Any], weights: dict[str, float] | None = None) -> float:
    """综合分；有校准权重时按权重重算。"""
    if weights:
        try:
            from .calibration import adjusted_composite

            return adjusted_composite(row, weights)
        except Exception:
            pass
    return float((row.get("grade") or {}).get("composite") or 0.0)


def rank_candidates(
    rows: list[dict[str, Any]], weights: dict[str, float] | None = None
) -> list[dict[str, Any]]:
    """按 (等级, 综合分) 排序；同等级内部综合分高的在前。

    ``weights`` 给了就用校准后的权重重新算综合分（calibration.py 拟合出来的
    是「这个人更在意哪一维」，用来在同一等级内部排队）。
    """
    if weights:
        from .calibration import adjusted_composite

        def score(row: dict[str, Any]) -> float:
            return adjusted_composite(row, weights)
    else:
        def score(row: dict[str, Any]) -> float:
            return float((row.get("grade") or {}).get("composite") or 0.0)

    return sorted(
        rows,
        key=lambda row: (
            GRADE_ORDER.get(str((row.get("grade") or {}).get("grade") or ""), 9),
            -score(row),
        ),
    )


def choose_best(
    rows: list[dict[str, Any]], weights: dict[str, float] | None = None
) -> dict[str, Any] | None:
    ranked = rank_candidates(rows, weights)
    return ranked[0] if ranked else None


def auto_select_first_frame(
    service: Any,
    scorer: Any,
    episode: dict[str, Any],
    scene: dict[str, Any],
    palette: list[str],
    *,
    force: bool = False,
    auditor: Any = None,
) -> dict[str, Any] | None:
    """给一镜自动选首帧。返回被选中的候选（没得选就返回 None）。

    排序用等级（A>B>C>F），同一等级内比综合分；如果给了 ``auditor``（视觉审核），
    被它判掉的候选会被跳过——这是唯一能看出「多了一个背对镜头的人」的办法。
    """
    if scene.get("firstFrameImageId") and not force:
        return None
    candidates = [c for c in (scene.get("keyframeCandidates") or []) if c.get("imageId")]
    if not candidates:
        return None
    weights: dict[str, float] | None = None
    try:
        from .calibration import load_weights

        weights = load_weights(getattr(service, "config", None))
    except Exception:
        weights = None
    scorer.refresh_index()
    references = scorer.references_for(episode)
    names = [str(n) for n in scene.get("characters") or []]
    cast_by_name = {
        str(member.get("name")): member
        for member in (episode.get("cast") or [])
        if isinstance(member, dict)
    }
    cast_brief = [
        {
            "name": name,
            "look": str(look_text(cast_by_name.get(name) or {}))[:120],
        }
        for name in names
    ]
    text = str(scene.get("videoPrompt") or scene.get("prompt") or "")
    staging = staging_from_scene(scene, episode)
    rows = []
    for candidate in candidates:
        image_id = str(candidate.get("imageId"))
        row = scorer.score_image(image_id, names, references, palette, text, staging=staging)
        row["imageId"] = image_id
        rows.append(row)
    ranked = rank_candidates(rows, weights)
    chosen = None
    blocked: list[dict[str, Any]] = []
    for row in ranked:
        grade = (row.get("grade") or {}).get("grade") or ""
        if grade == "F" and not force:
            continue
        if auditor is not None:
            path = scorer.image_index().get(row["imageId"])
            try:
                audit = auditor.audit(path, cast_brief) if path else {}
                verdict = judge_vision(audit, names)
            except Exception as exc:
                # 视觉审核不可用时不阻断自动选帧，只留一句说明。
                row["vision"] = {"ok": True, "problems": [], "error": type(exc).__name__}
                chosen = row
                break
            row["vision"] = {
                "ok": verdict["ok"],
                "problems": verdict["problems"],
                "notes": verdict.get("notes") or [],
                "people": [(p.get("who"), p.get("position")) for p in audit.get("people") or []],
            }
            if not verdict["ok"]:
                blocked.append({"imageId": row["imageId"], "problems": verdict["problems"]})
                continue
        chosen = row
        break
    if not chosen:
        return {
            "sceneId": scene.get("id"),
            "imageId": "",
            "blocked": blocked,
            "ranked": [
                {
                    "imageId": row["imageId"],
                    "grade": (row.get("grade") or {}).get("grade"),
                    "problems": (row.get("vision") or {}).get("problems") or [],
                }
                for row in ranked
            ],
        }
    service.set_keyframe(
        str(episode.get("id")), str(scene.get("id")), chosen["imageId"], role="first", source="auto"
    )
    return {
        "sceneId": scene.get("id"),
        "imageId": chosen["imageId"],
        "grade": (chosen.get("grade") or {}).get("grade"),
        "composite": (chosen.get("grade") or {}).get("composite"),
        "vision": chosen.get("vision"),
        "blocked": blocked,
        "ranked": [
            {
                "imageId": row["imageId"],
                "grade": (row.get("grade") or {}).get("grade"),
                "composite": (row.get("grade") or {}).get("composite"),
                "failed": (row.get("grade") or {}).get("failed"),
                "problems": (row.get("vision") or {}).get("problems") or [],
            }
            for row in ranked
        ],
    }

"""离线黄金集回归：固定夹具 → 稳定指标报告。

覆盖五类可量化信号（全部本地只读、零付费 API）：

- 成本：账本花费、生成/可用秒数、元/可用秒、每分钟成片、重抽与返工率；
- 质量门：preflight / delivery 的 ready、errors、各门状态与问题码计数；
- 身份命中：镜头评级（A/B/C/F）、身份可用线、景别与镜头语言是否一致；
- 可用窗口：运动曲线 → 动作起点、有效占比、建议 use 窗口；
- 关键帧：首尾帧一致性分数/结论与画风色板接近度；
- 镜头契约与连续性账本：每镜契约摘要（来源/景别/焦段/运镜/时段/问题码）、
  连续性账本与时段跳/换装/道具/轴线/锚点/首尾帧漂移计数。

夹具目录（默认 ``tests/golden``）包含一个最小 vault、固定 PNG 样本、
``scoring.json / motion.json / keyframes.json`` 等输入与 ``expected.json``。
运行时先把 fixture 复制到临时目录再调用真实服务（质量门体检会写报告、
``EpisodeService.get`` 可能迁移字段），因此不会改动仓库里的黄金数据，
也不依赖 ffmpeg / OpenCV / 视觉模型 / 外网。
"""

from __future__ import annotations

import json
import math
import shutil
import tempfile
from pathlib import Path
from typing import Any

from .config import Config
from .frame_check import compare as compare_frames
from .motion import analyze_curve
from . import shot_contract as shot_contract_layer
from .pipeline import EpisodeService
from .quality import QualityGateService
from .scoring import (
    GRADE_IDENTITY_PASS,
    grade_shot,
    palette_score,
    requested_shot_size,
)
from .store import Library

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_GOLDEN_DIR = ROOT / "tests" / "golden"


def load_json(path: Path | str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _counts(values: Any) -> dict[str, int]:
    result: dict[str, int] = {}
    for value in values:
        key = str(value)
        result[key] = result.get(key, 0) + 1
    return {key: result[key] for key in sorted(result)}


def _cost_metrics(report: dict[str, Any]) -> dict[str, Any]:
    spend = report.get("spend") or {}
    video = report.get("video") or {}
    return {
        "episodeId": str(report.get("episodeId") or ""),
        "events": int(report.get("events") or 0),
        "totals": {key: int(value) for key, value in sorted((report.get("totals") or {}).items())},
        "spendTotalYuan": round(float(spend.get("totalYuan") or 0.0), 4),
        "spendByKind": {
            key: round(float(value), 4)
            for key, value in sorted((spend.get("byKind") or {}).items())
        },
        "generatedSeconds": round(float(report.get("generatedSeconds") or 0.0), 3),
        "usableSeconds": round(float(report.get("usableSeconds") or 0.0), 3),
        "finalSeconds": round(float(report.get("finalSeconds") or 0.0), 3),
        "yuanPerUsableSecond": report.get("yuanPerUsableSecond"),
        "yuanPerMinute": report.get("yuanPerMinute"),
        "usableRatio": report.get("usableRatio"),
        "estimatedEvents": int(report.get("estimatedEvents") or 0),
        "video": {
            "attempts": int(video.get("attempts") or 0),
            "rerolls": int(video.get("rerolls") or 0),
            "reworkRate": video.get("reworkRate", 0.0),
            "plannedClips": int(video.get("plannedClips") or 0),
            "usableClips": int(video.get("usableClips") or 0),
        },
    }


def _quality_metrics(report: dict[str, Any]) -> dict[str, Any]:
    gates = report.get("gates") or []
    issues = report.get("issues") or []
    return {
        "ready": bool(report.get("ready")),
        "errors": int(report.get("errors") or 0),
        "warnings": int(report.get("warnings") or 0),
        "totalSeconds": round(float(report.get("totalSeconds") or 0.0), 3),
        "gateStatuses": {
            str(gate.get("id") or ""): str(gate.get("status") or "")
            for gate in gates
        },
        "issueCounts": _counts(str(issue.get("code") or "") for issue in issues),
    }


def _scoring_metrics(config: dict[str, Any]) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    grades: dict[str, int] = {}
    eligible = 0
    hits = 0
    size_matches = 0
    for shot in config.get("shots") or []:
        shot_id = str(shot.get("id") or "")
        row = shot.get("row") or {}
        expected_size = str(shot.get("expectedSize") or "")
        requested_size = requested_shot_size(shot.get("shotText"))
        grade = grade_shot(row, expected_size)
        presence = row.get("presence") or {}
        expected_people = int(presence.get("expected") or 0)
        identity = (row.get("identity") or {}).get("avg")
        identity_hit: bool | None = None
        if expected_people > 0:
            eligible += 1
            identity_hit = identity is not None and float(identity) >= GRADE_IDENTITY_PASS
            if identity_hit:
                hits += 1
        size_match = requested_size == expected_size
        if size_match:
            size_matches += 1
        grade_name = str(grade.get("grade") or "")
        grades[grade_name] = grades.get(grade_name, 0) + 1
        rows.append(
            {
                "id": shot_id,
                "requestedSize": requested_size,
                "expectedSize": expected_size,
                "sizeMatch": size_match,
                "grade": grade_name,
                "composite": grade.get("composite"),
                "failed": list(grade.get("failed") or []),
                "identityHit": identity_hit,
            }
        )
    return {
        "shots": rows,
        "summary": {
            "count": len(rows),
            "grades": {key: grades[key] for key in sorted(grades)},
            "identityEligible": eligible,
            "identityHits": hits,
            "identityHitRate": round(hits / eligible, 4) if eligible else None,
            "sizeMatches": size_matches,
        },
    }


def _motion_metrics(config: dict[str, Any]) -> dict[str, Any]:
    cases: list[dict[str, Any]] = []
    for case in config.get("cases") or []:
        result = analyze_curve(
            list(case.get("values") or []),
            float(case.get("fps") or 8.0),
            duration=case.get("duration"),
        )
        cases.append(
            {
                "id": str(case.get("id") or ""),
                "ok": bool(result.get("ok")),
                "moving": bool(result.get("moving")),
                "onset": result.get("onset"),
                "end": result.get("end"),
                "activeRatio": result.get("activeRatio"),
                "usableRatio": result.get("usableRatio"),
                "suggestedUse": list(result.get("suggestedUse") or []),
                "lateOnset": bool(result.get("lateOnset")),
                "notes": list(result.get("notes") or []),
            }
        )
    return {"cases": cases}


def _keyframe_metrics(golden: Path, config: dict[str, Any]) -> dict[str, Any]:
    pairs: list[dict[str, Any]] = []
    for pair in config.get("pairs") or []:
        result = compare_frames(golden / str(pair["first"]), golden / str(pair["last"]))
        pairs.append(
            {
                "id": str(pair.get("id") or ""),
                "score": result.get("score"),
                "verdict": result.get("verdict"),
                "layout": result.get("layout"),
                "color": result.get("color"),
                "cells": result.get("cells"),
                "worstCellScore": result.get("worstCellScore"),
                "edges": result.get("edges"),
                "note": result.get("note"),
            }
        )
    palette_rows: list[dict[str, Any]] = []
    for item in config.get("palette") or []:
        score, note = palette_score(golden / str(item["image"]), list(item.get("palette") or []))
        palette_rows.append(
            {
                "id": str(item.get("id") or ""),
                "score": score,
                "note": note,
            }
        )
    return {"pairs": pairs, "palette": palette_rows}


def run_regression(golden_dir: Path | str = DEFAULT_GOLDEN_DIR) -> dict[str, Any]:
    """运行全部离线回归项，返回不含时间戳的稳定报告。"""
    golden = Path(golden_dir).resolve()
    fixture = golden / "fixture"
    cost_cfg = load_json(golden / "costs.json")
    quality_cfg = load_json(golden / "quality.json")
    scoring_cfg = load_json(golden / "scoring.json")
    motion_cfg = load_json(golden / "motion.json")
    keyframe_cfg = load_json(golden / "keyframes.json")

    with tempfile.TemporaryDirectory(prefix="banzhuan-golden-") as tmp:
        vault = Path(tmp) / "fixture"
        shutil.copytree(fixture, vault, ignore=shutil.ignore_patterns(".DS_Store"))
        config = Config(vault)
        library = Library(config)
        episodes = EpisodeService(config, library)

        # 成本报告先跑：质量门会通过 EpisodeService.get 进入 episode，可能补全字段。
        cost_report = episodes.cost_report(str(cost_cfg.get("episodeId") or ""))
        costs = _cost_metrics(cost_report)

        quality_service = QualityGateService(config, library, episodes)
        episode_id = str(quality_cfg.get("episodeId") or cost_cfg.get("episodeId") or "")
        quality: dict[str, Any] = {"episodeId": episode_id}
        for mode in quality_cfg.get("modes") or ["preflight", "delivery"]:
            quality[str(mode)] = _quality_metrics(quality_service.audit(episode_id, str(mode)))

        contract_episode = episodes.get(episode_id)
        contracts = shot_contract_layer.golden_metrics(
            contract_episode, config=config, library=library
        )

    return {
        "schemaVersion": 1,
        "costs": costs,
        "quality": quality,
        "contracts": contracts,
        "scoring": _scoring_metrics(scoring_cfg),
        "motion": _motion_metrics(motion_cfg),
        "keyframes": _keyframe_metrics(golden, keyframe_cfg),
    }


def _is_range(spec: dict[str, Any]) -> bool:
    return bool(spec) and set(spec).issubset({"min", "max"}) and any(
        key in spec for key in ("min", "max")
    )


def compare_report(
    actual: Any,
    expected: Any,
    path: str = "report",
) -> list[str]:
    """按 expected 结构比对 actual：支持 ``{"min","max"}`` 区间与按 id 对齐的列表。

    返回差异描述列表；空列表表示一致。数字用 1e-4 绝对容差。
    """
    diffs: list[str] = []

    def _label(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, sort_keys=True)

    def walk(actual_value: Any, expected_value: Any, where: str) -> None:
        if isinstance(expected_value, dict):
            if _is_range(expected_value):
                if isinstance(actual_value, bool) or not isinstance(actual_value, (int, float)):
                    diffs.append(f"{where}: 期望数值范围，实际 {_label(actual_value)}")
                    return
                low = expected_value.get("min")
                high = expected_value.get("max")
                if low is not None and float(actual_value) < float(low) - 1e-9:
                    diffs.append(
                        f"{where}: 实际 {actual_value} 低于下限 {low}"
                    )
                if high is not None and float(actual_value) > float(high) + 1e-9:
                    diffs.append(
                        f"{where}: 实际 {actual_value} 高于上限 {high}"
                    )
                return
            if not isinstance(actual_value, dict):
                diffs.append(f"{where}: 期望对象，实际 {_label(actual_value)}")
                return
            for key, item in expected_value.items():
                if key not in actual_value:
                    diffs.append(f"{where}.{key}: 缺失（期望 {_label(item)}）")
                else:
                    walk(actual_value[key], item, f"{where}.{key}")
            return
        if isinstance(expected_value, list):
            if not isinstance(actual_value, list):
                diffs.append(f"{where}: 期望列表，实际 {_label(actual_value)}")
                return
            expected_ids = [
                item.get("id") for item in expected_value if isinstance(item, dict) and "id" in item
            ]
            if len(expected_ids) == len(expected_value) and expected_ids:
                actual_items = [
                    item for item in actual_value if isinstance(item, dict) and "id" in item
                ]
                actual_by_id = {item["id"]: item for item in actual_items}
                actual_ids = [item["id"] for item in actual_items]
                if set(actual_ids) != set(expected_ids) or len(actual_ids) != len(expected_ids):
                    diffs.append(
                        f"{where}: id 集合不一致 期望 {_label(expected_ids)} 实际 {_label(actual_ids)}"
                    )
                for item in expected_value:
                    key = item["id"]
                    if key in actual_by_id:
                        walk(actual_by_id[key], item, f"{where}[{key}]")
                return
            if len(actual_value) != len(expected_value):
                diffs.append(
                    f"{where}: 长度不一致 期望 {len(expected_value)} 实际 {len(actual_value)}"
                )
            for index in range(min(len(actual_value), len(expected_value))):
                walk(actual_value[index], expected_value[index], f"{where}[{index}]")
            return
        if isinstance(expected_value, bool):
            if not isinstance(actual_value, bool) or actual_value != expected_value:
                diffs.append(
                    f"{where}: 期望 {_label(expected_value)}，实际 {_label(actual_value)}"
                )
            return
        if expected_value is None:
            if actual_value is not None:
                diffs.append(
                    f"{where}: 期望 null，实际 {_label(actual_value)}"
                )
            return
        if isinstance(expected_value, (int, float)):
            if isinstance(actual_value, bool) or not isinstance(actual_value, (int, float)):
                diffs.append(
                    f"{where}: 期望数值 {expected_value}，实际 {_label(actual_value)}"
                )
                return
            if not math.isclose(
                float(actual_value), float(expected_value), rel_tol=0.0, abs_tol=1e-4
            ):
                diffs.append(
                    f"{where}: 期望 {expected_value}，实际 {actual_value}"
                )
            return
        if actual_value != expected_value:
            diffs.append(
                f"{where}: 期望 {_label(expected_value)}，实际 {_label(actual_value)}"
            )

    walk(actual, expected, path)
    return diffs


def format_report(report: dict[str, Any]) -> str:
    """把回归报告排成终端可读文本（固定顺序，不含时间戳）。"""
    lines: list[str] = ["黄金集离线回归 · 零付费 API / 不依赖 ffmpeg"]
    costs = report.get("costs") or {}
    spend = costs.get("spendByKind") or {}
    spend_text = " / ".join(f"{key} ¥{float(value):.2f}" for key, value in spend.items())
    video = costs.get("video") or {}
    ratio = costs.get("usableRatio")
    lines.append(
        f"[成本] {costs.get('episodeId')}：{costs.get('events', 0)} 次调用，"
        f"估算花费 ¥{float(costs.get('spendTotalYuan') or 0):.2f}"
        + (f"（{spend_text}）" if spend_text else "")
    )
    lines.append(
        f"       生成 {float(costs.get('generatedSeconds') or 0):.2f}s → "
        f"可用 {float(costs.get('usableSeconds') or 0):.2f}s"
        + (f"（利用率 {float(ratio) * 100:.1f}%）" if ratio is not None else "")
        + "；元/可用秒 "
        + (
            f"¥{float(costs['yuanPerUsableSecond']):.2f}"
            if costs.get("yuanPerUsableSecond") is not None
            else "—"
        )
        + "；每分钟成片 "
        + (
            f"¥{float(costs['yuanPerMinute']):.2f}"
            if costs.get("yuanPerMinute") is not None
            else "—"
        )
    )
    lines.append(
        f"       视频尝试 {video.get('attempts', 0)} 次 / 重抽 {video.get('rerolls', 0)} 次 / "
        f"返工率 {float(video.get('reworkRate') or 0) * 100:.1f}%；"
        f"片段 {video.get('usableClips', 0)}/{video.get('plannedClips', 0)}"
    )

    quality = report.get("quality") or {}
    for mode in ("preflight", "delivery"):
        if mode not in quality:
            continue
        item = quality[mode]
        issues = item.get("issueCounts") or {}
        issue_text = ", ".join(f"{key}×{value}" for key, value in issues.items()) or "无"
        lines.append(
            f"[质量门] {mode} ready={item.get('ready')} errors={item.get('errors')} "
            f"warnings={item.get('warnings')} issues={issue_text}"
        )

    contracts = report.get("contracts") or {}
    contract_summary = contracts.get("summary") or {}
    if contract_summary:
        lines.append(
            f"[镜头契约] {contract_summary.get('sceneCount', 0)} 镜：声明 "
            f"{contract_summary.get('declaredContracts', 0)}"
            f"（显式 {contract_summary.get('explicitContracts', 0)} / 生成 {contract_summary.get('generatedContracts', 0)}）"
            f" / 推导 {contract_summary.get('inferredContracts', 0)}；"
            f"错误 {contract_summary.get('errors', 0)} 警告 {contract_summary.get('warnings', 0)}；"
            f"账本 {len(contracts.get('ledger') or [])} 行；"
            f"时段跳 {contract_summary.get('timeJumps', 0)} / 换装 {contract_summary.get('wardrobeChanges', 0)}"
            f" / 道具 {contract_summary.get('propChanges', 0)} / 轴线 {contract_summary.get('axisFlips', 0)}"
            f" / 锚点 {contract_summary.get('anchorDrifts', 0)}"
        )

    scoring = report.get("scoring") or {}
    summary = scoring.get("summary") or {}
    grades = summary.get("grades") or {}
    grade_text = " ".join(f"{key}={value}" for key, value in grades.items()) or "—"
    hit_rate = summary.get("identityHitRate")
    lines.append(
        f"[身份/评级] {summary.get('count', 0)} 镜：{grade_text}；"
        f"身份命中 {summary.get('identityHits', 0)}/{summary.get('identityEligible', 0)}"
        + (f"（{float(hit_rate) * 100:.1f}%）" if hit_rate is not None else "")
        + f"；景别匹配 {summary.get('sizeMatches', 0)}/{summary.get('count', 0)}"
    )

    motion = report.get("motion") or {}
    for case in motion.get("cases") or []:
        onset = case.get("onset")
        lines.append(
            f"[可用窗口] {case.get('id')} moving={case.get('moving')} "
            f"onset={'—' if onset is None else f'{float(onset):.2f}s'} "
            f"usable={float(case.get('usableRatio') or 0) * 100:.1f}% "
            f"late={case.get('lateOnset')} use={case.get('suggestedUse')}"
        )

    keyframes = report.get("keyframes") or {}
    pair_text = "；".join(
        f"{item.get('id')} {item.get('verdict')}({float(item.get('score') or 0):.4f})"
        for item in keyframes.get("pairs") or []
    )
    if pair_text:
        lines.append(f"[关键帧] {pair_text}")
    palette_text = "；".join(
        f"{item.get('id')} {float(item.get('score') or 0):.1f}"
        for item in keyframes.get("palette") or []
    )
    if palette_text:
        lines.append(f"[色板] {palette_text}")
    return "\n".join(lines)

"""原文世界白模（chapter-world）。

与依赖分镜契约的 ``previs.py`` 不同：这里只需要章节原文（可带可选的角色/地点/
道具/节拍结构化资料），就能确定性地推断出白模片场：

- 场景区：集市、长街、魔女协会、工业园与通用室景/场景，按原文与地点资料启用；
- 角色与道具：结构化优先，缺失时从原文关键词与节拍推断；
- 路人运动：8 个以内的临时人偶沿集市/长街/广场步道循环行走，按镜头起始时间
  连续取样并做起始位置避让；
- 机位：按节拍模板生成多镜头、多关键帧相机路径（推、跟、摇、升降、环绕）；
- 输出：Kunpeng Director 工程 ``project.json`` + ``meta.json``（含镜头字幕片段），
  独立写入 ``vault/previs/<episodeId>/world/``，不覆盖分镜白模。

完全确定性，不调用任何模型或外网。
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .previs import (
    ACTION_IDS,
    ASPECT_RATIOS,
    CAST_PALETTE,
    ENGINE_COMMIT,
    ENGINE_LICENSE,
    ENGINE_NAME,
    ENGINE_VERSION,
    GENERATOR,
    MOVING_ACTIONS,
    PROP_COLORS,
    SCHEMA_VERSION,
    SHOT_SCALES,
    _base_state,
    _clamp,
    _hash8,
    _inspect_saved_project,
    _num,
    _round3,
    _safe_id,
    _vec,
    _write_payload_files,
    list_backups,
    normalize_aspect,
    project_digest,
)

MODE = "chapter-world"
WORLD_ADAPTER = "darkroom.previs.world/1"
WORLD_FPS = 24

PASSER_PALETTE = (
    "#7f93a8", "#9a8f7f", "#8f9f8a", "#a08c9b",
    "#8a95a6", "#9c9684", "#7f9a9a", "#a3947f",
)

_FALLBACK_NAMES = {
    "market": "集市",
    "street": "长街",
    "association": "魔女协会",
    "industrial": "北部工业园",
    "generic": "场景",
}


# ---------------------------------------------------------------------------
# 文本 / 基础工具
# ---------------------------------------------------------------------------


def _source_text(episode: dict[str, Any], chapter_text: str = "") -> str:
    explicit = chapter_text if isinstance(chapter_text, str) else ""
    if explicit.strip():
        return explicit
    chapter = episode.get("chapter")
    if isinstance(chapter, str) and chapter.strip():
        return chapter
    parts: list[str] = []
    for beat in episode.get("beats") or []:
        if isinstance(beat, dict):
            text = str(beat.get("sourceText") or "").strip()
            if text:
                parts.append(text)
    return "\n".join(parts)


def world_available(episode: dict[str, Any], chapter_text: str = "") -> bool:
    """有章节原文，或有带内容的节拍，就可以做原文世界白模。"""
    if not isinstance(episode, dict):
        return False
    if _source_text(episode, chapter_text).strip():
        return True
    beats = episode.get("beats")
    if not isinstance(beats, list):
        return False
    for beat in beats:
        if not isinstance(beat, dict):
            continue
        if any(
            str(beat.get(key) or "").strip()
            for key in ("title", "summary", "sourceText")
        ):
            return True
    return False


def _chapter_title(source_text: str, fallback: str) -> str:
    match = re.match(r"\s*(第[0-9一二三四五六七八九十百零两]+章[^\n]{0,30})", source_text or "")
    if match:
        title = match.group(1).strip()
        if title:
            return title
    return fallback


def _clean_caption_text(text: Any) -> str:
    body = str(text or "").replace("\r", "\n")
    body = re.sub(r"\s+", " ", body).strip()
    body = re.sub(
        r"^第[0-9一二三四五六七八九十百零两]+章\s*[^。！？!?…“”\"「」\s]{1,14}",
        "",
        body,
    ).strip()
    return body


def _split_captions(text: Any, count: int, max_len: int = 64) -> list[str]:
    """把一段原文切成 count 段字幕，优先落在句末/逗号，单段不超过 max_len。"""
    if count <= 0:
        return []
    body = _clean_caption_text(text)
    if not body:
        return [""] * count
    if count == 1:
        chunk = body
        return [chunk[:max_len] + ("…" if len(chunk) > max_len else "")]
    n = len(body)
    sentence_end = "。！？!?…"
    closers = "”」』\""
    clause_end = "，；;：:、,"
    chunks: list[str] = []
    pos = 0
    for index in range(count):
        remaining = count - index
        if remaining == 1:
            chunks.append(body[pos:])
            pos = n
            break
        target = pos + max(1, round((n - pos) / remaining))
        max_cut = n - (remaining - 1)
        low = max(pos + 1, target - 16)
        high = min(max_cut, target + 16)

        def best_cut(marks: str, include_closers: bool = False) -> int | None:
            best: tuple[int, int] | None = None
            for idx in range(low - 1, high):
                ch = body[idx]
                hit = ch in marks
                if not hit and include_closers and ch in closers and idx > pos:
                    hit = body[idx - 1] in sentence_end or body[idx - 1] in closers
                if not hit:
                    continue
                end_idx = idx + 1
                dist = abs(end_idx - target)
                if best is None or dist < best[0]:
                    best = (dist, end_idx)
            return best[1] if best else None

        cut = best_cut(sentence_end, include_closers=True)
        if cut is None:
            cut = best_cut(clause_end)
        if cut is None:
            cut = min(high, max(low, target))
        cut = max(pos + 1, min(cut, n - (remaining - 1)))
        chunks.append(body[pos:cut].strip())
        pos = cut
    result: list[str] = []
    for chunk in chunks:
        chunk = chunk.strip()
        if len(chunk) > max_len:
            chunk = chunk[:max_len].rstrip() + "…"
        result.append(chunk)
    return result


def _el(
    element_id: str,
    kind: str,
    name: str,
    x: float,
    y: float,
    z: float,
    sx: float,
    sy: float,
    sz: float,
    color: str,
    *,
    ry: float = 0.0,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    element: dict[str, Any] = {
        "id": element_id,
        "kind": kind,
        "name": name,
        "position": _vec(x, y, z),
        "rotationDeg": _vec(0.0, ry, 0.0),
        "scale": _vec(sx, sy, sz),
        "color": color,
        "visible": True,
        "groupId": None,
    }
    if extra:
        element.update(extra)
    return element


def _yaw_between(a: tuple[float, float], b: tuple[float, float]) -> float:
    dx = b[0] - a[0]
    dz = b[1] - a[1]
    if abs(dx) < 1e-6 and abs(dz) < 1e-6:
        return 0.0
    return _round3(math.degrees(math.atan2(dx, dz)))


def _focal_from_fov(fov: float, aspect: str) -> float:
    ratio = ASPECT_RATIOS.get(normalize_aspect(aspect), 16 / 9)
    sensor_height = 36.0 / ratio
    try:
        focal = sensor_height / (2.0 * math.tan(math.radians(max(1.0, fov)) / 2.0))
    except (ValueError, ZeroDivisionError):
        focal = 35.0
    return round(_clamp(focal, 8.0, 300.0), 1)


# ---------------------------------------------------------------------------
# 场景区静态布局
# ---------------------------------------------------------------------------


def _layout_market() -> list[dict[str, Any]]:
    return [
        _el("world-market-stall", "box", "木板面包摊", -5.2, 0.45, -4.2, 2.6, 0.9, 1.2, "#a97c50"),
        _el("world-market-awning", "box", "面包摊布棚", -6.3, 2.5, -4.2, 1.2, 0.12, 2.2, "#c9b28b"),
        _el("world-market-sacks", "box", "面粉袋", -6.1, 0.32, -2.4, 1.0, 0.64, 0.8, "#d9cbb0"),
        _el("world-market-crates", "box", "木箱", -6.2, 0.38, -6.0, 1.0, 0.76, 0.8, "#8a6a45"),
        _el("world-market-sign", "wall", "面包摊招牌", -3.7, 2.15, -5.3, 0.12, 0.8, 1.5, "#b0895b"),
        _el("world-market-beast", "box", "拴着的驮兽", -6.3, 0.8, -8.1, 1.7, 1.2, 0.8, "#9c8a72"),
        _el("world-market-grocery", "box", "杂货摊", 5.0, 0.45, -3.0, 2.2, 0.9, 1.1, "#a97c50"),
        _el("world-market-grocery-awning", "box", "杂货摊布棚", 6.2, 2.45, -3.0, 1.2, 0.12, 2.0, "#c9b28b"),
        _el("world-market-crates-right", "box", "木箱堆", 6.3, 0.4, -5.6, 1.2, 0.8, 1.0, "#8a6a45"),
        _el("world-market-board", "wall", "布告牌", 3.6, 1.2, -7.6, 0.12, 1.6, 1.2, "#b5a27e"),
        _el("world-market-gate-left", "box", "集市出口柱", -3.8, 1.8, -9.9, 0.4, 3.6, 0.4, "#7f8ca3"),
        _el("world-market-gate-right", "box", "集市出口柱", 3.8, 1.8, -9.9, 0.4, 3.6, 0.4, "#7f8ca3"),
        _el(
            "world-market-crowd", "crowd", "围观人群", 9.0, 0.0, -9.6, 1.0, 1.0, 1.0, "#8fa3b8",
            extra={"rows": 3, "cols": 4, "spacing": 0.8, "poseId": "stand"},
        ),
    ]


def _layout_street() -> list[dict[str, Any]]:
    elements: list[dict[str, Any]] = []
    left = [(-13.4, 4.8), (-18.6, 5.8), (-23.8, 4.4), (-29.0, 5.2), (-33.6, 4.0)]
    right = [(-13.6, 5.4), (-18.8, 4.6), (-24.0, 5.8), (-29.2, 4.4), (-33.8, 5.0)]
    for idx, (z, height) in enumerate(left, start=1):
        elements.append(
            _el(
                f"world-street-l{idx}", "box", f"长街房屋·左{idx}",
                -6.8, height / 2.0, z, 3.0, height, 3.6, "#8f97a6",
            )
        )
    for idx, (z, height) in enumerate(right, start=1):
        elements.append(
            _el(
                f"world-street-r{idx}", "box", f"长街房屋·右{idx}",
                6.8, height / 2.0, z, 3.0, height, 3.6, "#8f97a6",
            )
        )
    for idx, (x, z) in enumerate(
        [(-4.9, -12.0), (-4.9, -21.6), (-4.9, -31.2), (4.9, -16.8), (4.9, -26.4)],
        start=1,
    ):
        elements.append(
            _el(
                f"world-street-lamp{idx}", "cylinder", "长街路灯",
                x, 1.6, z, 0.16, 3.2, 0.16, "#d9c06a",
            )
        )
    elements.extend(
        [
            _el("world-street-newsstand", "box", "街边报摊", 4.6, 0.55, -21.2, 1.2, 1.1, 0.9, "#9d7b52"),
            _el("world-street-news-awning", "box", "报摊遮阳棚", 5.8, 2.35, -21.2, 1.2, 0.12, 1.8, "#c9b28b"),
            _el("world-street-sign", "wall", "路牌", 4.2, 1.9, -11.8, 0.12, 0.8, 1.4, "#b5a27e"),
            _el("world-street-pillar-left", "box", "广场柱", -3.6, 1.5, -35.8, 0.25, 3.0, 0.25, "#8f97a6"),
            _el("world-street-pillar-right", "box", "广场柱", 3.6, 1.5, -35.8, 0.25, 3.0, 0.25, "#8f97a6"),
        ]
    )
    return elements


def _layout_association() -> list[dict[str, Any]]:
    return [
        _el("world-assoc-tower", "cylinder", "魔女协会塔", 0.0, 4.2, -43.0, 4.2, 8.4, 4.2, "#a7a3b5"),
        _el("world-assoc-porch", "box", "魔女协会门廊", 0.0, 1.7, -40.2, 3.6, 3.4, 0.5, "#8d89a3"),
        _el("world-assoc-ring", "cylinder", "协会铜环", -4.8, 3.4, -42.0, 2.2, 0.35, 2.2, "#c9a227"),
        _el("world-assoc-steps", "box", "协会台阶", 0.0, 0.15, -38.4, 4.6, 0.3, 1.2, "#b9b2a3"),
    ]


def _layout_industrial() -> list[dict[str, Any]]:
    return [
        _el("world-ind-furnace", "cylinder", "炼金高炉", -17.0, 3.1, -30.0, 3.4, 6.2, 3.4, "#b08d57"),
        _el("world-ind-tower-east", "cylinder", "抽取塔·东", -11.6, 2.7, -35.2, 2.2, 5.4, 2.2, "#9aa0ad"),
        _el("world-ind-tower-west", "cylinder", "抽取塔·西", -22.0, 2.9, -36.0, 2.4, 5.8, 2.4, "#9aa0ad"),
        _el("world-ind-factory", "box", "工业园厂房", -16.0, 1.4, -24.8, 5.0, 2.8, 3.0, "#7f8896"),
        _el("world-ind-glow", "sphere", "彩色辉光", -16.2, 6.9, -30.6, 3.2, 1.0, 3.2, "#78d9d0"),
    ]


def _layout_generic() -> list[dict[str, Any]]:
    return [
        _el("world-generic-backdrop", "wall", "场景背景墙", 14.0, 1.4, -8.5, 5.0, 2.8, 0.12, "#7f8ca3"),
        _el("world-generic-left", "wall", "场景左墙", 11.6, 1.2, -5.0, 0.12, 2.4, 4.0, "#8b95a3"),
        _el("world-generic-right", "wall", "场景右墙", 16.4, 1.2, -5.0, 0.12, 2.4, 4.0, "#8b95a3"),
        _el("world-generic-table", "box", "场景桌子", 14.0, 0.375, -3.2, 1.8, 0.75, 0.9, "#a88b64"),
        _el("world-generic-door", "wall", "场景门", 15.6, 1.1, -8.35, 1.0, 2.2, 0.16, "#8fa3bf"),
        _el("world-generic-crate", "box", "场景木箱", 11.8, 0.4, -7.8, 0.7, 0.8, 0.6, "#8a6a45"),
    ]


_ZONE_LAYOUTS = {
    "market": _layout_market,
    "street": _layout_street,
    "association": _layout_association,
    "industrial": _layout_industrial,
    "generic": _layout_generic,
}

_ZONE_ORDER = ("market", "street", "association", "industrial", "generic")

_ZONE_CAST_SPOTS: dict[str, list[tuple[float, float]]] = {
    "market": [
        (-2.4, -3.9), (-3.25, -4.65), (-1.3, -2.8), (-4.1, -3.1),
        (1.2, -4.8), (-4.4, -6.8),
    ],
    "street": [
        (-0.9, -10.2), (3.8, -20.6), (-4.1, -19.8), (4.2, -14.4),
        (4.2, -18.4), (-1.2, -14.4),
    ],
    "association": [
        (0.0, -36.8), (1.4, -37.6), (-1.4, -37.6), (2.6, -38.0),
        (3.4, -37.4), (-2.6, -38.0),
    ],
    "industrial": [
        (-10.5, -25.5), (-9.6, -26.4), (-11.4, -24.8), (-10.6, -27.0),
        (-12.6, -26.2), (-8.6, -25.2),
    ],
    "generic": [
        (13.0, -5.0), (14.4, -5.4), (12.0, -4.6), (15.6, -4.8),
        (13.2, -7.4), (14.8, -7.6),
    ],
}


# ---------------------------------------------------------------------------
# 路人
# ---------------------------------------------------------------------------

_LANES: dict[str, dict[str, Any]] = {
    "lane-a": {
        "id": "lane-a", "label": "长街左道·北行", "axis": "z",
        "x": -3.2, "z0": -11.5, "z1": -34.5, "zone": "street",
    },
    "lane-c": {
        "id": "lane-c", "label": "长街左道·南行", "axis": "z",
        "x": -2.1, "z0": -34.5, "z1": -11.5, "zone": "street",
    },
    "market-1": {
        "id": "market-1", "label": "集市横道·东行", "axis": "x",
        "z": -8.6, "x0": -2.4, "x1": 2.4, "zone": "market",
    },
    "market-2": {
        "id": "market-2", "label": "集市横道·西行", "axis": "x",
        "z": -7.7, "x0": 2.4, "x1": -2.4, "zone": "market",
    },
    "generic-1": {
        "id": "generic-1", "label": "广场步道·东行", "axis": "x",
        "z": -6.0, "x0": 10.5, "x1": 17.5, "zone": "generic",
    },
    "generic-2": {
        "id": "generic-2", "label": "广场步道·西行", "axis": "x",
        "z": -6.9, "x0": 17.5, "x1": 10.5, "zone": "generic",
    },
}

_PASSER_TEMPLATES: tuple[dict[str, Any], ...] = (
    {"lane": "lane-a", "name": "挑担商贩", "phase": 3.0, "speed": 1.05, "heightM": 1.72},
    {"lane": "lane-a", "name": "扛包伙计", "phase": 16.8, "speed": 1.15, "heightM": 1.75},
    {"lane": "lane-c", "name": "赶集妇人", "phase": 5.0, "speed": 1.25, "heightM": 1.62},
    {"lane": "lane-c", "name": "慢行老妇", "phase": 17.5, "speed": 1.25, "heightM": 1.52},
    {"lane": "market-1", "name": "集市行人甲", "phase": 3.6, "speed": 0.85, "heightM": 1.68},
    {"lane": "market-1", "name": "集市行人乙", "phase": 0.2, "speed": 0.85, "heightM": 1.66},
    {"lane": "market-2", "name": "集市少年", "phase": 0.4, "speed": 0.90, "heightM": 1.58},
    {"lane": "market-2", "name": "集市旅人", "phase": 2.4, "speed": 0.90, "heightM": 1.70},
    {"lane": "generic-1", "name": "广场行人甲", "phase": 0.4, "speed": 0.70, "heightM": 1.70},
    {"lane": "generic-1", "name": "广场行人乙", "phase": 3.9, "speed": 0.70, "heightM": 1.62},
    {"lane": "generic-2", "name": "广场行人丙", "phase": 0.6, "speed": 0.65, "heightM": 1.74},
    {"lane": "generic-2", "name": "广场行人丁", "phase": 4.1, "speed": 0.65, "heightM": 1.55},
)


def _lane_length(lane: dict[str, Any]) -> float:
    if lane["axis"] == "z":
        return abs(float(lane["z1"]) - float(lane["z0"]))
    return abs(float(lane["x1"]) - float(lane["x0"]))


def _lane_pos(lane: dict[str, Any], u: float) -> tuple[float, float]:
    if lane["axis"] == "z":
        z0, z1 = float(lane["z0"]), float(lane["z1"])
        sign = 1.0 if z1 >= z0 else -1.0
        return (float(lane["x"]), z0 + sign * u)
    x0, x1 = float(lane["x0"]), float(lane["x1"])
    sign = 1.0 if x1 >= x0 else -1.0
    return (x0 + sign * u, float(lane["z"]))


# ---------------------------------------------------------------------------
# 摄像机模板
# ---------------------------------------------------------------------------

_CAMERA_SPECS: dict[str, dict[str, Any]] = {
    "establish": {
        "size": "大远景", "contract": "push_in", "engine": "push", "fov": 52,
        "poses": [
            (0.0, (0.8, 4.6, 4.0), (-2.6, 1.0, -5.0)),
            (1.0, (0.2, 2.9, 1.6), (-2.4, 1.1, -4.6)),
        ],
    },
    "dialogue": {
        "size": "中景", "contract": "push_in", "engine": "push", "fov": 38,
        "poses": [
            (0.0, (0.6, 1.55, -1.4), (-2.8, 1.15, -4.1)),
            (1.0, (-0.2, 1.45, -2.5), (-3.0, 1.15, -4.25)),
        ],
    },
    "leave": {
        "size": "中全景", "contract": "track", "engine": "follow", "fov": 42,
        "poses": [
            (0.0, (-0.9, 1.8, 1.4), (-1.8, 1.2, -5.0)),
            (1.0, (-0.7, 1.7, -5.2), (-1.2, 1.2, -9.8)),
        ],
    },
    "roam": {
        "size": "全景", "contract": "track", "engine": "steadicam", "fov": 44,
        "poses": [
            (0.0, (2.6, 1.7, -8.8), (-0.9, 1.2, -12.6)),
            (0.5, (0.1, 1.85, -11.5), (-0.9, 1.25, -15.4)),
            (1.0, (-1.2, 1.6, -13.5), (-0.9, 1.25, -17.2)),
        ],
    },
    "mech": {
        "size": "全景", "contract": "track", "engine": "tracking", "fov": 44,
        "poses": [
            (0.0, (2.9, 1.75, -13.6), (0.4, 1.5, -14.6)),
            (1.0, (2.9, 1.75, -19.2), (0.4, 1.5, -20.8)),
        ],
    },
    "panel": {
        "size": "近景", "contract": "push_in", "engine": "push", "fov": 32,
        "poses": [
            (0.0, (0.9, 1.55, -15.6), (-2.9, 1.45, -18.35)),
            (1.0, (0.2, 1.5, -16.4), (-2.9, 1.45, -18.4)),
        ],
    },
    "news": {
        "size": "中近景", "contract": "push_in", "engine": "push", "fov": 36,
        "poses": [
            (0.0, (1.0, 1.55, -17.9), (3.1, 1.3, -20.5)),
            (1.0, (1.7, 1.5, -18.9), (3.1, 1.3, -20.5)),
        ],
    },
    "walk": {
        "size": "中全景", "contract": "track", "engine": "tracking", "fov": 42,
        "poses": [
            (0.0, (3.6, 1.7, -19.0), (1.4, 1.25, -22.6)),
            (1.0, (3.2, 1.7, -27.0), (0.4, 1.25, -29.8)),
        ],
    },
    "approach": {
        "size": "全景", "contract": "tilt_up", "engine": "crane-up", "fov": 46,
        "poses": [
            (0.0, (-1.4, 1.5, -27.2), (-0.2, 1.4, -32.0)),
            (1.0, (-1.0, 3.4, -29.2), (-0.3, 2.2, -40.0)),
        ],
    },
    "final": {
        "size": "远景", "contract": "orbit", "engine": "orbit", "fov": 42,
        "poses": [
            (0.0, (2.8, 1.75, -31.7), (-0.4, 1.5, -37.2)),
            (0.5, (0.2, 2.1, -30.5), (-0.4, 2.4, -41.0)),
            (1.0, (-1.2, 1.9, -31.9), (-0.3, 2.8, -42.0)),
        ],
    },
    "wide_generic": {
        "size": "全景", "contract": "push_in", "engine": "push", "fov": 48,
        "poses": [
            (0.0, (13.2, 2.2, -0.4), (13.4, 1.1, -5.2)),
            (1.0, (13.6, 1.8, -1.8), (13.5, 1.2, -5.2)),
        ],
    },
    "medium_generic": {
        "size": "中景", "contract": "push_in", "engine": "push", "fov": 38,
        "poses": [
            (0.0, (14.9, 1.6, -2.6), (14.0, 1.15, -5.0)),
            (1.0, (14.4, 1.55, -3.4), (14.0, 1.25, -5.0)),
        ],
    },
    "wide_assoc": {
        "size": "远景", "contract": "push_in", "engine": "push", "fov": 50,
        "poses": [
            (0.0, (1.6, 2.0, -34.6), (0.0, 3.0, -41.0)),
            (1.0, (0.4, 1.9, -36.0), (0.0, 3.4, -41.4)),
        ],
    },
    "medium_assoc": {
        "size": "中景", "contract": "push_in", "engine": "push", "fov": 38,
        "poses": [
            (0.0, (2.0, 1.6, -35.2), (0.0, 1.25, -36.8)),
            (1.0, (1.2, 1.55, -36.2), (0.0, 1.3, -36.8)),
        ],
    },
    "wide_ind": {
        "size": "全景", "contract": "pan_right", "engine": "pan-right", "fov": 46,
        "poses": [
            (0.0, (-6.5, 2.4, -21.0), (-16.5, 3.0, -30.0)),
            (1.0, (-8.5, 2.6, -23.5), (-16.5, 3.2, -30.0)),
        ],
    },
    "medium_ind": {
        "size": "中景", "contract": "push_in", "engine": "push", "fov": 42,
        "poses": [
            (0.0, (-7.4, 1.75, -22.6), (-10.5, 1.3, -25.5)),
            (1.0, (-8.2, 1.65, -23.6), (-10.5, 1.3, -25.5)),
        ],
    },
}

_TEMPLATE_LABELS = {
    "establish": "集市建立镜头",
    "dialogue": "摊前对话",
    "leave": "离开集市",
    "roam": "长街行走",
    "mech": "步行机走过",
    "panel": "召唤显示面板",
    "news": "报童卖报",
    "walk": "读报前行",
    "approach": "走向协会",
    "final": "协会远景",
    "wide_generic": "场景全景",
    "medium_generic": "场景中景",
    "wide_assoc": "协会远景",
    "medium_assoc": "协会中景",
    "wide_ind": "工业园全景",
    "medium_ind": "工业园中景",
}


# ---------------------------------------------------------------------------
# 推断：区域 / 角色 / 道具 / 节拍
# ---------------------------------------------------------------------------


def _classify_location(text: str) -> str:
    name = str(text or "").strip()
    if not name:
        return "generic"
    if re.search(r"集市|市场|摊位|面包摊|摊贩", name):
        return "market"
    if re.search(r"魔女协会|协会塔|高塔|协会", name):
        return "association"
    if re.search(r"工业园|高炉|抽取塔|厂房|地脉", name):
        return "industrial"
    if re.search(r"长街|主街|大街|街道|街头|石板路|大道|巷|道路", name):
        return "street"
    if re.search(r"房间|屋内|室内|酒馆|旅店|客厅|卧室|店铺|店里|森林|树林|林地", name):
        return "generic"
    if re.search(r"集市|市场|摊位|面包摊", name):
        return "market"
    if re.search(r"魔女协会|协会塔|高塔", name):
        return "association"
    if re.search(r"工业园|炼金高炉|抽取塔|地脉|高炉", name):
        return "industrial"
    if re.search(r"长街|街道|街头|石板路|道路|大街", name):
        return "street"
    return "generic"


def _classify_text_zone(text: str, available: set[str] | None = None) -> str:
    body = str(text or "")
    candidates = [
        ("association", r"魔女协会|协会塔|高塔"),
        ("industrial", r"工业园|炼金高炉|抽取塔|地脉|高炉"),
        ("market", r"集市|市场|摊位|面包摊|摊贩"),
        ("street", r"长街|主街|大街|街道|街头|石板路|道路"),
        ("generic", r"房间|屋内|室内|酒馆|旅店|客厅|卧室|店铺|森林|树林|林地"),
    ]
    best: tuple[int, int, str] | None = None
    for order, (key, pattern) in enumerate(candidates):
        if available is not None and key not in available:
            continue
        match = re.search(pattern, body)
        if match and (best is None or (match.start(), order) < (best[0], best[1])):
            best = (match.start(), order, key)
    if best is not None:
        return best[2]
    if available:
        if "street" in available:
            return "street"
        return next(iter(available))
    return "generic"


def _detect_zones(
    episode: dict[str, Any],
    source_text: str,
    beat_locations: list[str],
) -> list[dict[str, Any]]:
    names: dict[str, str] = {}
    present: set[str] = set()

    def register(name: str) -> None:
        clean = str(name or "").strip()
        if not clean:
            return
        kind = _classify_location(clean)
        present.add(kind)
        names.setdefault(kind, clean)

    for item in episode.get("locations") or []:
        if isinstance(item, dict):
            register(str(item.get("name") or ""))
        elif isinstance(item, str):
            register(item)
    for loc in beat_locations:
        register(loc)

    text = source_text or ""
    if re.search(r"集市|市场|摊位|面包摊|摊贩", text):
        present.add("market")
    if re.search(r"魔女协会|协会塔|高塔", text):
        present.add("association")
    if re.search(r"工业园|炼金高炉|抽取塔|地脉|高炉", text):
        present.add("industrial")
    if re.search(r"长街|街道|街头|石板路|道路|大街", text):
        present.add("street")
    if not present:
        present.add("generic")

    zones: list[dict[str, Any]] = []
    for kind in _ZONE_ORDER:
        if kind not in present:
            continue
        zones.append(
            {
                "key": kind,
                "name": names.get(kind) or _FALLBACK_NAMES.get(kind, kind),
                "elements": _ZONE_LAYOUTS[kind](),
            }
        )
    return zones


def _infer_height(name: str, item: dict[str, Any] | None = None) -> float:
    if isinstance(item, dict):
        raw = item.get("heightM") if item.get("heightM") is not None else item.get("height")
        try:
            height = float(raw)
            if math.isfinite(height) and 1.2 <= height <= 2.1:
                return round(height, 2)
        except (TypeError, ValueError):
            pass
    if re.search(r"报童|男童|女童|孩童|孩子|儿童|童", name):
        return 1.35
    if re.search(r"老妇|老妪|老奶奶", name):
        return 1.52
    if re.search(r"莉娜|少女|魔女|女孩|姑娘", name):
        return 1.58
    if re.search(r"妇人|女人|女子|阿姨|大婶", name):
        return 1.62
    if re.search(r"少年|青年", name):
        return 1.68
    if re.search(r"商贩|摊主|摊贩|大叔|老板|店主|伙计|汉子|男人|男子|旅人", name):
        return 1.74
    return 1.68


def _cast_role(name: str, index: int) -> str:
    if index == 0:
        return "lead"
    if re.search(r"商贩|摊主|摊贩|老板|店主|摊", name):
        return "vendor"
    if re.search(r"报童|卖报|报贩", name):
        return "newsboy"
    return "extra"


_CROWD_NAME_RE = re.compile(r"围观|路人|群众|人群|众人|有人|声音|旁白|画外")


def _infer_cast(
    episode: dict[str, Any],
    beats: list[dict[str, Any]],
    source_text: str,
) -> list[dict[str, Any]]:
    raw_entries: list[tuple[str, dict[str, Any]]] = []
    seen: set[str] = set()

    def add(name: str, item: dict[str, Any] | None = None) -> None:
        clean = str(name or "").strip()
        if not clean or clean in seen:
            return
        seen.add(clean)
        raw_entries.append((clean, item or {}))

    for item in episode.get("cast") or []:
        if isinstance(item, dict):
            add(str(item.get("name") or item.get("characterName") or ""), item)
        elif isinstance(item, str):
            add(item)

    structured = bool(raw_entries)
    if not structured:
        for beat in beats:
            for name in beat.get("characters") or []:
                if name and not _CROWD_NAME_RE.search(name):
                    add(name)
        if not raw_entries:
            for beat in beats:
                for line in beat.get("dialogue") or []:
                    if not isinstance(line, dict):
                        continue
                    speaker = str(line.get("speaker") or "").strip()
                    if speaker and not _CROWD_NAME_RE.search(speaker):
                        add(speaker)
        if not raw_entries:
            for keyword in ("莉娜", "商贩", "摊主", "报童", "老妇", "旅人", "少女", "少年", "妇人", "伙计"):
                if keyword in (source_text or ""):
                    add(keyword)
        if not raw_entries:
            add("主角")
    else:
        for beat in beats:
            for name in beat.get("characters") or []:
                if len(raw_entries) >= 6:
                    break
                if name and not _CROWD_NAME_RE.search(name):
                    add(name)

    cast: list[dict[str, Any]] = []
    for index, (name, item) in enumerate(raw_entries[:8]):
        role = _cast_role(name, index)
        character_id = str(item.get("characterId") or item.get("character_id") or "").strip()
        element_id = f"cast-{_safe_id(character_id or name)}"
        cast.append(
            {
                "name": name,
                "characterId": character_id,
                "role": role,
                "heightM": _infer_height(name, item),
                "color": CAST_PALETTE[index % len(CAST_PALETTE)],
                "elementId": element_id,
            }
        )
    return cast


_PROP_KEYWORDS: tuple[tuple[str, str], ...] = (
    (r"魔导步行机|步行机|机甲", "魔导步行机"),
    (r"显示面板|状态面板|状态栏|光幕", "显示面板"),
    (r"报纸", "报纸"),
    (r"黑面包|面包", "黑面包"),
    (r"铜鹿|铜币|硬币", "铜鹿"),
    (r"信封|信纸", "信"),
    (r"钥匙", "钥匙"),
    (r"长剑|短剑|宝剑|剑", "剑"),
    (r"提灯|油灯|灯笼", "灯"),
    (r"包裹|包袱", "包裹"),
    (r"地图", "地图"),
    (r"怀表", "怀表"),
    (r"药瓶|药水", "药瓶"),
    (r"钱袋|钱包", "钱袋"),
    (r"书|笔记", "书"),
    (r"杯子|茶杯|酒杯", "杯子"),
)


def _prop_kind(name: str) -> str:
    if re.search(r"面包", name):
        return "bread"
    if re.search(r"铜鹿|铜币|硬币|钱袋", name):
        return "coin"
    if re.search(r"面板|状态栏|光幕", name):
        return "panel"
    if re.search(r"报纸", name):
        return "paper"
    if re.search(r"步行机|机甲", name):
        return "mech"
    return "generic"


def _infer_prop_names(
    episode: dict[str, Any],
    beats: list[dict[str, Any]],
    source_text: str,
) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()

    def add(name: str) -> None:
        clean = str(name or "").strip()
        if clean and clean not in seen:
            seen.add(clean)
            names.append(clean)

    for item in episode.get("props") or []:
        if isinstance(item, dict):
            add(str(item.get("name") or ""))
        elif isinstance(item, str):
            add(item)
    for beat in beats:
        for name in beat.get("props") or []:
            add(name)
    if not names:
        for pattern, name in _PROP_KEYWORDS:
            if re.search(pattern, source_text or ""):
                add(name)
    return names


def _prop_element(
    name: str,
    kind: str,
    index: int,
    shelf_index: int,
    zones: set[str],
    used_ids: set[str],
) -> dict[str, Any]:
    def unique_id(base: str) -> str:
        candidate = base
        suffix = 2
        while candidate in used_ids:
            candidate = f"{base}-{suffix}"
            suffix += 1
        used_ids.add(candidate)
        return candidate

    if kind == "bread" and "market" in zones:
        return _el(unique_id("prop-bread"), "box", name, -3.65, 0.98, -3.90, 0.42, 0.24, 0.30, "#4a3423")
    if kind == "coin" and "market" in zones:
        return _el(unique_id("prop-coin"), "box", name, -3.02, 0.98, -3.32, 0.18, 0.06, 0.18, "#d4a017")
    if kind == "panel" and "street" in zones:
        return _el(unique_id("prop-panel"), "wall", name, -4.5, 1.7, -18.5, 0.08, 1.2, 1.8, "#9fe3ea")
    if kind == "paper" and "street" in zones:
        return _el(unique_id("prop-paper"), "wall", name, 2.8, 1.3, -19.75, 0.9, 0.7, 0.06, "#e8e2d0")
    if kind == "mech" and "street" in zones:
        return _el(
            unique_id("prop-mech"), "cylinder", name, 0.8, 1.1, -11.8, 1.3, 2.2, 1.3, "#b08d57",
            ry=180.0,
        )
    x = -2.25 + 0.9 * shelf_index
    return _el(
        unique_id(f"prop-{_hash8(name)}"), "box", name,
        x, 0.3, -6.4, 0.5, 0.6, 0.45, PROP_COLORS[index % len(PROP_COLORS)],
    )


def _beats_from_text(
    source_text: str,
    cast: list[dict[str, Any]],
    prop_names: list[str],
    zones: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    text = str(source_text or "").strip()
    paragraphs = [p.strip() for p in re.split(r"\n+", text) if p.strip()]
    paragraphs = [
        p for p in paragraphs
        if not re.fullmatch(r"第[0-9一二三四五六七八九十百零两]+章.*", p)
    ]
    if not paragraphs:
        paragraphs = [text] if text else []
    zone_keys = {zone["key"] for zone in zones}
    chunks: list[str] = []
    buffer = ""
    for paragraph in paragraphs:
        if len(paragraph) > 260:
            if buffer:
                chunks.append(buffer)
                buffer = ""
            sub = ""
            for sentence in re.split(r"(?<=[。！？!?…])", paragraph):
                if sub and len(sub) + len(sentence) > 240:
                    chunks.append(sub)
                    sub = ""
                sub += sentence
            if sub:
                chunks.append(sub)
        else:
            zone_para = _classify_text_zone(paragraph, zone_keys)
            zone_buffer = _classify_text_zone(buffer, zone_keys) if buffer else ""
            if buffer and (len(buffer) + len(paragraph) > 300 or zone_para != zone_buffer):
                chunks.append(buffer)
                buffer = ""
            buffer += paragraph
    if buffer:
        chunks.append(buffer)
    if len(chunks) > 5:
        step = math.ceil(len(chunks) / 5)
        merged = ["".join(chunks[i:i + step]) for i in range(0, len(chunks), step)]
        chunks = merged[:5]
    if not chunks:
        return []

    cast_names = [item["name"] for item in cast]
    beats: list[dict[str, Any]] = []
    for index, chunk in enumerate(chunks):
        characters = [name for name in cast_names if name and name in chunk]
        props = [name for name in prop_names if name and name in chunk]
        zone_key = _classify_text_zone(chunk, zone_keys)
        location = next((zone["name"] for zone in zones if zone["key"] == zone_key), "")
        title = chunk[:12].strip("“”\"「」『』，。！？!?… \n") or f"第{index + 1}拍"
        beats.append(
            {
                "id": f"b{index + 1}",
                "title": title,
                "summary": chunk[:80],
                "location": location,
                "zone_key": zone_key,
                "characters": characters or ([cast_names[0]] if cast_names else []),
                "props": props,
                "sourceText": chunk,
                "targetDuration": 10.0,
                "modeTags": [],
                "dialogue": [],
            }
        )
    return beats


def _normalize_beats(
    episode: dict[str, Any],
    source_text: str,
    cast: list[dict[str, Any]],
    prop_names: list[str],
    zones: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    warnings: list[str] = []
    raw = episode.get("beats")
    structured: list[dict[str, Any]] = []
    if isinstance(raw, list):
        for index, item in enumerate(raw):
            if not isinstance(item, dict):
                continue
            raw_chars = item.get("characters")
            chars = [str(x).strip() for x in raw_chars if str(x).strip()] if isinstance(raw_chars, list) else []
            raw_props = item.get("props")
            props = [str(x).strip() for x in raw_props if str(x).strip()] if isinstance(raw_props, list) else []
            dialogue = item.get("dialogue") if isinstance(item.get("dialogue"), list) else []
            structured.append(
                {
                    "id": str(item.get("id") or f"b{index + 1}"),
                    "title": str(item.get("title") or "").strip() or f"第{index + 1}拍",
                    "summary": str(item.get("summary") or "").strip(),
                    "location": str(item.get("location") or "").strip(),
                    "characters": chars,
                    "props": props,
                    "sourceText": str(item.get("sourceText") or "").strip(),
                    "targetDuration": _num(item.get("targetDuration"), 10.0),
                    "modeTags": [str(t) for t in (item.get("modeTags") or [])] if isinstance(item.get("modeTags"), list) else [],
                    "dialogue": dialogue,
                    "setting": str(item.get("setting") or "").strip(),
                }
            )
    if not structured:
        structured = _beats_from_text(source_text, cast, prop_names, zones)
    zone_keys = [zone["key"] for zone in zones]
    available = set(zone_keys)
    for beat in structured:
        if beat["targetDuration"] <= 0:
            beat["targetDuration"] = 10.0
        location = beat.get("location") or ""
        kind = _classify_location(location) if location else ""
        if location and kind in available:
            zone_key = kind
        else:
            zone_key = _classify_text_zone(beat.get("sourceText") or beat.get("summary") or "", available)
        beat["zone_key"] = zone_key
        if not beat.get("location"):
            beat["location"] = next(
                (zone["name"] for zone in zones if zone["key"] == zone_key),
                location,
            )
        if not beat.get("characters"):
            beat["characters"] = [item["name"] for item in cast[:1]]
    if not structured:
        raise ValueError("当前集没有可用于原文世界白模的节拍或章节原文")
    return structured, warnings


def _beat_templates(
    beat: dict[str, Any],
    index: int,
    total: int,
    cast: list[dict[str, Any]],
) -> list[str]:
    zone_key = beat["zone_key"]
    char_names = set(beat.get("characters") or [])
    roles_in_beat: set[str] = set()
    for item in cast:
        if item["role"] == "lead" or item["name"] in char_names:
            roles_in_beat.add(item["role"])
    props_used = set(beat.get("props") or [])
    kinds = {_prop_kind(name) for name in props_used}

    if total == 1:
        if zone_key == "market" and "vendor" in roles_in_beat:
            return ["establish", "dialogue"]
        if zone_key == "market":
            return ["establish"]
        if zone_key == "street":
            return ["roam"]
        return [
            {"association": "wide_assoc", "industrial": "wide_ind"}.get(zone_key, "wide_generic"),
            {"association": "medium_assoc", "industrial": "medium_ind"}.get(zone_key, "medium_generic"),
        ]
    if index == 0 and zone_key == "market" and "vendor" in roles_in_beat:
        return ["establish", "dialogue", "leave"]
    if index == total - 1 and zone_key == "street":
        return ["approach", "final"]
    if "mech" in kinds and "panel" in kinds:
        return ["mech", "panel"]
    if "paper" in kinds and "newsboy" in roles_in_beat:
        return ["news", "walk"]
    if zone_key == "street":
        if len(char_names) <= 1:
            return ["roam"]
        return ["roam", "walk"]
    if zone_key == "market":
        if "vendor" in roles_in_beat or len(cast) >= 2:
            return ["establish", "dialogue"]
        return ["establish"]
    if zone_key == "association":
        return ["wide_assoc", "medium_assoc"]
    if zone_key == "industrial":
        return ["wide_ind", "medium_ind"]
    return ["wide_generic", "medium_generic"]


def _template_weights(templates: list[str]) -> list[float]:
    if len(templates) == 1:
        return [1.0]
    if templates == ["establish", "dialogue", "leave"]:
        return [0.25, 0.45, 0.30]
    if templates == ["establish", "dialogue"]:
        return [0.45, 0.55]
    if templates == ["mech", "panel"]:
        return [0.55, 0.45]
    if templates == ["news", "walk"]:
        return [0.47, 0.53]
    if templates == ["approach", "final"]:
        return [0.5, 0.5]
    equal = 1.0 / len(templates)
    return [equal] * len(templates)


def _allocate_durations(weights: list[float], target_seconds: float, warnings: list[str]) -> tuple[list[float], list[float], float]:
    """按权重分配每镜时长，返回 (starts, durations, total)，总长精确等于 target_seconds。"""
    count = len(weights)
    target = max(0.25 * count, _num(target_seconds, 10.0 * count))
    if target > _num(target_seconds, 0.0) + 1e-6 and _num(target_seconds, 0.0) > 0:
        warnings.append(
            f"目标时长 {target_seconds:.1f} 秒不足以容纳 {count} 个镜头，已延长到 {target:.1f} 秒"
        )
    total_weight = sum(weights) or 1.0
    boundaries = [0.0]
    cumulative = 0.0
    for index, weight in enumerate(weights):
        cumulative += weight
        if index == count - 1:
            boundary = _round3(target)
        else:
            boundary = _round3(target * cumulative / total_weight)
        boundary = max(boundary, boundaries[-1] + 0.25)
        boundaries.append(boundary)
    if boundaries[-1] != _round3(target):
        boundaries[-1] = _round3(target)
        # 保证最后一镜也 >=0.25
        if boundaries[-1] < boundaries[-2] + 0.25:
            boundaries[-1] = _round3(boundaries[-2] + 0.25)
    starts = boundaries[:-1]
    durations = [_round3(boundaries[i + 1] - boundaries[i]) for i in range(count)]
    return starts, durations, boundaries[-1]


def _build_homes(
    cast: list[dict[str, Any]],
    beats: list[dict[str, Any]],
    zones: dict[str, dict[str, Any]],
    zone_order: list[str],
) -> dict[str, tuple[float, float]]:
    homes: dict[str, tuple[float, float]] = {}
    for index, item in enumerate(cast):
        name = item["name"]
        role = item["role"]
        home_zone = None
        for beat in beats:
            if name in (beat.get("characters") or []):
                home_zone = beat["zone_key"]
                break
        if role == "vendor" and "market" in zones:
            homes[name] = _ZONE_CAST_SPOTS["market"][1]
            continue
        if role == "newsboy" and "street" in zones:
            homes[name] = _ZONE_CAST_SPOTS["street"][1]
            continue
        if home_zone is None:
            home_zone = zone_order[0] if zone_order else "generic"
        if home_zone not in _ZONE_CAST_SPOTS:
            home_zone = "generic"
        spots = _ZONE_CAST_SPOTS[home_zone]
        homes[name] = spots[index % len(spots)]
    return homes


def infer_world(episode: dict[str, Any], chapter_text: str = "") -> dict[str, Any]:
    """从原文/结构化资料推断世界白模计划（不写文件）。"""
    if not isinstance(episode, dict):
        raise ValueError("episode 必须是对象")
    episode_id = str(episode.get("id") or "").strip() or "episode"
    title = str(episode.get("title") or "").strip() or episode_id
    aspect = normalize_aspect(episode.get("ratio") or episode.get("aspect"), "16:9")
    source_text = _source_text(episode, chapter_text)
    chapter_title = _chapter_title(source_text, title)
    warnings: list[str] = []

    raw_beats = episode.get("beats") if isinstance(episode.get("beats"), list) else []
    beat_locations: list[str] = []
    for item in raw_beats:
        if isinstance(item, dict):
            loc = str(item.get("location") or "").strip()
            if loc:
                beat_locations.append(loc)
    zones = _detect_zones(episode, source_text, beat_locations)
    zone_by_key = {zone["key"]: zone for zone in zones}
    zone_order = [zone["key"] for zone in zones]

    provisional_beats: list[dict[str, Any]] = []
    if isinstance(raw_beats, list):
        for index, item in enumerate(raw_beats):
            if not isinstance(item, dict):
                continue
            provisional_beats.append(
                {
                    "characters": item.get("characters") if isinstance(item.get("characters"), list) else [],
                    "props": item.get("props") if isinstance(item.get("props"), list) else [],
                    "dialogue": item.get("dialogue") if isinstance(item.get("dialogue"), list) else [],
                }
            )
    cast = _infer_cast(episode, provisional_beats, source_text)
    prop_names = _infer_prop_names(
        episode,
        [beat for beat in provisional_beats] if provisional_beats else [],
        source_text,
    )
    beats, beat_warnings = _normalize_beats(episode, source_text, cast, prop_names, zones)
    warnings.extend(beat_warnings)
    # 节拍里出现但全局 props 未列出的道具名补进来。
    for beat in beats:
        for name in beat.get("props") or []:
            if name not in prop_names:
                prop_names.append(name)

    zones_set = set(zone_order)
    props: list[dict[str, Any]] = []
    used_prop_ids: set[str] = set()
    shelf_index = 0
    for index, name in enumerate(prop_names[:12]):
        kind = _prop_kind(name)
        if kind == "generic" or (
            kind in {"bread", "coin"} and "market" not in zones_set
        ) or (
            kind in {"panel", "paper", "mech"} and "street" not in zones_set
        ):
            shelf_idx_for_el = shelf_index
            shelf_index += 1
        else:
            shelf_idx_for_el = 0
        element = _prop_element(name, kind, index, shelf_idx_for_el, zones_set, used_prop_ids)
        beat_ids = {
            beat["id"] for beat in beats
            if name in (beat.get("props") or [])
        }
        props.append(
            {
                "name": name,
                "kind": kind,
                "element": element,
                "beats": beat_ids,
                "visibleAll": not beat_ids,
            }
        )

    cast_names = [item["name"] for item in cast]
    lead = cast[0] if cast else None
    vendor = next((item for item in cast if item["role"] == "vendor"), None)
    newsboy = next((item for item in cast if item["role"] == "newsboy"), None)
    cast_by_name = {item["name"]: item for item in cast}

    target_seconds = _num(episode.get("targetSeconds"), 0.0)
    if target_seconds <= 0:
        target_seconds = sum(beat["targetDuration"] for beat in beats)
    if target_seconds <= 0:
        target_seconds = 10.0 * len(beats)

    # 逐个节拍选模板并分配字幕、时长。
    shot_specs: list[dict[str, Any]] = []
    beat_shots: dict[str, list[dict[str, Any]]] = {}
    weights: list[float] = []
    for beat_index, beat in enumerate(beats):
        templates = _beat_templates(beat, beat_index, len(beats), cast)
        fractions = _template_weights(templates)
        caption_text = beat.get("sourceText") or beat.get("summary") or beat.get("title") or ""
        captions = _split_captions(caption_text, len(templates))
        beat_entries: list[dict[str, Any]] = []
        for t_index, template in enumerate(templates):
            caption = captions[t_index].strip() if t_index < len(captions) else ""
            if not caption:
                caption = beat.get("title") or ""
            spec = {
                "template": template,
                "beat": beat,
                "beat_index": beat_index,
                "zone_key": beat["zone_key"],
                "caption": caption,
            }
            shot_specs.append(spec)
            beat_entries.append(spec)
            weights.append(max(0.05, beat["targetDuration"]) * fractions[t_index])
        beat_shots[beat["id"]] = beat_entries

    starts, durations, total_seconds = _allocate_durations(weights, target_seconds, warnings)
    for index, spec in enumerate(shot_specs):
        spec["shot_id"] = f"shot-{index + 1:02d}"
        spec["start"] = starts[index]
        spec["duration"] = durations[index]
        spec["title"] = f"{spec['beat']['title']} · {_TEMPLATE_LABELS.get(spec['template'], spec['template'])}"

    # 路人：按启用场景挑选固定模板。
    passers: list[dict[str, Any]] = []
    for item in _PASSER_TEMPLATES:
        lane = _LANES.get(item["lane"])
        if not lane or lane["zone"] not in zones_set:
            continue
        index = len(passers)
        element_id = f"passer-{index + 1:02d}"
        lane_pos = _lane_pos(lane, item["phase"] % max(0.05, _lane_length(lane)))
        element = {
            "id": element_id,
            "kind": "mannequin",
            "name": item["name"],
            "position": _vec(lane_pos[0], 0.0, lane_pos[1]),
            "rotationDeg": _vec(0.0, 0.0, 0.0),
            "scale": _vec(1.0, 1.0, 1.0),
            "color": PASSER_PALETTE[index % len(PASSER_PALETTE)],
            "visible": True,
            "groupId": None,
            "poseId": "stand",
            "joints": {},
            "heightM": round(float(item["heightM"]), 2),
            "identitySource": "temporary",
            "performanceProfileId": "neutral",
        }
        passers.append(
            {
                "id": element_id,
                "name": item["name"],
                "lane": lane,
                "phase": float(item["phase"]),
                "speed": float(item["speed"]),
                "heightM": float(item["heightM"]),
                "elementId": element_id,
                "element": element,
            }
        )

    homes = _build_homes(cast, beats, zone_by_key, zone_order)
    beat_summaries: list[dict[str, Any]] = []
    for beat in beats:
        beat_duration = sum(
            durations[shot_specs.index(spec)] for spec in beat_shots.get(beat["id"], [])
        )
        beat_summaries.append(
            {
                "id": beat["id"],
                "title": beat["title"],
                "location": beat.get("location") or "",
                "zone": beat["zone_key"],
                "durationSec": _round3(beat_duration),
                "shotCount": len(beat_shots.get(beat["id"], [])),
            }
        )

    return {
        "available": True,
        "episodeId": episode_id,
        "title": title,
        "chapterTitle": chapter_title,
        "aspect": aspect,
        "targetSeconds": target_seconds,
        "sourceText": source_text,
        "zones": zones,
        "zoneOrder": zone_order,
        "cast": cast,
        "castByName": cast_by_name,
        "leadName": lead["name"] if lead else "",
        "vendorName": vendor["name"] if vendor else "",
        "newsboyName": newsboy["name"] if newsboy else "",
        "props": props,
        "beats": beats,
        "beatSummaries": beat_summaries,
        "shotSpecs": shot_specs,
        "homes": homes,
        "passers": passers,
        "warnings": warnings,
        "totalSeconds": total_seconds,
    }


# ---------------------------------------------------------------------------
# 工程构建
# ---------------------------------------------------------------------------


def _cast_element(item: dict[str, Any]) -> dict[str, Any]:
    element: dict[str, Any] = {
        "id": item["elementId"],
        "kind": "mannequin",
        "name": item["name"],
        "position": _vec(0.0, 0.0, 0.0),
        "rotationDeg": _vec(0.0, 0.0, 0.0),
        "scale": _vec(1.0, 1.0, 1.0),
        "color": item["color"],
        "visible": True,
        "groupId": None,
        "poseId": "stand",
        "joints": {},
        "heightM": round(float(item.get("heightM") or 1.68), 2),
        "identitySource": "workshop" if item.get("characterId") else "temporary",
        "performanceProfileId": "neutral",
    }
    if item.get("characterId"):
        element["characterId"] = item["characterId"]
    return element


def _camera_keyframes(
    shot_id: str,
    duration: float,
    spec: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    for index, (frac, pos, target) in enumerate(spec["poses"]):
        time_sec = _round3(_clamp(float(frac) * duration, 0.0, duration))
        frames.append(
            {
                "id": f"ckf-{shot_id}-{index}",
                "timeSec": time_sec,
                "position": _vec(pos[0], max(0.3, pos[1]), pos[2]),
                "target": _vec(target[0], max(0.2, target[1]), target[2]),
                "fov": round(float(spec["fov"]), 2),
                "rollDeg": 0.0,
                "interpolation": "smooth",
                "source": "template",
            }
        )
    end = frames[-1]
    camera_end = {
        "position": copy.deepcopy(end["position"]),
        "target": copy.deepcopy(end["target"]),
        "fov": end["fov"],
        "rollDeg": 0.0,
    }
    return frames, camera_end


def _build_shot(
    plan: dict[str, Any],
    spec: dict[str, Any],
    *,
    now: int,
    cast_elements: list[dict[str, Any]],
    cast_by_name: dict[str, dict[str, Any]],
    static_elements: list[dict[str, Any]],
    props: list[dict[str, Any]],
    passers: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    shot_id = spec["shot_id"]
    template = spec["template"]
    beat = spec["beat"]
    zone_key = spec["zone_key"]
    duration = float(spec["duration"])
    start = float(spec["start"])
    aspect = plan["aspect"]
    cam = _CAMERA_SPECS[template]
    lead_name = plan["leadName"]
    vendor_name = plan["vendorName"]
    newsboy_name = plan["newsboyName"]
    homes = plan["homes"]
    spots: dict[str, tuple[float, float]] = {name: spot for name, spot in homes.items()}
    faces: dict[str, tuple[float, float]] = {}
    actions: list[dict[str, Any]] = []

    def set_spot(name: str, x: float, z: float) -> None:
        if name and name in spots:
            spots[name] = (float(x), float(z))

    def add_clip(
        element: dict[str, Any],
        action_id: str,
        clip_start: float,
        clip_dur: float,
        *,
        base_xz: tuple[float, float] | None = None,
        from_xz: tuple[float, float] | None = None,
        to_xz: tuple[float, float] | None = None,
        y: float = 0.0,
    ) -> dict[str, Any] | None:
        if action_id not in ACTION_IDS:
            return None
        bx, bz = base_xz if base_xz is not None else (
            float(element["position"]["x"]), float(element["position"]["z"])
        )
        moving = action_id in MOVING_ACTIONS
        if moving and (from_xz is None or to_xz is None):
            from_xz = from_xz or (bx, bz)
            to_xz = to_xz or (bx, bz)
        start_r = _round3(_clamp(clip_start, 0.0, max(0.0, duration - 0.05)))
        dur_r = _clamp(clip_dur, 0.05, max(0.05, duration - start_r))
        if moving and from_xz and to_xz:
            dist = math.hypot(to_xz[0] - from_xz[0], to_xz[1] - from_xz[1])
            if dist > 0.01 and dist / max(dur_r, 0.01) > 5.5:
                dur_r = dist / 5.5
        dur_r = _round3(min(dur_r, max(0.05, duration - start_r)))
        start_r = _round3(min(start_r, max(0.0, duration - dur_r)))
        if start_r + dur_r > duration + 0.01:
            dur_r = _round3(max(0.05, duration - start_r))
            if start_r + dur_r > duration + 0.01:
                start_r = 0.0
                dur_r = _round3(duration)
        fx, fz = from_xz if (moving and from_xz is not None) else (bx, bz)
        tx, tz = to_xz if (moving and to_xz is not None) else (bx, bz)
        clip = {
            "id": f"act-{shot_id}-{element['id']}-{action_id}-{len(actions) + 1}",
            "elementId": element["id"],
            "action": action_id,
            "startSec": start_r,
            "durationSec": dur_r,
            "from": _vec(fx, y, fz),
            "to": _vec(tx, y, tz),
            "templateId": action_id,
            "intensity": 1.0,
            "locked": False,
            "source": "agent",
        }
        actions.append(clip)
        return clip

    lead_el = cast_by_name.get(lead_name)
    vendor_el = cast_by_name.get(vendor_name)
    newsboy_el = cast_by_name.get(newsboy_name)
    other_names = [item["name"] for item in plan["cast"] if item["name"] not in {lead_name, vendor_name, newsboy_name}]
    props_by_kind = {prop["kind"]: prop for prop in props if prop["kind"] != "generic"}

    def partner_name() -> str:
        if vendor_name:
            return vendor_name
        for item in plan["cast"]:
            if item["name"] != lead_name:
                return item["name"]
        return ""

    market_spots = _ZONE_CAST_SPOTS["market"]
    mech_prop = props_by_kind.get("mech") if "mech" in props_by_kind and "street" in plan["zoneOrder"] else None
    mech_visible = bool(
        mech_prop
        and (mech_prop["visibleAll"] or beat["id"] in mech_prop["beats"])
    )

    # ---- 模板：站位 / 动作 ----
    if template == "establish":
        if zone_key == "market":
            set_spot(lead_name, *market_spots[0])
            if vendor_name:
                set_spot(vendor_name, *market_spots[1])
                faces[lead_name] = market_spots[1]
                faces[vendor_name] = market_spots[0]
            else:
                faces[lead_name] = (0.0, -8.0)
        else:
            zone_spots = _ZONE_CAST_SPOTS.get(zone_key, _ZONE_CAST_SPOTS["generic"])
            for idx, item in enumerate(plan["cast"]):
                spot = zone_spots[idx % len(zone_spots)]
                set_spot(item["name"], *spot)
        if lead_el:
            add_clip(lead_el, "idle-breathe", 0.15, min(2.8, duration * 0.5), base_xz=spots.get(lead_name))
        if vendor_el:
            add_clip(vendor_el, "idle-breathe", 0.25, min(2.2, duration * 0.4), base_xz=spots.get(vendor_name))

    elif template == "dialogue":
        set_spot(lead_name, *market_spots[0])
        partner = vendor_name or partner_name()
        if partner:
            set_spot(partner, *market_spots[1])
            faces[lead_name] = spots.get(partner, (0.0, -5.0))
            faces[partner] = spots.get(lead_name, (-2.4, -3.9))
        if lead_el:
            add_clip(lead_el, "speak", 0.1, min(3.2, duration * 0.42), base_xz=spots.get(lead_name))
            if duration >= 2.0:
                add_clip(
                    lead_el, "receive", max(0.2, duration - 1.25), min(1.2, duration * 0.25),
                    base_xz=spots.get(lead_name),
                )
        partner_el = cast_by_name.get(partner) if partner else None
        if partner_el:
            add_clip(partner_el, "shake-head", 0.3, min(0.9, duration * 0.2), base_xz=spots.get(partner))
            add_clip(
                partner_el, "hand-over", max(0.2, duration * 0.78), min(1.2, duration * 0.25),
                base_xz=spots.get(partner),
            )

    elif template == "leave":
        leave_from = market_spots[0]
        leave_to = (-0.9, -10.2)
        set_spot(lead_name, *leave_from)
        faces[lead_name] = leave_to
        if vendor_name:
            set_spot(vendor_name, *market_spots[1])
        if lead_el:
            add_clip(
                lead_el, "walk", 0.0, duration,
                base_xz=leave_from, from_xz=leave_from, to_xz=leave_to,
            )
        if vendor_el:
            add_clip(vendor_el, "idle-breathe", 0.2, min(2.4, duration * 0.5), base_xz=spots.get(vendor_name))

    elif template == "roam":
        roam_from = (-0.9, -10.2)
        roam_to = (-0.9, -18.0)
        set_spot(lead_name, *roam_from)
        faces[lead_name] = roam_to
        if lead_el:
            add_clip(
                lead_el, "walk", 0.0, duration,
                base_xz=roam_from, from_xz=roam_from, to_xz=roam_to,
            )

    elif template == "mech":
        set_spot(lead_name, -1.3, -17.8)
        faces[lead_name] = (0.8, -15.0)
        if lead_el:
            add_clip(lead_el, "look-up", 0.15, min(0.9, duration * 0.25), base_xz=spots.get(lead_name))
            add_clip(lead_el, "look-at", duration * 0.5, min(1.6, duration * 0.35), base_xz=spots.get(lead_name))
        if mech_visible and mech_prop:
            mech_el = mech_prop["element"]
            mech_from = (0.8, -11.8)
            mech_to = (0.8, -11.8 - 1.6 * duration)
            add_clip(
                mech_el, "walk", 0.0, duration,
                base_xz=mech_from, from_xz=mech_from, to_xz=mech_to, y=1.1,
            )

    elif template == "panel":
        set_spot(lead_name, -1.3, -17.8)
        faces[lead_name] = (-4.5, -18.5)
        if lead_el:
            add_clip(lead_el, "look-at", 0.15, min(1.2, duration * 0.3), base_xz=spots.get(lead_name))
            add_clip(lead_el, "raise-hand", duration * 0.35, min(0.8, duration * 0.25), base_xz=spots.get(lead_name))
            add_clip(lead_el, "read", duration * 0.55, min(1.8, duration * 0.35), base_xz=spots.get(lead_name))

    elif template == "news":
        news_lead = (2.2, -20.4)
        news_boy = (3.8, -20.6)
        set_spot(lead_name, *news_lead)
        faces[lead_name] = news_boy
        if newsboy_name:
            set_spot(newsboy_name, *news_boy)
            faces[newsboy_name] = news_lead
        if newsboy_el:
            add_clip(newsboy_el, "speak", 0.1, min(2.4, duration * 0.4), base_xz=spots.get(newsboy_name))
            add_clip(
                newsboy_el, "hand-over", duration * 0.62, min(1.2, duration * 0.2),
                base_xz=spots.get(newsboy_name),
            )
        if lead_el:
            if newsboy_el:
                add_clip(
                    lead_el, "receive", duration * 0.64, min(0.95, duration * 0.16),
                    base_xz=spots.get(lead_name),
                )
            read_start = duration * 0.84
            read_dur = min(1.8, max(0.05, duration - read_start - 0.05))
            add_clip(lead_el, "read", read_start, read_dur, base_xz=spots.get(lead_name))

    elif template == "walk":
        walk_from = (1.6, -21.4)
        walk_to = (0.3, -28.6)
        set_spot(lead_name, *walk_from)
        faces[lead_name] = walk_to
        if newsboy_name:
            set_spot(newsboy_name, 3.8, -20.6)
        if lead_el:
            add_clip(
                lead_el, "walk", 0.0, duration,
                base_xz=walk_from, from_xz=walk_from, to_xz=walk_to,
            )
        if newsboy_el:
            add_clip(newsboy_el, "idle-breathe", 0.2, min(2.0, duration * 0.3), base_xz=spots.get(newsboy_name))

    elif template == "approach":
        approach_from = (0.3, -28.6)
        approach_to = (-0.5, -35.2)
        set_spot(lead_name, *approach_from)
        faces[lead_name] = approach_to
        if lead_el:
            add_clip(
                lead_el, "walk", 0.0, duration,
                base_xz=approach_from, from_xz=approach_from, to_xz=approach_to,
            )

    elif template == "final":
        set_spot(lead_name, -0.5, -35.2)
        faces[lead_name] = (0.0, -43.0)
        if lead_el:
            add_clip(lead_el, "look-up", 0.25, min(0.9, duration * 0.25), base_xz=spots.get(lead_name))
            add_clip(lead_el, "idle-breathe", duration * 0.4, min(2.4, duration * 0.55), base_xz=spots.get(lead_name))

    else:
        # wide_* / medium_*：通用场景、协会、工业园。
        zone_spots = _ZONE_CAST_SPOTS.get(zone_key, _ZONE_CAST_SPOTS["generic"])
        for idx, item in enumerate(plan["cast"]):
            spot = zone_spots[idx % len(zone_spots)]
            set_spot(item["name"], *spot)
        if lead_el:
            faces[lead_name] = (zone_spots[0][0], zone_spots[0][1] - 4.0)
        if template.startswith("wide"):
            if lead_el:
                add_clip(lead_el, "idle-breathe", 0.2, min(2.6, duration * 0.5), base_xz=spots.get(lead_name))
            second = partner_name()
            if second and second in cast_by_name:
                add_clip(
                    cast_by_name[second], "idle-breathe", 0.25, min(2.2, duration * 0.4),
                    base_xz=spots.get(second),
                )
        else:
            has_dialogue = bool(beat.get("dialogue"))
            if lead_el:
                action = "speak" if (has_dialogue and duration > 0.8) else "idle-breathe"
                add_clip(lead_el, action, 0.15, min(2.6, duration * 0.5), base_xz=spots.get(lead_name))
            second = partner_name()
            if second and second in cast_by_name:
                action = "listen" if has_dialogue else "idle-breathe"
                add_clip(
                    cast_by_name[second], action, 0.2, min(2.2, duration * 0.45),
                    base_xz=spots.get(second),
                )

    # ---- 相机关键帧 ----
    camera_keyframes, camera_end = _camera_keyframes(shot_id, duration, cam)
    cam_start = camera_keyframes[0]
    position = camera_keyframes[0]["position"]
    target = camera_keyframes[0]["target"]
    fov = camera_keyframes[0]["fov"]
    focal = _focal_from_fov(float(fov), aspect)

    # ---- 元素状态 ----
    states: dict[str, Any] = {}
    for el in static_elements:
        states[el["id"]] = _base_state(el, True)

    for el in cast_elements:
        name = el["name"]
        x, z = spots.get(name, (0.0, 0.0))
        yaw = 180.0
        if name in faces:
            yaw = _yaw_between((x, z), faces[name])
        states[el["id"]] = {
            "position": _vec(x, 0.0, z),
            "rotationDeg": _vec(0.0, yaw, 0.0),
            "scale": copy.deepcopy(el["scale"]),
            "visible": True,
        }

    visible_props: list[dict[str, Any]] = []
    for prop in props:
        el = prop["element"]
        visible = bool(prop["visibleAll"] or beat["id"] in prop["beats"])
        state = _base_state(el, visible)
        if visible and prop["kind"] == "mech":
            state["position"] = _vec(0.8, 1.1, -11.8)
            state["rotationDeg"] = _vec(0.0, 180.0, 0.0)
        states[el["id"]] = state
        if visible:
            visible_props.append(prop)

    # ---- 路人在镜头起点的站位与行走 ----
    occupied: list[tuple[float, float, float]] = []
    for el in static_elements:
        pos = el["position"]
        occupied.append((float(pos["x"]), float(pos["z"]), 0.6))
    for prop in visible_props:
        pos = prop["element"]["position"]
        occupied.append((float(pos["x"]), float(pos["z"]), 0.55))
    for name in spots:
        x, z = spots[name]
        occupied.append((x, z, 0.55))
    for keyframe in camera_keyframes:
        kp = keyframe["position"]
        occupied.append((float(kp["x"]), float(kp["z"]), 0.7))
    if mech_visible and mech_prop:
        occupied.append((0.8, -11.8, 0.7))
        occupied.append((0.8, -11.8 - 1.6 * duration, 0.7))
        occupied.append((0.8, -11.8 - 0.8 * duration, 0.7))

    placed_passers: list[tuple[float, float, float]] = []
    deltas = (0.0, 0.7, -0.7, 1.4, -1.4, 2.1, -2.1, 2.8, -2.8, 3.5, -3.5, 4.2, -4.2, 4.9, -4.9)
    for passer in passers:
        lane = passer["lane"]
        length = _lane_length(lane)
        if length < 0.6:
            continue
        speed = float(passer["speed"])
        base_u = (float(passer["phase"]) + start * speed) % length
        chosen_u: float | None = None
        chosen_pt: tuple[float, float] | None = None
        span = max(0.05, length - 0.5)

        def clear(pt: tuple[float, float]) -> bool:
            for ox, oz, min_d in occupied:
                if math.hypot(pt[0] - ox, pt[1] - oz) < min_d:
                    return False
            for ox, oz, min_d in placed_passers:
                if math.hypot(pt[0] - ox, pt[1] - oz) < min_d:
                    return False
            return True

        for delta in deltas:
            cand = (base_u + delta) % span
            if length - cand < 0.5:
                continue
            pt = _lane_pos(lane, cand)
            if clear(pt):
                chosen_u = cand
                chosen_pt = pt
                break
        if chosen_pt is None:
            best: tuple[float, float, tuple[float, float]] | None = None
            for delta in deltas:
                cand = (base_u + delta) % span
                if length - cand < 0.5:
                    continue
                pt = _lane_pos(lane, cand)
                clearance = min(
                    [math.hypot(pt[0] - ox, pt[1] - oz) for ox, oz, _ in occupied] or [9.9]
                )
                for ox, oz, _ in placed_passers:
                    clearance = min(clearance, math.hypot(pt[0] - ox, pt[1] - oz))
                if best is None or clearance > best[0]:
                    best = (clearance, cand, pt)
            if best is not None:
                chosen_u = best[1]
                chosen_pt = best[2]
        if chosen_pt is None or chosen_u is None:
            chosen_u = 0.0
            chosen_pt = _lane_pos(lane, 0.0)
        remaining = max(0.0, length - chosen_u)
        travel = min(speed * duration, max(0.0, remaining - 0.05))
        end_pt = _lane_pos(lane, min(length, chosen_u + travel)) if travel > 0 else chosen_pt
        yaw = _yaw_between(chosen_pt, end_pt) if travel >= 0.15 else 0.0
        el = passer["element"]
        state = _base_state(el, True)
        state["position"] = _vec(chosen_pt[0], 0.0, chosen_pt[1])
        state["rotationDeg"] = _vec(0.0, yaw, 0.0)
        states[el["id"]] = state
        placed_passers.append((chosen_pt[0], chosen_pt[1], 0.6))
        if travel >= 0.15:
            add_clip(
                el, "walk", 0.0, min(duration, travel / speed),
                base_xz=chosen_pt, from_xz=chosen_pt, to_xz=end_pt, y=0.0,
            )

    # ---- 镜头汇总 ----
    lead_action = next(
        (clip["action"] for clip in actions if lead_el and clip["elementId"] == lead_el["id"]),
        "",
    )
    shot: dict[str, Any] = {
        "id": shot_id,
        "name": f"{shot_id} · {spec['title']}",
        "position": position,
        "target": target,
        "fov": fov,
        "rollDeg": 0.0,
        "focalLengthMm": focal,
        "shotScale": SHOT_SCALES.get(cam["size"], "medium"),
        "aspect": aspect,
        "createdAt": now,
        "startSec": _round3(start),
        "durationSec": _round3(duration),
        "cameraEnd": camera_end,
        "cameraMove": cam["engine"],
        "cameraKeyframes": camera_keyframes,
        "elementStates": states,
        "actions": actions,
        "notes": f"原文世界模板 {template} · 节拍 {beat['title']} · 场景 {beat.get('location') or zone_key}",
    }
    if lead_el:
        shot["primaryElementId"] = lead_el["id"]

    cast_summary = list(beat.get("characters") or []) or [item["name"] for item in plan["cast"]]
    scene_summary: dict[str, Any] = {
        "sceneId": shot_id,
        "shotId": shot_id,
        "title": spec["title"],
        "beatId": beat["id"],
        "beatTitle": beat["title"],
        "zone": zone_key,
        "zoneName": next(
            (zone["name"] for zone in plan["zones"] if zone["key"] == zone_key),
            beat.get("location") or zone_key,
        ),
        "caption": spec["caption"],
        "startSec": _round3(start),
        "durationSec": _round3(duration),
        "shotSize": cam["size"],
        "cameraAngle": "eye_level",
        "cameraMove": cam["contract"],
        "engineCameraMove": cam["engine"],
        "focalLengthMm": focal,
        "fov": fov,
        "action": lead_action,
        "actionLabel": _TEMPLATE_LABELS.get(template, template),
        "actionMatched": True,
        "cast": cast_summary,
        "contractSource": "chapter-world",
    }
    return shot, scene_summary


def _world_digest(project: dict[str, Any], plan: dict[str, Any]) -> str:
    beats = [
        {
            "id": beat["id"],
            "title": beat["title"],
            "location": beat.get("location") or "",
            "zone": beat["zone_key"],
            "targetDuration": beat.get("targetDuration", 0),
            "characters": list(beat.get("characters") or []),
            "props": list(beat.get("props") or []),
            "sourceText": beat.get("sourceText") or "",
        }
        for beat in plan["beats"]
    ]
    structured = {
        "projectDigest": project_digest(project),
        "sourceHash": hashlib.sha256((plan.get("sourceText") or "").encode("utf-8")).hexdigest(),
        "episodeId": plan["episodeId"],
        "title": plan["title"],
        "aspect": plan["aspect"],
        "targetSeconds": plan["targetSeconds"],
        "cast": [
            {"name": item["name"], "characterId": item.get("characterId") or "", "role": item["role"]}
            for item in plan["cast"]
        ],
        "props": [item["name"] for item in plan["props"]],
        "beats": beats,
    }
    payload = WORLD_ADAPTER + "\n" + json.dumps(
        structured, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def build_world_payload(
    episode: dict[str, Any],
    chapter_text: str = "",
    *,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """把原文/结构化资料构建为 Kunpeng 原文世界工程 project + meta。"""
    if not world_available(episode, chapter_text):
        raise ValueError("当前集没有可用于原文世界白模的章节原文或节拍")
    plan = infer_world(episode, chapter_text)
    now = int(time.time() * 1000) if now_ms is None else int(now_ms)
    cast_elements = [_cast_element(item) for item in plan["cast"]]
    cast_by_name = {el["name"]: el for el in cast_elements}
    static_elements: list[dict[str, Any]] = []
    for zone in plan["zones"]:
        static_elements.extend(zone["elements"])
    prop_elements = [prop["element"] for prop in plan["props"]]
    passer_elements = [passer["element"] for passer in plan["passers"]]
    elements = [*cast_elements, *static_elements, *prop_elements, *passer_elements]

    shots: list[dict[str, Any]] = []
    scene_summaries: list[dict[str, Any]] = []
    for spec in plan["shotSpecs"]:
        shot, scene_summary = _build_shot(
            plan,
            spec,
            now=now,
            cast_elements=cast_elements,
            cast_by_name=cast_by_name,
            static_elements=static_elements,
            props=plan["props"],
            passers=plan["passers"],
        )
        shots.append(shot)
        scene_summaries.append(scene_summary)

    total = _round3(sum(float(shot["durationSec"]) for shot in shots))
    plan_id = "plan-world"
    project: dict[str, Any] = {
        "version": 1,
        "id": f"previs-world-{_safe_id(plan['episodeId'])}",
        "name": f"{plan['title']} · 原文世界白模",
        "aspect": plan["aspect"],
        "elements": elements,
        "plans": [
            {
                "id": plan_id,
                "name": "章节原文世界预演",
                "summary": f"{len(shots)} 镜 · {total:.1f} 秒 · 原文推断场景、路人与机位",
                "createdAt": now,
                "shots": shots,
            }
        ],
        "activePlanId": plan_id,
        "activeShotId": shots[0]["id"] if shots else "",
        "currentFrame": 0,
        "createdAt": now,
        "updatedAt": now,
    }
    digest = _world_digest(project, plan)
    generated_at = (
        datetime.fromtimestamp(now / 1000.0).astimezone().isoformat(timespec="seconds")
        if now_ms is not None
        else datetime.now().astimezone().isoformat(timespec="seconds")
    )
    world_summary: dict[str, Any] = {
        "zones": [{"key": zone["key"], "name": zone["name"]} for zone in plan["zones"]],
        "landmarks": [zone["name"] for zone in plan["zones"]],
        "cast": [item["name"] for item in plan["cast"]],
        "props": [item["name"] for item in plan["props"]],
        "passersby": [
            {
                "id": passer["id"],
                "name": passer["name"],
                "lane": passer["lane"]["label"],
                "speed": passer["speed"],
            }
            for passer in plan["passers"]
        ],
        "passerCount": len(plan["passers"]),
        "beats": plan["beatSummaries"],
        "sceneCount": len(shots),
        "totalSeconds": total,
        "captionCount": sum(1 for item in scene_summaries if item.get("caption")),
        "fps": WORLD_FPS,
    }
    meta: dict[str, Any] = {
        "schemaVersion": SCHEMA_VERSION,
        "generator": GENERATOR,
        "mode": MODE,
        "adapter": WORLD_ADAPTER,
        "engine": {
            "name": ENGINE_NAME,
            "version": ENGINE_VERSION,
            "commit": ENGINE_COMMIT,
            "license": ENGINE_LICENSE,
        },
        "episodeId": plan["episodeId"],
        "title": plan["title"],
        "chapterTitle": plan["chapterTitle"],
        "aspect": plan["aspect"],
        "sourceDigest": digest,
        "generatedAt": generated_at,
        "sceneCount": len(shots),
        "totalSeconds": total,
        "scenes": scene_summaries,
        "warnings": plan["warnings"],
        "world": world_summary,
    }
    return {"project": project, "meta": meta, "plan": plan}


def write_world_project(
    out_dir: str | Path,
    episode: dict[str, Any],
    chapter_text: str = "",
    *,
    force: bool = False,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """构建并落盘原文世界白模；同 digest 不覆盖，覆盖前备份。"""
    payload = build_world_payload(episode, chapter_text, now_ms=now_ms)
    return _write_payload_files(out_dir, payload, force=force, mode=MODE)


def world_state(
    episode: dict[str, Any],
    chapter_text: str,
    out_dir: str | Path,
) -> dict[str, Any]:
    """只读返回原文世界白模状态（不启动 sidecar）。"""
    if not isinstance(episode, dict):
        raise ValueError("episode 必须是对象")
    episode_id = str(episode.get("id") or "").strip() or "episode"
    title = str(episode.get("title") or "").strip() or episode_id
    aspect = normalize_aspect(episode.get("ratio") or episode.get("aspect"), "16:9")
    out_path = Path(out_dir)
    project_path = out_path / "project.json"
    meta_path = out_path / "meta.json"
    backups = list_backups(out_path)
    base: dict[str, Any] = {
        "episodeId": episode_id,
        "title": title,
        "aspect": aspect,
        "mode": MODE,
        "outputDir": str(out_path),
        "projectPath": str(project_path),
        "metaPath": str(meta_path),
        "plannedSceneCount": 0,
        "plannedTotalSeconds": 0.0,
        "backups": len(backups),
        "latestBackup": backups[-1] if backups else "",
        "generatedAt": "",
        "engineVersion": ENGINE_VERSION,
        "generator": GENERATOR,
        "available": False,
        "status": "unavailable",
        "sceneCount": 0,
        "totalSeconds": 0.0,
        "digest": "",
        "currentDigest": "",
        "stale": False,
        "scenes": [],
        "warnings": [],
        "world": {
            "zones": [],
            "landmarks": [],
            "cast": [],
            "props": [],
            "passersby": [],
            "passerCount": 0,
            "beats": [],
            "sceneCount": 0,
            "totalSeconds": 0.0,
            "captionCount": 0,
            "fps": WORLD_FPS,
        },
    }
    if not world_available(episode, chapter_text):
        base["warnings"] = ["当前集还没有章节原文或节拍，无法生成原文世界白模"]
        return base
    payload = build_world_payload(episode, chapter_text, now_ms=0)
    fresh_meta = payload["meta"]
    base["title"] = str(fresh_meta.get("title") or title)
    base["aspect"] = str(fresh_meta.get("aspect") or aspect)
    base["available"] = True
    base["plannedSceneCount"] = int(fresh_meta.get("sceneCount") or 0)
    base["plannedTotalSeconds"] = _round3(_num(fresh_meta.get("totalSeconds"), 0.0))
    snapshot = _inspect_saved_project(
        out_path,
        episode_id=episode_id,
        planned_count=base["plannedSceneCount"],
        planned_total=base["plannedTotalSeconds"],
        fresh_meta=fresh_meta,
        current_digest=str(fresh_meta["sourceDigest"]),
        mode=MODE,
    )
    base.update(snapshot)
    base["world"] = fresh_meta.get("world") or base["world"]
    return base

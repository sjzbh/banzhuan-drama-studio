# -*- coding: utf-8 -*-
"""零成本 Animatic 预演：用现有分镜元数据生成逐镜卡片与整集预览。

生成之前先看节奏与构图意图，不花一分钱：

- 每镜一张 16:9 分镜卡（Pillow）：景别、机位/运镜、时长/剪窗、人物、场景、
  动作、对白、转场、声音；已有首帧/关键帧图片时直接嵌进卡片；
- 整集预览：有 ffmpeg 时把卡片按每镜成片时长串成 ``preview.mp4``；
- 无 ffmpeg 时自动回退为离线 ``preview.html`` 幻灯片（支持自动播放/切镜）；
- 只读本地 episode JSON、图片库和已有素材，**不调用任何付费 API**。

时长口径复用 ``voice.scene_play_seconds``：已合成按实际素材/``useWindow``，
一镜多段按帧距/剪窗求和，未生成时回退计划时长——和成本报告的可用秒数一致。
"""

from __future__ import annotations

import argparse
import array
import csv
import hashlib
import html
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import uuid
import wave
from functools import lru_cache
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

from . import keyframe_chain, timing
from .config import Config
from .store import Library
from .utils import atomic_write_json, atomic_write_text, read_json, now_iso

try:  # 允许在没有 Pillow 的环境里 import 本模块做纯元数据规划
    from PIL import Image, ImageDraw, ImageFont, ImageOps
except Exception:  # pragma: no cover
    Image = None  # type: ignore
    ImageDraw = None  # type: ignore
    ImageFont = None  # type: ignore
    ImageOps = None  # type: ignore

CARD_WIDTH = 1280
CARD_HEIGHT = 720
CARD_FPS = 24
MANIFEST_SCHEMA_VERSION = 2
AUDIO_RATE = 24000

# 预演确认用 digest：只覆盖节奏/景别/台词等“人审过的内容”，
# 不含预览图片与卡片文件名——否则先确认预演、后补关键帧会让确认无故失效。
DIGEST_EXCLUDED_KEYS = {"card", "previewSource", "previewImageId"}

# Animatic 2.0：2.5D 运镜 / 转场 / 时间线手调与导出
MOTIONS = ("none", "push_in", "pull_out", "pan_left", "pan_right", "tilt_up", "tilt_down")
MOTION_LABELS = {
    "none": "固定",
    "push_in": "推近",
    "pull_out": "拉远",
    "pan_left": "左摇",
    "pan_right": "右摇",
    "tilt_up": "上摇",
    "tilt_down": "下摇",
}
TRANSITION_EFFECTS = ("cut", "fade", "dissolve")
TRANSITION_LABELS = {"cut": "硬切", "fade": "淡入", "dissolve": "叠化"}
EDIT_KEYS = ("durations", "moves", "transitions")

# 导出文件清单（manifest.exports / 静态媒体路由共用）
EXPORT_FILES = {
    "otio": "timeline.otio",
    "fcpxml": "timeline.fcpxml",
    "edl": "timeline.edl",
    "shotlist": "shotlist.csv",
}
EXPORT_MEDIA_TYPES = {
    ".otio": "application/json; charset=utf-8",
    ".fcpxml": "application/xml; charset=utf-8",
    ".edl": "text/plain; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    ".wav": "audio/wav",
}

# 和成片/交付的暗色界面一致的预演配色
BG = (18, 22, 28)
PANEL = (29, 34, 43)
PANEL_2 = (35, 41, 52)
BORDER = (58, 66, 80)
INK = (238, 235, 228)
DIM = (158, 166, 178)
ACCENT = (224, 164, 88)
ACCENT_DIM = (108, 86, 56)

_ANGLE_LABELS = {
    "front": "正面",
    "three_quarter": "四分之三侧",
    "three-quarter": "四分之三侧",
    "quarter": "四分之三侧",
    "profile": "侧面",
    "side": "侧面",
    "back": "背面",
    "over_shoulder": "过肩",
    "over-shoulder": "过肩",
    "ots": "过肩",
}


# ---------------------------------------------------------------------------
# 元数据整理
# ---------------------------------------------------------------------------


def selected_scenes(episode: dict[str, Any]) -> list[dict[str, Any]]:
    """按成片顺序取参与预演的镜头（跳过隐藏与回收站）。"""
    result = []
    for scene in episode.get("scenes") or []:
        if not isinstance(scene, dict):
            continue
        if not scene.get("selected", True) or scene.get("trashed"):
            continue
        result.append(scene)
    return result


def normalize_dialogue(scene: dict[str, Any]) -> list[dict[str, str]]:
    """把 ``dialogue`` 规整成 ``[{"speaker","line","delivery"}]``；兼容字符串。"""
    raw = scene.get("dialogue") if isinstance(scene, dict) else scene
    if isinstance(raw, str):
        raw = [raw]
    entries: list[dict[str, str]] = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                line = str(item.get("line") or item.get("text") or "").strip()
                speaker = str(item.get("speaker") or "").strip()[:40]
                delivery = str(item.get("delivery") or "").strip()[:60]
            elif isinstance(item, str):
                line, speaker, delivery = item.strip(), "", ""
            else:
                continue
            if line:
                entries.append({"speaker": speaker, "line": line[:400], "delivery": delivery})
    return entries[:12]


def scene_cast(scene: dict[str, Any]) -> list[str]:
    names: list[str] = []

    def add(value: Any) -> None:
        name = str(value or "").strip()
        if name and name not in names:
            names.append(name)

    for ref in scene.get("castRefs") or []:
        if isinstance(ref, dict):
            add(ref.get("name") or ref.get("characterName") or ref.get("title"))
        else:
            add(ref)
    for item in scene.get("characters") or []:
        if isinstance(item, dict):
            add(item.get("name") or item.get("characterName"))
        else:
            add(item)
    return names


def scene_location(episode: dict[str, Any], scene: dict[str, Any]) -> str:
    asset_id = str(scene.get("sceneAssetId") or "").strip()
    setting = str(scene.get("location") or scene.get("setting") or "").strip()
    for location in episode.get("locations") or []:
        if not isinstance(location, dict):
            continue
        loc_ids = {str(location.get("id") or ""), str(location.get("assetId") or "")}
        name = str(location.get("name") or location.get("title") or "").strip()
        if asset_id and asset_id in loc_ids:
            return name or setting or asset_id
        if setting and name and setting in {name, str(location.get("id") or "")}:
            return name
    if setting:
        return setting
    if asset_id:
        return asset_id
    return ""


def staging_label(staging: Any) -> str:
    if not isinstance(staging, dict):
        return ""
    parts: list[str] = []
    angle = str(staging.get("angle") or "").strip()
    if angle:
        parts.append(_ANGLE_LABELS.get(angle.lower(), angle))
    for key, prefix in (("distance", "距离"), ("separation", "间距")):
        value = staging.get(key)
        if isinstance(value, (int, float)) and math.isfinite(float(value)):
            parts.append(f"{prefix} {float(value):g}")
    between = str(staging.get("between") or "").strip()
    if between:
        parts.append(f"隔 {between}")
    return " · ".join(parts)


def motion_from_camera(camera: Any) -> str:
    """从镜头语言文本推断一个保守的 2.5D 运镜；只做本地关键词匹配。"""
    text = str(camera or "").strip().lower()
    if not text:
        return "none"
    rules = (
        ("push_in", ("推近", "推进", "推镜", "缓慢推", "zoom in", "push in", "dolly in")),
        ("pull_out", ("拉远", "拉开", "后拉", "拉镜", "zoom out", "pull out", "dolly out")),
        ("pan_left", ("左摇", "向左", "左移", "pan left")),
        ("pan_right", ("右摇", "向右", "右移", "pan right")),
        ("tilt_up", ("上摇", "升起", "上升", "仰摇", "tilt up", "crane up")),
        ("tilt_down", ("下摇", "下降", "俯摇", "tilt down", "crane down")),
    )
    for motion, words in rules:
        if any(word in text for word in words):
            return motion
    return "none"


def transition_effect_from_text(text: Any) -> str:
    value = str(text or "").strip().lower()
    if not value:
        return "cut"
    if any(word in value for word in ("叠化", "dissolve", "溶入", "溶接")):
        return "dissolve"
    if any(word in value for word in ("淡入", "淡出", "渐隐", "fade", "黑场")):
        return "fade"
    return "cut"


def normalize_edits(raw: Any) -> dict[str, dict[str, Any]]:
    """宽松读取 episode.animaticEdits；非法/过期镜头条目直接忽略。"""
    result: dict[str, dict[str, Any]] = {key: {} for key in EDIT_KEYS}
    if not isinstance(raw, dict):
        return result
    durations = raw.get("durations")
    if isinstance(durations, dict):
        for scene_id, value in durations.items():
            sid = str(scene_id or "").strip()
            if not sid:
                continue
            try:
                seconds = float(value)
            except (TypeError, ValueError):
                continue
            if math.isfinite(seconds) and 0.1 <= seconds <= 600:
                result["durations"][sid] = round(seconds, 3)
    moves = raw.get("moves")
    if isinstance(moves, dict):
        for scene_id, value in moves.items():
            sid = str(scene_id or "").strip()
            motion = str(value or "").strip().lower()
            if sid and motion in MOTIONS:
                result["moves"][sid] = motion
    transitions = raw.get("transitions")
    if isinstance(transitions, dict):
        for scene_id, value in transitions.items():
            sid = str(scene_id or "").strip()
            effect = str(value or "").strip().lower()
            if sid and effect in TRANSITION_EFFECTS:
                result["transitions"][sid] = effect
    return result


def merge_edits(raw: Any, changes: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """校验并合并时间线编辑；仅更新 changes 里出现的键，空值删除覆盖。"""
    if not isinstance(changes, dict):
        raise ValueError("时间线编辑必须是对象")
    result = normalize_edits(raw)
    for key in EDIT_KEYS:
        if key not in changes:
            continue
        table = changes.get(key)
        if table is None:
            result[key] = {}
            continue
        if not isinstance(table, dict):
            raise ValueError(f"{key} 必须是 {{sceneId: value}} 对象")
        for scene_id, value in table.items():
            sid = str(scene_id or "").strip()
            if not sid:
                raise ValueError("镜头 ID 不能为空")
            is_clear = value is None or (
                isinstance(value, str) and value.strip().lower() in {"", "auto", "reset"}
            )
            if is_clear:
                result[key].pop(sid, None)
                continue
            if key == "durations":
                try:
                    seconds = float(value)
                except (TypeError, ValueError):
                    raise ValueError(f"镜头 {sid} 的时长必须是数字")
                if not math.isfinite(seconds) or seconds < 0.1 or seconds > 600:
                    raise ValueError(f"镜头 {sid} 的时长必须在 0.1–600 秒之间")
                result[key][sid] = round(seconds, 3)
            elif key == "moves":
                motion = str(value or "").strip().lower()
                if motion not in MOTIONS:
                    raise ValueError(f"镜头 {sid} 的运镜必须是：{', '.join(MOTIONS)}")
                result[key][sid] = motion
            else:
                effect = str(value or "").strip().lower()
                if effect not in TRANSITION_EFFECTS:
                    raise ValueError(f"镜头 {sid} 的转场必须是：{', '.join(TRANSITION_EFFECTS)}")
                result[key][sid] = effect
    return result


def _number(value: Any, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number) or number <= 0:
        return default
    return number


def _scene_seconds_fallback(scene: dict[str, Any]) -> float:
    segments = keyframe_chain.usable_segments(scene)
    if segments:
        total = keyframe_chain.segments_total_seconds(scene)
        if total > 0:
            return round(total, 3)
    base = max(0.5, _number(scene.get("duration"), 5.0))
    window = timing.use_window_seconds(scene, base)
    return round(window if window else base, 3)


def _playable_seconds(episode: dict[str, Any], config: Config | None) -> dict[str, float]:
    """每镜成片时长；优先与配音/成本共用同一口径，失败时本地回退。"""
    playable: dict[str, float] = {}
    if config is not None:
        try:
            from . import voice as voice_layer

            measured = voice_layer.scene_play_seconds(episode, config)
            if isinstance(measured, dict):
                playable = {
                    str(key): round(float(value), 3)
                    for key, value in measured.items()
                    if isinstance(value, (int, float)) and math.isfinite(float(value)) and value > 0
                }
        except Exception:
            playable = {}
    for order, scene in enumerate(selected_scenes(episode), start=1):
        scene_id = str(scene.get("id") or f"s{order}")
        if scene_id not in playable:
            playable[scene_id] = _scene_seconds_fallback(scene)
    return playable


def _preview_image(
    config: Config, library: Library | None, scene: dict[str, Any]
) -> tuple[Path | None, str, str]:
    """优先用首帧，其次关键帧/尾帧；只读已存在的本地图片。"""
    candidates: list[tuple[str, str]] = []

    def add(image_id: Any, label: str) -> None:
        ref = str(image_id or "").strip()
        if ref and all(ref != item[0] for item in candidates):
            candidates.append((ref, label))

    add(scene.get("firstFrameImageId"), "首帧")
    add(scene.get("keyframeImageId"), "关键帧")
    for item in scene.get("keyframes") or []:
        if isinstance(item, dict):
            role = str(item.get("role") or "").strip().lower()
            add(item.get("imageId"), "尾帧" if role == "last" else "关键帧")
    if library is None:
        return None, "", ""
    for image_id, label in candidates:
        image = library.images.get(image_id)
        file_name = str(getattr(image, "file", "") or "").strip()
        if not file_name:
            continue
        path = config.images_dir / file_name
        if path.is_file():
            return path, label, image_id
    return None, "", ""


def _timing_meta(scene: dict[str, Any], duration: float) -> tuple[float, dict[str, float] | None, str, list[dict[str, Any]]]:
    """返回 (计划秒数, useWindow, 给卡片看的一行, 分段明细)。"""
    segments = keyframe_chain.usable_segments(scene)
    planned = max(0.5, _number(scene.get("duration"), 5.0))
    if segments:
        plan = keyframe_chain.segment_plan(scene)
        detail = [
            {
                "segmentId": str(item.get("segmentId") or ""),
                "duration": round(float(item.get("duration") or 0), 3),
                "frameSeconds": round(float(item.get("frameSeconds") or 0), 3),
                "cutSeconds": round(float(item.get("cutSeconds") or 0), 3),
            }
            for item in plan
        ]
        label = f"{duration:.2f}s · 一镜多段 ×{len(detail)}"
        return round(planned, 3), None, label, detail
    window = timing.normalize_use_window(scene.get("useWindow"), planned)
    if window:
        label = f"{duration:.2f}s · 剪窗 {window['start']:.2f}→{window['end']:.2f}"
    else:
        label = f"{duration:.2f}s · 计划"
    return round(planned, 3), window, label, []


def _episode_slug(episode_id: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_-]", "", episode_id)[:60]
    return safe or "episode"


def _public_cards(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {key: value for key, value in card.items() if not str(key).startswith("_")}
        for card in cards
    ]


def content_digest(cards: list[dict[str, Any]]) -> str:
    """分镜预演内容摘要（稳定、无时间戳，16 位十六进制）。

    覆盖每镜的时长、景别、机位/运镜、人物、场景、动作、对白、转场与声音；
    忽略 ``previewSource`` / ``previewImageId`` / ``card`` 与以下划线开头的私有字段，
    因此生成/替换关键帧不会让已确认的预演失效，而改分镜时长/镜头语言则会。
    """
    payload: list[dict[str, Any]] = []
    for card in cards:
        if not isinstance(card, dict):
            continue
        row = {
            key: value
            for key, value in card.items()
            if not str(key).startswith("_") and key not in DIGEST_EXCLUDED_KEYS
        }
        payload.append(row)
    raw = json.dumps(
        {"v": 1, "cards": payload},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def animatic_dir_for(config: Config, episode_id: str) -> Path:
    return config.animatic_dir / _episode_slug(episode_id)


def _episode_requires_confirm(
    config: Config,
    episode: dict[str, Any],
    settings: dict[str, Any] | None = None,
) -> bool:
    """单集显式开关优先；没写时跟随全局设置 ``requireAnimaticConfirm``。"""
    saved = episode.get("requireAnimaticConfirm") if isinstance(episode, dict) else None
    if isinstance(saved, bool):
        return saved
    if settings is None:
        settings = config.load_settings()
    return bool(settings.get("requireAnimaticConfirm", False))


def _normalize_manifest_preview(preview: Any) -> dict[str, Any]:
    raw = preview if isinstance(preview, dict) else {}
    try:
        fps = int(raw.get("fps") or CARD_FPS)
    except (TypeError, ValueError):
        fps = CARD_FPS
    return {
        "mode": "video" if str(raw.get("mode") or "") == "video" else "html",
        "video": str(raw.get("video") or ""),
        "html": str(raw.get("html") or ""),
        "fps": fps,
        "fallbackReason": str(raw.get("fallbackReason") or ""),
    }


def _finite_seconds(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number) or number < 0:
        return default
    return number


def _normalize_manifest_audio(audio: Any) -> dict[str, Any]:
    raw = audio if isinstance(audio, dict) else {}
    cues = []
    for item in raw.get("cues") or []:
        if not isinstance(item, dict):
            continue
        cues.append(
            {
                "sceneId": str(item.get("sceneId") or ""),
                "start": round(_finite_seconds(item.get("start")), 3),
                "end": round(_finite_seconds(item.get("end")), 3),
                "speaker": str(item.get("speaker") or ""),
                "text": str(item.get("text") or "")[:200],
                "source": str(item.get("source") or ""),
            }
        )
    try:
        lines = max(0, int(raw.get("lines") if raw.get("lines") is not None else len(cues)))
    except (TypeError, ValueError):
        lines = len(cues)
    return {
        "mode": "voice" if str(raw.get("mode") or "") == "voice" else "silent",
        "track": str(raw.get("track") or ""),
        "duration": round(_finite_seconds(raw.get("duration")), 3),
        "lines": lines,
        "cues": cues,
        "reason": str(raw.get("reason") or ""),
    }


def _normalize_comments(raw: Any) -> list[dict[str, Any]]:
    comments: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return comments
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        try:
            time_value = float(item.get("time") or 0)
        except (TypeError, ValueError):
            time_value = 0.0
        comments.append(
            {
                "id": str(item.get("id") or f"c-{index + 1}"),
                "sceneId": str(item.get("sceneId") or ""),
                "time": round(max(0.0, time_value), 3),
                "text": text[:1000],
                "author": str(item.get("author") or "")[:60],
                "createdAt": str(item.get("createdAt") or ""),
                "resolved": bool(item.get("resolved", False)),
            }
        )
    return comments


def _normalize_review(raw: Any, *, manifest_digest: str, status: str) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or not raw:
        return None
    decision = str(raw.get("decision") or "")
    if decision not in {"approved", "changes_requested"}:
        return None
    digest = str(raw.get("digest") or "")
    return {
        "decision": decision,
        "note": str(raw.get("note") or "")[:1000],
        "reviewer": str(raw.get("reviewer") or "")[:60],
        "digest": digest,
        "createdAt": str(raw.get("createdAt") or ""),
        "current": bool(
            digest and manifest_digest and digest == manifest_digest and status in {"ready", "confirmed"}
        ),
    }


def _timeline_rows(public_cards: list[dict[str, Any]], edits: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for card in public_cards:
        scene_id = str(card.get("id") or "")
        rows.append(
            {
                "id": scene_id,
                "order": int(card.get("order") or len(rows) + 1),
                "title": str(card.get("title") or ""),
                "start": round(float(card.get("start") or 0), 3),
                "end": round(float(card.get("end") or 0), 3),
                "duration": round(float(card.get("duration") or 0), 3),
                "plannedSeconds": round(float(card.get("plannedSeconds") or 0), 3),
                "timingLabel": str(card.get("timingLabel") or ""),
                "shotSize": str(card.get("shotSize") or ""),
                "camera": str(card.get("camera") or ""),
                "motion": str(card.get("motion") or "none"),
                "motionLabel": str(card.get("motionLabel") or MOTION_LABELS.get(str(card.get("motion") or "none"), "")),
                "motionSource": str(card.get("motionSource") or "default"),
                "transitionEffect": str(card.get("transitionEffect") or "cut"),
                "transitionLabel": str(card.get("transitionLabel") or TRANSITION_LABELS.get("cut", "硬切")),
                "transitionSource": str(card.get("transitionSource") or "default"),
                "cast": list(card.get("cast") or []),
                "location": str(card.get("location") or ""),
                "dialogue": list(card.get("dialogue") or []),
                "durationOverride": edits["durations"].get(scene_id),
                "motionOverride": edits["moves"].get(scene_id),
                "transitionOverride": edits["transitions"].get(scene_id),
            }
        )
    return rows


def state(
    config: Config,
    episode: dict[str, Any],
    *,
    library: Library | None = None,
    out_dir: str | Path | None = None,
    settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """返回某集 Animatic 预演的状态（只读，不落盘、不花钱）。

    status:
      - ``none``：还没生成过预演
      - ``ready``：预演与当前分镜一致，等待人工确认
      - ``confirmed``：预演与当前分镜一致，且已确认
      - ``stale``：分镜已改动（或 manifest 属于别的剧集），需要重新生成预演
    """
    if not isinstance(episode, dict):
        raise ValueError("episode 必须是对象")
    episode_id = str(episode.get("id") or "").strip() or "episode"
    if out_dir is not None and str(out_dir).strip():
        out_path = Path(str(out_dir)).expanduser()
        if not out_path.is_absolute():
            out_path = out_path.resolve()
    else:
        out_path = animatic_dir_for(config, episode_id)
    manifest_path = out_path / "animatic.json"
    raw_manifest = read_json(manifest_path, None)
    manifest = raw_manifest if isinstance(raw_manifest, dict) else None
    if manifest is not None and not isinstance(manifest.get("cards"), list):
        manifest = None

    if library is None:
        library = Library(config)
    planned_cards, _, _ = plan_cards(config, episode, library=library)
    public_planned = _public_cards(planned_cards)
    current_digest = content_digest(public_planned)
    planned_count = len(public_planned)
    planned_total = round(
        sum(float(card.get("duration") or 0) for card in public_planned),
        3,
    )
    edits = normalize_edits(episode.get("animaticEdits"))

    saved = episode.get("animatic") if isinstance(episode.get("animatic"), dict) else {}
    confirmed_digest = str(saved.get("digest") or "")
    confirmed_at = str(saved.get("confirmedAt") or "")

    manifest_digest = ""
    status = "none"
    card_count = planned_count
    total_seconds = planned_total
    preview: dict[str, Any] | None = None
    audio: dict[str, Any] | None = None
    exports: dict[str, str] = {}
    warnings: list[str] = []
    urls: dict[str, str] = {}
    if manifest is not None:
        manifest_cards = [card for card in (manifest.get("cards") or []) if isinstance(card, dict)]
        manifest_digest = str(manifest.get("contentDigest") or "").strip() or content_digest(manifest_cards)
        card_count = int(manifest.get("cardCount") or len(manifest_cards))
        try:
            total_seconds = round(float(manifest.get("totalSeconds") or 0), 3)
        except (TypeError, ValueError):
            total_seconds = 0.0
        preview = _normalize_manifest_preview(manifest.get("preview"))
        audio = _normalize_manifest_audio(manifest.get("audio"))
        raw_exports = manifest.get("exports") if isinstance(manifest.get("exports"), dict) else {}
        exports = {
            str(key): str(value)
            for key, value in raw_exports.items()
            if str(key) in EXPORT_FILES and str(value)
        }
        warnings = [str(item) for item in (manifest.get("warnings") or []) if str(item).strip()]
        manifest_episode = str(manifest.get("episodeId") or "")
        if (manifest_episode and manifest_episode != episode_id) or manifest_digest != current_digest:
            status = "stale"
        elif confirmed_digest and confirmed_digest == manifest_digest:
            status = "confirmed"
        else:
            status = "ready"
        slug = _episode_slug(episode_id)
        if preview.get("html"):
            urls["html"] = f"/animatic-media/{slug}/{preview['html'].lstrip('/')}"
        if preview.get("video"):
            urls["video"] = f"/animatic-media/{slug}/{preview['video'].lstrip('/')}"
        if audio.get("track"):
            urls["audio"] = f"/animatic-media/{slug}/{audio['track'].lstrip('/')}"
        for key, filename in exports.items():
            urls[key] = f"/animatic-media/{slug}/{filename.lstrip('/')}"

    comments = _normalize_comments(episode.get("animaticComments"))
    review = _normalize_review(
        episode.get("animaticReview"),
        manifest_digest=manifest_digest,
        status=status,
    )
    confirmed = status == "confirmed"
    required = _episode_requires_confirm(config, episode, settings)
    return {
        "episodeId": episode_id,
        "status": status,
        "required": required,
        "confirmed": confirmed,
        "blocked": required and not confirmed,
        "cardCount": card_count,
        "totalSeconds": total_seconds,
        "plannedCardCount": planned_count,
        "plannedTotalSeconds": planned_total,
        "digest": manifest_digest,
        "currentDigest": current_digest,
        "confirmedDigest": confirmed_digest,
        "confirmedAt": confirmed_at if confirmed else "",
        "outputDir": str(out_path),
        "manifestPath": str(manifest_path),
        "preview": preview,
        "audio": audio,
        "exports": exports,
        "edits": edits,
        "timeline": _timeline_rows(public_planned, edits),
        "comments": comments,
        "review": review,
        "urls": urls,
        "warnings": warnings,
    }


def comment_record(
    episode: dict[str, Any],
    *,
    scene_id: str = "",
    time: float = 0.0,
    text: str,
    author: str = "",
    created_at: str | None = None,
) -> dict[str, Any]:
    """构造并追加一条预演评论/逐帧批注（写入 episode.animaticComments）。"""
    body = str(text or "").strip()
    if not body:
        raise ValueError("评论内容不能为空")
    if len(body) > 1000:
        raise ValueError("评论内容不能超过 1000 字")
    try:
        at = float(time or 0)
    except (TypeError, ValueError):
        raise ValueError("评论时间必须是数字（秒）")
    if not math.isfinite(at) or at < 0:
        raise ValueError("评论时间不能为负")
    sid = str(scene_id or "").strip()
    selected_ids = {
        str(scene.get("id") or "")
        for scene in selected_scenes(episode)
        if isinstance(scene, dict)
    }
    if sid and selected_ids and sid not in selected_ids:
        raise ValueError(f"镜头 {sid} 不在当前选中分镜里")
    record = {
        "id": f"c-{uuid.uuid4().hex[:10]}",
        "sceneId": sid,
        "time": round(at, 3),
        "text": body[:1000],
        "author": str(author or "").strip()[:60],
        "createdAt": created_at or now_iso(),
        "resolved": False,
    }
    existing = _normalize_comments(episode.get("animaticComments"))
    existing.append(record)
    episode["animaticComments"] = existing
    return record


def delete_comment(episode: dict[str, Any], comment_id: str) -> bool:
    target = str(comment_id or "").strip()
    existing = _normalize_comments(episode.get("animaticComments"))
    kept = [item for item in existing if item.get("id") != target]
    if len(kept) == len(existing):
        raise ValueError(f"评论 {target or '（空）'} 不存在")
    if kept:
        episode["animaticComments"] = kept
    else:
        episode.pop("animaticComments", None)
    return True


def review_record(
    current: dict[str, Any],
    decision: str,
    *,
    note: str = "",
    reviewer: str = "",
    created_at: str | None = None,
) -> dict[str, Any]:
    """构造审看结论（通过 / 要求修改）；绑定当前 manifest digest。"""
    status = str(current.get("status") or "none")
    if status == "none":
        raise ValueError("还没有 Animatic 预演，请先生成预演")
    if status == "stale":
        raise ValueError("预演已过期，请重新生成后再审看")
    if int(current.get("cardCount") or 0) <= 0:
        raise ValueError("预演没有可审看的分镜")
    choice = str(decision or "").strip().lower()
    if choice in {"approve", "approved", "pass", "ok"}:
        choice = "approved"
    elif choice in {"changes", "changes_requested", "reject", "rejected", "revise"}:
        choice = "changes_requested"
    else:
        raise ValueError("审看结论必须是 approved 或 changes_requested")
    digest = str(current.get("digest") or "")
    if not digest:
        raise ValueError("预演缺少内容摘要，请重新生成预演")
    return {
        "decision": choice,
        "note": str(note or "").strip()[:1000],
        "reviewer": str(reviewer or "").strip()[:60],
        "digest": digest,
        "createdAt": created_at or now_iso(),
    }


def confirmation_record(
    current: dict[str, Any],
    confirmed_at: str | None = None,
    *,
    digest: str | None = None,
) -> dict[str, Any]:
    """校验并构造写入 episode 的确认记录。"""
    status = str(current.get("status") or "none")
    if status == "none":
        raise ValueError("还没有 Animatic 预演，请先在「06 预演」卡生成预演")
    if status == "stale":
        raise ValueError("分镜已改动，Animatic 预演已过期；请重新生成预演后再确认")
    if int(current.get("cardCount") or 0) <= 0:
        raise ValueError("预演没有可确认的分镜（场景为空、已隐藏或已移入回收站）")
    expected = str(current.get("digest") or "")
    if digest is not None and str(digest).strip() and str(digest).strip() != expected:
        raise ValueError("Animatic 预演已更新（digest 不一致），请刷新预演状态后重新确认")
    if not expected:
        raise ValueError("Animatic 预演缺少内容摘要，请重新生成预演")
    return {
        "digest": expected,
        "confirmedAt": confirmed_at or now_iso(),
        "cardCount": int(current.get("cardCount") or 0),
        "totalSeconds": float(current.get("totalSeconds") or 0),
        "outputDir": str(current.get("outputDir") or ""),
    }


def require_confirmed(
    config: Config,
    episode: dict[str, Any],
    *,
    library: Library | None = None,
    action: str = "付费生成",
    out_dir: str | Path | None = None,
    settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """付费/生成闸门：开启 ``requireAnimaticConfirm`` 时要求最新预演已被确认。

    没开启时直接返回当前状态（不抛错）；返回状态供调用方记录。
    """
    current = state(
        config,
        episode,
        library=library,
        out_dir=out_dir,
        settings=settings,
    )
    if not current.get("required") or current.get("confirmed"):
        return current
    status = current.get("status")
    if status == "none":
        reason = "还没有生成 Animatic 预演"
    elif status == "stale":
        reason = "分镜已改动，Animatic 预演已过期"
    elif status == "ready":
        reason = "Animatic 预演还没有确认"
    else:
        reason = "Animatic 预演状态异常"
    raise ValueError(
        f"生成前需要已确认的 Animatic 预演（{action}）：{reason}。"
        "请到「06 预演」卡生成并确认节奏/景别/时长，"
        "或在设置里关闭「生成前要求确认预演」。"
    )


def plan_cards(
    config: Config,
    episode: dict[str, Any],
    *,
    library: Library | None = None,
) -> tuple[list[dict[str, Any]], list[str], list[str]]:
    """只算元数据，不落盘；返回 (cards, warnings, card_filenames)。"""
    scenes = selected_scenes(episode)
    playable = _playable_seconds(episode, config)
    edits = normalize_edits(episode.get("animaticEdits") if isinstance(episode, dict) else None)
    cards: list[dict[str, Any]] = []
    warnings: list[str] = []
    filenames: list[str] = []
    cursor = 0.0
    used_names: set[str] = set()
    for order, scene in enumerate(scenes, start=1):
        raw_id = str(scene.get("id") or "").strip() or f"s{order}"
        scene_id = raw_id
        slug = re.sub(r"[^A-Za-z0-9_-]", "", raw_id)[:32] or f"shot{order:02d}"
        base_name = f"{order:02d}-{slug}"
        filename = f"{base_name}.png"
        suffix = 2
        while filename in used_names:
            filename = f"{base_name}-{suffix}.png"
            suffix += 1
        used_names.add(filename)
        filenames.append(filename)

        duration = playable.get(scene_id) or _scene_seconds_fallback(scene)
        duration_override = edits["durations"].get(scene_id)
        if duration_override is not None:
            duration = duration_override
        duration = round(max(0.05, duration), 3)
        start = round(cursor, 3)
        end = round(cursor + duration, 3)
        cursor = end
        planned, window, timing_label, segments = _timing_meta(scene, duration)
        if duration_override is not None:
            timing_label = f"{duration:.2f}s · 预演手调（原 {playable.get(scene_id) or _scene_seconds_fallback(scene):.2f}s）"
        auto_motion = motion_from_camera(scene.get("camera"))
        motion_override = edits["moves"].get(scene_id)
        motion = motion_override if motion_override is not None else auto_motion
        motion_source = "override" if motion_override is not None else ("camera" if auto_motion != "none" else "default")
        effect_override = edits["transitions"].get(scene_id)
        effect = effect_override if effect_override is not None else transition_effect_from_text(scene.get("transition"))
        effect_source = "override" if effect_override is not None else ("text" if effect != "cut" else "default")
        preview_path, preview_source, preview_image_id = _preview_image(config, library, scene)
        dialogue = normalize_dialogue(scene)
        cast = scene_cast(scene)
        location = scene_location(episode, scene)
        card = {
            "id": scene_id,
            "order": order,
            "title": str(scene.get("title") or f"镜头 {order}").strip()[:80],
            "start": start,
            "end": end,
            "duration": duration,
            "plannedSeconds": planned,
            "timingLabel": timing_label,
            "useWindow": window,
            "shotSize": str(scene.get("shotSize") or "").strip()[:40],
            "camera": str(scene.get("camera") or "").strip()[:200],
            "staging": staging_label(scene.get("staging")),
            "function": str(scene.get("function") or "").strip()[:40],
            "transition": str(scene.get("transition") or "").strip()[:240],
            "sound": str(scene.get("sound") or "").strip()[:240],
            "cast": cast,
            "location": location,
            "action": str(scene.get("action") or "").strip()[:400],
            "visualDetail": str(scene.get("visualDetail") or "").strip()[:600],
            "readableText": [
                str(value).strip()[:80]
                for value in (scene.get("readableText") or [])
                if str(value).strip()
            ][:2],
            "dialogue": dialogue,
            "previewSource": preview_source,
            "previewImageId": preview_image_id,
            "segments": segments,
            "motion": motion,
            "motionLabel": MOTION_LABELS.get(motion, motion),
            "motionSource": motion_source,
            "transitionEffect": effect,
            "transitionLabel": TRANSITION_LABELS.get(effect, effect),
            "transitionSource": effect_source,
            "durationSource": "override" if duration_override is not None else "timeline",
            "card": f"cards/{filename}",
        }
        if not str(scene.get("prompt") or "").strip() and not card["action"] and not card["visualDetail"]:
            warnings.append(f"镜头 {scene_id} 没有动作/画面描述，仅显示分镜元数据")
        card["_previewPath"] = preview_path
        cards.append(card)
    # 卡片可能缺少首帧；只给一条汇总提示，避免每镜刷屏
    if cards and all(not card["previewSource"] for card in cards):
        warnings.append("所有镜头都没有可用的首帧/关键帧图片，卡片使用文字占位图")
    return cards, warnings, filenames


# ---------------------------------------------------------------------------
# 分镜卡渲染（Pillow）
# ---------------------------------------------------------------------------


def _font_candidates(mono: bool) -> list[str]:
    env_name = "BANZHUAN_FONT_MONO" if mono else "BANZHUAN_FONT"
    out: list[str] = []
    env_value = os.environ.get(env_name, "").strip()
    if env_value:
        out.append(env_value)
    if mono:
        out.extend(
            [
                r"C:\Windows\Fonts\consola.ttf",
                r"C:\Windows\Fonts\consolab.ttf",
                "/System/Library/Fonts/SFNSMono.ttf",
                "/System/Library/Fonts/Menlo.ttc",
                "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
            ]
        )
    out.extend(
        [
            r"C:\Windows\Fonts\msyh.ttc",
            r"C:\Windows\Fonts\msyhbd.ttc",
            r"C:\Windows\Fonts\simhei.ttf",
            "/System/Library/Fonts/Hiragino Sans GB.ttc",
            "/System/Library/Fonts/STHeiti Medium.ttc",
            "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ]
    )
    return out


@lru_cache(maxsize=128)
def _font(size: int, mono: bool = False):
    if ImageFont is None:
        raise RuntimeError("Pillow 未安装，无法生成分镜卡（请先 pip install pillow）")
    for raw in _font_candidates(mono):
        try:
            path = Path(raw)
            if path.is_file():
                return ImageFont.truetype(str(path), max(8, int(size)))
        except Exception:
            continue
    try:
        return ImageFont.load_default(size=max(8, int(size)))
    except TypeError:  # 旧版 Pillow
        return ImageFont.load_default()


def _truncate(draw: Any, text: Any, font: Any, max_width: float) -> str:
    value = str(text or "")
    if max_width <= 0:
        return ""
    if draw.textlength(value, font=font) <= max_width:
        return value
    while value and draw.textlength(value + "…", font=font) > max_width:
        value = value[:-1]
    return value + "…"


def _wrap_lines(
    draw: Any,
    text: Any,
    font: Any,
    max_width: float,
    max_lines: int | None = None,
) -> list[str]:
    value = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines: list[str] = []
    for paragraph in value.split("\n"):
        buf = ""
        for char in paragraph:
            if buf and draw.textlength(buf + char, font=font) > max_width:
                lines.append(buf)
                buf = char
            else:
                buf += char
        lines.append(buf)
    while lines and not lines[-1]:
        lines.pop()
    if max_lines is not None and len(lines) > max_lines:
        kept = lines[:max_lines]
        last = kept[-1]
        while last and draw.textlength(last + "…", font=font) > max_width:
            last = last[:-1]
        kept[-1] = last + "…"
        lines = kept
    return lines


def _right_text(draw: Any, x_right: float, y: float, text: str, font: Any, fill: Any) -> None:
    draw.text((x_right - draw.textlength(text, font=font), y), text, font=font, fill=fill)


def _pill(
    draw: Any,
    x: float,
    y: float,
    width: float,
    height: float,
    text: str,
    *,
    font: Any,
    fill: Any = PANEL_2,
    outline: Any = BORDER,
    ink: Any = INK,
    accent: bool = False,
) -> None:
    if accent:
        outline = ACCENT
        ink = ACCENT
    draw.rounded_rectangle([x, y, x + width, y + height], radius=height / 2, fill=fill, outline=outline, width=1)
    label = _truncate(draw, text, font, width - 24)
    draw.text((x + 12, y + max(3, (height - _line_height(font)) / 2)), label, font=font, fill=ink)


def _line_height(font: Any) -> float:
    box = font.getbbox("国Ag") if hasattr(font, "getbbox") else (0, 0, 0, 16)
    return max(14.0, float(box[3] - box[1]))


def _draw_placeholder(draw: Any, x: float, y: float, w: float, h: float, card: dict[str, Any]) -> None:
    draw.rounded_rectangle([x, y, x + w, y + h], radius=12, fill=(25, 30, 39))
    for idx in (1, 2):
        gx = x + w * idx / 3
        gy = y + h * idx / 3
        draw.line([(gx, y + 14), (gx, y + h - 14)], fill=(42, 49, 61), width=1)
        draw.line([(x + 14, gy), (x + w - 14, gy)], fill=(42, 49, 61), width=1)
    corner = 34
    for cx, cy, dx, dy in (
        (x + 18, y + 18, 1, 1),
        (x + w - 18, y + 18, -1, 1),
        (x + 18, y + h - 18, 1, -1),
        (x + w - 18, y + h - 18, -1, -1),
    ):
        draw.line([(cx, cy), (cx + dx * corner, cy)], fill=ACCENT, width=4)
        draw.line([(cx, cy), (cx, cy + dy * corner)], fill=ACCENT, width=4)
    shot = str(card.get("shotSize") or "镜头")
    shot_font = _font(58)
    shot = _truncate(draw, shot, shot_font, w - 120)
    draw.text((x + w / 2, y + h / 2 - 42), shot, font=shot_font, fill=INK, anchor="ma")
    sub = "未生成首帧 · 静态分镜卡"
    draw.text((x + w / 2, y + h / 2 + 38), sub, font=_font(20), fill=DIM, anchor="ma")


def render_card(
    episode: dict[str, Any],
    card: dict[str, Any],
    total_seconds: float,
    *,
    timeline_cards: list[dict[str, Any]] | None = None,
    preview_path: Path | None = None,
) -> Any:
    """把一镜的元数据画成 1280×720 分镜卡（RGB）。"""
    if Image is None or ImageDraw is None:
        raise RuntimeError("Pillow 未安装，无法生成分镜卡（请先 pip install pillow）")
    img = Image.new("RGB", (CARD_WIDTH, CARD_HEIGHT), BG)
    draw = ImageDraw.Draw(img)
    total_cards = len(timeline_cards) if timeline_cards else 1
    order = int(card.get("order") or 1)

    # 顶栏
    draw.rectangle([0, 0, CARD_WIDTH, 6], fill=ACCENT)
    draw.text((48, 30), "ANIMATIC", font=_font(24, mono=True), fill=ACCENT)
    draw.text((186, 34), "零成本预演 · 静态分镜卡", font=_font(18), fill=DIM)
    ep_title = _truncate(
        draw,
        episode.get("title") or episode.get("id") or "",
        _font(18),
        560,
    )
    _right_text(draw, CARD_WIDTH - 48, 36, ep_title, _font(18), DIM)
    draw.line([(48, 76), (CARD_WIDTH - 48, 76)], fill=BORDER, width=1)

    # 左侧预览区（16:9）
    px, py, pw, ph = 48, 100, 704, 396
    preview = preview_path if preview_path is not None else card.get("_previewPath")
    image_ok = False
    if preview and Path(preview).is_file():
        try:
            resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS")
            with Image.open(preview) as raw:
                fitted = ImageOps.fit(raw.convert("RGB"), (pw, ph), method=resample)
            img.paste(fitted, (px, py))
            draw = ImageDraw.Draw(img)
            image_ok = True
        except Exception:
            image_ok = False
    if image_ok:
        draw.rectangle([px, py, px + pw, py + ph], outline=BORDER, width=2)
        source = str(card.get("previewSource") or "预览图")
        image_id = str(card.get("previewImageId") or "")
        label = f"{source} · {image_id}" if image_id else source
        label_font = _font(16)
        label_w = min(pw - 28, draw.textlength(label, font=label_font) + 28)
        _pill(draw, px + 14, py + 14, label_w, 32, label, font=label_font, fill=(16, 20, 26), outline=ACCENT, ink=ACCENT)
    else:
        _draw_placeholder(draw, px, py, pw, ph, card)

    # 镜头标题与编号
    title_font = _font(32)
    title = _truncate(draw, f"#{order} {card.get('title') or '未命名镜头'}", title_font, 470)
    draw.text((48, 516), title, font=title_font, fill=INK)
    _right_text(
        draw,
        752,
        528,
        f"镜头 {order}/{total_cards} · {card.get('id') or ''}",
        _font(17, mono=True),
        DIM,
    )

    # 三枚信息药丸：景别 / 运镜 / 时长
    pill_font = _font(16)
    gap = 10
    pill_w = (pw - gap * 2) / 3
    pills = [
        f"景别 {card.get('shotSize') or '—'}",
        f"运镜 {card.get('camera') or '—'}",
        f"时长 {float(card.get('duration') or 0):.2f}s",
    ]
    pill_y = 570
    for index, text in enumerate(pills):
        _pill(draw, 48 + index * (pill_w + gap), pill_y, pill_w, 34, text, font=pill_font)

    # 全片时间线
    cards_for_bar = timeline_cards or [card]
    bar_x0, bar_x1 = 48, 752
    bar_y0, bar_y1 = 620, 630
    draw.rounded_rectangle([bar_x0, bar_y0, bar_x1, bar_y1], radius=5, fill=(38, 44, 55))
    total_durations = sum(max(0.0, float(item.get("duration") or 0)) for item in cards_for_bar)
    if total_durations > 0 and cards_for_bar:
        bar_gap = 3
        usable = (bar_x1 - bar_x0) - bar_gap * max(0, len(cards_for_bar) - 1)
        x = float(bar_x0)
        for item in cards_for_bar:
            width = usable * max(0.0, float(item.get("duration") or 0)) / total_durations
            if width > 0:
                active = str(item.get("id") or "") == str(card.get("id") or "") and int(item.get("order") or 0) == order
                draw.rounded_rectangle(
                    [x, bar_y0, x + max(1.0, width), bar_y1],
                    radius=4,
                    fill=ACCENT if active else (78, 86, 102),
                )
            x += width + bar_gap
    label = (
        f"全片 {float(total_seconds or 0):.2f}s · "
        f"本镜 {float(card.get('start') or 0):.2f}–{float(card.get('end') or 0):.2f}s"
    )
    draw.text((48, 640), label, font=_font(16), fill=DIM)

    # 右侧信息面板
    rx, ry, rw, rh = 776, 100, 456, 564
    bottom = ry + rh - 20
    draw.rounded_rectangle([rx, ry, rx + rw, ry + rh], radius=14, fill=PANEL, outline=BORDER, width=1)
    ix = rx + 22
    inner_w = rw - 44
    ix_right = ix + inner_w
    y = ry + 18
    draw.text((ix, y), "镜头信息", font=_font(20), fill=ACCENT)
    _right_text(draw, ix_right, y + 2, f"{card.get('id') or ''} · {order}/{total_cards}", _font(15, mono=True), DIM)
    y += 30

    info_rows: list[tuple[str, str]] = []
    if card.get("shotSize"):
        info_rows.append(("景别", str(card["shotSize"])))
    if card.get("camera"):
        info_rows.append(("运镜", str(card["camera"])))
    if card.get("staging"):
        info_rows.append(("机位", str(card["staging"])))
    if card.get("timingLabel"):
        info_rows.append(("时长", str(card["timingLabel"])))
    if card.get("transition"):
        info_rows.append(("转场", str(card["transition"])))
    if card.get("sound"):
        info_rows.append(("声音", str(card["sound"])))
    if card.get("cast"):
        info_rows.append(("人物", "、".join(card["cast"])))
    if card.get("location"):
        info_rows.append(("场景", str(card["location"])))
    label_font = _font(15)
    value_font = _font(18)
    for key, value in info_rows:
        draw.text((ix, y + 1), key, font=label_font, fill=DIM)
        draw.text((ix + 68, y), _truncate(draw, value, value_font, inner_w - 68), font=value_font, fill=INK)
        y += 29

    # 动作 / 画面
    y += 6
    draw.line([(ix, y), (ix_right, y)], fill=BORDER, width=1)
    y += 14
    draw.text((ix, y), "动作 / 画面", font=_font(17), fill=ACCENT)
    y += 26
    body = str(card.get("action") or "").strip() or str(card.get("visualDetail") or "").strip()
    readable = [str(item) for item in (card.get("readableText") or []) if str(item).strip()]
    if readable:
        body = (body + " ｜ " if body else "") + "字卡：" + " / ".join(readable)
    if not body:
        body = "—"
    body_font = _font(17)
    action_max_lines = max(1, min(3, int((bottom - y - 96) / 24)))
    for line in _wrap_lines(draw, body, body_font, inner_w, action_max_lines):
        draw.text((ix, y), line, font=body_font, fill=INK)
        y += 24

    # 对白
    y += 6
    draw.line([(ix, y), (ix_right, y)], fill=BORDER, width=1)
    y += 14
    draw.text((ix, y), "对白", font=_font(17), fill=ACCENT)
    y += 26
    dialogue = card.get("dialogue") or []
    dialogue_font = _font(17)
    line_budget = max(1, int((bottom - y) / 23))
    if not dialogue:
        draw.text((ix, y), "（无对白）", font=dialogue_font, fill=DIM)
    else:
        lines: list[str] = []
        for item in dialogue:
            speaker = str(item.get("speaker") or "").strip()
            line = str(item.get("line") or "").strip()
            delivery = str(item.get("delivery") or "").strip()
            if not line:
                continue
            text = f"{speaker}：{line}" if speaker else line
            if delivery:
                text += f"（{delivery}）"
            lines.extend(_wrap_lines(draw, text, dialogue_font, inner_w))
        shown = lines[:line_budget]
        if len(lines) > line_budget and shown:
            last = shown[-1]
            while last and draw.textlength(last + "…", font=dialogue_font) > inner_w:
                last = last[:-1]
            shown[-1] = last + "…"
        for line in shown:
            draw.text((ix, y), line, font=dialogue_font, fill=INK)
            y += 23

    # 页脚
    draw.text(
        (48, 684),
        "ANIMATIC 预演 · 静态分镜卡 · 仅本地生成，无付费 API 调用",
        font=_font(14),
        fill=DIM,
    )
    _right_text(
        draw,
        CARD_WIDTH - 48,
        684,
        f"全片 {float(total_seconds or 0):.2f}s · 第 {order}/{total_cards} 镜",
        _font(14),
        DIM,
    )
    return img


# ---------------------------------------------------------------------------
# HTML 幻灯片回退
# ---------------------------------------------------------------------------

def _relative_source(path: Path, config: Config) -> str:
    try:
        return str(path.resolve().relative_to(Path(config.vault_dir).resolve())).replace("\\", "/")
    except (ValueError, OSError):
        return path.name


def plan_audio(
    config: Config,
    episode: dict[str, Any],
    cards: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    """按镜头时间线规划台词音轨（只读本地已有配音，不调用 TTS）。

    优先使用 voicePlan 已就绪的台词；没有时退回 scene.dialogue[].audioFile。
    返回 (public_meta, private_cues, warnings)。
    """
    warnings: list[str] = []
    total = round(max((float(card.get("end") or 0) for card in cards), default=0.0), 3)
    if not cards:
        return {
            "mode": "silent", "track": "", "duration": 0.0, "lines": 0, "cues": [],
            "reason": "没有可预演的分镜",
        }, [], warnings

    try:
        from . import voice as voice_layer
    except Exception:  # pragma: no cover
        voice_layer = None  # type: ignore

    scenes_by_id: dict[str, dict[str, Any]] = {}
    for scene in selected_scenes(episode):
        scenes_by_id[str(scene.get("id") or "")] = scene
    plan = episode.get("voicePlan") if isinstance(episode.get("voicePlan"), dict) else {}
    voice_by_scene: dict[str, list[dict[str, Any]]] = {}
    for line in plan.get("lines") or []:
        if not isinstance(line, dict) or line.get("status") != "ready":
            continue
        voice_by_scene.setdefault(str(line.get("sceneId") or ""), []).append(line)

    cues: list[dict[str, Any]] = []
    missing = 0
    for card in cards:
        scene_id = str(card.get("id") or "")
        scene = scenes_by_id.get(scene_id)
        if not scene:
            continue
        card_start = float(card.get("start") or 0)
        card_duration = max(0.05, float(card.get("duration") or 0))
        card_end = card_start + card_duration
        lines = voice_by_scene.get(scene_id) or []
        if lines and voice_layer is not None:
            playhead = float(getattr(voice_layer, "HEAD_PAD", 0.12))
            for index, line in enumerate(lines):
                try:
                    path = voice_layer.line_wav(line, config)
                except Exception:
                    path = None
                if path is None or not path.is_file():
                    missing += 1
                    continue
                try:
                    seconds = float(voice_layer.line_seconds(line) or 0)
                except (TypeError, ValueError):
                    seconds = 0.0
                if seconds <= 0:
                    seconds = float(voice_layer.audio_duration(path) or 0)
                if seconds <= 0:
                    missing += 1
                    continue
                pause_before = float(line.get("pauseBefore") or 0)
                pause_after = float(line.get("pauseAfter") or 0)
                overlap = float(line.get("overlap") or 0)
                rel = max(0.0, playhead + pause_before - overlap)
                if rel + seconds > card_duration:
                    rel = max(0.0, card_duration - seconds - 0.02)
                if rel >= card_duration:
                    continue
                start = round(card_start + rel, 3)
                end = round(min(card_end, start + seconds), 3)
                if end <= start:
                    continue
                cues.append(
                    {
                        "sceneId": scene_id,
                        "lineIndex": index,
                        "speaker": str(line.get("speaker") or "")[:40],
                        "text": str(line.get("text") or "")[:200],
                        "start": start,
                        "end": end,
                        "duration": round(end - start, 3),
                        "source": _relative_source(path, config),
                        "_path": path,
                    }
                )
                playhead = rel + seconds + pause_after
        else:
            playhead = float(getattr(voice_layer, "HEAD_PAD", 0.12)) if voice_layer else 0.12
            for index, line in enumerate(scene.get("dialogue") or []):
                if not isinstance(line, dict):
                    continue
                value = str(line.get("audioFile") or "").strip()
                if not value:
                    continue
                path = Path(value)
                if not path.is_absolute():
                    path = config.vault_dir / path
                if not path.is_file():
                    missing += 1
                    continue
                seconds = float(line.get("audioSeconds") or 0)
                if seconds <= 0 and voice_layer is not None:
                    seconds = float(voice_layer.audio_duration(path) or 0)
                if seconds <= 0:
                    missing += 1
                    continue
                rel = max(0.0, playhead)
                if rel + seconds > card_duration:
                    rel = max(0.0, card_duration - seconds - 0.02)
                if rel >= card_duration:
                    continue
                start = round(card_start + rel, 3)
                end = round(min(card_end, start + seconds), 3)
                if end <= start:
                    continue
                cues.append(
                    {
                        "sceneId": scene_id,
                        "lineIndex": index,
                        "speaker": str(line.get("speaker") or "")[:40],
                        "text": str(line.get("line") or line.get("text") or "")[:200],
                        "start": start,
                        "end": end,
                        "duration": round(end - start, 3),
                        "source": _relative_source(path, config),
                        "_path": path,
                    }
                )
                playhead = rel + seconds

    if missing:
        warnings.append(f"{missing} 句台词音频不存在或无法读取，未进入预演音轨")
    public_cues = [
        {key: value for key, value in cue.items() if not str(key).startswith("_")}
        for cue in cues
    ]
    if not cues:
        return {
            "mode": "silent",
            "track": "",
            "duration": total,
            "lines": 0,
            "cues": [],
            "reason": "还没有可用的配音/台词音频；预演保持静音",
        }, [], warnings
    return {
        "mode": "voice",
        "track": "",
        "duration": total,
        "lines": len(cues),
        "cues": public_cues,
        "reason": "",
    }, cues, warnings


def _build_audio_track(cues: list[dict[str, Any]], total_seconds: float, out_path: Path) -> bool:
    """把已有台词 WAV 按时间线拼成一条 24k 单声道 PCM 轨（纯本地，无 ffmpeg）。"""
    frames_total = int(round(max(0.0, float(total_seconds)) * AUDIO_RATE))
    if frames_total <= 0 or not cues:
        return False
    mixer = array.array("h", [0]) * frames_total
    if sys.byteorder != "little":
        mixer.byteswap()
    mixed = 0
    for cue in cues:
        path = cue.get("_path")
        if not isinstance(path, Path) or not path.is_file():
            continue
        try:
            with wave.open(str(path), "rb") as handle:
                if (
                    handle.getframerate() != AUDIO_RATE
                    or handle.getnchannels() != 1
                    or handle.getsampwidth() != 2
                ):
                    continue
                raw = handle.readframes(handle.getnframes())
        except (wave.Error, OSError):
            continue
        samples = array.array("h")
        samples.frombytes(raw)
        if sys.byteorder != "little":
            samples.byteswap()
        start = max(0, int(round(float(cue.get("start") or 0) * AUDIO_RATE)))
        max_frames = min(len(samples), frames_total - start)
        if max_frames <= 0:
            continue
        for index in range(max_frames):
            value = mixer[start + index] + samples[index]
            if value > 32767:
                value = 32767
            elif value < -32768:
                value = -32768
            mixer[start + index] = value
        mixed += 1
    if mixed <= 0:
        return False
    if sys.byteorder != "little":
        mixer.byteswap()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out_path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(AUDIO_RATE)
        handle.writeframes(mixer.tobytes())
    return True


# ---------------------------------------------------------------------------
# 时间线导出：OTIO / FCPXML / EDL / 镜头表 CSV
# ---------------------------------------------------------------------------


def _frame_count(seconds: Any, fps: int = CARD_FPS) -> int:
    try:
        value = float(seconds or 0)
    except (TypeError, ValueError):
        value = 0.0
    return max(0, int(round(value * fps)))


def _timecode(seconds: Any, fps: int = CARD_FPS) -> str:
    frames = _frame_count(seconds, fps)
    ff = frames % fps
    total_seconds = frames // fps
    ss = total_seconds % 60
    mm = (total_seconds // 60) % 60
    hh = total_seconds // 3600
    return f"{hh:02d}:{mm:02d}:{ss:02d}:{ff:02d}"


def export_otio(manifest: dict[str, Any], comments: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """OpenTimelineIO 时间线（JSON），视频轨每个镜头一个 Clip，评论写入 Marker。"""
    fps = int(manifest.get("fps") or CARD_FPS)
    clips = []
    for card in manifest.get("cards") or []:
        duration = float(card.get("duration") or 0)
        clips.append(
            {
                "OTIO_SCHEMA": "Clip.1",
                "name": f"{int(card.get('order') or 0):02d} {card.get('title') or card.get('id') or ''}".strip(),
                "source_range": {
                    "OTIO_SCHEMA": "RationalTime.1",
                    "rate": fps,
                    "value": _frame_count(duration, fps),
                },
                "media_reference": {
                    "OTIO_SCHEMA": "ExternalReference.1",
                    "target_url": str(card.get("card") or ""),
                    "available_range": {
                        "OTIO_SCHEMA": "TimeRange.1",
                        "start_time": {"OTIO_SCHEMA": "RationalTime.1", "rate": fps, "value": 0},
                        "duration": {
                            "OTIO_SCHEMA": "RationalTime.1",
                            "rate": fps,
                            "value": _frame_count(duration, fps),
                        },
                    },
                    "metadata": {
                        "banzhuan": {
                            "sceneId": str(card.get("id") or ""),
                            "motion": str(card.get("motion") or "none"),
                            "transitionEffect": str(card.get("transitionEffect") or "cut"),
                            "shotSize": str(card.get("shotSize") or ""),
                            "camera": str(card.get("camera") or ""),
                        }
                    },
                },
                "metadata": {
                    "banzhuan": {
                        "sceneId": str(card.get("id") or ""),
                        "motion": str(card.get("motion") or "none"),
                        "transitionEffect": str(card.get("transitionEffect") or "cut"),
                        "startSeconds": round(float(card.get("start") or 0), 3),
                        "endSeconds": round(float(card.get("end") or 0), 3),
                    }
                },
            }
        )
    markers = []
    for comment in comments or []:
        if not isinstance(comment, dict):
            continue
        markers.append(
            {
                "OTIO_SCHEMA": "Marker.2",
                "name": str(comment.get("author") or "comment")[:40],
                "color": "RED" if not comment.get("resolved") else "GREEN",
                "marked_range": {
                    "OTIO_SCHEMA": "TimeRange.1",
                    "start_time": {
                        "OTIO_SCHEMA": "RationalTime.1",
                        "rate": fps,
                        "value": _frame_count(comment.get("time") or 0, fps),
                    },
                    "duration": {"OTIO_SCHEMA": "RationalTime.1", "rate": fps, "value": 0},
                },
                "metadata": {
                    "banzhuan": {
                        "commentId": str(comment.get("id") or ""),
                        "sceneId": str(comment.get("sceneId") or ""),
                        "text": str(comment.get("text") or ""),
                    }
                },
            }
        )
    return {
        "OTIO_SCHEMA": "Timeline.1",
        "name": str(manifest.get("title") or manifest.get("episodeId") or "Animatic"),
        "global_start_time": {"OTIO_SCHEMA": "RationalTime.1", "rate": fps, "value": 0},
        "metadata": {
            "banzhuan": {
                "episodeId": str(manifest.get("episodeId") or ""),
                "contentDigest": str(manifest.get("contentDigest") or ""),
                "fps": fps,
                "totalSeconds": float(manifest.get("totalSeconds") or 0),
            }
        },
        "tracks": {
            "OTIO_SCHEMA": "Stack.1",
            "name": "tracks",
            "children": [
                {
                    "OTIO_SCHEMA": "Track.1",
                    "name": "V1",
                    "kind": "Video",
                    "metadata": {"banzhuan": {"fps": fps}},
                    "markers": markers,
                    "children": clips,
                }
            ],
        },
    }


def export_fcpxml(manifest: dict[str, Any], comments: list[dict[str, Any]] | None = None) -> str:
    """FCPXML 1.9 时间线（可供 Final Cut Pro / DaVinci Resolve 导入的简化版本）。"""
    fps = int(manifest.get("fps") or CARD_FPS)
    title = xml_escape(str(manifest.get("title") or manifest.get("episodeId") or "Animatic"))
    cards = [card for card in (manifest.get("cards") or []) if isinstance(card, dict)]
    resources = [
        f'    <format id="r1" name="FFVideoFormat720p{int(manifest.get("fps") or 24)}" '
        f'frameDuration="1/{fps}s" width="{CARD_WIDTH}" height="{CARD_HEIGHT}"/>'
    ]
    clips_xml = []
    offset_frames = 0
    for index, card in enumerate(cards, start=1):
        duration = float(card.get("duration") or 0)
        frames = max(1, _frame_count(duration, fps))
        asset_id = f"a{index}"
        name = xml_escape(f"{int(card.get('order') or index):02d} {card.get('title') or card.get('id') or ''}".strip())
        src = xml_escape(str(card.get("card") or "").replace("\\", "/"))
        resources.append(
            f'    <asset id="{asset_id}" name="{name}" start="0s" duration="{frames}/{fps}s" '
            f'hasVideo="1" format="r1">\n'
            f'      <media-rep kind="original-media" src="{src}"/>\n'
            f"    </asset>"
        )
        start = f"{offset_frames}/{fps}s" if offset_frames else "0s"
        clips_xml.append(
            f'        <asset-clip ref="{asset_id}" offset="{start}" name="{name}" '
            f'duration="{frames}/{fps}s" start="0s"/>'
        )
        offset_frames += frames
    markers = []
    for comment in comments or []:
        if not isinstance(comment, dict):
            continue
        at = max(0, _frame_count(comment.get("time") or 0, fps))
        text = xml_escape(str(comment.get("text") or "")[:400])
        note = str(comment.get("sceneId") or "")
        markers.append(
            f'      <marker start="{at}/{fps}s" duration="0s" value="{xml_escape(note or "comment")}" note="{text}"/>'
        )
    total = f"{max(offset_frames, 1)}/{fps}s"
    spine = "\n".join(clips_xml)
    marker_xml = ("\n" + "\n".join(markers)) if markers else ""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<fcpxml version="1.9">\n'
        "  <resources>\n"
        + "\n".join(resources)
        + "\n  </resources>\n"
        "  <library>\n"
        f'    <event name="{title}">\n'
        f'      <project name="{title}">\n'
        f'        <sequence format="r1" duration="{total}" tcStart="0s" tcFormat="NDF">\n'
        "          <spine>\n"
        f"{spine}\n"
        "          </spine>\n"
        f"{marker_xml}\n"
        "        </sequence>\n"
        "      </project>\n"
        "    </event>\n"
        "  </library>\n"
        "</fcpxml>\n"
    )


def export_edl(manifest: dict[str, Any], comments: list[dict[str, Any]] | None = None) -> str:
    """CMX3600 EDL（非丢帧 24fps），每个镜头一个视频事件。"""
    fps = int(manifest.get("fps") or CARD_FPS)
    title = str(manifest.get("title") or manifest.get("episodeId") or "ANIMATIC").upper()[:60]
    lines = [f"TITLE: {title}", "FCM: NON-DROP FRAME", ""]
    comments_by_scene: dict[str, list[str]] = {}
    for comment in comments or []:
        if isinstance(comment, dict) and comment.get("sceneId"):
            comments_by_scene.setdefault(str(comment.get("sceneId")), []).append(str(comment.get("text") or ""))
    for index, card in enumerate([item for item in (manifest.get("cards") or []) if isinstance(item, dict)], start=1):
        start = float(card.get("start") or 0)
        end = float(card.get("end") or start + float(card.get("duration") or 0))
        label = str(card.get("title") or card.get("id") or "").replace("\n", " ")[:60]
        lines.append(
            f"{index:03d}  AX       V     C        "
            f"{_timecode(start, fps)} {_timecode(end, fps)} "
            f"{_timecode(start, fps)} {_timecode(end, fps)}"
        )
        lines.append(f"* FROM CLIP NAME: {label}")
        for note in comments_by_scene.get(str(card.get("id") or ""), []):
            lines.append(f"* NOTE: {note.replace(chr(10), ' ')[:200]}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def export_shotlist_csv(manifest: dict[str, Any], comments: list[dict[str, Any]] | None = None) -> str:
    """镜头表 CSV：顺序、时间码、时长、景别、运镜、转场、人物、地点、台词、批注数。"""
    counts: dict[str, int] = {}
    for comment in comments or []:
        if isinstance(comment, dict):
            sid = str(comment.get("sceneId") or "")
            counts[sid] = counts.get(sid, 0) + 1
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(
        [
            "order", "sceneId", "title", "startSec", "endSec", "durationSec",
            "startTC", "endTC", "shotSize", "camera", "motion", "transition",
            "cast", "location", "dialogue", "comments",
        ]
    )
    for card in manifest.get("cards") or []:
        if not isinstance(card, dict):
            continue
        sid = str(card.get("id") or "")
        dialogue = " / ".join(
            f"{item.get('speaker') or ''}：{item.get('line') or ''}".strip("：")
            for item in (card.get("dialogue") or [])
            if isinstance(item, dict)
        )
        start = float(card.get("start") or 0)
        end = float(card.get("end") or start + float(card.get("duration") or 0))
        writer.writerow(
            [
                int(card.get("order") or 0),
                sid,
                str(card.get("title") or ""),
                f"{start:.3f}",
                f"{end:.3f}",
                f"{float(card.get('duration') or 0):.3f}",
                _timecode(start),
                _timecode(end),
                str(card.get("shotSize") or ""),
                str(card.get("camera") or ""),
                str(card.get("motion") or "none"),
                str(card.get("transitionEffect") or "cut"),
                "、".join(str(name) for name in (card.get("cast") or [])),
                str(card.get("location") or ""),
                dialogue,
                counts.get(sid, 0),
            ]
        )
    return buffer.getvalue()


def write_exports(
    manifest: dict[str, Any],
    out_dir: Path,
    comments: list[dict[str, Any]] | None = None,
) -> dict[str, str]:
    """把 OTIO / FCPXML / EDL / 镜头表写到预演目录，返回 manifest.exports。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_text(out_dir / EXPORT_FILES["otio"], json.dumps(export_otio(manifest, comments), ensure_ascii=False, indent=2))
    atomic_write_text(out_dir / EXPORT_FILES["fcpxml"], export_fcpxml(manifest, comments))
    atomic_write_text(out_dir / EXPORT_FILES["edl"], export_edl(manifest, comments))
    atomic_write_text(out_dir / EXPORT_FILES["shotlist"], export_shotlist_csv(manifest, comments))
    return dict(EXPORT_FILES)


_HTML_TEMPLATE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__ · Animatic 预演</title>
<style>
  :root { color-scheme: dark; }
  * { box-sizing: border-box; }
  body {
    margin: 0; min-height: 100vh; background: #12161c; color: #eeebe4;
    font-family: "Noto Sans SC", "Hiragino Sans GB", "Microsoft YaHei", system-ui, sans-serif;
    display: flex; justify-content: center; padding: 24px;
  }
  .deck { width: min(1120px, 100%); display: flex; flex-direction: column; gap: 14px; }
  header { display: flex; justify-content: space-between; align-items: flex-end; gap: 16px; }
  .eyebrow { color: #e0a458; font-size: 13px; letter-spacing: .14em; text-transform: uppercase; }
  h1 { margin: 4px 0 0; font-size: clamp(20px, 3vw, 30px); }
  .meta { color: #9ea6b2; font-size: 14px; white-space: nowrap; display: flex; gap: 14px; }
  .stage { background: #1d222b; border: 1px solid #3a4250; border-radius: 14px; overflow: hidden; aspect-ratio: 16 / 9; }
  .slide { display: none; width: 100%; height: 100%; position: relative; overflow: hidden; background: #12161c; }
  .slide.active { display: block; }
  .slide img {
    width: 100%; height: 100%; object-fit: contain; display: block; background: #12161c;
    transform-origin: 50% 50%; will-change: transform;
  }
  .slide.active.motion-push_in img { animation: kb-in var(--dur, 2s) linear both; }
  .slide.active.motion-pull_out img { animation: kb-out var(--dur, 2s) linear both; }
  .slide.active.motion-pan_left img { animation: kb-pan-left var(--dur, 2s) linear both; }
  .slide.active.motion-pan_right img { animation: kb-pan-right var(--dur, 2s) linear both; }
  .slide.active.motion-tilt_up img { animation: kb-tilt-up var(--dur, 2s) linear both; }
  .slide.active.motion-tilt_down img { animation: kb-tilt-down var(--dur, 2s) linear both; }
  .slide.active.trans-fade, .slide.active.trans-dissolve { animation: fade-in .28s ease both; }
  @keyframes kb-in { from { transform: scale(1); } to { transform: scale(1.08); } }
  @keyframes kb-out { from { transform: scale(1.08); } to { transform: scale(1); } }
  @keyframes kb-pan-left { from { transform: scale(1.08) translateX(4%); } to { transform: scale(1.08) translateX(-4%); } }
  @keyframes kb-pan-right { from { transform: scale(1.08) translateX(-4%); } to { transform: scale(1.08) translateX(4%); } }
  @keyframes kb-tilt-up { from { transform: scale(1.08) translateY(4%); } to { transform: scale(1.08) translateY(-4%); } }
  @keyframes kb-tilt-down { from { transform: scale(1.08) translateY(-4%); } to { transform: scale(1.08) translateY(4%); } }
  @keyframes fade-in { from { opacity: 0; } to { opacity: 1; } }
  .audio-row { display: flex; align-items: center; gap: 10px; color: #9ea6b2; font-size: 12px; }
  .audio-row audio { width: 100%; height: 36px; }
  .empty { color: #9ea6b2; padding: 48px; text-align: center; }
  .progress { height: 8px; border-radius: 999px; background: #232934; overflow: hidden; }
  #bar { height: 100%; width: 0; background: #e0a458; transition: width .08s linear; }
  .controls { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
  button {
    background: #232934; color: #eeebe4; border: 1px solid #3a4250; border-radius: 999px;
    padding: 8px 16px; font-size: 14px; cursor: pointer;
  }
  button:hover { border-color: #e0a458; color: #e0a458; }
  .hint { color: #9ea6b2; font-size: 13px; margin-left: auto; }
  @media (max-width: 720px) { .hint { margin-left: 0; width: 100%; } }
</style>
</head>
<body data-total="__TOTAL__">
<main class="deck">
  <header>
    <div>
      <div class="eyebrow">ANIMATIC · 零成本预演</div>
      <h1>__TITLE__</h1>
    </div>
    <div class="meta"><span id="counter"></span><span id="clock"></span></div>
  </header>
  <div class="stage" id="stage">
__SLIDES__
  </div>
  <div class="audio-row">
__AUDIO__
  </div>
  <div class="progress"><div id="bar"></div></div>
  <footer class="controls">
    <button id="prev" type="button">← 上一镜</button>
    <button id="play" type="button">暂停</button>
    <button id="next" type="button">下一镜 →</button>
    <span class="hint">空格 播放/暂停 · ←/→ 切镜 · 每镜按成片时长自动推进</span>
  </footer>
</main>
<script>
(() => {
  const slides = Array.from(document.querySelectorAll('.slide'));
  const total = Number(document.body.dataset.total) || 0;
  const durations = slides.map((el) => Math.max(0.05, Number(el.dataset.duration) || 0));
  const prefix = [];
  let sum = 0;
  for (const d of durations) { prefix.push(sum); sum += d; }
  const counter = document.getElementById('counter');
  const clock = document.getElementById('clock');
  const bar = document.getElementById('bar');
  const playBtn = document.getElementById('play');
  const track = document.getElementById('voice-track');
  if (!slides.length) return;
  let index = 0;
  let playing = true;
  let offset = 0;
  let started = performance.now();
  const fmt = (seconds) => Number(seconds || 0).toFixed(2) + 's';
  function show(next) {
    index = Math.max(0, Math.min(slides.length - 1, next));
    slides.forEach((el, i) => el.classList.toggle('active', i === index));
    counter.textContent = '镜头 ' + (index + 1) + ' / ' + slides.length;
    if (playBtn) playBtn.textContent = playing ? '暂停' : '播放';
  }
  function paint(elapsed) {
    const pct = total > 0 ? Math.min(1, elapsed / total) : 0;
    bar.style.width = (pct * 100).toFixed(2) + '%';
    clock.textContent = fmt(elapsed) + ' / ' + fmt(total);
  }
  function elapsedNow(now) {
    const local = offset + (now - started) / 1000;
    return prefix[index] + Math.min(durations[index], Math.max(0, local));
  }
  function syncTrack(now) {
    if (!track) return;
    try {
      const at = elapsedNow(now);
      if (playing && !track.paused) return;
      track.currentTime = Math.min(total, at);
    } catch (err) { /* 音频元数据未就绪时忽略 */ }
  }
  function playTrack() {
    if (!track) return;
    track.play().catch(() => {});
  }
  function pauseTrack() {
    if (track) track.pause();
  }
  function tick(now) {
    if (playing) {
      const local = offset + (now - started) / 1000;
      if (local >= durations[index]) {
        if (index < slides.length - 1) {
          index += 1;
          offset = 0;
          started = now;
          show(index);
        } else {
          offset = durations[index];
          playing = false;
          pauseTrack();
          show(index);
          paint(total);
          requestAnimationFrame(tick);
          return;
        }
      } else if (track && track.paused && track.readyState >= 2) {
        syncTrack(now);
        playTrack();
      }
    }
    paint(elapsedNow(now));
    requestAnimationFrame(tick);
  }
  function seek(delta) {
    const now = performance.now();
    if (delta > 0 && index < slides.length - 1) { index += 1; offset = 0; started = now; show(index); }
    if (delta < 0 && index > 0) { index -= 1; offset = 0; started = now; show(index); }
    if (!playing) paint(prefix[index]);
    syncTrack(now);
    if (playing) { playTrack(); }
  }
  function toggle() {
    const now = performance.now();
    if (playing) {
      offset = Math.min(durations[index], offset + (now - started) / 1000);
      playing = false;
      pauseTrack();
    } else {
      if (offset >= durations[index]) { offset = 0; }
      started = now;
      playing = true;
      syncTrack(now);
      playTrack();
    }
    show(index);
  }
  document.getElementById('prev').addEventListener('click', () => seek(-1));
  document.getElementById('next').addEventListener('click', () => seek(1));
  playBtn.addEventListener('click', toggle);
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'ArrowRight') seek(1);
    if (ev.key === 'ArrowLeft') seek(-1);
    if (ev.key === ' ') { ev.preventDefault(); toggle(); }
  });
  show(0);
  paint(0);
  requestAnimationFrame(tick);
})();
</script>
</body>
</html>
"""


def _html_number(value: float) -> str:
    text = f"{float(value):.3f}".rstrip("0").rstrip(".")
    return text or "0"


def render_html(manifest: dict[str, Any]) -> str:
    """离线 HTML 幻灯片：卡片用相对路径引用，支持 2.5D 运镜/转场与音轨，无外部 CDN。"""
    title = html.escape(str(manifest.get("title") or manifest.get("episodeId") or "未命名"))
    cards = manifest.get("cards") or []
    slides: list[str] = []
    if not cards:
        slides.append('    <div class="empty">没有可预演的分镜（场景为空、已隐藏或已移入回收站）。</div>')
    for card in cards:
        src = html.escape(str(card.get("card") or "").replace("\\", "/"))
        alt_title = html.escape(f"镜头 {card.get('order')}：{card.get('title') or ''}")
        duration = _html_number(card.get("duration") or 0)
        motion = str(card.get("motion") or "none")
        if motion not in MOTIONS:
            motion = "none"
        effect = str(card.get("transitionEffect") or "cut")
        if effect not in TRANSITION_EFFECTS:
            effect = "cut"
        classes = f"slide motion-{motion} trans-{effect}"
        slides.append(
            f'    <section class="{classes}" data-duration="{duration}" '
            f'data-shot="{html.escape(str(card.get("id") or ""))}" '
            f'data-motion="{motion}" style="--dur:{duration}s">'
            f'<img src="{src}" alt="{alt_title}"></section>'
        )
    audio = manifest.get("audio") if isinstance(manifest.get("audio"), dict) else {}
    track_name = str(audio.get("track") or "")
    audio_html = (
        f'<audio id="voice-track" controls preload="auto" src="{html.escape(track_name)}">'
        "你的浏览器不支持音频播放。</audio>"
        if track_name
        else '<span>静音预演（未检测到可用台词音频）</span>'
    )
    return (
        _HTML_TEMPLATE.replace("__TITLE__", title)
        .replace("__TOTAL__", _html_number(manifest.get("totalSeconds") or 0))
        .replace("__SLIDES__", "\n".join(slides))
        .replace("__AUDIO__", audio_html)
    )


# ---------------------------------------------------------------------------
# ffmpeg 串联
# ---------------------------------------------------------------------------


def _resolve_ffmpeg(explicit: str | None = None) -> str | None:
    if explicit:
        path = Path(str(explicit)).expanduser()
        if path.is_file():
            return str(path)
        return shutil.which(str(explicit))
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        from .composite import _ffmpeg

        return _ffmpeg()
    except Exception:
        return None


def _concat_quote(path: str) -> str:
    return path.replace("'", "'\\''")


def _write_concat_list(cards: list[dict[str, Any]], out_dir: Path, list_path: Path) -> None:
    lines = ["ffconcat version 1.0"]
    for card in cards:
        absolute = (out_dir / str(card["card"])).resolve().as_posix()
        lines.append(f"file '{_concat_quote(absolute)}'")
        lines.append(f"duration {float(card.get('duration') or 0):.3f}")
    # concat demuxer 需要最后一张再写一次，否则末镜时长可能被忽略
    last = (out_dir / str(cards[-1]["card"])).resolve().as_posix()
    lines.append(f"file '{_concat_quote(last)}'")
    list_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _motion_expressions(motion: str, frames: int) -> tuple[str, str, str]:
    """给 zoompan 返回 (z, x, y) 表达式；frames 是镜头总帧数。"""
    total = max(1, int(frames))
    center_x = "iw/2-(iw/zoom/2)"
    center_y = "ih/2-(ih/zoom/2)"
    if motion == "push_in":
        return f"1+0.08*on/{total}", center_x, center_y
    if motion == "pull_out":
        return f"1.08-0.08*on/{total}", center_x, center_y
    if motion == "pan_left":
        return "1.08", f"(iw-iw/zoom)*(1-on/{total})", center_y
    if motion == "pan_right":
        return "1.08", f"(iw-iw/zoom)*on/{total}", center_y
    if motion == "tilt_up":
        return "1.08", center_x, f"(ih-ih/zoom)*(1-on/{total})"
    if motion == "tilt_down":
        return "1.08", center_x, f"(ih-ih/zoom)*on/{total}"
    return "1", "0", "0"


def _render_video(
    ffmpeg: str,
    cards: list[dict[str, Any]],
    out_dir: Path,
    video_path: Path,
    *,
    audio_path: Path | None = None,
) -> None:
    """渲染 2.5D 预演 MP4：每镜 Ken Burns 运镜、可选淡入转场与台词音轨。

    只使用本地 ffmpeg；镜头图片仍复用 ``cards/*.png``，不产生额外付费调用。
    """
    inputs: list[str] = []
    filters: list[str] = []
    labels: list[str] = []
    total_seconds = 0.0
    for index, card in enumerate(cards):
        duration = max(0.05, float(card.get("duration") or 0))
        total_seconds += duration
        image_path = (out_dir / str(card.get("card") or "")).resolve().as_posix()
        inputs.extend(
            [
                "-loop", "1",
                "-framerate", str(CARD_FPS),
                "-t", f"{duration:.3f}",
                "-i", image_path,
            ]
        )
        frames = max(1, int(round(duration * CARD_FPS)))
        z, x, y = _motion_expressions(str(card.get("motion") or "none"), frames)
        chain = (
            f"[{index}:v]scale={CARD_WIDTH * 2}:{CARD_HEIGHT * 2},"
            f"zoompan=z='{z}':x='{x}':y='{y}':d=1:s={CARD_WIDTH}x{CARD_HEIGHT}:fps={CARD_FPS},"
            "setsar=1,format=yuv420p"
        )
        effect = str(card.get("transitionEffect") or "cut")
        if effect in {"fade", "dissolve"}:
            chain += ",fade=t=in:st=0:d=0.22"
        chain += f"[v{index}]"
        filters.append(chain)
        labels.append(f"[v{index}]")
    filters.append(f"{''.join(labels)}concat=n={len(labels)}:v=1:a=0[vout]")
    cmd = [
        ffmpeg,
        "-y",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        *inputs,
    ]
    if audio_path is not None:
        cmd.extend(["-i", str(audio_path)])
    cmd.extend(["-filter_complex", ";".join(filters), "-map", "[vout]"])
    if audio_path is not None:
        cmd.extend(
            [
                "-map", f"{len(cards)}:a",
                "-c:a", "aac",
                "-b:a", "128k",
            ]
        )
    cmd.extend(
        [
            "-c:v", "libx264",
            "-preset", "veryfast",
            "-crf", "20",
            "-pix_fmt", "yuv420p",
            "-movflags", "+faststart",
            "-t", f"{max(0.05, total_seconds):.3f}",
            str(video_path),
        ]
    )
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode != 0 or not video_path.is_file() or video_path.stat().st_size <= 0:
            detail = (result.stderr or result.stdout or "").strip().splitlines()
            message = detail[-1] if detail else f"退出码 {result.returncode}"
            raise RuntimeError(message)
    except Exception:
        try:
            if video_path.exists():
                video_path.unlink()
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------


def generate_animatic(
    config: Config,
    episode: dict[str, Any],
    *,
    library: Library | None = None,
    out_dir: str | Path | None = None,
    ffmpeg: str | None = None,
    use_ffmpeg: bool = True,
) -> dict[str, Any]:
    """生成逐镜分镜卡 + 整集预览（2.5D MP4/HTML 回退 + 音轨 + NLE 导出）。

    只读 episode/图片库/已有配音与首帧/关键帧，不调用任何付费 API。返回 manifest（含 outputDir）。
    """
    if Image is None or ImageDraw is None:
        raise RuntimeError("Pillow 未安装，无法生成分镜卡（请先 pip install pillow）")
    if not isinstance(episode, dict):
        raise ValueError("episode 必须是对象")
    episode_id = str(episode.get("id") or "").strip() or "episode"
    if library is None:
        library = Library(config)
    if out_dir is not None and str(out_dir).strip():
        out_path = Path(str(out_dir)).expanduser()
        if not out_path.is_absolute():
            out_path = out_path.resolve()
    else:
        out_path = config.animatic_dir / _episode_slug(episode_id)
    cards_dir = out_path / "cards"
    cards_dir.mkdir(parents=True, exist_ok=True)
    for stale in cards_dir.glob("*.png"):
        try:
            stale.unlink()
        except OSError:
            pass
    stale_names = ["preview.mp4", "audio.wav", ".cards.ffconcat", *EXPORT_FILES.values()]
    for stale_name in stale_names:
        stale_path = out_path / stale_name
        try:
            if stale_path.exists():
                stale_path.unlink()
        except OSError:
            pass

    cards, warnings, _ = plan_cards(config, episode, library=library)
    total_seconds = round(
        sum(float(card.get("duration") or 0) for card in cards),
        3,
    )
    public_cards = _public_cards(cards)
    digest = content_digest(public_cards)
    for card in cards:
        image = render_card(
            episode,
            card,
            total_seconds,
            timeline_cards=cards,
        )
        image.save(cards_dir / Path(card["card"]).name, format="PNG")

    audio_meta, audio_cues, audio_warnings = plan_audio(config, episode, cards)
    warnings.extend(audio_warnings)
    audio_path = out_path / "audio.wav"
    if audio_cues:
        try:
            built = _build_audio_track(audio_cues, total_seconds, audio_path)
        except Exception as exc:  # noqa: BLE001 - 音轨失败不应阻断预演
            built = False
            audio_meta["reason"] = f"音轨合成失败：{exc}"
        if built:
            audio_meta["mode"] = "voice"
            audio_meta["track"] = "audio.wav"
            audio_meta["reason"] = ""
        else:
            audio_meta["mode"] = "silent"
            audio_meta["track"] = ""
            if not audio_meta.get("reason"):
                audio_meta["reason"] = "台词音频不是 24k 单声道 PCM16，未写入预演音轨"
            warnings.append(audio_meta["reason"])

    preview: dict[str, Any] = {
        "mode": "html",
        "video": "",
        "html": "preview.html",
        "fps": CARD_FPS,
        "fallbackReason": "",
    }
    if not cards:
        preview["fallbackReason"] = "没有可预演的分镜（场景为空、已隐藏或已移入回收站）"
        warnings.append(preview["fallbackReason"])
    elif not use_ffmpeg:
        preview["fallbackReason"] = "已跳过 ffmpeg（--no-video），使用 HTML 幻灯片回退"
        warnings.append(preview["fallbackReason"])
    else:
        binary = _resolve_ffmpeg(ffmpeg)
        if not binary:
            preview["fallbackReason"] = "未找到 ffmpeg，已回退为 HTML 幻灯片"
            warnings.append(preview["fallbackReason"])
        else:
            video_path = out_path / "preview.mp4"
            try:
                _render_video(
                    binary,
                    cards,
                    out_path,
                    video_path,
                    audio_path=audio_path if audio_meta.get("track") else None,
                )
                preview["mode"] = "video"
                preview["video"] = "preview.mp4"
            except Exception as exc:
                preview["fallbackReason"] = f"ffmpeg 生成失败，已回退为 HTML 幻灯片：{exc}"
                warnings.append(preview["fallbackReason"])

    manifest: dict[str, Any] = {
        "schemaVersion": MANIFEST_SCHEMA_VERSION,
        "episodeId": episode_id,
        "title": str(episode.get("title") or ""),
        "totalSeconds": total_seconds,
        "cardCount": len(public_cards),
        "fps": CARD_FPS,
        "preview": preview,
        "audio": audio_meta,
        "edits": normalize_edits(episode.get("animaticEdits")),
        "contentDigest": digest,
        "cards": public_cards,
        "warnings": warnings,
    }
    comments = _normalize_comments(episode.get("animaticComments"))
    manifest["exports"] = write_exports(manifest, out_path, comments)
    atomic_write_text(out_path / "preview.html", render_html(manifest))
    atomic_write_json(out_path / "animatic.json", manifest)
    return {"outputDir": str(out_path), **manifest}


def format_summary(result: dict[str, Any]) -> str:
    out_dir = str(result.get("outputDir") or "")
    preview = result.get("preview") or {}
    lines = [
        f"{result.get('episodeId') or '-'} · {result.get('title') or '未命名'} · Animatic 预演",
        f"  {result.get('cardCount', 0)} 镜 · 全片 {float(result.get('totalSeconds') or 0):.2f}s · 分镜卡 {result.get('cardCount', 0)} 张",
        f"  输出目录：{out_dir}",
    ]
    if preview.get("video"):
        lines.append(f"  整集预览：{Path(out_dir) / preview['video']}（ffmpeg {preview.get('fps', CARD_FPS)}fps）")
    if preview.get("html"):
        lines.append(f"  HTML 回退：{Path(out_dir) / preview['html']}")
    if preview.get("fallbackReason"):
        lines.append(f"  提示：{preview['fallbackReason']}")
    audio = result.get("audio") or {}
    if audio.get("track"):
        lines.append(
            f"  预演音轨：{Path(out_dir) / audio['track']}（{int(audio.get('lines') or 0)} 句台词）"
        )
    elif audio:
        lines.append(f"  预演音轨：静音（{audio.get('reason') or '无可用台词音频'}）")
    exports = result.get("exports") or {}
    if exports:
        names = " / ".join(str(value) for value in exports.values())
        lines.append(f"  时间线导出：{names}")
    for warning in result.get("warnings") or []:
        if warning and warning != preview.get("fallbackReason"):
            lines.append(f"  警告：{warning}")
    lines.append("  零付费 API 调用；只读本地分镜元数据与已有首帧。")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="零成本 Animatic 预演：逐镜分镜卡 + 整集预览（不发付费 API）")
    parser.add_argument("--vault", required=True, help="vault 目录")
    parser.add_argument("--episode", required=True, help="剧集 ID，例如 ep0001")
    parser.add_argument("--out", default="", help="输出目录（默认 vault/animatic/<episodeId>/）")
    parser.add_argument("--ffmpeg", default="", help="指定 ffmpeg 可执行文件路径")
    parser.add_argument("--no-video", action="store_true", help="跳过 ffmpeg，只输出 HTML 幻灯片")
    parser.add_argument("--json", action="store_true", help="输出 JSON manifest")
    args = parser.parse_args(argv)

    try:
        from .pipeline import EpisodeService

        config = Config(Path(args.vault))
        library = Library(config)
        service = EpisodeService(config, library)
        episode = service.get(args.episode)
        result = generate_animatic(
            config,
            episode,
            library=library,
            out_dir=args.out or None,
            ffmpeg=args.ffmpeg or None,
            use_ffmpeg=not args.no_video,
        )
    except Exception as exc:
        message = str(exc.args[0]) if isinstance(exc, KeyError) and exc.args else str(exc)
        if args.json:
            print(json.dumps({"error": message}, ensure_ascii=False, indent=2))
        else:
            print(f"[animatic] {message}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(format_summary(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())

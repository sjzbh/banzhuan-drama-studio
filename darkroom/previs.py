"""3D 白模片场预演（Previs）：把分镜/镜头契约映射成 Kunpeng Director 工程。

设计边界
--------
- 纯本地、零付费调用：适配器只读 episode 的分镜、staging 与镜头契约，写出
  ``vault/previs/<episodeId>/project.json`` 与 ``meta.json``；
- 引擎是 vendored 的 Kunpeng Director 预构建插件（MIT），Node 20+ 通过
  ``--http`` 以 sidecar 方式运行在 127.0.0.1，每个剧集独立端口与数据目录；
- 白模预演不需要独立显卡/大显存；浏览器 WebGL 就能看白模舞台；
- 源内容 digest 覆盖生成出的 3D 工程内容：分镜/契约没变时不覆盖用户在
  3D 舞台里手动调整过的工程；强制重建或源变更覆盖前先把旧工程备份到
  ``backups/<时间戳>/``。
"""

from __future__ import annotations

import atexit
import copy
import hashlib
import json
import math
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

from .animatic import selected_scenes
from .shot_contract import contract_of
from .staging import staging_from_scene
from .utils import atomic_write_json, now_iso, read_json

SCHEMA_VERSION = 1
GENERATOR = "darkroom.previs/1"
ENGINE_NAME = "kunpeng-director"
ENGINE_VERSION = "0.2.0"
ENGINE_COMMIT = "1c629c943f533271ba64a9c13437b23ab65ce6c9"
ENGINE_LICENSE = "MIT"

ASPECTS = ("16:9", "9:16", "4:3", "1:1")
ASPECT_RATIOS = {"16:9": 16 / 9, "9:16": 9 / 16, "4:3": 4 / 3, "1:1": 1.0}
SHOT_SCALES = {
    "大远景": "extreme-wide",
    "远景": "wide",
    "全景": "wide",
    "中全景": "medium",
    "中景": "medium",
    "中近景": "medium-close",
    "近景": "close-up",
    "特写": "extreme-close-up",
}
CAMERA_MOVE_MAP = {
    "fixed": "static",
    "push_in": "push",
    "pull_out": "pull",
    "pan_left": "pan-left",
    "pan_right": "pan-right",
    "tilt_up": "tilt-up",
    "tilt_down": "tilt-down",
    "track": "tracking",
    "handheld": "handheld",
}
CAMERA_MOVES = (
    "static",
    "push",
    "pull",
    "truck-left",
    "truck-right",
    "crane-up",
    "crane-down",
    "pan-left",
    "pan-right",
    "tilt-up",
    "tilt-down",
    "orbit",
    "arc-left",
    "arc-right",
    "follow",
    "tracking",
    "steadicam",
    "handheld",
    "handheld-intense",
    "jib-up",
    "jib-down",
    "zoom-in",
    "zoom-out",
    "dolly-zoom",
    "whip-pan-left",
    "whip-pan-right",
    "roll-left",
    "roll-right",
)
ACTION_IDS = {
    "stand", "wait", "walk", "fast-walk", "run", "stop", "sit", "stand-up",
    "turn", "look-back", "crouch", "kneel", "lie-down", "raise-hand", "wave",
    "point", "pick-up", "put-down", "push", "pull", "open-door", "close-door",
    "hug", "face-to-face", "pass-by", "follow", "dodge", "fall", "get-up",
    "enter-car", "exit-car", "sew", "read", "write", "speak", "nod",
    "shake-head", "look-up", "look-down", "look-at", "reach", "hold",
    "idle-breathe", "listen", "hesitate", "bow", "cross-arms", "hands-on-hips",
    "clap", "drink", "phone", "hand-over", "receive", "step-back",
    "step-forward", "glance", "inspect", "knock",
}
# 与 Kunpeng motionTemplates 的默认时长保持同一量级。
ACTION_DURATIONS = {
    "stand": 2.0, "wait": 2.0, "idle-breathe": 3.0, "stop": 0.8, "turn": 1.2,
    "walk": 2.5, "fast-walk": 2.0, "run": 1.8, "step-forward": 1.0,
    "step-back": 1.0, "follow": 2.5, "pass-by": 2.2, "dodge": 0.9,
    "look-up": 0.9, "look-down": 0.9, "look-at": 1.2, "look-back": 1.1,
    "glance": 0.7, "inspect": 1.8, "speak": 2.0, "listen": 2.0, "nod": 0.8,
    "shake-head": 0.9, "face-to-face": 1.2, "hand-over": 1.2, "receive": 1.2,
    "reach": 1.0, "hold": 1.4, "pick-up": 1.3, "put-down": 1.3, "point": 1.0,
    "wave": 1.2, "raise-hand": 0.8, "clap": 1.4, "knock": 1.1, "phone": 1.5,
    "drink": 1.8, "sit": 1.5, "stand-up": 1.5, "crouch": 1.2, "kneel": 1.4,
    "lie-down": 1.8, "bow": 1.3, "cross-arms": 1.2, "hands-on-hips": 1.2,
    "hesitate": 1.5, "hug": 1.8, "fall": 1.2, "get-up": 1.8, "read": 2.0,
    "write": 2.0, "sew": 2.0, "open-door": 1.5, "close-door": 1.4, "push": 1.5,
    "pull": 1.5, "enter-car": 2.2, "exit-car": 2.2,
}
MOVING_ACTIONS = {
    "walk", "fast-walk", "run", "follow", "pass-by", "dodge",
    "enter-car", "exit-car", "step-forward", "step-back",
}

CAST_PALETTE = (
    "#6ea8fe", "#f28b82", "#fbbc04", "#81c995",
    "#c58af9", "#ff8bcb", "#78d9d0", "#ffab70",
)
ANCHOR_COLORS = {
    "door": "#8fa3bf",
    "window": "#79b8d9",
    "counter": "#b9a58a",
    "table": "#a88b64",
    "wall": "#9aa3af",
    "object": "#8f9bb3",
    "backdrop": "#7f8ca3",
}
PROP_COLORS = ("#d4a373", "#b5838d", "#a3b18a", "#e9c46a", "#8ecae6", "#cdb4db")

# 环境槽位：彼此中心距离 > 0.42m，且避开人物常用站位与相机常用位置。
ENV_SLOTS: tuple[dict[str, Any], ...] = (
    {"kind": "wall", "hint": "door", "position": (-2.4, 1.1, -0.9), "rotationDeg": (0, 90, 0), "scale": (1.0, 2.2, 0.16)},
    {"kind": "wall", "hint": "window", "position": (-0.8, 1.5, -2.2), "rotationDeg": (0, 0, 0), "scale": (2.2, 1.6, 0.12)},
    {"kind": "box", "hint": "counter", "position": (1.5, 0.475, -1.5), "rotationDeg": (0, 0, 0), "scale": (2.4, 0.95, 0.7)},
    {"kind": "box", "hint": "table", "position": (-1.8, 0.375, -1.9), "rotationDeg": (0, 0, 0), "scale": (1.8, 0.75, 0.9)},
    {"kind": "wall", "hint": "wall", "position": (2.6, 1.2, -2.2), "rotationDeg": (0, 0, 0), "scale": (2.0, 2.4, 0.15)},
    {"kind": "box", "hint": "object", "position": (-2.8, 0.45, -2.3), "rotationDeg": (0, 0, 0), "scale": (0.8, 0.9, 0.8)},
    {"kind": "box", "hint": "object", "position": (0.5, 0.45, -2.9), "rotationDeg": (0, 0, 0), "scale": (0.8, 0.9, 0.8)},
    {"kind": "box", "hint": "object", "position": (3.4, 0.45, -0.5), "rotationDeg": (0, 0, 0), "scale": (0.8, 0.9, 0.8)},
)
PROP_SLOTS: tuple[tuple[float, float], ...] = (
    (2.5, -0.55), (-2.7, -0.35), (1.1, -0.9), (-1.1, -0.95),
    (2.0, -2.0), (0.2, -0.5), (-3.2, -1.2), (3.2, -1.6),
)

# 动作关键词 → Kunpeng 动作 ID。按“文本里最早出现”选择，同位置按本表顺序。
ACTION_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"推开.{0,4}门|推门|开门|拉开门", "open-door"),
    (r"关门|合上门", "close-door"),
    (r"接过|接取|收下|接住", "receive"),
    (r"递给|递交|交给|递过|递出", "hand-over"),
    (r"拿起|捡起|拾起|端起|提起", "pick-up"),
    (r"放下|搁下|放在", "put-down"),
    (r"拥抱|抱住|搂住", "hug"),
    (r"面对面|对峙", "face-to-face"),
    (r"擦肩|经过", "pass-by"),
    (r"跟随|跟上", "follow"),
    (r"闪避|躲开|避开", "dodge"),
    (r"跑|冲进|冲向", "run"),
    (r"快步|大步", "fast-walk"),
    (r"走进|走入|进店|进门|走向|走到|走来|离开|走出|离去|迈向|踱步", "walk"),
    (r"后退|退后|退开", "step-back"),
    (r"上前|靠近|凑近|向前一步", "step-forward"),
    (r"回头|回望", "look-back"),
    (r"抬头|抬眼|仰望", "look-up"),
    (r"低头|垂眼|俯身", "look-down"),
    (r"环顾|四顾|张望", "glance"),
    (r"打量|端详|观察|查看|检查", "inspect"),
    (r"注视|凝视|看向|望向|盯着", "look-at"),
    (r"点头", "nod"),
    (r"摇头", "shake-head"),
    (r"挥手|招手", "wave"),
    (r"抬手|举手", "raise-hand"),
    (r"指向|指着", "point"),
    (r"坐下|落座", "sit"),
    (r"起身|站起|站起来", "stand-up"),
    (r"蹲下|蹲", "crouch"),
    (r"跪下|跪", "kneel"),
    (r"躺下|卧下|躺", "lie-down"),
    (r"跌倒|摔倒|倒下", "fall"),
    (r"爬起", "get-up"),
    (r"说话|开口|说道|问道|回答|喊|叫|笑", "speak"),
    (r"倾听|听", "listen"),
    (r"迟疑|犹豫", "hesitate"),
    (r"鞠躬|行礼", "bow"),
    (r"抱臂|双手抱胸", "cross-arms"),
    (r"叉腰", "hands-on-hips"),
    (r"鼓掌|拍手", "clap"),
    (r"喝茶|喝水|饮酒|饮茶|喝|饮", "drink"),
    (r"电话|手机|接听", "phone"),
    (r"伸手", "reach"),
    (r"拿|握|捧|托|持|端", "hold"),
    (r"敲门|敲", "knock"),
    (r"阅读|看书|读|翻", "read"),
    (r"书写|写", "write"),
    (r"缝纫|缝", "sew"),
    (r"上车|进入车", "enter-car"),
    (r"下车|离开车", "exit-car"),
    (r"等待|等候", "wait"),
    (r"站立|站", "stand"),
)


class PrevisUnavailable(RuntimeError):
    """3D 引擎不可用（Node 版本不满足/引擎文件缺失/启动失败）。"""

    def __init__(self, message: str, *, reason: str = "unavailable") -> None:
        super().__init__(message)
        self.reason = reason


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------


def _hash8(value: str) -> str:
    return hashlib.sha1(value.encode("utf-8")).hexdigest()[:8]


def _safe_id(value: Any, prefix: str = "") -> str:
    text = str(value or "").strip()
    clean = re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-")
    if not clean:
        clean = _hash8(text or prefix or "item")
    if prefix and not clean.startswith(prefix):
        clean = f"{prefix}-{clean}"
    return clean[:80]


def _episode_component(episode_id: str) -> str:
    """把 episode id 变成安全的目录名；不安全字符用稳定短哈希兜底。"""
    text = str(episode_id or "").strip()
    if re.fullmatch(r"[A-Za-z0-9._-]{1,80}", text) and text not in {".", ".."}:
        return text
    return f"ep-{_hash8(text)}"


def normalize_aspect(value: Any, default: str = "16:9") -> str:
    text = str(value or "").strip().replace("：", ":")
    if text in ASPECTS:
        return text
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*:\s*(\d+(?:\.\d+)?)", text)
    if match:
        width, height = float(match.group(1)), float(match.group(2))
        if width > 0 and height > 0:
            ratio = width / height
            if ratio >= 1.5:
                return "16:9"
            if ratio <= 0.8:
                return "9:16"
            if 0.92 <= ratio <= 1.08:
                return "1:1"
            return "4:3"
    return default if default in ASPECTS else "16:9"


def _num(value: Any, default: float) -> float:
    if isinstance(value, bool):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _round3(value: float) -> float:
    return round(float(value) + 0.0, 3)


def _vec(x: float = 0.0, y: float = 0.0, z: float = 0.0) -> dict[str, float]:
    return {"x": _round3(x), "y": _round3(y), "z": _round3(z)}


def _sub(a: dict[str, float], b: dict[str, float]) -> dict[str, float]:
    return {"x": a["x"] - b["x"], "y": a["y"] - b["y"], "z": a["z"] - b["z"]}


def _add(a: dict[str, float], b: dict[str, float]) -> dict[str, float]:
    return {"x": a["x"] + b["x"], "y": a["y"] + b["y"], "z": a["z"] + b["z"]}


def _scale(a: dict[str, float], amount: float) -> dict[str, float]:
    return {"x": a["x"] * amount, "y": a["y"] * amount, "z": a["z"] * amount}


def _norm(a: dict[str, float]) -> dict[str, float]:
    length = math.hypot(a["x"], a["y"], a["z"]) or 1.0
    return {"x": a["x"] / length, "y": a["y"] / length, "z": a["z"] / length}


def _fov_from_focal(focal_mm: float, aspect: str) -> float:
    """按 36mm 传感器宽度换算垂直 FOV（度），与 Kunpeng 的垂直 FOV 口径一致。"""
    focal = _clamp(_num(focal_mm, 35.0), 8.0, 300.0)
    ratio = ASPECT_RATIOS.get(normalize_aspect(aspect), 16 / 9)
    sensor_height = 36.0 / ratio
    fov = 2.0 * math.degrees(math.atan(sensor_height / (2.0 * focal)))
    return round(_clamp(fov, 8.0, 110.0), 2)


def _cast_names_from_contract(contract: dict[str, Any]) -> list[str]:
    names: list[str] = []
    raw = contract.get("cast")
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                name = str(item.get("name") or item.get("characterName") or "").strip()
            else:
                name = str(item or "").strip()
            if name and name not in names:
                names.append(name)
    return names


def _contract_prop_names(contract: dict[str, Any]) -> list[str]:
    names: list[str] = []
    raw = contract.get("props")
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                name = str(item.get("name") or item.get("prop") or "").strip()
            else:
                name = str(item or "").strip()
            if name and name not in names:
                names.append(name)
    return names


def _has_dialogue(contract: dict[str, Any], scene: dict[str, Any]) -> bool:
    for value in (contract.get("dialogue"), scene.get("dialogue")):
        if isinstance(value, str) and value.strip():
            return True
        if isinstance(value, list) and any(str(item).strip() for item in value):
            return True
    return False


# ---------------------------------------------------------------------------
# 场景 → 工程
# ---------------------------------------------------------------------------


def collect_plan(episode: dict[str, Any]) -> dict[str, Any]:
    """读取选中分镜并整理成 3D 适配器中间结构（只读，不写文件）。"""
    episode_id = str(episode.get("id") or "").strip() or "episode"
    title = str(episode.get("title") or "").strip() or episode_id
    cast_meta: dict[str, dict[str, str]] = {}
    cast_order: list[str] = []
    seen_cast: set[str] = set()
    for item in episode.get("cast") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("characterName") or "").strip()
        if not name:
            continue
        meta = cast_meta.setdefault(name, {})
        character_id = str(item.get("characterId") or item.get("character_id") or "").strip()
        if character_id and not meta.get("characterId"):
            meta["characterId"] = character_id
        ref_image = str(item.get("referenceImageId") or "").strip()
        if ref_image and not meta.get("referenceImageId"):
            meta["referenceImageId"] = ref_image
        height = item.get("heightM")
        if height is not None and not meta.get("heightM"):
            try:
                meta["heightM"] = str(_clamp(float(height), 1.2, 2.1))
            except (TypeError, ValueError):
                pass

    # 只为实际出现在选中分镜里的角色搭人偶，避免整部剧的配角堆进舞台。
    def register_cast(name: str) -> None:
        if name and name not in seen_cast:
            seen_cast.add(name)
            cast_order.append(name)
            cast_meta.setdefault(name, {})

    prop_meta: dict[str, str] = {}
    for item in episode.get("props") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if name:
            prop_meta[name] = str(item.get("id") or "").strip()

    shots: list[dict[str, Any]] = []
    warnings: list[str] = []
    anchors: list[str] = []
    location_names: list[str] = []
    prop_names: list[str] = []
    for index, scene in enumerate(selected_scenes(episode)):
        if not isinstance(scene, dict):
            continue
        contract = contract_of(scene, episode)
        staging = staging_from_scene(scene, episode)
        scene_id = str(scene.get("id") or "").strip() or f"scene-{index + 1:02d}"
        scene_title = str(scene.get("title") or "").strip() or scene_id
        names = _cast_names_from_contract(contract)
        for name in names:
            register_cast(name)

        # 从 scene.castRefs / scene.characters 补角色元数据（characterId / lookId）。
        for item in scene.get("castRefs") or []:
            if isinstance(item, dict):
                name = str(item.get("name") or item.get("characterName") or "").strip()
                if not name:
                    continue
                register_cast(name)
                meta = cast_meta.setdefault(name, {})
                character_id = str(item.get("characterId") or "").strip()
                if character_id and not meta.get("characterId"):
                    meta["characterId"] = character_id
                look_id = str(item.get("lookId") or item.get("referenceImageId") or "").strip()
                if look_id and not meta.get("referenceImageId"):
                    meta["referenceImageId"] = look_id
            else:
                name = str(item or "").strip()
                register_cast(name)

        location = contract.get("location") if isinstance(contract.get("location"), dict) else {}
        loc_name = str(location.get("name") or "").strip()
        if loc_name and loc_name not in location_names:
            location_names.append(loc_name)
        for anchor in location.get("anchors") or []:
            text = str(anchor or "").strip()
            if text and text not in anchors:
                anchors.append(text)
        for prop_name in _contract_prop_names(contract):
            if prop_name not in prop_names:
                prop_names.append(prop_name)
        for prop_id in scene.get("propAssetIds") or []:
            pid = str(prop_id or "").strip()
            if not pid:
                continue
            for prop_name, candidate_id in prop_meta.items():
                if candidate_id == pid and prop_name not in prop_names:
                    prop_names.append(prop_name)

        raw_duration = _num(scene.get("duration"), 0.0)
        if raw_duration <= 0:
            raw_duration = _num(contract.get("durationSec"), 0.0)
        if raw_duration <= 0:
            raw_duration = 3.0
            warnings.append(f"{scene_id}「{scene_title}」缺少时长，3D 预演按 3.0 秒处理")
        if raw_duration < 0.25:
            warnings.append(f"{scene_id}「{scene_title}」时长不足 0.25 秒，3D 预演按 0.25 秒处理")
            raw_duration = 0.25
        duration = _round3(raw_duration)

        if not names:
            warnings.append(f"{scene_id}「{scene_title}」未识别到出场人物，3D 舞台只摆场景元素")
        action_text = " ".join(
            part
            for part in (
                str((contract.get("action") or {}).get("main") if isinstance(contract.get("action"), dict) else "").strip(),
                scene_title,
                str(scene.get("action") or "").strip(),
            )
            if part
        )
        dialogue = _has_dialogue(contract, scene)
        shots.append(
            {
                "sceneId": scene_id,
                "title": scene_title,
                "durationSec": duration,
                "contract": contract,
                "staging": staging,
                "castNames": names,
                "actionText": action_text,
                "dialogue": dialogue,
            }
        )

    if shots:
        first_staging = shots[0].get("staging") if isinstance(shots[0].get("staging"), dict) else {}
        aspect = normalize_aspect(
            first_staging.get("aspect") or episode.get("ratio") or episode.get("aspect") or "16:9"
        )
    else:
        aspect = normalize_aspect(episode.get("ratio") or episode.get("aspect") or "16:9")

    cast_list = []
    for idx, name in enumerate(cast_order):
        meta = cast_meta.get(name, {})
        character_id = str(meta.get("characterId") or "").strip()
        cast_list.append(
            {
                "name": name,
                "characterId": character_id,
                "referenceImageId": str(meta.get("referenceImageId") or "").strip(),
                "heightM": _clamp(_num(meta.get("heightM"), 1.68), 1.2, 2.1),
                "color": CAST_PALETTE[int(_hash8(character_id or name), 16) % len(CAST_PALETTE)],
            }
        )
    # 没有锚点时用地点名补一面背景墙，避免舞台只剩悬空人物。
    fallback_backdrop = ""
    if shots and not anchors and location_names:
        fallback_backdrop = location_names[0]
        warnings.append(f"未识别到场景锚点，舞台使用「{fallback_backdrop}」默认背景墙")
    elif shots and not anchors and not location_names:
        warnings.append("未识别到场景锚点或地点，3D 舞台只有人物和道具")

    return {
        "episodeId": episode_id,
        "title": title,
        "aspect": aspect,
        "cast": cast_list,
        "locations": [
            {"id": str(item.get("id") or ""), "name": str(item.get("name") or "")}
            for item in (episode.get("locations") or [])
            if isinstance(item, dict)
        ],
        "props": prop_names,
        "anchors": anchors,
        "locationNames": location_names,
        "fallbackBackdrop": fallback_backdrop,
        "shots": shots,
        "warnings": warnings,
    }


def _classify_anchor(name: str) -> str:
    text = str(name or "")
    if re.search(r"门|入口|店口|门口", text):
        return "door"
    if re.search(r"窗|玻璃", text):
        return "window"
    if re.search(r"柜|吧台|收银|服务台", text):
        return "counter"
    if re.search(r"桌|台面|茶几|床|架", text):
        return "table"
    if re.search(r"墙|背景|幕|壁", text):
        return "wall"
    return "object"


def _actor_positions(count: int) -> list[dict[str, float]]:
    if count <= 0:
        return []
    if count == 1:
        return [_vec(0.0, 0.0, 0.0)]
    if count == 2:
        return [_vec(-0.75, 0.0, 0.0), _vec(0.75, 0.0, 0.0)]
    if count == 3:
        return [_vec(-1.2, 0.0, 0.0), _vec(0.0, 0.0, 0.0), _vec(1.2, 0.0, 0.0)]
    # 固定的 12 个安全站位：避开环境槽位、道具槽位与镜头常用机位。
    slots = (
        (-1.8, 0.0), (-0.6, 0.0), (0.6, 0.0), (1.8, 0.0),
        (-1.8, -0.9), (-0.6, -0.9), (0.6, -0.9), (1.8, -0.9),
        (-1.8, 0.9), (-0.6, 0.9), (0.6, 0.9), (1.8, 0.9),
    )
    positions = [_vec(x, 0.0, z) for x, z in slots[:count]]
    for i in range(len(slots), count):
        extra = i - len(slots)
        row, col = divmod(extra, 4)
        positions.append(_vec(-1.8 + col * 1.2, 0.0, 1.8 + row * 0.9))
    return positions


def _build_cast_elements(plan: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    cast = plan["cast"]
    positions = _actor_positions(len(cast))
    elements: list[dict[str, Any]] = []
    by_name: dict[str, dict[str, Any]] = {}
    for index, item in enumerate(cast):
        name = item["name"]
        character_id = item.get("characterId") or ""
        element_id = f"cast-{_safe_id(character_id or name)}"
        element: dict[str, Any] = {
            "id": element_id,
            "kind": "mannequin",
            "name": name,
            "position": positions[index],
            "rotationDeg": _vec(0.0, 0.0, 0.0),
            "scale": _vec(1.0, 1.0, 1.0),
            "color": item["color"],
            "visible": True,
            "groupId": None,
            "poseId": "stand",
            "joints": {},
            "heightM": round(float(item.get("heightM") or 1.68), 2),
            "identitySource": "workshop" if character_id else "temporary",
            "performanceProfileId": "neutral",
        }
        if character_id:
            element["characterId"] = character_id
        elements.append(element)
        by_name[name] = element
    return elements, by_name


def _build_env_elements(plan: dict[str, Any]) -> list[dict[str, Any]]:
    elements: list[dict[str, Any]] = []
    used_slots: set[int] = set()
    overflow_index = 0
    hint_to_slot = {slot["hint"]: idx for idx, slot in enumerate(ENV_SLOTS)}

    def choose_slot(hint: str) -> dict[str, Any]:
        nonlocal overflow_index
        preferred = hint_to_slot.get(hint)
        if preferred is not None and preferred not in used_slots:
            used_slots.add(preferred)
            return ENV_SLOTS[preferred]
        for idx, slot in enumerate(ENV_SLOTS):
            if idx not in used_slots:
                used_slots.add(idx)
                return slot
        row, col = divmod(overflow_index, 4)
        overflow_index += 1
        fallback = {
            "kind": "box",
            "hint": "object",
            "position": (-1.8 + col * 1.2, 0.22, -3.9 - row * 1.2),
            "rotationDeg": (0, 0, 0),
            "scale": (0.44, 0.44, 0.44),
        }
        return fallback

    for name in plan.get("anchors") or []:
        hint = _classify_anchor(name)
        slot = choose_slot(hint)
        px, py, pz = slot["position"]
        rx, ry, rz = slot["rotationDeg"]
        sx, sy, sz = slot["scale"]
        elements.append(
            {
                "id": f"env-{_hash8(hint + ':' + name)}",
                "kind": slot["kind"],
                "name": name,
                "position": _vec(px, py, pz),
                "rotationDeg": _vec(rx, ry, rz),
                "scale": _vec(sx, sy, sz),
                "color": ANCHOR_COLORS.get(hint, ANCHOR_COLORS["object"]),
                "visible": True,
                "groupId": None,
            }
        )
    backdrop = str(plan.get("fallbackBackdrop") or "").strip()
    if backdrop:
        elements.append(
            {
                "id": f"env-{_hash8('backdrop:' + backdrop)}",
                "kind": "wall",
                "name": f"{backdrop} · 背景墙",
                "position": _vec(0.0, 1.4, -2.8),
                "rotationDeg": _vec(0.0, 0.0, 0.0),
                "scale": _vec(4.5, 2.8, 0.12),
                "color": ANCHOR_COLORS["backdrop"],
                "visible": True,
                "groupId": None,
            }
        )
    return elements


def _build_prop_elements(plan: dict[str, Any]) -> list[dict[str, Any]]:
    elements: list[dict[str, Any]] = []
    for index, name in enumerate(plan.get("props") or []):
        if index < len(PROP_SLOTS):
            x, z = PROP_SLOTS[index]
        else:
            extra = index - len(PROP_SLOTS)
            row, col = divmod(extra, 5)
            x, z = -3.2 + col * 1.3, -2.5 - row * 0.9
        elements.append(
            {
                "id": f"prop-{_hash8(name)}",
                "kind": "box",
                "name": name,
                "position": _vec(x, 0.22, z),
                "rotationDeg": _vec(0.0, 0.0, 0.0),
                "scale": _vec(0.45, 0.4, 0.35),
                "color": PROP_COLORS[index % len(PROP_COLORS)],
                "visible": True,
                "groupId": None,
            }
        )
    return elements


def _base_state(element: dict[str, Any], visible: bool) -> dict[str, Any]:
    return {
        "position": copy.deepcopy(element["position"]),
        "rotationDeg": copy.deepcopy(element["rotationDeg"]),
        "scale": copy.deepcopy(element["scale"]),
        "visible": bool(visible),
    }


def _pick_action(text: str, *, has_dialogue: bool, has_cast: bool) -> tuple[str, bool]:
    body = str(text or "")
    best: tuple[int, int, str] | None = None
    for order, (pattern, action_id) in enumerate(ACTION_PATTERNS):
        match = re.search(pattern, body)
        if not match:
            continue
        candidate = (match.start(), order, action_id)
        if best is None or candidate < best:
            best = candidate
    if best is not None:
        return best[2], True
    if has_cast and has_dialogue:
        return "speak", False
    if has_cast:
        return "idle-breathe", False
    return "", False


def _camera_pose(
    *,
    angle: str,
    target: dict[str, float],
    distance: float,
    has_cast: bool,
) -> tuple[dict[str, float], dict[str, float]]:
    """返回 (position, target)。所有机位都避开场景元素和地面。"""
    target = copy.deepcopy(target)
    dist = _clamp(distance, 0.5, 12.0)
    if not has_cast:
        target["z"] = -1.0
        dist = max(2.6, dist)
    tx, ty, tz = target["x"], target["y"], target["z"]
    if angle == "high_angle":
        pos = _vec(tx, 2.6, tz + dist)
    elif angle == "low_angle":
        pos = _vec(tx, 0.9, tz + dist)
        target["y"] = max(1.1, ty + 0.1)
    elif angle == "top_down":
        pos = _vec(tx, 4.8, tz + max(0.5, min(dist, 2.0) * 0.4))
        target["y"] = max(0.6, ty - 0.2)
    elif angle == "side":
        pos = _vec(tx + dist, 1.55, tz)
    elif angle == "over_shoulder":
        pos = _vec(tx + 0.6, 1.6, tz + max(1.5, dist))
        target["x"] = tx - 0.12
    elif angle == "back":
        pos = _vec(tx + 0.6, 1.6, tz - min(dist, 1.4))
    elif angle == "pov":
        pos = _vec(tx, 1.55, tz + min(dist, 0.75))
        target["y"] = max(1.1, ty + 0.15)
    else:  # eye_level
        pos = _vec(tx, 1.55, tz + dist)
    return pos, target


def _camera_keyframes(
    shot_id: str,
    *,
    position: dict[str, float],
    target: dict[str, float],
    fov: float,
    duration: float,
    move: str,
    distance: float,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    forward = _norm(_sub(target, position))
    # 屏幕右方向 = forward × up（up=(0,1,0)）→ (-fz, 0, fx)
    right = _norm({"x": -forward["z"], "y": 0.0, "z": forward["x"]})
    start_pos = copy.deepcopy(position)
    start_target = copy.deepcopy(target)
    end_pos = copy.deepcopy(position)
    end_target = copy.deepcopy(target)
    end_fov = fov
    dist = _clamp(distance, 0.5, 12.0)
    if move == "push":
        end_pos = _add(position, _scale(forward, _clamp(dist * 0.22, 0.35, 1.4)))
    elif move == "pull":
        end_pos = _add(position, _scale(forward, -_clamp(dist * 0.25, 0.4, 1.5)))
    elif move == "pan-left":
        end_target = _add(target, _scale(right, -_clamp(dist * 0.25, 0.3, 1.0)))
    elif move == "pan-right":
        end_target = _add(target, _scale(right, _clamp(dist * 0.25, 0.3, 1.0)))
    elif move == "tilt-up":
        end_target = _add(target, _vec(0.0, _clamp(dist * 0.2, 0.3, 0.8), 0.0))
    elif move == "tilt-down":
        end_target = _add(target, _vec(0.0, -_clamp(dist * 0.2, 0.3, 0.8), 0.0))
        end_target["y"] = max(0.2, end_target["y"])
    elif move == "tracking":
        end_pos = _add(position, _scale(right, _clamp(dist * 0.35, 0.45, 1.2)))
    elif move == "handheld":
        pass
    # 摄影机/注视点不能落入地面。
    end_pos["y"] = max(0.3, end_pos["y"])
    end_target["y"] = max(0.2, end_target["y"])

    def keyframe(index: int, time_sec: float, pos: dict[str, float], tgt: dict[str, float], note: str = "") -> dict[str, Any]:
        frame: dict[str, Any] = {
            "id": f"ckf-{shot_id}-{index}",
            "timeSec": _round3(time_sec),
            "position": _vec(pos["x"], pos["y"], pos["z"]),
            "target": _vec(tgt["x"], tgt["y"], tgt["z"]),
            "fov": round(float(fov), 2),
            "rollDeg": 0.0,
            "interpolation": "smooth",
            "source": "template",
        }
        if note:
            frame["note"] = note
        return frame

    frames: list[dict[str, Any]] = [keyframe(0, 0.0, start_pos, start_target, "起始机位")]
    if move == "handheld":
        jitter = 0.035
        frames.append(keyframe(1, duration * 0.35, _add(start_pos, _vec(jitter, -jitter * 0.4, 0.0)), start_target, "手持呼吸"))
        frames.append(keyframe(2, duration * 0.68, _add(start_pos, _vec(-jitter * 0.7, jitter * 0.5, 0.0)), start_target, "身体反馈"))
        frames.append(keyframe(3, duration, start_pos, start_target, "结束机位"))
    else:
        frames.append(keyframe(1, duration, end_pos, end_target, "结束机位"))
    end = frames[-1]
    camera_end = {
        "position": copy.deepcopy(end["position"]),
        "target": copy.deepcopy(end["target"]),
        "fov": end["fov"],
        "rollDeg": 0.0,
    }
    return frames, camera_end


def _action_clip(
    *,
    shot_id: str,
    duration: float,
    element: dict[str, Any],
    action_id: str,
    action_text: str,
    has_dialogue: bool,
) -> dict[str, Any]:
    base = copy.deepcopy(element["position"])
    base["y"] = 0.0
    moving = action_id in MOVING_ACTIONS
    if moving:
        if action_id in {"step-forward", "step-back"}:
            offset = _vec(-0.4, 0.0, -0.25)
        else:
            offset = _vec(-0.95, 0.0, -0.6)
        if re.search(r"离开|走出|出去|离去|退场|退后|下车|跑开|退开", action_text):
            from_pos = copy.deepcopy(base)
            to_pos = _add(base, offset)
        else:
            from_pos = _add(base, offset)
            to_pos = copy.deepcopy(base)
        if action_id == "step-back":
            from_pos = copy.deepcopy(base)
            to_pos = _add(base, offset)
        start = 0.0
        dur = min(_round3(max(0.8, duration * 0.65)), 4.0, duration)
        if duration < 0.8:
            dur = duration
    else:
        from_pos = copy.deepcopy(base)
        to_pos = copy.deepcopy(base)
        default_dur = ACTION_DURATIONS.get(action_id, 1.5)
        if action_id == "speak" and not action_text:
            default_dur = max(1.2, min(2.0, duration * 0.5))
        start = 0.2 if duration > 0.7 else 0.0
        dur = min(default_dur, max(0.05, duration - start))
        if dur <= 0:
            start = 0.0
            dur = duration
    dur = _round3(_clamp(dur, 0.05, max(0.05, duration)))
    if start + dur > duration + 0.01:
        dur = _round3(max(0.05, duration - start))
    return {
        "id": f"act-{shot_id}-{element['id']}",
        "elementId": element["id"],
        "action": action_id,
        "startSec": _round3(start),
        "durationSec": dur,
        "from": from_pos,
        "to": to_pos,
        "templateId": action_id,
        "intensity": 1.0,
        "locked": False,
        "source": "agent",
    }


def _canonical_for_digest(project: dict[str, Any]) -> dict[str, Any]:
    canonical = copy.deepcopy(project)
    canonical["createdAt"] = 0
    canonical["updatedAt"] = 0
    for plan in canonical.get("plans") or []:
        plan["createdAt"] = 0
        for shot in plan.get("shots") or []:
            shot["createdAt"] = 0
    return canonical


def project_digest(project: dict[str, Any]) -> str:
    canonical = _canonical_for_digest(project)
    payload = GENERATOR + "\n" + json.dumps(
        canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def build_payload(episode: dict[str, Any], *, now_ms: int | None = None) -> dict[str, Any]:
    """把 episode 映射为 Kunpeng project + meta（纯函数，不写文件）。"""
    plan = collect_plan(episode)
    if not plan["shots"]:
        raise ValueError("当前集没有可用于 3D 预演的镜头（请先保留至少一个分镜）")
    now = int(time.time() * 1000) if now_ms is None else int(now_ms)
    aspect = plan["aspect"]
    cast_elements, cast_by_name = _build_cast_elements(plan)
    env_elements = _build_env_elements(plan)
    prop_elements = _build_prop_elements(plan)
    elements = [*cast_elements, *env_elements, *prop_elements]

    used_shot_ids: set[str] = set()
    shots: list[dict[str, Any]] = []
    scene_summaries: list[dict[str, Any]] = []
    cursor = 0.0
    for index, item in enumerate(plan["shots"]):
        scene_id = item["sceneId"]
        title = item["title"]
        duration = float(item["durationSec"])
        contract = item["contract"]
        staging = item["staging"]
        raw_shot_id = str(scene_id or "").strip()
        if re.fullmatch(r"[A-Za-z0-9._-]{1,80}", raw_shot_id) and raw_shot_id not in used_shot_ids:
            shot_id = raw_shot_id
        else:
            base_id = f"shot-{index + 1:02d}"
            suffix = 2
            shot_id = base_id
            while shot_id in used_shot_ids:
                shot_id = f"{base_id}-{suffix}"
                suffix += 1
        used_shot_ids.add(shot_id)

        visible_names = [name for name in item["castNames"] if name in cast_by_name]
        visible_set = set(visible_names)
        element_states: dict[str, Any] = {}
        for element in cast_elements:
            element_states[element["id"]] = _base_state(element, element["name"] in visible_set)
        for element in env_elements + prop_elements:
            element_states[element["id"]] = _base_state(element, True)

        visible_positions = [cast_by_name[name]["position"] for name in visible_names]
        has_cast = bool(visible_positions)
        target = _vec(
            sum(pos["x"] for pos in visible_positions) / len(visible_positions) if has_cast else 0.0,
            0.0,
            0.0,
        )
        shot_size_raw = str(contract.get("shotSize") or staging.get("shotSize") or "中景")
        shot_size = shot_size_raw if shot_size_raw in SHOT_SCALES else "中景"
        height_by_size = {
            "大远景": 1.0, "远景": 1.0, "全景": 1.05, "中全景": 1.15,
            "中景": 1.2, "中近景": 1.35, "近景": 1.4, "特写": 1.45,
        }
        target["y"] = height_by_size.get(shot_size, 1.2)
        angle = str(contract.get("cameraAngle") or "eye_level")
        if angle not in {"eye_level", "high_angle", "low_angle", "over_shoulder", "pov", "side", "back", "top_down"}:
            angle = "eye_level"
        distance = _clamp(_num(staging.get("distance"), 2.0), 0.5, 12.0)
        position, target = _camera_pose(angle=angle, target=target, distance=distance, has_cast=has_cast)
        focal = _clamp(_num(contract.get("focalLengthMm"), 35.0), 8.0, 300.0)
        fov = _fov_from_focal(focal, aspect)
        contract_move = str(contract.get("cameraMove") or "fixed")
        camera_move = CAMERA_MOVE_MAP.get(contract_move, "static")
        camera_keyframes, camera_end = _camera_keyframes(
            shot_id,
            position=position,
            target=target,
            fov=fov,
            duration=duration,
            move=camera_move,
            distance=distance,
        )

        primary_name = visible_names[0] if visible_names else ""
        primary = cast_by_name.get(primary_name) if primary_name else None
        actions: list[dict[str, Any]] = []
        action_id = ""
        matched = False
        if primary is not None:
            action_id, matched = _pick_action(
                item["actionText"],
                has_dialogue=bool(item.get("dialogue")),
                has_cast=True,
            )
            if action_id in ACTION_IDS:
                actions.append(
                    _action_clip(
                        shot_id=shot_id,
                        duration=duration,
                        element=primary,
                        action_id=action_id,
                        action_text=item["actionText"],
                        has_dialogue=bool(item.get("dialogue")),
                    )
                )
            else:
                action_id = ""

        shot: dict[str, Any] = {
            "id": shot_id,
            "name": f"{index + 1:02d} · {title}",
            "position": position,
            "target": target,
            "fov": fov,
            "rollDeg": 0.0,
            "focalLengthMm": round(focal, 1),
            "shotScale": SHOT_SCALES.get(shot_size, "medium"),
            "aspect": aspect,
            "createdAt": now,
            "startSec": _round3(cursor),
            "durationSec": _round3(duration),
            "cameraEnd": camera_end,
            "cameraMove": camera_move,
            "cameraKeyframes": camera_keyframes,
            "elementStates": element_states,
            "actions": actions,
            "notes": f"来源分镜 {scene_id} · 契约 {contract.get('source') or 'inferred'}",
        }
        if primary is not None:
            shot["primaryElementId"] = primary["id"]
        shots.append(shot)
        scene_summaries.append(
            {
                "sceneId": scene_id,
                "shotId": shot_id,
                "title": title,
                "startSec": _round3(cursor),
                "durationSec": _round3(duration),
                "shotSize": shot_size,
                "cameraAngle": angle,
                "cameraMove": contract_move,
                "engineCameraMove": camera_move,
                "focalLengthMm": round(focal, 1),
                "fov": fov,
                "action": action_id,
                "actionLabel": str(
                    (contract.get("action") or {}).get("main")
                    if isinstance(contract.get("action"), dict)
                    else scene_id
                )
                or "未识别动作",
                "actionMatched": matched,
                "cast": visible_names,
                "contractSource": str(contract.get("source") or "inferred"),
            }
        )
        cursor += duration

    total = _round3(cursor)
    plan_id = "plan-main"
    project: dict[str, Any] = {
        "version": 1,
        "id": f"previs-{_safe_id(plan['episodeId'])}",
        "name": f"{plan['title']} · 3D 白模预演",
        "aspect": aspect,
        "elements": elements,
        "plans": [
            {
                "id": plan_id,
                "name": "整集预演",
                "summary": f"{len(shots)} 镜 · {total:.1f} 秒 · 白模机位与走位",
                "createdAt": now,
                "shots": shots,
            }
        ],
        "activePlanId": plan_id,
        "activeShotId": shots[0]["id"],
        "currentFrame": 0,
        "createdAt": now,
        "updatedAt": now,
    }
    digest = project_digest(project)
    generated_at = (
        datetime.fromtimestamp(now / 1000.0).astimezone().isoformat(timespec="seconds")
        if now_ms is not None
        else now_iso()
    )
    meta: dict[str, Any] = {
        "schemaVersion": SCHEMA_VERSION,
        "generator": GENERATOR,
        "engine": {
            "name": ENGINE_NAME,
            "version": ENGINE_VERSION,
            "commit": ENGINE_COMMIT,
            "license": ENGINE_LICENSE,
        },
        "episodeId": plan["episodeId"],
        "title": plan["title"],
        "aspect": aspect,
        "sourceDigest": digest,
        "generatedAt": generated_at,
        "sceneCount": len(shots),
        "totalSeconds": total,
        "scenes": scene_summaries,
        "warnings": plan["warnings"],
        "aspectSource": "staging",
    }
    return {"project": project, "meta": meta, "plan": plan}


# ---------------------------------------------------------------------------
# 工程校验 / 落盘 / 状态
# ---------------------------------------------------------------------------


def validate_project(project: Any) -> list[str]:
    """Python 侧的工程结构校验（对齐 Kunpeng validateProject 的关键约束）。"""
    issues: list[str] = []
    if not isinstance(project, dict):
        return ["工程必须是 JSON 对象"]
    if project.get("version") != 1:
        issues.append(f"不支持的工程版本：{project.get('version')}")
    if project.get("aspect") not in ASPECTS:
        issues.append(f"不支持的画幅：{project.get('aspect')}")
    elements = project.get("elements")
    if not isinstance(elements, list) or not elements:
        issues.append("工程没有舞台元素")
        elements = []
    element_ids: set[str] = set()
    for element in elements:
        if not isinstance(element, dict):
            issues.append("舞台元素格式无效")
            continue
        element_id = str(element.get("id") or "")
        if not element_id:
            issues.append("舞台元素缺少 id")
        elif element_id in element_ids:
            issues.append(f"重复的元素 id：{element_id}")
        element_ids.add(element_id)
        if element.get("kind") not in {"box", "sphere", "cylinder", "wall", "mannequin", "billboard", "crowd"}:
            issues.append(f"元素 {element_id} 类型无效：{element.get('kind')}")
        for field in ("position", "rotationDeg", "scale"):
            vec = element.get(field)
            if not isinstance(vec, dict) or not all(isinstance(vec.get(axis), (int, float)) for axis in ("x", "y", "z")):
                issues.append(f"元素 {element_id} 的 {field} 无效")
        if element.get("kind") == "mannequin":
            for field in ("poseId", "joints", "heightM", "identitySource"):
                if field not in element:
                    issues.append(f"人偶 {element_id} 缺少 {field}")
    plans = project.get("plans")
    if not isinstance(plans, list) or not plans:
        issues.append("工程没有导演方案")
        plans = []
    shot_ids: set[str] = set()
    for plan in plans:
        if not isinstance(plan, dict):
            issues.append("导演方案格式无效")
            continue
        shots = plan.get("shots")
        if not isinstance(shots, list) or not shots:
            issues.append(f"方案 {plan.get('id')} 没有镜头")
            continue
        for shot in shots:
            if not isinstance(shot, dict):
                issues.append("镜头格式无效")
                continue
            shot_id = str(shot.get("id") or "")
            if not shot_id:
                issues.append("镜头缺少 id")
            elif shot_id in shot_ids:
                issues.append(f"重复的镜头 id：{shot_id}")
            shot_ids.add(shot_id)
            duration = _num(shot.get("durationSec"), 0.0)
            if duration < 0.25:
                issues.append(f"镜头 {shot_id} 时长过短（{duration}）")
            if shot.get("cameraMove") not in CAMERA_MOVES:
                issues.append(f"镜头 {shot_id} 运镜无效：{shot.get('cameraMove')}")
            if shot.get("aspect") not in ASPECTS:
                issues.append(f"镜头 {shot_id} 画幅无效：{shot.get('aspect')}")
            position = shot.get("position") if isinstance(shot.get("position"), dict) else {}
            camera_end = shot.get("cameraEnd") if isinstance(shot.get("cameraEnd"), dict) else {}
            end_position = camera_end.get("position") if isinstance(camera_end.get("position"), dict) else {}
            if _num(position.get("y"), 0.0) < 0.05:
                issues.append(f"镜头 {shot_id} 摄影机进入地面")
            if _num(end_position.get("y"), 0.0) < 0.05:
                issues.append(f"镜头 {shot_id} 结束机位进入地面")
            fov = _num(shot.get("fov"), 0.0)
            if not 1.0 <= fov <= 179.0:
                issues.append(f"镜头 {shot_id} FOV 无效：{fov}")
            states = shot.get("elementStates")
            if not isinstance(states, dict):
                issues.append(f"镜头 {shot_id} 缺少 elementStates")
                states = {}
            for action in shot.get("actions") or []:
                if not isinstance(action, dict):
                    issues.append(f"镜头 {shot_id} 动作格式无效")
                    continue
                if action.get("elementId") not in element_ids:
                    issues.append(f"镜头 {shot_id} 动作引用不存在的元素：{action.get('elementId')}")
                if action.get("action") not in ACTION_IDS:
                    issues.append(f"镜头 {shot_id} 动作无效：{action.get('action')}")
                start = _num(action.get("startSec"), 0.0)
                act_duration = _num(action.get("durationSec"), 0.0)
                if start < 0 or start + act_duration > duration + 0.01:
                    issues.append(f"镜头 {shot_id} 动作超出镜头时长")
                for field in ("from", "to"):
                    vec = action.get(field)
                    if not isinstance(vec, dict) or _num(vec.get("y"), -1.0) < 0:
                        issues.append(f"镜头 {shot_id} 动作 {field} 进入地面或格式无效")
                path_dist = 0.0
                if isinstance(action.get("from"), dict) and isinstance(action.get("to"), dict):
                    path_dist = math.hypot(
                        _num(action["to"].get("x"), 0.0) - _num(action["from"].get("x"), 0.0),
                        _num(action["to"].get("z"), 0.0) - _num(action["from"].get("z"), 0.0),
                    )
                if action.get("action") in MOVING_ACTIONS and path_dist < 0.15:
                    issues.append(f"镜头 {shot_id} 移动动作 {action.get('action')} 没有路径")
                if path_dist / max(act_duration, 0.01) > 6:
                    issues.append(f"镜头 {shot_id} 动作移动速度异常")
            for keyframe in shot.get("cameraKeyframes") or []:
                if not isinstance(keyframe, dict):
                    continue
                k_time = _num(keyframe.get("timeSec"), 0.0)
                if k_time < 0 or k_time > duration + 0.01:
                    issues.append(f"镜头 {shot_id} 相机关键帧超出镜头时长")
                k_pos = keyframe.get("position") if isinstance(keyframe.get("position"), dict) else {}
                if _num(k_pos.get("y"), 0.0) < 0.05:
                    issues.append(f"镜头 {shot_id} 相机关键帧进入地面")
            # 可见元素重叠/相机碰撞（与 Kunpeng inspect 同口径）
            visible: list[tuple[dict[str, Any], dict[str, Any]]] = []
            for element in elements:
                state = states.get(element.get("id")) if isinstance(states, dict) else None
                if isinstance(state, dict) and state.get("visible") is False:
                    continue
                pos = state.get("position") if isinstance(state, dict) and isinstance(state.get("position"), dict) else element.get("position")
                if isinstance(pos, dict):
                    visible.append((element, pos))
            if position:
                for element, pos in visible:
                    cam_dist = math.sqrt(
                        (_num(position.get("x"), 0.0) - _num(pos.get("x"), 0.0)) ** 2
                        + (_num(position.get("y"), 0.0) - _num(pos.get("y"), 0.0)) ** 2
                        + (_num(position.get("z"), 0.0) - _num(pos.get("z"), 0.0)) ** 2
                    )
                    if cam_dist < 0.65:
                        issues.append(f"镜头 {shot_id} 摄影机与「{element.get('name')}」碰撞")
            for left in range(len(visible)):
                for right in range(left + 1, len(visible)):
                    a_element, a_pos = visible[left]
                    b_element, b_pos = visible[right]
                    distance = math.hypot(
                        _num(a_pos.get("x"), 0.0) - _num(b_pos.get("x"), 0.0),
                        _num(a_pos.get("z"), 0.0) - _num(b_pos.get("z"), 0.0),
                    )
                    if distance < 0.42:
                        issues.append(
                            f"镜头 {shot_id}「{a_element.get('name')}」与「{b_element.get('name')}」位置重叠"
                        )
    return issues


def _backup_dir(out_dir: Path) -> Path:
    backups = out_dir / "backups"
    backups.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    target = backups / stamp
    counter = 2
    while target.exists():
        target = backups / f"{stamp}-{counter}"
        counter += 1
    target.mkdir(parents=True, exist_ok=True)
    return target


def _prune_backups(out_dir: Path, keep: int = 10) -> None:
    backups = out_dir / "backups"
    if not backups.is_dir():
        return
    dirs = sorted([p for p in backups.iterdir() if p.is_dir()], key=lambda p: p.name)
    for old in dirs[:-keep] if len(dirs) > keep else []:
        shutil.rmtree(old, ignore_errors=True)


def list_backups(out_dir: str | Path) -> list[str]:
    backups = Path(out_dir) / "backups"
    if not backups.is_dir():
        return []
    return sorted(p.name for p in backups.iterdir() if p.is_dir())


def _write_payload_files(
    out_dir: str | Path,
    payload: dict[str, Any],
    *,
    force: bool = False,
    mode: str = "storyboard",
) -> dict[str, Any]:
    """把已构建的 project/meta 落盘；同 digest 不覆盖，覆盖前备份。"""
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    project_path = out_path / "project.json"
    meta_path = out_path / "meta.json"
    project, meta = payload["project"], payload["meta"]
    digest = meta["sourceDigest"]
    issues = validate_project(project)
    if issues:
        raise ValueError("3D 预演工程校验未通过：" + "；".join(issues[:6]))

    existing_project = read_json(project_path, None)
    existing_meta = read_json(meta_path, None)
    has_existing_project = isinstance(existing_project, dict)
    same_source = (
        has_existing_project
        and isinstance(existing_meta, dict)
        and str(existing_meta.get("episodeId") or "") == str(meta.get("episodeId") or "")
        and str(existing_meta.get("sourceDigest") or "") == digest
        and str(existing_meta.get("generator") or "") == GENERATOR
        and existing_meta.get("schemaVersion") == SCHEMA_VERSION
        and str(existing_meta.get("mode") or "storyboard") == mode
    )
    if same_source and not force:
        return {
            "written": False,
            "skipped": True,
            "reason": "unchanged",
            "digest": digest,
            "backup": "",
            "projectPath": str(project_path),
            "metaPath": str(meta_path),
            "meta": existing_meta,
        }

    backup_rel = ""
    if project_path.exists() or meta_path.exists():
        backup = _backup_dir(out_path)
        if project_path.is_file():
            shutil.copy2(project_path, backup / "project.json")
        if meta_path.is_file():
            shutil.copy2(meta_path, backup / "meta.json")
        backup_rel = str(backup.relative_to(out_path))
        _prune_backups(out_path)

    atomic_write_json(project_path, project)
    atomic_write_json(meta_path, meta)
    return {
        "written": True,
        "skipped": False,
        "reason": "rebuilt" if (backup_rel or has_existing_project) else "created",
        "digest": digest,
        "backup": backup_rel,
        "projectPath": str(project_path),
        "metaPath": str(meta_path),
        "meta": meta,
    }


def write_project(
    out_dir: str | Path,
    episode: dict[str, Any],
    *,
    force: bool = False,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """构建并落盘 project.json / meta.json；同 digest 不覆盖，覆盖前备份。"""
    payload = build_payload(episode, now_ms=now_ms)
    return _write_payload_files(out_dir, payload, force=force, mode="storyboard")


def _inspect_saved_project(
    out_path: Path,
    *,
    episode_id: str,
    planned_count: int,
    planned_total: float,
    fresh_meta: dict[str, Any],
    current_digest: str,
    mode: str = "storyboard",
) -> dict[str, Any]:
    """对比磁盘上的工程与当前 payload，给 storyboard/world 两种模式共用。"""
    project_path = out_path / "project.json"
    meta_path = out_path / "meta.json"
    existing_project = read_json(project_path, None)
    existing_meta = read_json(meta_path, None)

    if not project_path.exists() and not meta_path.exists():
        status = "none"
        saved_meta: dict[str, Any] = {}
    elif not project_path.exists() or not meta_path.exists():
        status = "stale"
        saved_meta = existing_meta if isinstance(existing_meta, dict) else {}
    elif not isinstance(existing_project, dict) or not isinstance(existing_meta, dict):
        status = "stale"
        saved_meta = existing_meta if isinstance(existing_meta, dict) else {}
    else:
        saved_meta = existing_meta
        same_episode = str(saved_meta.get("episodeId") or "") == episode_id
        same_digest = str(saved_meta.get("sourceDigest") or "") == current_digest
        same_generator = (
            str(saved_meta.get("generator") or "") == GENERATOR
            and saved_meta.get("schemaVersion") == SCHEMA_VERSION
            and str(saved_meta.get("mode") or "storyboard") == mode
        )
        status = "ready" if (same_episode and same_digest and same_generator) else "stale"

    if saved_meta:
        scene_count = int(_num(saved_meta.get("sceneCount"), planned_count))
        total_seconds = _round3(_num(saved_meta.get("totalSeconds"), planned_total))
        scenes = saved_meta.get("scenes") if isinstance(saved_meta.get("scenes"), list) else []
        warnings = [str(item) for item in (saved_meta.get("warnings") or []) if str(item).strip()]
        saved_digest = str(saved_meta.get("sourceDigest") or "")
        generated_at = str(saved_meta.get("generatedAt") or "")
    else:
        scene_count = planned_count
        total_seconds = planned_total
        scenes = []
        warnings = list(fresh_meta.get("warnings") or [])
        saved_digest = ""
        generated_at = ""

    if status == "stale" and not saved_digest:
        warnings = list(fresh_meta.get("warnings") or [])
    return {
        "status": status,
        "sceneCount": scene_count,
        "totalSeconds": total_seconds,
        "digest": saved_digest,
        "currentDigest": current_digest,
        "stale": status == "stale",
        "scenes": scenes,
        "warnings": warnings,
        "generatedAt": generated_at,
    }


def state(episode: dict[str, Any], out_dir: str | Path) -> dict[str, Any]:
    """返回某集 3D 白模预演状态（只读，不启动 sidecar）。"""
    if not isinstance(episode, dict):
        raise ValueError("episode 必须是对象")
    episode_id = str(episode.get("id") or "").strip() or "episode"
    out_path = Path(out_dir)
    project_path = out_path / "project.json"
    meta_path = out_path / "meta.json"
    plan = collect_plan(episode)
    planned_count = len(plan["shots"])
    planned_total = _round3(sum(float(item["durationSec"]) for item in plan["shots"]))
    backups = list_backups(out_path)

    base: dict[str, Any] = {
        "episodeId": episode_id,
        "title": plan["title"],
        "aspect": plan["aspect"],
        "outputDir": str(out_path),
        "projectPath": str(project_path),
        "metaPath": str(meta_path),
        "plannedSceneCount": planned_count,
        "plannedTotalSeconds": planned_total,
        "backups": len(backups),
        "latestBackup": backups[-1] if backups else "",
        "generatedAt": "",
        "engineVersion": ENGINE_VERSION,
        "generator": GENERATOR,
    }
    if planned_count == 0:
        base.update(
            {
                "status": "empty",
                "sceneCount": 0,
                "totalSeconds": 0.0,
                "digest": "",
                "currentDigest": "",
                "stale": False,
                "scenes": [],
                "warnings": ["当前集没有参与 3D 预演的镜头"],
            }
        )
        return base

    payload = build_payload(episode, now_ms=0)
    fresh_meta = payload["meta"]
    snapshot = _inspect_saved_project(
        out_path,
        episode_id=episode_id,
        planned_count=planned_count,
        planned_total=planned_total,
        fresh_meta=fresh_meta,
        current_digest=str(fresh_meta["sourceDigest"]),
        mode="storyboard",
    )
    base.update(snapshot)
    return base


# ---------------------------------------------------------------------------
# Sidecar 进程管理
# ---------------------------------------------------------------------------


def default_engine_path(config: Any) -> Path:
    return Path(config.project_root) / "vendor" / "kunpeng-director" / "dist" / "mcp-server.js"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _tail_text(path: Path, limit: int = 500) -> str:
    try:
        raw = path.read_bytes()
    except OSError:
        return ""
    text = raw[-limit * 4:].decode("utf-8", errors="replace")
    text = re.sub(r"\s+", " ", text).strip()
    return text[-limit:]


class PrevisService:
    """每集一个本地 Kunpeng sidecar 生命周期管理 + 预演状态/构建入口。"""

    def __init__(
        self,
        config: Any,
        episodes: Any,
        *,
        node_bin: str | None = None,
        engine_path: str | Path | None = None,
        start_timeout: float = 15.0,
    ) -> None:
        self.config = config
        self.episodes = episodes
        self.lock = threading.RLock()
        self._node_override = node_bin
        self._engine_path = Path(engine_path) if engine_path else default_engine_path(config)
        self.start_timeout = float(start_timeout)
        self._stages: dict[str, dict[str, Any]] = {}
        atexit.register(self.stop_all)

    # -- paths / process table ------------------------------------------------
    def dir_for(self, episode_id: str) -> Path:
        return Path(self.config.previs_dir) / _episode_component(episode_id)

    def world_dir_for(self, episode_id: str) -> Path:
        """原文世界白模独立目录，避免与分镜白模互相覆盖。"""
        return self.dir_for(episode_id) / "world"

    @staticmethod
    def _stage_key(episode_id: str, mode: str = "storyboard") -> str:
        return episode_id if mode == "storyboard" else f"{episode_id}::world"

    def _node_candidates(self) -> list[str]:
        if self._node_override:
            return [str(self._node_override)]
        env_node = str(os.environ.get("BANZHUAN_PREVIS_NODE") or "").strip()
        if env_node:
            return [env_node]
        found = shutil.which("node")
        candidates = [found] if found else []
        for path in (
            "/opt/homebrew/bin/node",
            "/usr/local/bin/node",
            r"C:\Program Files\nodejs\node.exe",
            r"C:\Program Files (x86)\nodejs\node.exe",
        ):
            if path not in candidates and os.path.isfile(path):
                candidates.append(path)
        return candidates

    def _probe_node(self) -> dict[str, Any]:
        candidates = self._node_candidates()
        if not candidates:
            return {
                "available": False,
                "path": "",
                "version": "",
                "reason": "未找到 Node.js 20+；请安装 Node.js 或设置 BANZHUAN_PREVIS_NODE 后再打开 3D 舞台",
            }
        node = candidates[0]
        if not os.path.isfile(node):
            return {
                "available": False,
                "path": node,
                "version": "",
                "reason": f"Node.js 不存在：{node}",
            }
        try:
            result = subprocess.run(
                [node, "--version"],
                capture_output=True,
                text=True,
                timeout=4,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return {
                "available": False,
                "path": node,
                "version": "",
                "reason": f"Node.js 无法运行：{exc}",
            }
        version = (result.stdout or result.stderr or "").strip().splitlines()[0] if (result.stdout or result.stderr) else ""
        match = re.search(r"v?(\d+)\.(\d+)\.(\d+)", version)
        if result.returncode != 0 or not match:
            return {
                "available": False,
                "path": node,
                "version": version,
                "reason": f"Node.js 版本探测失败：{(result.stderr or version or '').strip()[:160]}",
            }
        major = int(match.group(1))
        if major < 20:
            return {
                "available": False,
                "path": node,
                "version": version,
                "reason": f"需要 Node.js 20+，当前是 {version}",
            }
        return {"available": True, "path": node, "version": version, "reason": ""}

    def engine_info(self) -> dict[str, Any]:
        node = self._probe_node()
        engine_ok = self._engine_path.is_file() and (self._engine_path.parent / "web" / "index.html").is_file()
        reason = ""
        available = True
        if not engine_ok:
            available = False
            reason = "未找到内置 Kunpeng 3D 引擎（vendor/kunpeng-director/dist/mcp-server.js）"
        elif not node.get("available"):
            available = False
            reason = str(node.get("reason") or "Node.js 不可用")
        return {
            "name": ENGINE_NAME,
            "version": ENGINE_VERSION,
            "commit": ENGINE_COMMIT,
            "license": ENGINE_LICENSE,
            "available": available,
            "node": {
                "available": bool(node.get("available")),
                "version": str(node.get("version") or ""),
                "path": str(node.get("path") or ""),
            },
            "reason": reason,
        }

    def _require_engine(self) -> str:
        info = self.engine_info()
        if not info["available"]:
            raise PrevisUnavailable(str(info.get("reason") or "3D 引擎不可用"))
        node = info.get("node") if isinstance(info.get("node"), dict) else {}
        return str(node.get("path") or "")

    # -- stage lifecycle ------------------------------------------------------
    def _terminate_entry(self, entry: dict[str, Any]) -> None:
        proc = entry.get("proc")
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        try:
                            proc.wait(timeout=2)
                        except subprocess.TimeoutExpired:
                            pass
            except OSError:
                pass
        log_handle = entry.get("log")
        if log_handle is not None:
            try:
                log_handle.close()
            except OSError:
                pass

    def _live_entry(self, episode_id: str) -> dict[str, Any] | None:
        entry = self._stages.get(episode_id)
        if not entry:
            return None
        proc = entry.get("proc")
        if proc is not None and proc.poll() is None:
            return entry
        self._stages.pop(episode_id, None)
        self._terminate_entry(entry)
        return None

    def _public_stage(self, episode_id: str, mode: str = "storyboard") -> dict[str, Any]:
        with self.lock:
            entry = self._live_entry(self._stage_key(episode_id, mode))
            if not entry:
                return {"running": False, "url": None, "port": None, "pid": None}
            return {
                "running": True,
                "url": entry["url"],
                "port": entry["port"],
                "pid": entry["proc"].pid if entry.get("proc") is not None else None,
            }

    def _health_ok(self, port: int) -> bool:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(f"http://127.0.0.1:{port}/api/health", timeout=0.6) as response:
                if response.status != 200:
                    return False
                data = json.loads(response.read().decode("utf-8"))
                return bool(isinstance(data, dict) and data.get("ok"))
        except Exception:  # noqa: BLE001
            return False

    def _spawn_stage(
        self,
        episode_id: str,
        out_dir: Path,
        node: str,
        *,
        mode: str = "storyboard",
    ) -> dict[str, Any]:
        key = self._stage_key(episode_id, mode)
        port = _free_port()
        url = f"http://127.0.0.1:{port}/"
        log_path = out_dir / "stage.log"
        try:
            log_handle = open(log_path, "wb")
        except OSError:
            log_handle = None
        env = os.environ.copy()
        env["KUNPENG_DIRECTOR_HOME"] = str(out_dir)
        kwargs: dict[str, Any] = {}
        if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        try:
            proc = subprocess.Popen(
                [node, str(self._engine_path), "--http", str(port)],
                cwd=str(out_dir),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log_handle if log_handle is not None else subprocess.DEVNULL,
                stderr=subprocess.STDOUT if log_handle is not None else subprocess.DEVNULL,
                **kwargs,
            )
        except OSError as exc:
            if log_handle is not None:
                try:
                    log_handle.close()
                except OSError:
                    pass
            raise PrevisUnavailable(f"3D 舞台启动失败：{exc}", reason="start_failed") from exc
        entry: dict[str, Any] = {
            "proc": proc,
            "port": port,
            "url": url,
            "home": str(out_dir),
            "logPath": str(log_path),
            "log": log_handle,
            "startedAt": time.time(),
        }
        self._stages[key] = entry
        deadline = time.monotonic() + max(1.0, self.start_timeout)
        failure = ""
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                failure = f"3D 舞台进程提前退出（退出码 {proc.returncode}）"
                break
            if self._health_ok(port):
                return entry
            time.sleep(0.1)
        else:
            failure = "等待 3D 舞台就绪超时"
        self._stages.pop(key, None)
        self._terminate_entry(entry)
        tail = _tail_text(log_path)
        message = failure + (f"：{tail}" if tail else "")
        raise PrevisUnavailable(message[:600], reason="start_failed")

    def _chapter_text_for(self, episode: dict[str, Any], episode_id: str) -> str:
        getter = getattr(self.episodes, "chapter_text", None)
        if callable(getter):
            try:
                text = getter(episode_id)
            except Exception:  # noqa: BLE001 - vault 缺章节文件时回退 episode 内联原文
                text = ""
            if isinstance(text, str) and text.strip():
                return text
        text = episode.get("chapter") if isinstance(episode, dict) else ""
        return text if isinstance(text, str) else ""

    def _combined_state(self, episode: dict[str, Any], episode_id: str) -> dict[str, Any]:
        from . import previs_world

        current = state(episode, self.dir_for(episode_id))
        engine = self.engine_info()
        current["engine"] = engine
        current["stage"] = self._public_stage(episode_id, "storyboard")
        chapter_text = self._chapter_text_for(episode, episode_id)
        world = previs_world.world_state(episode, chapter_text, self.world_dir_for(episode_id))
        world["engine"] = engine
        world["stage"] = self._public_stage(episode_id, "chapter-world")
        current["mode"] = (
            "storyboard"
            if current.get("status") != "empty"
            else ("chapter-world" if world.get("available") else "storyboard")
        )
        current["world"] = world
        return current

    def _state_for(self, episode: dict[str, Any], episode_id: str) -> dict[str, Any]:
        return self._combined_state(episode, episode_id)

    # -- public API -----------------------------------------------------------
    def state(self, episode_id: str) -> dict[str, Any]:
        episode = self.episodes.get(episode_id)
        return self._combined_state(episode, episode_id)

    def open_stage(
        self,
        episode_id: str,
        *,
        force: bool = False,
        mode: str = "storyboard",
    ) -> dict[str, Any]:
        if mode not in {"storyboard", "chapter-world"}:
            raise ValueError(f"不支持的 3D 预演模式：{mode}")
        with self.lock:
            node = self._require_engine()
            episode = self.episodes.get(episode_id)
            if mode == "chapter-world":
                from . import previs_world

                chapter_text = self._chapter_text_for(episode, episode_id)
                out_dir = self.world_dir_for(episode_id)
                out_dir.mkdir(parents=True, exist_ok=True)
                result = previs_world.write_world_project(
                    out_dir, episode, chapter_text, force=force
                )
                key = self._stage_key(episode_id, mode)
                entry = self._live_entry(key)
                if entry is None:
                    self._spawn_stage(episode_id, out_dir, node, mode=mode)
                current = self._combined_state(episode, episode_id)
                build = {
                    "written": bool(result.get("written")),
                    "skipped": bool(result.get("skipped")),
                    "reason": str(result.get("reason") or ""),
                    "backup": str(result.get("backup") or ""),
                    "digest": str(result.get("digest") or ""),
                }
                current["build"] = build
                if isinstance(current.get("world"), dict):
                    current["world"]["build"] = dict(build)
                return current
            out_dir = self.dir_for(episode_id)
            out_dir.mkdir(parents=True, exist_ok=True)
            result = write_project(out_dir, episode, force=force)
            entry = self._live_entry(episode_id)
            if entry is None:
                self._spawn_stage(episode_id, out_dir, node)
            current = self._combined_state(episode, episode_id)
            current["build"] = {
                "written": bool(result.get("written")),
                "skipped": bool(result.get("skipped")),
                "reason": str(result.get("reason") or ""),
                "backup": str(result.get("backup") or ""),
                "digest": str(result.get("digest") or ""),
            }
            return current

    def stop_stage(self, episode_id: str, *, mode: str = "storyboard") -> dict[str, Any]:
        with self.lock:
            episode = self.episodes.get(episode_id)
            entry = self._stages.pop(self._stage_key(episode_id, mode), None)
            if entry is not None:
                self._terminate_entry(entry)
            return self._combined_state(episode, episode_id)

    def stop_all(self) -> None:
        with self.lock:
            entries = list(self._stages.items())
            self._stages.clear()
        for _episode_id, entry in entries:
            self._terminate_entry(entry)

"""Pipeline stage: qa.

Extracted from the former 595 KB pipeline.py. Methods operate on the same
EpisodeService instance via mixin inheritance.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .. import tone as tone_layer
from .. import voice as voice_layer
from .. import speech as speech_layer
from .. import timing as timing_layer
from .. import frame_check
from .. import voice_style
from .. import shot_contract as shot_contract_layer
from ..seed_audio import SeedAudioClient, extract_audio
from .. import composite as composite_layer
from .. import graphic as graphic_layer
from ..config import Config
from ..gallery import Gallery
from ..people import AGE_BAND_LABELS, AGE_BAND_WORDS, FEMALE_WORDS, MALE_WORDS, age_band_of, gender_of
from ..assets import AssetService
from ..bible import CharacterBibleService
from ..cost import CostService
from .. import director_styles as director_style_layer
from .. import shot_lod as shot_lod_layer
from .. import world_culture as world_culture_layer
from ..director import action_plan_for_beat, format_action_plan, format_rules, rules_for
from ..graphic import detect as detect_graphic_blocks
from ..gag import (
    ability_line as gag_ability_line,
    coerce_enabled,
    gag_enabled,
    image_lines as gag_image_lines,
    merge_negative as gag_merge_negative,
    negative_extra as gag_negative_extra,
    normalize_gag as gag_normalize,
    performance_clause as gag_performance_clause,
    video_lines as gag_video_lines,
)
from ..style_bible import StyleBibleService
from ..looks import compose_look, compose_outfit, look_text, normalize_face_body
from ..providers import (
    ArkClient,
    DeepSeekClient,
    ImageGenerationService,
    ProviderError,
    build_text_provider,
    _extract_video_url,
    _normalize_status,
)
from ..store import Character, Library
from ..taste import TasteStore
from ..staging import (
    framing_lock as staging_framing_lock,
    staging_from_scene,
    validate_scene as validate_scene_staging,
)
from ..styles import (
    CHARACTER_SHEET_TAIL,
    DEFAULT_STYLE_KEY,
    PROPORTION_HALF,
    infer_style_key,
    normalize_style_key,
    resolve_style,
    strip_composition,
    strip_pose,
    strip_style_words,
    style_character,
    style_conflict_words,
    style_negative,
    style_revision,
    style_scene,
    style_scene_line,
    style_visual,
    style_visual_line,
)
from ..utils import atomic_write_json, atomic_write_text, clip_text, now_iso, read_json, split_list
from .common import *  # noqa: F401,F403


class QaMixin:
    def frame_consistency(self, episode_id: str, scene_id: str) -> dict[str, Any]:
        """比这一镜锁定的首帧和尾帧（本地像素比较，不花钱）。"""
        with self.lock:
            episode = self._load(episode_id)
            scene = next(
                (item for item in (episode.get("scenes") or []) if str(item.get("id")) == str(scene_id)),
                None,
            )
            if not scene:
                raise KeyError("分镜不存在")
            first_id = str(scene.get("firstFrameImageId") or "").strip()
            last_id = str(scene.get("lastFrameImageId") or "").strip()
            if not first_id or not last_id:
                raise ValueError("这一镜还没有同时锁定首帧和尾帧")
            first_image = self.library.get_image(first_id)
            last_image = self.library.get_image(last_id)
            if not first_image or not last_image:
                raise ValueError("首帧或尾帧的图片文件不存在")
            first_path = self.config.images_dir / first_image.file
            last_path = self.config.images_dir / last_image.file
            result = frame_check.compare(first_path, last_path)
            result.update(
                {
                    "sceneId": str(scene.get("id") or ""),
                    "firstFrameImageId": first_id,
                    "lastFrameImageId": last_id,
                    "frameMode": self._frame_mode(scene),
                }
            )
            return result

    def validate_scenes(
        self,
        episode: dict[str, Any],
        scene_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """Pre-flight checks before spending money on Seedance."""
        self._ensure_asset_ids(episode)
        selected = {str(scene_id) for scene_id in (scene_ids or []) if str(scene_id).strip()}
        scenes: list[dict[str, Any]] = []
        for scene in episode.get("scenes") or []:
            if not isinstance(scene, dict) or scene.get("trashed"):
                continue
            if selected:
                if str(scene.get("id")) in selected:
                    scenes.append(scene)
            elif scene.get("selected", True) and scene.get("status") not in {
                "succeeded",
                "queued",
                "running",
            }:
                scenes.append(scene)
        cast_by_name = {
            str(member.get("name")): member
            for member in (episode.get("cast") or [])
            if isinstance(member, dict)
        }
        current_style = _episode_style_key(episode)
        current_label = resolve_style(current_style)["label"]
        beats_by_id = {
            str(beat.get("id")): beat
            for beat in (episode.get("beats") or [])
            if isinstance(beat, dict)
        }
        issues: list[dict[str, str]] = []

        def add(level: str, scene_id: str, code: str, message: str) -> None:
            issues.append(
                {"level": level, "sceneId": scene_id, "code": code, "message": message}
            )

        if not scenes:
            add("error", "", "no_scenes", "没有待生成的分镜")
        location_ids = {
            str(item.get("id")) for item in (episode.get("locations") or []) if isinstance(item, dict)
        }
        prop_ids = {
            str(item.get("id")) for item in (episode.get("props") or []) if isinstance(item, dict)
        }
        for scene in scenes:
            scene_id = str(scene.get("id") or "")
            asset_refs = scene.get("assetRefs") if isinstance(scene.get("assetRefs"), dict) else {}
            if asset_refs:
                scene_asset_id = str(scene.get("sceneAssetId") or asset_refs.get("scene", {}).get("id") or "")
                if scene_asset_id and scene_asset_id not in location_ids:
                    add("error", scene_id, "unknown_scene_asset", f"场景资产 {scene_asset_id} 不在场景表里")
                for prop_id in scene.get("propAssetIds") or []:
                    if str(prop_id) not in prop_ids:
                        add("error", scene_id, "unknown_prop_asset", f"道具资产 {prop_id} 不在道具表里")
                for ref in scene.get("castRefs") or []:
                    if not isinstance(ref, dict):
                        continue
                    character_id = str(ref.get("characterId") or "")
                    if not character_id:
                        add("warning", scene_id, "cast_not_prepared", f"角色「{ref.get('name')}」尚未绑定人物卡")
                    elif not self.library.get_character(character_id):
                        add("error", scene_id, "unknown_character_asset", f"角色资产 {character_id} 不存在")
                ref_style = str(asset_refs.get("style", {}).get("id") or "")
                if ref_style and ref_style != current_style:
                    add(
                        "error",
                        scene_id,
                        "style_asset_mismatch",
                        f"镜头快照画风是「{ref_style}」，本集已改为「{current_style}」；请重拆该镜。",
                    )
            first_frame_id = str(scene.get("firstFrameImageId") or "")
            if first_frame_id and not self.library.get_image(first_frame_id):
                add("error", scene_id, "missing_first_frame", "首帧图不存在")
            keyframe_id = str(scene.get("keyframeImageId") or "")
            if keyframe_id and not self.library.get_image(keyframe_id):
                add("error", scene_id, "missing_keyframe", "已选关键帧不存在")
        for scene in scenes:
            scene_id = str(scene.get("id") or "")
            names = [str(name) for name in (scene.get("characters") or []) if str(name).strip()]
            if scene.get("lineType") == "dialogue" and not names:
                add("error", scene_id, "dialogue_without_cast", "有台词但没有绑定角色")
            for name in names:
                member = cast_by_name.get(name)
                if member is None:
                    add("error", scene_id, "unknown_character", f"角色「{name}」不在角色表里")
                    continue
                if not member.get("referenceImageId"):
                    add("error", scene_id, "missing_reference", f"角色「{name}」还没有参考图")
                    continue
                prepared = (
                    normalize_style_key(member.get("styleKey"))
                    if str(member.get("styleKey") or "").strip()
                    else ""
                )
                reference_image = self.library.get_image(str(member.get("referenceImageId")))
                image_style = (
                    normalize_style_key(reference_image.style_key)
                    if reference_image is not None and reference_image.style_key
                    else ""
                )
                if (prepared and prepared != current_style) or (image_style and image_style != current_style):
                    add(
                        "error",
                        scene_id,
                        "style_mismatch",
                        f"角色「{name}」的参考图还是「{resolve_style(prepared or image_style)['label']}」，"
                        f"本集是「{current_label}」。先在角色阶段按新画风重做参考图。",
                    )
                elif (
                    reference_image is not None
                    and reference_image.style_key
                    and reference_image.style_revision < style_revision(current_style)
                ):
                    add(
                        "error",
                        scene_id,
                        "style_outdated",
                        f"角色「{name}」的参考图是「{current_label}」旧版画风，"
                        "已按新提示词重做画风；先在角色阶段重做这张参考图。",
                    )
                character_id = str(member.get("characterId") or "")
                character = self.library.get_character(character_id) if character_id else None
                if character is not None:
                    conflict_words = style_conflict_words(look_text(character), current_style)
                    if conflict_words:
                        add(
                            "warning",
                            scene_id,
                            "appearance_style_words",
                            f"人物卡「{character.name}」外观里还留着旧画风词（{'、'.join(conflict_words[:3])}）；"
                            "生成提示词会自动剥离，但建议在人物卡里清理。",
                        )
            if len(names) > 4:
                add(
                    "error",
                    scene_id,
                    "too_many_references",
                    f"本镜绑定了 {len(names)} 个角色，单镜最多参考 4 个",
                )
            if scene.get("lineType") == "visual" and scene.get("dialogue"):
                add("error", scene_id, "visual_with_dialogue", "画面型镜头不能带台词")
            prompt_text = "\n".join(
                str(scene.get(key) or "") for key in ("prompt", "videoPrompt", "script")
            )
            conflict_words = style_conflict_words(prompt_text, current_style)
            if conflict_words:
                add(
                    "warning",
                    scene_id,
                    "prompt_style_words",
                    f"镜头提示词里写着别的画风词（{'、'.join(conflict_words[:3])}），与「{current_label}」冲突；"
                    "生成时会以画风预设为准，建议改掉。",
                )
            if scene.get("characters") and re.search(r"空椅|空房|空无一人|空荡|无人|一个人也没有", prompt_text):
                add(
                    "error",
                    scene_id,
                    "empty_room_with_cast",
                    "这个镜头有绑定角色，但提示词强调空椅/空房/无人；模型会先画空房间，再让角色凭空出现。"
                    "必须改成分镜：先建立房间和角色初始位置，或生成包含全部角色的关键帧作为首帧。",
                )
            if re.search(r"航拍|无人机|高位俯压|高位下压|穿墙|穿门|穿窗|隔墙", prompt_text):
                add(
                    "warning",
                    scene_id,
                    "camera_path_implausible",
                    "机位/运动可能没有真实落脚点（航拍、高位下压、穿墙/穿门）；住宅和室内镜头建议固定机位、轻微手持或滑轨，"
                    "门外到门内用开门/门缝/切镜完成。",
                )
            action_marks = re.findall(r"踹|踢开|破门|抄起|扛|夹起|抱起|抓起|冲到|冲出", prompt_text)
            duration = float(scene.get("duration") or 0)
            if duration and duration <= 6 and len(action_marks) >= 3:
                add(
                    "error",
                    scene_id,
                    "too_many_actions",
                    "这个 5–6 秒镜头里有多个主动作（破门/抓人/扛人/冲出等），模型会跳步或凭空生成；"
                    "必须拆成多镜，或做一条明确的长镜头链，每段仍只完成一个主动作。",
                )
            # 镜头语言的几何检查：距离/间距/遮挡/画幅与景别是否自洽。
            # 拆镜模型显式给了 staging 就按 error 拦住；靠文字推断的只报警告。
            for item in validate_scene_staging(scene, episode):
                add(item["level"], scene_id, item["code"], item["message"])
            # 镜头契约结构校验（staging 已在上一行单独检查，不重复报几何问题）。
            for item in shot_contract_layer.preflight_scene(
                scene, episode, include_staging=False
            )["issues"]:
                add(item["level"], scene_id, item["code"], item["message"])
            beat = beats_by_id.get(str(scene.get("beatId") or ""))
            if beat is not None and not str(beat.get("sourceText") or "").strip():
                add(
                    "warning",
                    scene_id,
                    "missing_source_text",
                    f"镜头所属节拍 B.{beat.get('index')} 没有原文段落；先补原文再生成，便于回查。",
                )
            try:
                duration = int(scene.get("duration") or 5)
            except (TypeError, ValueError):
                duration = 5
            if not SCENE_MIN_DURATION <= duration <= SCENE_MAX_DURATION:
                add(
                    "error",
                    scene_id,
                    "bad_duration",
                    f"镜头时长 {duration} 秒不在支持范围（{SCENE_MIN_DURATION}–{SCENE_MAX_DURATION} 秒）",
                )
        total = 0
        for scene in scenes:
            try:
                total += int(scene.get("duration") or 5)
            except (TypeError, ValueError):
                total += 5
        target = int(episode.get("targetSeconds") or 0)
        if target and scenes and abs(total - target) > max(30, int(target * 0.5)):
            add(
                "warning",
                "",
                "duration_mismatch",
                f"选中镜头合计 {total} 秒，与本章目标 {target} 秒差距较大",
            )
        if len(scenes) > 3:
            add(
                "warning",
                "",
                "batch_large",
                f"本次选中 {len(scenes)} 镜；建议先试跑 2–3 镜确认画风和身份，再批量生成。",
            )
        return {
            "ok": not any(item["level"] == "error" for item in issues),
            "issues": issues,
            "sceneCount": len(scenes),
            "totalDuration": total,
            "estimatedCostYuan": round(total * VIDEO_PRICE_PER_SECOND_YUAN, 2),
        }

    def check_scenes(self, episode_id: str, scene_ids: list[str] | None = None) -> dict[str, Any]:
        with self.lock:
            return self.validate_scenes(self._load(episode_id), scene_ids)

"""Pipeline stage: director.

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
from .. import situation as situation_layer
from .. import semantic as semantic_layer
from .. import frame_check
from .. import voice_style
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


class DirectorMixin:
    def _world_landmark_line(self, episode: dict[str, Any]) -> str:
        """地标锁：协会塔/工业园等固定地标，防止场景图各画各的。"""
        card = episode.get("worldCulture") if isinstance(episode.get("worldCulture"), dict) else {}
        return world_culture_layer.landmark_lock_line(card)

    def _world_culture_line(self, episode: dict[str, Any]) -> str:
        """世界文化锁：场景/招牌提示词自动带上，不问作者。"""
        card = episode.get("worldCulture") if isinstance(episode.get("worldCulture"), dict) else {}
        return world_culture_layer.lock_line(card)

    def _director_style(self, episode: dict[str, Any]) -> Any:
        """这一集选中的导演风格（MD 库）；没选返回 None。"""
        settings = episode.get("settings") if isinstance(episode.get("settings"), dict) else {}
        key = str(settings.get("directorStyle") or "").strip()
        if not key:
            return None
        return director_style_layer.style_for(self.config, key)

    def _director_plan_line(self, episode: dict[str, Any]) -> str:
        """导演计划/拆镜头只拿「核心风格」一句，技术字段一律不进文本模型。"""
        style = self._director_style(episode)
        if not style:
            return ""
        core = style.core.strip()
        if not core:
            return ""
        return f"导演风格：{core}"

    def _director_image_block(self, episode: dict[str, Any]) -> str:
        """关键帧：视觉 + 调色 + 镜头参考 + 英文后缀。"""
        return director_style_layer.compose(self._director_style(episode), director_style_layer.STAGE_IMAGE)

    def _director_video_block(self, episode: dict[str, Any]) -> str:
        """视频：视觉 + 调色；机型/后缀已经在关键帧里，不重复。"""
        return director_style_layer.compose(self._director_style(episode), director_style_layer.STAGE_VIDEO)

    def direct_beat(self, episode_id: str, beat_index: int, force: bool = False) -> dict[str, Any]:
        # 读盘、算 prompt 是毫秒级，放在锁内；模型调用要几十秒到几分钟，必须放锁外——
        # 否则整个 EpisodeService 的锁被占住，页面上其它漫剧请求会一起排队（看起来就是假死）。
        with self.lock:
            episode = self._load(episode_id)
            beat = self._beat_by_index(episode, beat_index)
            if not beat:
                raise ValueError("节拍不存在")
            if not force and beat.get("director") and beat.get("status") in {"directed", "expanded"}:
                return self._public(episode)
            settings = self.config.load_settings()
            client, text_model, provider = self._text_llm(settings)
            # 本拍没角色的（片头词/旁白/纯环境）不要把人硬塞进来：
            # 先按原文把明显不在场的名字剔掉，再只把本拍角色喂给导演。
            beat_names = [str(n).strip() for n in (beat.get("characters") or []) if str(n).strip()]
            source_text = str(beat.get("sourceText") or "")
            if beat_names and source_text and not _beat_has_spoken_dialogue(beat):
                kept = [name for name in beat_names if name in source_text]
                if kept != beat_names:
                    beat_names = kept
                    beat["characters"] = kept
            if not beat_names:
                cast = []
            else:
                cast = [
                    _cast_brief(member)
                    for member in episode.get("cast", [])
                    if str(member.get("name") or "") in beat_names
                ]
                if not cast:
                    # 名字对不上（形态名/别名），退回全量，别让导演无卡可用。
                    cast = [_cast_brief(member) for member in episode.get("cast", [])]
            context = self._beat_context(episode, beat_index)
            is_first = bool(context["is_first"])
            brief = _beat_brief(beat)
            action_plan = action_plan_for_beat(beat)
            director_rules = format_rules(beat, limit=12)
            neighbors = {
                "previous": context["previous"].get("summary") if context["previous"] else None,
                "current": {
                    "title": brief["title"],
                    "summary": brief["summary"],
                    "intent": brief["intent"],
                    "dialogue": brief["dialogue"],
                    "characters": brief["characters"],
                },
                "next": context["following"].get("summary") if context["following"] else None,
            }
            director_plan_line = self._director_plan_line(episode)
            visual_line = (
                f"{director_plan_line}\n"
                if director_plan_line
                else f"统一视觉：{_episode_visual(episode)}\n"
            )
            situation_line = situation_layer.prompt_for_beat(episode, beat_index)
            semantic_block = semantic_layer.prompt_block(beat)
            semantic_hint = semantic_layer.director_instruction(beat)
            empty_cast_line = (
                "本拍没有出场角色：只允许空镜/环境/道具/字幕旁白，画面里不要出现任何人物。\n"
                if not cast
                else ""
            )
            instruction = (
                f"章节标题：{episode.get('title') or '未命名'}\n"
                f"目标成片：{episode.get('targetSeconds') or 120} 秒\n"
                f"{visual_line}"
                f"角色：{json.dumps(cast, ensure_ascii=False)}\n"
                f"{empty_cast_line}"
                f"节拍上下文：{json.dumps(neighbors, ensure_ascii=False)}\n"
                f"当前节拍：{json.dumps(brief, ensure_ascii=False)}\n"
                f"{situation_line + chr(10) if situation_line else ''}"
                f"{semantic_block + chr(10) if semantic_block else ''}"
                f"{semantic_hint + chr(10) if semantic_hint else ''}"
                f"{shot_budget_line(*_prompt_budget(beat))}\n"
                f"已使用动作（拆镜头时绝不能重复）：{json.dumps(context['usedActions'], ensure_ascii=False)}\n"
                f"{_season_prompt_block(episode.get('seasonContext'))}\n"
                f"{_mode_instruction(beat)}\n"
                f"{_narration_block(beat)}\n"
                f"导演知识库（必须遵守）：\n{director_rules}\n"
                f"{format_action_plan(action_plan)}\n\n"
                "先判断这一节拍的叙事功能，再从 intent / summary / dialogue / setting 设计能表达意图的 coverage。"
                "不要依赖原文，不要把 summary 逐句翻译成画面。只输出 JSON。"
            )

        raw = client.chat_json(
            [
                {"role": "system", "content": DIRECTOR_SYSTEM_PROMPT},
                {"role": "user", "content": instruction},
            ],
            model=text_model,
            temperature=0.25,
            max_tokens=16000,
        )

        # 模型跑完再进锁：重读一次磁盘，期间节拍可能被改过或被删掉。
        with self.lock:
            episode = self._load(episode_id)
            beat = self._beat_by_index(episode, beat_index)
            if not beat:
                raise ValueError("节拍不存在")
            director = self._normalize_director(raw, beat, is_first)
            # 重读后的节拍再修一次人物表：模型把不在原文里的角色塞进来的，落盘时剔掉。
            beat_names_after = [
                str(name).strip() for name in (beat.get("characters") or []) if str(name).strip()
            ]
            source_after = str(beat.get("sourceText") or "")
            if beat_names_after and source_after and not _beat_has_spoken_dialogue(beat):
                kept_after = [name for name in beat_names_after if name in source_after]
                if kept_after != beat_names_after:
                    beat["characters"] = kept_after
            if action_plan:
                beat["actionPlan"] = action_plan
                director["actionPattern"] = action_plan["id"]
                director["actionLabel"] = action_plan["label"]
                director["knowledgeRules"] = [item["id"] for item in rules_for(beat, limit=12)]
                director = self._ensure_action_coverage(director, action_plan, beat)
            director["model"] = text_model
            director["provider"] = provider
            beat["director"] = director
            if beat.get("status") != "expanded":
                beat["status"] = "directed"
            beat["error"] = ""
            episode["updated"] = now_iso()
            self._save(episode)
            return self._public(episode)

    def _critique_shots(
        self,
        client: Any,
        text_model: str,
        episode: dict[str, Any],
        beat: dict[str, Any],
        shots: list[dict[str, Any]],
        used_actions: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        situation_line = situation_layer.prompt_for_beat(episode, int(beat.get("index") or 0))
        semantic_block = semantic_layer.prompt_block(beat)
        bearer_line = semantic_layer.pause_bearer_line(beat.get("director"))
        instruction = (
            f"导演计划：{json.dumps(beat.get('director') or {}, ensure_ascii=False)}\n"
            f"{situation_line + chr(10) if situation_line else ''}"
            f"{semantic_block + chr(10) if semantic_block else ''}"
            f"{bearer_line + chr(10) if bearer_line else ''}"
            f"节拍：{json.dumps({'title': beat.get('title'), 'summary': beat.get('summary'), 'intent': beat.get('intent'), 'dialogue': beat.get('dialogue') or []}, ensure_ascii=False)}\n"
            f"已使用动作：{json.dumps(used_actions, ensure_ascii=False)}\n"
            f"待审核镜头：{json.dumps(shots, ensure_ascii=False)}\n\n"
            "请检查并返回修正后的完整 shots。只输出 JSON。"
        )
        try:
            raw = client.chat_json(
                [
                    {"role": "system", "content": CRITIC_SYSTEM_PROMPT},
                    {"role": "user", "content": instruction},
                ],
                model=text_model,
                temperature=0.1,
                max_tokens=16000,
            )
        except Exception:
            return shots
        corrected = raw.get("shots") if isinstance(raw.get("shots"), list) else []
        return corrected if corrected else shots

    def _mark_beat_failed(self, episode_id: str, beat_index: int, message: str) -> None:
        """把失败写回节拍；单独进锁，因为模型调用是在锁外跑的。"""
        with self.lock:
            episode = self._load(episode_id)
            beat = self._beat_by_index(episode, beat_index)
            if not beat:
                return
            beat["status"] = "failed"
            beat["error"] = str(message)[:600]
            episode["updated"] = now_iso()
            self._save(episode)

    def audit_beat(self, episode_id: str, beat_index: int) -> dict[str, Any]:
        """拿原文审一遍这一拍的镜头语言：矛盾、场景、视角、人数、道具、台词。

        这是全流程里唯一让模型同时看到原文和镜头语言的地方——审核必须对照原文，
        而导演/拆镜头是刻意不看原文的（只看 summary/intent）。
        """
        with self.lock:
            episode = self._load(episode_id)
            beats = episode.get("beats") if isinstance(episode.get("beats"), list) else []
            beat = next((item for item in beats if int(item.get("index") or 0) == int(beat_index)), None)
            if not beat:
                raise ValueError("节拍不存在")
            scene_ids = {str(value) for value in (beat.get("sceneIds") or [])}
            scenes = [
                scene for scene in (episode.get("scenes") or [])
                if isinstance(scene, dict) and str(scene.get("id")) in scene_ids
            ]
            if not scenes:
                raise ValueError("这一拍还没有镜头，先拆镜头再审核")
            source_text = str(beat.get("sourceText") or "").strip()
            if not source_text:
                raise ValueError("这一拍没有原文段落，无法审核")

            payload = {
                "原文": source_text[:2600],
                "节拍": {
                    "title": beat.get("title"),
                    "summary": beat.get("summary"),
                    "intent": beat.get("intent"),
                    "setting": beat.get("setting"),
                    "dialogue": beat.get("dialogue") or [],
                },
                "场景表": [
                    {
                        "name": item.get("name"),
                        "time": item.get("time"),
                        "interiorExterior": item.get("interiorExterior"),
                        "description": item.get("description"),
                    }
                    for item in (episode.get("locations") or [])
                    if isinstance(item, dict)
                ],
                "镜头": [
                    {
                        "id": scene.get("id"),
                        "function": scene.get("function"),
                        "actionKey": scene.get("actionKey"),
                        "duration": scene.get("duration"),
                        "characters": scene.get("characters") or [],
                        "setting": scene.get("setting"),
                        "action": scene.get("action"),
                        "entryState": scene.get("entryState"),
                        "exitState": scene.get("exitState"),
                        "dialogue": scene.get("dialogue") or [],
                        "prompt": str(scene.get("prompt") or "")[:700],
                    }
                    for scene in scenes
                ],
            }
            settings = self.config.load_settings()
            client, text_model, provider = self._text_llm(settings)
            raw = client.chat_json(
                [
                    {"role": "system", "content": AUDIT_SYSTEM_PROMPT},
                    {
                        "role": "user",
                        "content": json.dumps(payload, ensure_ascii=False)
                        + "\n\n请对照原文审核这些镜头，只输出 JSON。",
                    },
                ],
                model=text_model,
                temperature=0.1,
                max_tokens=8000,
            )
            issues = []
            for item in raw.get("issues") or []:
                if not isinstance(item, dict):
                    continue
                issues.append(
                    {
                        "shotId": str(item.get("shotId") or "")[:20],
                        "type": str(item.get("type") or "contradiction")[:24],
                        "detail": str(item.get("detail") or "")[:500],
                        "fix": str(item.get("fix") or "")[:300],
                    }
                )
            audit = {
                "ok": bool(raw.get("ok", not issues)) and not issues,
                "issues": issues,
                "summary": str(raw.get("summary") or "")[:300],
                "model": text_model,
                "provider": provider,
                "audited": now_iso(),
            }
            beat["audit"] = audit
            episode["updated"] = now_iso()
            self._save(episode)
            return {"episode": self._public(episode), "audit": audit}

"""Chapter → storyboard → character cards → scene videos → one episode.

The pipeline deliberately pauses between costly stages.  Analysis is text-model
only; character images are generated on request; scene videos are generated on
request; final assembly is local ffmpeg work.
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

from . import tone as tone_layer
from . import voice as voice_layer
from . import speech as speech_layer
from . import timing as timing_layer
from . import situation as situation_layer
from . import shot_contract as shot_contract_layer
from .shot_contract import ShotContractMixin
from .reference_pack import ReferencePackMixin
from .situation import SituationMixin
from . import keyframe_chain
from .keyframe_chain import KeyframeChainMixin
from . import frame_check
from . import voice_style
from .seed_audio import SeedAudioClient, extract_audio
from . import composite as composite_layer
from . import graphic as graphic_layer
from .config import Config
from .gallery import Gallery
from .people import AGE_BAND_LABELS, AGE_BAND_WORDS, FEMALE_WORDS, MALE_WORDS, age_band_of, gender_of
from .assets import AssetService
from .bible import CharacterBibleService
from .cost import CostService
from . import director_styles as director_style_layer
from . import shot_lod as shot_lod_layer
from . import world_culture as world_culture_layer
from .director import action_plan_for_beat, format_action_plan, format_rules, rules_for
from .graphic import detect as detect_graphic_blocks
from .gag import (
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
from .style_bible import StyleBibleService
from .looks import compose_look, compose_outfit, look_text, normalize_face_body
from .providers import (
    ArkClient,
    DeepSeekClient,
    ImageGenerationService,
    ProviderError,
    build_text_provider,
    _extract_video_url,
    _normalize_status,
)
from .store import Character, Library
from .taste import TasteStore
from .staging import (
    framing_lock as staging_framing_lock,
    staging_from_scene,
    validate_scene as validate_scene_staging,
)
from .styles import (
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
from .utils import atomic_write_json, atomic_write_text, clip_text, now_iso, read_json, split_list
from .drama.common import *  # noqa: F401,F403
from .drama.ingest import IngestMixin
from .drama.director import DirectorMixin
from .drama.storyboard import StoryboardMixin
from .drama.casting import CastingMixin
from .drama.render import RenderMixin
from .drama.qa import QaMixin


class EpisodeService(
    IngestMixin,
    DirectorMixin,
    StoryboardMixin,
    CastingMixin,
    RenderMixin,
    QaMixin,
    ShotContractMixin,
    SituationMixin,
    KeyframeChainMixin,
    ReferencePackMixin,
):
    def __init__(
        self,
        config: Config,
        library: Library,
        bibles: CharacterBibleService | None = None,
        style_bible: StyleBibleService | None = None,
        taste: Any = None,
    ) -> None:
        self.config = config
        self.library = library
        self.asset_service = AssetService(config)
        self.gallery = Gallery(config)
        self.bibles = bibles or CharacterBibleService(config, library)
        self.style_bible = style_bible or StyleBibleService(config)
        self.taste = taste or TasteStore(config)
        self.costs = CostService(config)
        self.lock = threading.RLock()
        self.seed_audio = SeedAudioClient(config)
        # 配音是分钟级任务（CPU 上 ~15s/句），不能挂在一次 HTTP 请求里。
        # job 只是内存里的进度牌：页面刷新就重来，产物始终在 episode.json。
        self._voice_jobs: dict[str, dict[str, Any]] = {}

    @staticmethod
    def _taste_scope(episode: dict[str, Any] | None = None) -> str:
        """口味作用域：同一季/同一本书共用一档，独立集走全局档。

        优先用 episode.tasteScope（显式指定），其次用 seasonId（季 = 一本书的改编单元）。
        """
        if not isinstance(episode, dict):
            return ""
        explicit = str(episode.get("tasteScope") or "").strip()
        if explicit:
            return explicit
        return str(episode.get("seasonId") or "").strip()

    def _taste_hints(self, episode: dict[str, Any] | None = None) -> tuple[str, str]:
        """返回 (正向偏好, 负向偏好)，任何异常都退化成空串，不影响出图。"""
        try:
            store = self.taste.scoped(self._taste_scope(episode)) if episode is not None else self.taste
            return store.prompt_hint(), store.negative_hint()
        except Exception:
            return "", ""

    def _episode_files(self) -> list[Path]:
        return sorted(self.config.episodes_dir.glob("*.json"), key=lambda path: path.name, reverse=True)

    def _next_id(self) -> str:
        numbers = []
        for path in self.config.episodes_dir.glob("*.json"):
            match = re.match(r"^(?:ep)?(\d+)", path.stem, re.IGNORECASE)
            if match:
                numbers.append(int(match.group(1)))
        number = max(numbers, default=0) + 1
        return f"ep{number:04d}"

    @staticmethod
    def _novel_key(value: Any) -> str:
        """小说名的归一化键：去空白、忽略大小写；空名归到 __untitled__。"""
        return re.sub(r"\s+", "", str(value or "")).strip().lower() or "__untitled__"

    def _next_project_no(self, novel_title: str) -> int:
        """同一本小说下的下一个项目编号（不同画风/重制各占一个号）。"""
        key = self._novel_key(novel_title)
        highest = 0
        for path in self._episode_files():
            raw = read_json(path, None)
            if not isinstance(raw, dict):
                continue
            if self._novel_key(raw.get("novelTitle")) != key:
                continue
            try:
                highest = max(highest, int(raw.get("projectNo") or 0))
            except (TypeError, ValueError):
                continue
        return highest + 1

    def _path(self, episode_id: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9_-]", "", episode_id)[:60]
        if not safe:
            raise ValueError("无效的漫剧编号")
        return self.config.episodes_dir / f"{safe}.json"

    def _chapter_path(self, episode_id: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9_-]", "", episode_id)[:60]
        if not safe:
            raise ValueError("无效的漫剧编号")
        return self.config.chapters_dir / f"{safe}.md"

    def chapter_text(self, episode_id: str) -> str:
        episode = self._load(episode_id)
        stored = str(episode.get("chapter") or "").strip()
        path = self._chapter_path(episode_id)
        if path.exists():
            text = path.read_text(encoding="utf-8").strip()
            if text:
                return text
        return stored

    def _media_dir(self, episode_id: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9_-]", "", episode_id)[:60]
        if not safe:
            raise ValueError("无效的漫剧编号")
        path = self.config.episodes_dir / safe
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _load(self, episode_id: str) -> dict[str, Any]:
        data = read_json(self._path(episode_id), None)
        if not isinstance(data, dict):
            raise KeyError("漫剧项目不存在")
        return data

    def _save(self, episode: dict[str, Any]) -> None:
        episode["updated"] = now_iso()
        atomic_write_json(self._path(str(episode["id"])), episode)

    @staticmethod
    def _new_keyframe_id(scene_id: str, order: int) -> str:
        return f"kf-{scene_id}-{order}"

    _KEYFRAME_ROLE_ALIASES = {
        "start": "first",
        "end": "last",
        "key": "event",
        "middle": "event",
        "mid": "event",
        "plate": "event",
    }

    @classmethod
    def _normalize_keyframe_role(cls, value: Any) -> str:
        role = str(value or "").strip().lower()
        role = cls._KEYFRAME_ROLE_ALIASES.get(role, role)
        return role if role in {"first", "event", "last"} else "event"

    def _migrate_keyframes(self, episode: dict[str, Any]) -> bool:
        """把旧的 scene.keyframeImageId 迁移成 scene.keyframes[]。

        keyframe 是独立素材：role=first 是镜头代表帧（首帧），
        role=event 是「这个镜头后必定发生的事件」。
        """
        changed = False
        for scene in episode.get("scenes") or []:
            if not isinstance(scene, dict):
                continue
            scene_id = str(scene.get("id") or "")
            keyframes = scene.get("keyframes")
            if isinstance(keyframes, list):
                # 空数组表示「这个镜头明确没有关键帧」，不能再从旧字段复活
                if not keyframes:
                    continue
                # 已迁移：补全 keyframeId / order / sceneId，并保证最多一个 first
                seen_first = False
                for index, item in enumerate(keyframes):
                    if not isinstance(item, dict):
                        continue
                    if item.get("order") != index:
                        item["order"] = index
                        changed = True
                    if not item.get("sceneId"):
                        item["sceneId"] = scene_id
                        changed = True
                    if not item.get("keyframeId"):
                        item["keyframeId"] = self._new_keyframe_id(scene_id, index)
                        changed = True
                    role = self._normalize_keyframe_role(item.get("role"))
                    if role == "first":
                        if seen_first:
                            item["role"] = "event"
                            changed = True
                        else:
                            seen_first = True
                    elif item.get("role") != role:
                        item["role"] = role
                        changed = True
                    if item.get("frameSeconds") is not None:
                        normalized_frame = keyframe_chain.normalize_frame_seconds(
                            item.get("frameSeconds"), default=None
                        )
                        if normalized_frame != item.get("frameSeconds"):
                            item["frameSeconds"] = normalized_frame
                            changed = True
                continue

            image_id = str(scene.get("keyframeImageId") or scene.get("firstFrameImageId") or "")
            if not image_id:
                continue
            scene["keyframes"] = [
                {
                    "keyframeId": self._new_keyframe_id(scene_id, 0),
                    "imageId": image_id,
                    "sceneId": scene_id,
                    "role": "first",
                    "order": 0,
                    "event": "",
                    "prompt": str(scene.get("keyframePrompt") or ""),
                    "created": str(scene.get("updated") or now_iso()),
                }
            ]
            changed = True
        return changed

    @staticmethod
    def _sync_scene_keyframe_fields(scene: dict[str, Any]) -> None:
        """把 scene.keyframes[] 回写到旧字段，保证老代码/老前端仍可用。

        注意：keyframeImageId 保留「最后选中的那张图」语义，这里不覆盖；
        镜头代表帧看 firstFrameImageId。
        """
        keyframes = [item for item in (scene.get("keyframes") or []) if isinstance(item, dict)]
        image_ids = [str(item.get("imageId") or "") for item in keyframes if item.get("imageId")]
        scene["keyframeImageIds"] = image_ids
        if image_ids and not scene.get("keyframeStatus"):
            scene["keyframeStatus"] = "candidates"
        first = next((item for item in keyframes if item.get("role") == "first"), None)
        if first and first.get("imageId"):
            scene["firstFrameImageId"] = first["imageId"]
            # 从上一镜末帧接过来的首帧（chain）不能被改标签，否则视频提示词会少掉衔接说明
            if str(scene.get("firstFrameKind") or "").strip().lower() != "chain":
                scene["firstFrameKind"] = "keyframe"
        last = next((item for item in keyframes if item.get("role") == "last"), None)
        if last and last.get("imageId"):
            scene["lastFrameImageId"] = last["imageId"]

    _EMPTY_SHOT_RE = re.compile(r"不出现人物(?!动作)|空无一人|无人入镜|没有人物|画面无人|纯空镜")

    _PENDING_FORM_RE = re.compile(r"原文尚未描写|待补")

    def _new_numeric_id(self, episode: dict[str, Any]) -> int:
        used = set()
        for beat in episode.get("beats", []) or []:
            if beat.get("serial"):
                used.add(int(beat["serial"]))
        for scene in episode.get("scenes", []) or []:
            if scene.get("serial"):
                used.add(int(scene["serial"]))
        for take in episode.get("takes", []) or []:
            if take.get("id"):
                used.add(int(take["id"]))
        while True:
            value = secrets.randbelow(900_000_000_000) + 100_000_000_000
            if value not in used:
                return value

    def _ensure_mapping(self, episode: dict[str, Any]) -> bool:
        """Migrate single-video scenes into a stable shot → takes mapping."""
        changed = False
        beats = episode.get("beats") if isinstance(episode.get("beats"), list) else []
        scenes = episode.get("scenes") if isinstance(episode.get("scenes"), list) else []
        takes = episode.get("takes") if isinstance(episode.get("takes"), list) else []
        for beat in beats:
            if not beat.get("serial"):
                beat["serial"] = self._new_numeric_id(episode)
                changed = True
        for scene in scenes:
            if not scene.get("serial"):
                scene["serial"] = self._new_numeric_id(episode)
                changed = True
            scene.setdefault("takeIds", [])
            scene.setdefault("primaryTakeId", None)
            scene.setdefault("trashed", False)
        take_by_id = {str(take.get("id")): take for take in takes if isinstance(take, dict)}
        for take in takes:
            scene_id = take.get("sceneId")
            scene = next((item for item in scenes if item.get("id") == scene_id), None)
            if not scene:
                continue
            take_ids = scene.setdefault("takeIds", [])
            if str(take.get("id")) not in {str(value) for value in take_ids}:
                take_ids.append(str(take.get("id")))
                changed = True
            if take.get("status") == "active" and not scene.get("primaryTakeId"):
                scene["primaryTakeId"] = str(take.get("id"))
                scene["videoFile"] = take.get("file") or scene.get("videoFile")
                changed = True
        active_by_scene = {
            scene.get("id"): {
                str(take.get("id"))
                for take in takes
                if take.get("sceneId") == scene.get("id") and take.get("status") == "active"
            }
            for scene in scenes
        }
        for scene in scenes:
            cleaned = [str(value) for value in scene.get("takeIds", []) if str(value) in active_by_scene.get(scene.get("id"), set())]
            if cleaned != [str(value) for value in scene.get("takeIds", [])]:
                scene["takeIds"] = cleaned
                changed = True
        for scene in scenes:
            if scene.get("trashed"):
                continue
            if scene.get("videoFile") and not any(
                take.get("file") == scene.get("videoFile") and take.get("sceneId") == scene.get("id")
                for take in takes
            ):
                take_id = self._new_numeric_id(episode)
                take = {
                    "id": take_id,
                    "file": scene.get("videoFile"),
                    "sceneId": scene.get("id"),
                    "status": "active",
                    "created": scene.get("created") or now_iso(),
                    "sourceTaskId": scene.get("providerTaskId") or None,
                }
                takes.append(take)
                scene.setdefault("takeIds", []).append(str(take_id))
                scene["primaryTakeId"] = str(take_id)
                changed = True
            primary_id = scene.get("primaryTakeId")
            primary = take_by_id.get(str(primary_id)) if primary_id else None
            if primary:
                if scene.get("videoFile") != primary.get("file"):
                    scene["videoFile"] = primary.get("file")
                    changed = True
                if scene.get("status") == "draft":
                    scene["status"] = "succeeded"
                    changed = True
        episode["takes"] = takes
        return changed

    def _set_scene_primary(self, scene: dict[str, Any], takes: list[dict[str, Any]]) -> None:
        active = [
            take for take in takes
            if take.get("sceneId") == scene.get("id") and take.get("status") == "active"
        ]
        if active:
            primary = active[0]
            scene["primaryTakeId"] = str(primary.get("id"))
            scene["videoFile"] = primary.get("file")
            scene["status"] = "succeeded"
        else:
            scene["primaryTakeId"] = None
            scene["videoFile"] = None
            if scene.get("status") == "succeeded":
                scene["status"] = "draft"

    def trash_take(self, episode_id: str, take_id: str) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            self._ensure_mapping(episode)
            takes = episode.get("takes", [])
            take = next((item for item in takes if str(item.get("id")) == str(take_id)), None)
            if not take:
                raise ValueError("成片不存在")
            old_scene_id = take.get("sceneId")
            take["status"] = "trash"
            take["trashedFromSceneId"] = old_scene_id
            take["trashedAt"] = now_iso()
            take["sceneId"] = None
            for scene in episode.get("scenes", []):
                scene["takeIds"] = [str(value) for value in scene.get("takeIds", []) if str(value) != str(take_id)]
                if str(scene.get("primaryTakeId")) == str(take_id):
                    self._set_scene_primary(scene, takes)
            episode["updated"] = now_iso()
            self._save(episode)
            return self._public(episode)

    def restore_take(self, episode_id: str, take_id: str) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            self._ensure_mapping(episode)
            takes = episode.get("takes", [])
            take = next((item for item in takes if str(item.get("id")) == str(take_id)), None)
            if not take or take.get("status") != "trash":
                raise ValueError("废片不存在")
            scene_id = take.get("trashedFromSceneId")
            scene = next((item for item in episode.get("scenes", []) if item.get("id") == scene_id and not item.get("trashed")), None)
            if not scene:
                raise ValueError("原镜头已不存在或已进回收站")
            take["status"] = "active"
            take["sceneId"] = scene.get("id")
            take.pop("trashedFromSceneId", None)
            take.pop("trashedAt", None)
            scene.setdefault("takeIds", [])
            if str(take_id) not in {str(value) for value in scene["takeIds"]}:
                scene["takeIds"].append(str(take_id))
            self._set_scene_primary(scene, takes)
            episode["updated"] = now_iso()
            self._save(episode)
            return self._public(episode)

    def map_take(self, episode_id: str, take_id: str, scene_id: str) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            self._ensure_mapping(episode)
            takes = episode.get("takes", [])
            take = next((item for item in takes if str(item.get("id")) == str(take_id)), None)
            if not take:
                raise ValueError("成片不存在")
            target = next((item for item in episode.get("scenes", []) if item.get("id") == scene_id and not item.get("trashed")), None)
            if not target:
                raise ValueError("目标镜头不存在")
            if str(take.get("sceneId")) == str(scene_id):
                return self._public(episode)
            old_scene = next((item for item in episode.get("scenes", []) if item.get("id") == take.get("sceneId")), None)
            old_primary = target.get("primaryTakeId")
            if old_primary and str(old_primary) != str(take_id):
                old = next((item for item in takes if str(item.get("id")) == str(old_primary)), None)
                if old and old.get("status") == "active":
                    old["status"] = "trash"
                    old["trashedFromSceneId"] = target.get("id")
                    old["trashedAt"] = now_iso()
                    old["sceneId"] = None
                    target["takeIds"] = [
                        str(value) for value in target.get("takeIds", [])
                        if str(value) != str(old.get("id"))
                    ]
            target["takeIds"] = [str(value) for value in target.get("takeIds", []) if str(value) != str(take_id)]
            target.setdefault("takeIds", [])
            if str(take_id) not in {str(value) for value in target["takeIds"]}:
                target["takeIds"].append(str(take_id))
            take["status"] = "active"
            take["sceneId"] = target.get("id")
            target["primaryTakeId"] = str(take_id)
            target["videoFile"] = take.get("file")
            target["status"] = "succeeded"
            if old_scene and old_scene.get("id") != target.get("id"):
                old_scene["takeIds"] = [str(value) for value in old_scene.get("takeIds", []) if str(value) != str(take_id)]
                if str(old_scene.get("primaryTakeId")) == str(take_id):
                    self._set_scene_primary(old_scene, takes)
            episode["updated"] = now_iso()
            self._save(episode)
            return self._public(episode)

    def primary_take(self, episode_id: str, take_id: str) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            self._ensure_mapping(episode)
            takes = episode.get("takes", [])
            take = next((item for item in takes if str(item.get("id")) == str(take_id)), None)
            if not take or take.get("status") != "active":
                raise ValueError("成片不存在或已在回收站")
            scene = next((item for item in episode.get("scenes", []) if item.get("id") == take.get("sceneId")), None)
            if not scene:
                raise ValueError("成片没有映射到镜头")
            scene["primaryTakeId"] = str(take.get("id"))
            scene["videoFile"] = take.get("file")
            scene["status"] = "succeeded"
            episode["updated"] = now_iso()
            self._save(episode)
            return self._public(episode)

    def restore_scene(self, episode_id: str, scene_id: str) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            self._ensure_mapping(episode)
            scene = next((item for item in episode.get("scenes", []) if item.get("id") == scene_id), None)
            if not scene:
                raise ValueError("镜头不存在")
            scene["trashed"] = False
            for beat in episode.get("beats", []):
                if beat.get("id") == scene.get("beatId") and scene.get("id") not in beat.get("sceneIds", []):
                    beat.setdefault("sceneIds", []).append(scene.get("id"))
            takes = episode.get("takes", [])
            for take in takes:
                if str(take.get("trashedFromSceneId")) == str(scene_id) and take.get("status") == "trash":
                    take["status"] = "active"
                    take["sceneId"] = scene.get("id")
                    take.pop("trashedFromSceneId", None)
                    take.pop("trashedAt", None)
                    if str(take.get("id")) not in {str(value) for value in scene.get("takeIds", [])}:
                        scene.setdefault("takeIds", []).append(str(take.get("id")))
            self._set_scene_primary(scene, takes)
            episode["updated"] = now_iso()
            self._save(episode)
            return self._public(episode)

    def trash_scene(self, episode_id: str, scene_id: str) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            self._ensure_mapping(episode)
            scene = next((item for item in episode.get("scenes", []) if item.get("id") == scene_id), None)
            if not scene:
                raise ValueError("镜头不存在")
            scene["trashed"] = True
            scene["primaryTakeId"] = None
            scene["videoFile"] = None
            scene["status"] = "draft"
            takes = episode.get("takes", [])
            for take in takes:
                if take.get("sceneId") == scene.get("id"):
                    take["status"] = "trash"
                    take["trashedFromSceneId"] = scene.get("id")
                    take["trashedAt"] = now_iso()
                    take["sceneId"] = None
            for beat in episode.get("beats", []):
                beat["sceneIds"] = [value for value in beat.get("sceneIds", []) if value != scene.get("id")]
            episode["updated"] = now_iso()
            self._save(episode)
            return self._public(episode)

    def reorder_scenes(self, episode_id: str, ordered_ids: list[str]) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            scenes = episode.get("scenes", [])
            order = [str(value) for value in ordered_ids]
            by_id = {scene.get("id"): scene for scene in scenes}
            ordered = [by_id[value] for value in order if value in by_id]
            ordered.extend(scene for scene in scenes if scene.get("id") not in set(order))
            for index, scene in enumerate(ordered, start=1):
                scene["index"] = index
            episode["scenes"] = ordered
            for beat in episode.get("beats", []):
                allowed = set(beat.get("sceneIds", []))
                beat["sceneIds"] = [scene.get("id") for scene in ordered if scene.get("id") in allowed]
            episode["updated"] = now_iso()
            self._save(episode)
            return self._public(episode)

    def _scene_asset_for_location(self, episode_id: str, name: str) -> dict[str, Any] | None:
        """按「地点名 + 本集 tag」找已存在的场景资产，避免重复建卡/图找不到。"""
        clean = str(name or "").strip()
        if not clean:
            return None
        episode_id = str(episode_id or "").strip()
        for asset in self.asset_service.list("scene"):
            if not isinstance(asset, dict):
                continue
            if str(asset.get("name") or "").strip() != clean:
                continue
            tags = [str(tag) for tag in (asset.get("tags") or [])]
            if not episode_id or episode_id in tags:
                return asset
        return None

    def _fixed_set_dressing(self, value: str) -> str:
        """场景卡只留固定陈设；人物/载具/报童/步行机是另一层资产。"""
        movable = (
            "魔导步行机", "报童", "行人", "人群", "路人", "主角", "马车", "载具",
            "牲口", "动物", "坐骑", "宠物", "卫兵", "商贩",
        )
        parts = [part.strip() for part in re.split(r"[、,，;；]", str(value or "")) if part.strip()]
        kept = [part for part in parts if not any(term in part for term in movable)]
        return "、".join(kept)

    def _world_master_image_id(self, episode_id: str) -> str:
        """找本集的世界母版图；场景卡生成时当参考，防止每次从文字重新发明建筑。"""
        for asset in self.asset_service.list("scene"):
            if not isinstance(asset, dict):
                continue
            name = str(asset.get("name") or "")
            tags = [str(tag) for tag in (asset.get("tags") or [])]
            if "世界母版" not in name and "world master" not in name.lower():
                continue
            if episode_id and episode_id not in tags:
                continue
            image_ids = [str(value) for value in (asset.get("imageIds") or []) if str(value).strip()]
            if image_ids:
                return image_ids[-1]
        return ""

    def _ensure_asset_ids(self, episode: dict[str, Any]) -> dict[str, Any]:
        """Give episode-local cards stable IDs: SCN / PRP / CAST."""
        for index, item in enumerate(episode.get("locations") or [], start=1):
            if isinstance(item, dict) and not str(item.get("id") or "").strip():
                item["id"] = f"SCN-{index:04d}"
        for index, item in enumerate(episode.get("props") or [], start=1):
            if isinstance(item, dict) and not str(item.get("id") or "").strip():
                item["id"] = f"PRP-{index:04d}"
        for index, item in enumerate(episode.get("cast") or [], start=1):
            if isinstance(item, dict) and not str(item.get("assetId") or "").strip():
                item["assetId"] = f"CAST-{index:04d}"
        return episode

    def _scene_asset_refs(
        self,
        episode: dict[str, Any],
        beat: dict[str, Any],
        characters: list[str],
    ) -> dict[str, Any]:
        """Snapshot the IDs a shot actually refers to.

        The LLM still speaks in names; the application resolves names to stable
        card IDs once, at storyboard time.  Future renames do not silently
        change what an approved shot meant.
        """
        self._ensure_asset_ids(episode)
        location_name = str(beat.get("location") or "").strip()
        location = next(
            (
                item for item in (episode.get("locations") or [])
                if isinstance(item, dict) and str(item.get("name") or "") == location_name
            ),
            None,
        )
        prop_names = [str(name) for name in (beat.get("props") or []) if str(name).strip()]
        props = [
            item for item in (episode.get("props") or [])
            if isinstance(item, dict) and str(item.get("name") or "") in prop_names
        ]
        cast_by_name = {
            str(item.get("name")): item
            for item in (episode.get("cast") or [])
            if isinstance(item, dict)
        }
        cast_refs = []
        for name in characters:
            member = cast_by_name.get(name) or {}
            cast_refs.append(
                {
                    "name": name,
                    "assetId": str(member.get("assetId") or ""),
                    "characterId": str(member.get("characterId") or ""),
                    "lookId": str(member.get("referenceImageId") or ""),
                }
            )
        style_key = _episode_style_key(episode)
        style = resolve_style(style_key)
        lut = self.style_bible.lut_path(str(episode.get("id") or ""))
        return {
            "cast": cast_refs,
            "scene": {
                "id": str((location or {}).get("id") or ""),
                "name": str((location or {}).get("name") or location_name),
            },
            "props": [
                {"id": str(item.get("id") or ""), "name": str(item.get("name") or "")}
                for item in props
            ],
            "style": {"id": style_key, "label": str(style.get("label") or "")},
            "lut": {
                "id": f"LUT-{lut.stem}" if lut else "",
                "path": str(lut.relative_to(self.config.vault_dir)) if lut else "",
                "ready": bool(lut),
            },
        }

    def _scene_location_image(self, episode: dict[str, Any], scene: dict[str, Any]) -> str:
        """本镜对应的场景卡图（按 setting 里出现的 location 名称匹配，取最长命中）。"""
        setting = str(scene.get("setting") or "")
        best = ""
        best_len = 0
        for location in episode.get("locations") or []:
            if not isinstance(location, dict):
                continue
            name = str(location.get("name") or "").strip()
            image_id = str(location.get("imageId") or "")
            if not name or not image_id:
                continue
            if name in setting and len(name) > best_len:
                best = image_id
                best_len = len(name)
        return best

    def cost_report(self, episode_id: str) -> dict[str, Any]:
        """单集成本报告：生成/可用秒数、元/可用秒、每分钟成片、重抽与返工率。"""
        return self.costs.episode_report(self._load(episode_id))

    def animatic(
        self,
        episode_id: str,
        *,
        out_dir: str | Path | None = None,
        ffmpeg: str | None = None,
        use_ffmpeg: bool = True,
    ) -> dict[str, Any]:
        """零成本 Animatic 预演：逐镜分镜卡 + 整集预览（HTML 回退），不调用付费 API。"""
        from . import animatic as animatic_layer

        episode = self.get(episode_id)
        return animatic_layer.generate_animatic(
            self.config,
            episode,
            library=self.library,
            out_dir=out_dir,
            ffmpeg=ffmpeg,
            use_ffmpeg=use_ffmpeg,
        )

    def animatic_state(self, episode_id: str, *, out_dir: str | Path | None = None) -> dict[str, Any]:
        """当前分镜对应的 Animatic 状态（none/ready/confirmed/stale + 确认闸门信息）。"""
        from . import animatic as animatic_layer

        episode = self.get(episode_id)
        return animatic_layer.state(
            self.config,
            episode,
            library=self.library,
            out_dir=out_dir,
        )

    def confirm_animatic(
        self,
        episode_id: str,
        *,
        digest: str | None = None,
        out_dir: str | Path | None = None,
    ) -> dict[str, Any]:
        """确认当前分镜的 Animatic 节奏/景别/时长；写入 episode.animatic。"""
        from . import animatic as animatic_layer

        with self.lock:
            # get() 会做分镜/角色归一化并按需落盘，保证状态摘要与预演生成时同源。
            self.get(episode_id)
            episode = self._load(episode_id)
            current = animatic_layer.state(
                self.config,
                episode,
                library=self.library,
                out_dir=out_dir,
            )
            episode["animatic"] = animatic_layer.confirmation_record(
                current,
                now_iso(),
                digest=digest,
            )
            self._save(episode)
            return animatic_layer.state(
                self.config,
                episode,
                library=self.library,
                out_dir=out_dir,
            )

    def clear_animatic_confirm(
        self,
        episode_id: str,
        *,
        out_dir: str | Path | None = None,
    ) -> dict[str, Any]:
        """撤销 Animatic 确认（保留已生成的预演文件）。"""
        from . import animatic as animatic_layer

        with self.lock:
            self.get(episode_id)
            episode = self._load(episode_id)
            if "animatic" in episode:
                episode.pop("animatic", None)
                self._save(episode)
            current = animatic_layer.state(
                self.config,
                episode,
                library=self.library,
                out_dir=out_dir,
            )
        return current

    def update_animatic_timeline(
        self,
        episode_id: str,
        *,
        durations: dict[str, Any] | None = None,
        moves: dict[str, Any] | None = None,
        transitions: dict[str, Any] | None = None,
        out_dir: str | Path | None = None,
    ) -> dict[str, Any]:
        """保存预演时间线手调（时长/运镜/转场）。改动会让旧预演与确认变 stale。"""
        from . import animatic as animatic_layer

        changes: dict[str, Any] = {}
        if durations is not None:
            changes["durations"] = durations
        if moves is not None:
            changes["moves"] = moves
        if transitions is not None:
            changes["transitions"] = transitions
        if not changes:
            raise ValueError("没有要保存的时间线改动（durations / moves / transitions）")
        with self.lock:
            self.get(episode_id)
            episode = self._load(episode_id)
            edits = animatic_layer.merge_edits(episode.get("animaticEdits"), changes)
            if any(edits[key] for key in animatic_layer.EDIT_KEYS):
                episode["animaticEdits"] = edits
            else:
                episode.pop("animaticEdits", None)
            episode["updated"] = now_iso()
            self._save(episode)
            return animatic_layer.state(
                self.config,
                episode,
                library=self.library,
                out_dir=out_dir,
            )

    def add_animatic_comment(
        self,
        episode_id: str,
        *,
        scene_id: str = "",
        time: float = 0.0,
        text: str,
        author: str = "",
        out_dir: str | Path | None = None,
    ) -> dict[str, Any]:
        """追加一条预演评论/逐帧批注；返回评论与最新状态。"""
        from . import animatic as animatic_layer

        with self.lock:
            self.get(episode_id)
            episode = self._load(episode_id)
            comment = animatic_layer.comment_record(
                episode,
                scene_id=scene_id,
                time=time,
                text=text,
                author=author,
            )
            episode["updated"] = now_iso()
            self._save(episode)
            current = animatic_layer.state(
                self.config,
                episode,
                library=self.library,
                out_dir=out_dir,
            )
            return {"comment": comment, "animatic": current}

    def delete_animatic_comment(
        self,
        episode_id: str,
        comment_id: str,
        *,
        out_dir: str | Path | None = None,
    ) -> dict[str, Any]:
        """删除一条预演评论。"""
        from . import animatic as animatic_layer

        with self.lock:
            self.get(episode_id)
            episode = self._load(episode_id)
            animatic_layer.delete_comment(episode, comment_id)
            episode["updated"] = now_iso()
            self._save(episode)
            return animatic_layer.state(
                self.config,
                episode,
                library=self.library,
                out_dir=out_dir,
            )

    def review_animatic(
        self,
        episode_id: str,
        decision: str,
        *,
        note: str = "",
        reviewer: str = "",
        out_dir: str | Path | None = None,
    ) -> dict[str, Any]:
        """提交预演审看结论（通过 / 要求修改）；绑定当前 manifest digest。"""
        from . import animatic as animatic_layer

        with self.lock:
            self.get(episode_id)
            episode = self._load(episode_id)
            current = animatic_layer.state(
                self.config,
                episode,
                library=self.library,
                out_dir=out_dir,
            )
            episode["animaticReview"] = animatic_layer.review_record(
                current,
                decision,
                note=note,
                reviewer=reviewer,
            )
            episode["updated"] = now_iso()
            self._save(episode)
            return animatic_layer.state(
                self.config,
                episode,
                library=self.library,
                out_dir=out_dir,
            )

    def export_animatic(
        self,
        episode_id: str,
        *,
        out_dir: str | Path | None = None,
    ) -> dict[str, Any]:
        """把当前已生成的预演重新导出为 OTIO / FCPXML / EDL / 镜头表 CSV。"""
        from . import animatic as animatic_layer

        with self.lock:
            self.get(episode_id)
            episode = self._load(episode_id)
            current = animatic_layer.state(
                self.config,
                episode,
                library=self.library,
                out_dir=out_dir,
            )
            if current.get("status") == "none":
                raise ValueError("还没有 Animatic 预演，请先生成预演")
            if current.get("status") == "stale":
                raise ValueError("预演已过期，请重新生成后再导出")
            out_path = Path(str(current.get("outputDir") or ""))
            manifest = read_json(out_path / "animatic.json", None)
            if not isinstance(manifest, dict):
                raise ValueError("预演 manifest 不存在，请重新生成预演")
            comments = animatic_layer._normalize_comments(episode.get("animaticComments"))
            exports = animatic_layer.write_exports(manifest, out_path, comments)
            manifest["exports"] = exports
            atomic_write_json(out_path / "animatic.json", manifest)
            updated = animatic_layer.state(
                self.config,
                episode,
                library=self.library,
                out_dir=out_dir,
            )
            return {
                "exports": exports,
                "urls": {key: updated["urls"].get(key, "") for key in exports},
                "animatic": updated,
            }

    def guard_animatic(self, episode: dict[str, Any], *, action: str = "付费生成") -> dict[str, Any]:
        """付费/生成前闸门；设置关闭时是无操作。"""
        from . import animatic as animatic_layer

        return animatic_layer.require_confirmed(
            self.config,
            episode,
            library=self.library,
            action=action,
        )

    def _public(self, episode: dict[str, Any]) -> dict[str, Any]:
        data = json.loads(json.dumps(episode, ensure_ascii=False))
        self._ensure_asset_ids(data)
        current_style = _episode_style_key(data)
        data["currentStyleKey"] = current_style
        # 首尾帧分类：UI 靠它决定「尾帧能不能用首帧派生 / 要不要警告」
        for scene in data.get("scenes") or []:
            if isinstance(scene, dict):
                scene["frameMode"] = self._frame_mode(scene)
        for member in data.get("cast", []):
            image_id = member.get("referenceImageId")
            image = self.library.images.get(image_id) if image_id else None
            member["referenceImageUrl"] = (
                f"/media/images/{quote(image.file)}" if image else member.get("referenceImageUrl")
            )
            member["referenceThumbUrl"] = (
                f"/media/thumbs/{quote(image.thumb)}" if image else member.get("referenceThumbUrl")
            )
            prepared = (
                normalize_style_key(member.get("styleKey"))
                if str(member.get("styleKey") or "").strip()
                else ""
            )
            stale = bool(prepared and prepared != current_style)
            if not stale and image:
                image_style = normalize_style_key(image.style_key) if image.style_key else current_style
                if image_style != current_style:
                    stale = True
                elif image.style_revision < style_revision(current_style):
                    stale = True
            member["styleStale"] = stale
        for take in data.get("takes", []):
            if take.get("file"):
                take["videoUrl"] = f"/media/episodes/{quote(data['id'])}/{quote(take['file'])}"
            else:
                take["videoUrl"] = None
        for scene in data.get("scenes", []):
            if scene.get("videoFile"):
                scene["videoUrl"] = f"/media/episodes/{quote(data['id'])}/{quote(scene['videoFile'])}"
            else:
                scene["videoUrl"] = None
            for segment in scene.get("segments") or []:
                if not isinstance(segment, dict):
                    continue
                file_name = str(segment.get("videoFile") or "")
                segment["videoUrl"] = (
                    f"/media/episodes/{quote(data['id'])}/{quote(file_name)}" if file_name else None
                )
            for keyframe in scene.get("keyframes") or []:
                if not isinstance(keyframe, dict):
                    continue
                image_id = str(keyframe.get("imageId") or "")
                image = self.library.images.get(image_id) if image_id else None
                if image:
                    keyframe["imageUrl"] = f"/media/images/{quote(image.file)}"
                    keyframe["thumbUrl"] = f"/media/thumbs/{quote(image.thumb)}"
            # 画风切过之后，旧关键帧要能在镜头卡上单独标出来（不然只有一条顶部横幅）。
            stale = False
            probes = [
                str(scene.get("keyframeImageId") or ""),
                str(scene.get("firstFrameImageId") or ""),
            ] + [str(value) for value in (scene.get("keyframeImageIds") or [])]
            for probe in probes:
                if not probe:
                    continue
                probe_image = self.library.images.get(probe)
                if not probe_image:
                    continue
                probe_style = (
                    normalize_style_key(probe_image.style_key) if probe_image.style_key else current_style
                )
                if probe_style != current_style or probe_image.style_revision < style_revision(current_style):
                    stale = True
                break
            scene["styleStale"] = stale
            # 镜头卡上直接显示几何问题，不用等到点生成才看见。
            if not scene.get("trashed"):
                issues = validate_scene_staging(scene, data)
                if issues:
                    scene["stagingIssues"] = [
                        {"level": item["level"], "code": item["code"], "message": item["message"]}
                        for item in issues
                    ]
                contract_issues = shot_contract_layer.preflight_scene(scene, data)["issues"]
                if contract_issues:
                    scene["contractIssues"] = [
                        {"level": item["level"], "code": item["code"], "message": item["message"]}
                        for item in contract_issues
                    ]
                else:
                    scene.pop("contractIssues", None)
        for location in data.get("locations", []):
            if not isinstance(location, dict):
                continue
            candidates = [
                str(value)
                for value in (location.get("imageIds") or [])
                if str(value).strip()
            ]
            image_id = str(location.get("imageId") or "").strip()
            if image_id and image_id not in candidates:
                candidates.append(image_id)
            if not candidates:
                asset = None
                if location.get("assetId"):
                    asset = self.asset_service.get(str(location.get("assetId") or ""))
                if not asset:
                    asset = self._scene_asset_for_location(
                        str(data.get("id") or ""), str(location.get("name") or "")
                    )
                if asset:
                    if not location.get("assetId"):
                        location["assetId"] = str(asset.get("id") or "")
                    candidates = [
                        str(value)
                        for value in (asset.get("imageIds") or [])
                        if str(value).strip()
                    ]
            image = None
            image_id = ""
            for candidate in reversed(candidates):
                probe = self.library.images.get(candidate)
                if not probe:
                    continue
                probe_style = normalize_style_key(probe.style_key) if probe.style_key else ""
                if probe_style and probe_style != current_style:
                    # 画风切过之后，别再把旧画风的空镜自动绑回场景卡。
                    continue
                image = probe
                image_id = candidate
                break
            if image:
                location["imageId"] = image_id
                location["imageUrl"] = f"/media/images/{quote(image.file)}"
                location["thumbUrl"] = f"/media/thumbs/{quote(image.thumb)}"
        if data.get("finalVideoFile"):
            data["finalVideoUrl"] = f"/media/episodes/{quote(data['id'])}/{quote(data['finalVideoFile'])}"
        else:
            data["finalVideoUrl"] = None
        data["toneSummary"] = tone_layer.summary(data)
        data["voiceSummary"] = voice_layer.summary(data)
        return data

    def list_episodes(self) -> list[dict[str, Any]]:
        items = []
        for path in self._episode_files():
            raw = read_json(path, None)
            if not isinstance(raw, dict):
                continue
            scenes = raw.get("scenes", [])
            tone_data = tone_layer.tone_for_episode(raw) or {}
            items.append(
                {
                    "id": raw.get("id"),
                    "title": raw.get("title"),
                    "novelTitle": str(raw.get("novelTitle") or ""),
                    "projectNo": int(raw.get("projectNo") or 0),
                    "variant": str(raw.get("variant") or ""),
                    "status": raw.get("status", "draft"),
                    "summary": raw.get("summary", ""),
                    "targetSeconds": raw.get("targetSeconds"),
                    "seriesId": raw.get("seriesId"),
                    "seriesTitle": raw.get("seriesTitle"),
                    "seriesMaster": bool(raw.get("seriesMaster")),
                    "episodeNo": int(raw.get("episodeNo") or 0),
                    "chapterCount": len(raw.get("chapters") or []),
                    "sceneCount": len(scenes),
                    "beatCount": len(raw.get("beats", [])),
                    "castCount": len(raw.get("cast", [])),
                    "toneKey": tone_data.get("key") or "",
                    "toneLabel": tone_data.get("label") or "",
                    "chapterChars": len(str(raw.get("chapter") or "")),
                    "created": raw.get("created"),
                    "updated": raw.get("updated"),
                    "finalVideoUrl": (
                        f"/media/episodes/{quote(str(raw.get('id')))}/{quote(str(raw.get('finalVideoFile')))}"
                        if raw.get("finalVideoFile")
                        else None
                    ),
                    "finalDuration": int(raw.get("finalDuration") or 0),
                }
            )
        return items

    def get(self, episode_id: str) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            changed = self._ensure_mapping(episode)
            if self._auto_link_cast(episode):
                changed = True
            if self._migrate_keyframes(episode):
                changed = True
            if self._normalize_scene_cast(episode):
                changed = True
            if changed:
                self._save(episode)
            return self._public(episode)

    _GRAPHIC_PLACEMENT = {
        "panel": {"x": 0.012, "y": 0.120, "width": 0.62, "mode": "alpha"},
        "notice": {"x": 0.040, "y": 0.150, "width": 0.34, "mode": "wall"},
        "newspaper": {"x": 0.050, "y": 0.100, "width": 0.58, "mode": "alpha"},
    }

    _GRAPHIC_STYLE = {"panel": "cold_hud", "notice": "parchment", "newspaper": "letterpress"}

    def update(self, episode_id: str, data: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            if "title" in data:
                episode["title"] = str(data["title"] or episode.get("title") or "未命名").strip()[:80]
            if "novelTitle" in data:
                episode["novelTitle"] = re.sub(
                    r"\s+", " ", str(data.get("novelTitle") or "")
                ).strip()[:80]
            if "variant" in data:
                episode["variant"] = str(data.get("variant") or "").strip()[:40]
            if "projectNo" in data:
                try:
                    episode["projectNo"] = max(0, int(data.get("projectNo") or 0))
                except (TypeError, ValueError):
                    pass
            if "style" in data:
                episode["visualStyle"] = str(data.get("style") or "").strip()[:240]
            if "styleKey" in data:
                key = normalize_style_key(data.get("styleKey"))
                settings = episode.get("settings") if isinstance(episode.get("settings"), dict) else {}
                previous = str(settings.get("styleKey") or "") or _episode_style_key(episode)
                settings["styleKey"] = key
                episode["settings"] = settings
                episode["visualStyle"] = style_visual(key)
                if key and key != previous:
                    counts = visual_asset_counts(episode)
                    if counts["castRefs"] or counts["keyframes"] or counts["videos"]:
                        # 有视觉资产按旧画风出货：记下来，刷新页面也还在，直到逐项重做。
                        episode["styleStaleSince"] = now_iso()
                        episode["styleStaleFrom"] = previous
                    else:
                        episode.pop("styleStaleSince", None)
                        episode.pop("styleStaleFrom", None)
            if "directorStyle" in data:
                raw_key = str(data.get("directorStyle") or "").strip()
                style = director_style_layer.style_for(self.config, raw_key) if raw_key else None
                settings = episode.get("settings") if isinstance(episode.get("settings"), dict) else {}
                settings["directorStyle"] = style.key if style else ""
                episode["settings"] = settings
            if "gagEnabled" in data or "gag" in data or "comedy" in data:
                value = data.get("gagEnabled", data.get("gag", data.get("comedy")))
                settings = episode.get("settings") if isinstance(episode.get("settings"), dict) else {}
                settings["gagEnabled"] = coerce_enabled(value)
                episode["settings"] = settings
            if "requireAnimaticConfirm" in data:
                # 付费生成前是否强制要求已确认 Animatic；显式写入后覆盖全局设置。
                episode["requireAnimaticConfirm"] = coerce_enabled(
                    data.get("requireAnimaticConfirm"), False
                )
            if "branchFlags" in data:
                # 增强支线的开关：关掉只是"不参与"，不影响主线出片。
                raw_flags = data.get("branchFlags")
                if isinstance(raw_flags, dict):
                    allowed = {"director", "cast", "world", "voice"}
                    episode["branchFlags"] = {
                        str(key): bool(value)
                        for key, value in raw_flags.items()
                        if str(key) in allowed
                    }
            if "tone" in data or "toneKey" in data:
                settings = episode.get("settings") if isinstance(episode.get("settings"), dict) else {}
                raw = data.get("tone") if "tone" in data else data.get("toneKey")
                key = str(data.get("toneKey") or "").strip()
                if raw in (None, "", {}):
                    episode.pop("tone", None)
                    settings["toneKey"] = ""
                else:
                    normalized = tone_layer.coerce_tone(raw, key)
                    if normalized:
                        episode["tone"] = normalized
                        settings["toneKey"] = normalized["key"]
                    else:
                        episode.pop("tone", None)
                        settings["toneKey"] = ""
                episode["settings"] = settings
            if "audio" in data:
                episode["audio"] = bool(data.get("audio"))
            if "videoResolution" in data:
                value = str(data.get("videoResolution") or "").strip().lower()
                episode["videoResolution"] = value if value in {"480p", "720p", "1080p"} else "720p"
            if "profile" in data:
                value = str(data.get("profile") or "").strip().lower()
                episode["profile"] = value if value in {"delivery", "private", "internal"} else "delivery"
            if "musicFile" in data:
                value = str(data.get("musicFile") or "").strip()[:240]
                if value:
                    episode["musicFile"] = value
                else:
                    episode.pop("musicFile", None)
            if "musicGainDb" in data:
                try:
                    episode["musicGainDb"] = max(-40.0, min(0.0, float(data.get("musicGainDb"))))
                except (TypeError, ValueError):
                    pass
            if "musicDucking" in data:
                episode["musicDucking"] = bool(data.get("musicDucking"))
            if "audioMode" in data:
                value = str(data.get("audioMode") or "").strip().lower()
                settings = episode.get("settings") if isinstance(episode.get("settings"), dict) else {}
                settings["audioMode"] = value if value in voice_layer.AUDIO_MODES else "native"
                episode["settings"] = settings
            if "locations" in data:
                episode["locations"] = _normalize_locations(data.get("locations"))
            if "props" in data:
                episode["props"] = _normalize_props(data.get("props"))
            raw_scenes = data.get("scenes")
            contract_touched = False
            if isinstance(raw_scenes, list):
                by_id = {scene.get("id"): scene for scene in episode.get("scenes", [])}
                for patch in raw_scenes:
                    if not isinstance(patch, dict):
                        continue
                    scene = by_id.get(patch.get("id"))
                    if not scene:
                        continue
                    if "prompt" in patch:
                        scene["prompt"] = str(patch.get("prompt") or "").strip()[:2400]
                    if "contract" in patch:
                        raw_contract = patch.get("contract")
                        if raw_contract in (None, "", {}):
                            scene.pop("contract", None)
                        elif isinstance(raw_contract, dict):
                            contract_errors = shot_contract_layer.raw_contract_errors(
                                scene, raw_contract, episode
                            )
                            if contract_errors:
                                raise ValueError(
                                    shot_contract_layer.blocking_message(contract_errors, "保存")
                                )
                            scene["contract"] = shot_contract_layer.normalize_contract(
                                raw_contract, scene, episode, source="explicit"
                            )
                        else:
                            raise ValueError("镜头契约必须是 JSON 对象")
                        contract_touched = True
                    if "videoPrompt" in patch:
                        scene["videoPrompt"] = str(patch.get("videoPrompt") or "").strip()[:2200]
                    if "script" in patch:
                        scene["script"] = str(patch.get("script") or "").strip()[:6000]
                    if "performance" in patch:
                        scene["performance"] = str(patch.get("performance") or "").strip()[:600]
                    if "gag" in patch:
                        # 喜剧动作：只认 gag.py 里的 key（中文触发词也收）。
                        scene["gag"] = gag_normalize(patch.get("gag"))
                    if "tone" in patch or "toneFunction" in patch or "toneDelta" in patch or "toneScale" in patch:
                        raw = patch.get("tone")
                        item: dict[str, Any] = {}
                        if isinstance(raw, dict):
                            function = str(raw.get("function") or "").strip()
                            if function in tone_layer.FUNCTION_DELTAS:
                                item["function"] = function
                            if isinstance(raw.get("delta"), dict):
                                item["delta"] = {
                                    axis: tone_layer.clamp(raw["delta"].get(axis), -0.45, 0.45)
                                    for axis in tone_layer.AXES
                                    if raw["delta"].get(axis) is not None
                                }
                            if raw.get("scale") is not None:
                                item["scale"] = tone_layer.clamp(raw.get("scale"), 0.0, 1.6)
                            for field in ("hinge", "residual"):
                                if raw.get(field):
                                    item[field] = str(raw.get(field)).strip()[:160]
                            if isinstance(raw.get("invariants"), list):
                                item["invariants"] = [
                                    str(value).strip()[:80]
                                    for value in raw["invariants"][:4]
                                    if str(value).strip()
                                ]
                            if raw.get("ramp") is not None:
                                try:
                                    item["ramp"] = max(0, min(3, int(raw.get("ramp"))))
                                except (TypeError, ValueError):
                                    pass
                        elif isinstance(raw, str) and raw.strip() in tone_layer.FUNCTION_DELTAS:
                            item["function"] = raw.strip()
                        function = str(patch.get("toneFunction") or "").strip()
                        if function in tone_layer.FUNCTION_DELTAS:
                            item["function"] = function
                        if isinstance(patch.get("toneDelta"), dict):
                            item["delta"] = {
                                axis: tone_layer.clamp(patch["toneDelta"].get(axis), -0.45, 0.45)
                                for axis in tone_layer.AXES
                                if patch["toneDelta"].get(axis) is not None
                            }
                        if patch.get("toneScale") is not None:
                            item["scale"] = tone_layer.clamp(patch.get("toneScale"), 0.0, 1.6)
                        if item:
                            scene["tone"] = item
                        else:
                            scene.pop("tone", None)
                    if "subtext" in patch:
                        scene["subtext"] = str(patch.get("subtext") or "").strip()[:400]
                    if "visualDetail" in patch:
                        scene["visualDetail"] = str(patch.get("visualDetail") or "").strip()[:600]
                    if "title" in patch:
                        scene["title"] = str(patch.get("title") or "").strip()[:40]
                    if "function" in patch:
                        value = str(patch.get("function") or "").strip()
                        allowed = {"establishing", "insert", "action", "reaction", "dialogue", "transition", "climax"}
                        scene["function"] = value if value in allowed else ""
                    for key, limit in {
                        "actionKey": 60,
                        "shotSize": 40,
                        "camera": 200,
                        "action": 400,
                        "entryState": 300,
                        "exitState": 300,
                        "sound": 240,
                        "transition": 240,
                    }.items():
                        if key in patch:
                            scene[key] = str(patch.get(key) or "").strip()[:limit]
                    if "duration" in patch:
                        scene["duration"] = _clamp_scene_duration(patch.get("duration"), default=5)
                    if "readableText" in patch:
                        values = patch.get("readableText") or []
                        if isinstance(values, str):
                            values = re.split(r"[,，/、\s]+", values)
                        scene["readableText"] = [
                            str(value).strip()[:80] for value in values if str(value).strip()
                        ][:2]
                    if "dialogue" in patch:
                        dialogue = []
                        for item in patch.get("dialogue") or []:
                            if not isinstance(item, dict):
                                continue
                            speaker = str(item.get("speaker") or "").strip()
                            line = str(item.get("line") or "").strip()
                            if speaker and line:
                                entry = {
                                    "speaker": speaker[:40],
                                    "line": line[:220],
                                    "delivery": str(item.get("delivery") or "").strip()[:80],
                                }
                                if item.get("performance"):
                                    entry["performance"] = item.get("performance")
                                dialogue.append(entry)
                        scene["dialogue"] = dialogue[:8]
                    if "selected" in patch:
                        scene["selected"] = bool(patch.get("selected"))
            if contract_touched:
                episode["continuityLedger"] = shot_contract_layer.ledger_payload(episode)
            self._save(episode)
            return self._public(episode)

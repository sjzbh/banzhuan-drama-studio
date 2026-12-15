"""Pipeline stage: casting.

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


class CastingMixin:
    def _normalize_scene_cast(self, episode: dict[str, Any]) -> bool:
        """拆镜头后做一致性归一：

        1. 镜头语言明确「不出现人物」的空镜，不绑角色（否则出图会要求人物入镜，与镜头语言打架）；
        2. 外形还没定稿的形态（原文尚未描写/待补）不进任何镜头，避免模型凭空编一张脸。
        """
        changed = False
        cast_by_name = {
            str(member.get("name")): member
            for member in (episode.get("cast") or [])
            if isinstance(member, dict)
        }
        for scene in episode.get("scenes") or []:
            if not isinstance(scene, dict):
                continue
            action_text = " ".join(
                str(scene.get(key) or "")
                for key in ("action", "videoPrompt", "script", "prompt")
            )
            is_empty = bool(self._EMPTY_SHOT_RE.search(action_text))
            setting_text = f"{scene.get('setting') or ''} {scene.get('prompt') or ''}"
            interior = "内景" in setting_text and "外景" not in setting_text
            if scene.get("emptyShot") and not is_empty:
                scene.pop("emptyShot", None)
                scene.pop("shotWarning", None)
                changed = True
            # 内景镜头却没有人：多半是机位/镜头语言写错了，标出来便于人工复核
            if is_empty and interior:
                if scene.get("shotWarning") != "内景镜头没有角色：确认机位是否真的看不到人物，否则应让人物入镜":
                    scene["shotWarning"] = "内景镜头没有角色：确认机位是否真的看不到人物，否则应让人物入镜"
                    changed = True
            elif not is_empty and scene.get("shotWarning"):
                scene.pop("shotWarning", None)
                changed = True
            names = [str(name) for name in (scene.get("characters") or [])]
            if not names:
                continue
            if is_empty:
                scene["characters"] = []
                scene["emptyShot"] = True
                changed = True
                continue
            kept: list[str] = []
            for name in names:
                member = cast_by_name.get(name) or {}
                appearance = str(member.get("appearance") or member.get("face") or "")
                if not member.get("characterId") and self._PENDING_FORM_RE.search(appearance):
                    changed = True
                    continue
                kept.append(name)
            if kept != names:
                scene["characters"] = kept
                changed = True
        return changed

    def _existing_character(self, name: str, identity_code: str = "") -> Character | None:
        if identity_code:
            found = self.library.find_character_by_identity(identity_code)
            if found:
                return found
        # 新项目默认是空项目：不按姓名去资产库里自动继承。
        # 资产由用户在每一步手动点选（cast[].characterId），
        # 否则用同一本小说开新项目会撞上旧项目的人物卡。
        if not bool(self.config.load_settings().get("characterAutoReuse")):
            return None
        target = self._name_key(name)
        if not target:
            return None
        for character in self.library.characters.values():
            if self._name_key(character.name) == target:
                return character
        return None

    @staticmethod
    def _name_key(name: Any) -> str:
        return re.sub(r"\s+", "", str(name or "")).casefold()

    def _form_groups(self, cast: list[dict[str, Any]] | None) -> dict[str, list[dict[str, Any]]]:
        """Group cast entries that are the same person in different forms."""
        groups: dict[str, list[dict[str, Any]]] = {}
        for member in cast or []:
            if not isinstance(member, dict):
                continue
            form_of = str(member.get("formOf") or "").strip()
            if not form_of:
                continue
            groups.setdefault(self._name_key(form_of), []).append(member)
        for members in groups.values():
            members.sort(key=lambda item: self._form_change_at(item))
        return groups

    @staticmethod
    def _form_change_at(member: dict[str, Any]) -> int:
        try:
            return max(0, int(member.get("formChangeAt") or 0))
        except (TypeError, ValueError):
            return 0

    def _pick_form_for_span(
        self,
        members: list[dict[str, Any]],
        sentence_start: int = 0,
        sentence_end: int = 0,
    ) -> dict[str, Any] | None:
        """Pick the form visible in a sentence span.

        The form whose change point falls inside (or before) the span wins;
        a span that crosses the change uses the post-change form.
        """
        if not members:
            return None
        if len(members) == 1:
            return members[0]
        span_end = max(int(sentence_start or 0), int(sentence_end or 0))
        chosen = members[0]
        for member in members:
            change_at = self._form_change_at(member)
            if change_at and change_at <= span_end:
                chosen = member
        return chosen

    def _resolve_cast_names(
        self,
        cast: list[dict[str, Any]] | None,
        raw_names: Any,
        sentence_start: int = 0,
        sentence_end: int = 0,
        groups: dict[str, list[dict[str, Any]]] | None = None,
    ) -> list[str]:
        """Map model-written names onto cast entries, including form names."""
        known_names = {str(member.get("name")) for member in cast or [] if isinstance(member, dict)}
        form_groups = groups if groups is not None else self._form_groups(cast)
        resolved: list[str] = []
        for raw_name in split_list(raw_names):
            candidate = str(raw_name).strip()
            if not candidate:
                continue
            if candidate in known_names:
                resolved.append(candidate)
                continue
            members = form_groups.get(self._name_key(candidate))
            if not members:
                # Loose match: 模型可能把「星瑕·变化后（待揭晓）」写成「星瑕·变化后」，
                # 也可能写别的形态名。按「本名·…」前缀归到同一组，形态再由句子区间决定。
                flat = self._name_key(candidate)
                for key, group in sorted(form_groups.items(), key=lambda item: -len(item[0])):
                    if flat.startswith(key) and flat[len(key):len(key) + 1] in {"·", "・", ".", "•"}:
                        members = group
                        break
            if not members:
                continue
            picked = self._pick_form_for_span(members, sentence_start, sentence_end)
            if picked and picked.get("name"):
                resolved.append(str(picked["name"]))
        return list(dict.fromkeys(resolved))

    def _reference_image(self, character: Character, style_key: str = "") -> tuple[str, str] | None:
        """Return the canonical reference for one style.

        A card can hold looks for several styles (a realistic show and a
        cel-shaded spin-off, for example).  The pipeline must only reuse an
        image generated for the episode's style; otherwise a realistic face
        silently leaks into an anime episode.  Cards from before per-image
        style tags keep working through the legacy fallback below.
        """
        current = normalize_style_key(style_key) if str(style_key or "").strip() else ""
        current_revision = style_revision(current) if current else 0
        card_style = normalize_style_key(character.style_key) if character.style_key else ""

        def usable(image_id: str) -> Any:
            image = self.library.images.get(image_id)
            if not image or image.source == "placeholder":
                return None
            if not (self.config.images_dir / image.file).exists():
                return None
            return image

        # 卡片封面优先：人工「设为封面」的那张，就是这一档要用的参考。
        # 以前只按 image_ids 顺序取第一张，导致新生成的图挂上卡也换不掉旧参考。
        cover = usable(character.base_image_id) if character.base_image_id else None
        if cover is not None:
            cover_style = normalize_style_key(cover.style_key) if cover.style_key else ""
            if not current:
                return cover.id, f"/media/thumbs/{quote(cover.thumb)}"
            if cover_style == current and cover.style_revision >= current_revision:
                return cover.id, f"/media/thumbs/{quote(cover.thumb)}"
            if not cover_style and (not card_style or card_style == current):
                return cover.id, f"/media/thumbs/{quote(cover.thumb)}"

        if current:
            for image_id in character.image_ids:
                image = usable(image_id)
                if image and image.style_key and normalize_style_key(image.style_key) == current:
                    if image.style_revision >= current_revision:
                        return image.id, f"/media/thumbs/{quote(image.thumb)}"
            # Legacy: untagged images belong to the card's original style.  If
            # the card has no lock yet, treat its images as the current style.
            # A revision bump makes them stale; never use an old cartoon face
            # as the identity reference for a newly reworked look.
            if not card_style or card_style == current:
                for image_id in character.image_ids:
                    image = usable(image_id)
                    if image and not image.style_key:
                        return image.id, f"/media/thumbs/{quote(image.thumb)}"
            return None
        for image_id in character.image_ids:
            image = usable(image_id)
            if image:
                return image.id, f"/media/thumbs/{quote(image.thumb)}"
        return None

    def _seed_reference_image(
        self,
        character: Character,
        style_key: str = "",
        exclude_image_ids: set[str] | None = None,
    ) -> str:
        """给「原文没写长相」的角色挑一张现有立绘当 img2img 种子。

        只在性别和年龄带都对得上时才用：同人群加分、同风格加分、已被别的卡占用减分。
        同集其它角色的脸必须排除（报童不能长成面包贩的样子）。
        找不到合格的就返回空——宁可用纯提示词，也不拿错性别的脸去带偏。
        """
        drop = {str(item) for item in (exclude_image_ids or set()) if str(item)}
        want_text = " ".join(
            [character.name] + list(character.people or []) + list(character.tags or [])
        )
        want_band = age_band_of(want_text)
        want_gender = gender_of(want_text)
        want_people = {str(item).strip() for item in (character.people or []) if str(item).strip()}
        if not (want_band or want_gender or want_people):
            return ""
        current = normalize_style_key(style_key) if str(style_key or "").strip() else ""
        used = {
            str(getattr(item, "base_image_id", "") or "")
            for item in getattr(self.library, "characters", {}).values()
        }
        best_id = ""
        best_score = 0
        for image in getattr(self.library, "images", {}).values():
            if image.source == "placeholder":
                continue
            if image.id in drop:
                continue
            if not (self.config.images_dir / image.file).exists():
                continue
            tags_text = " ".join(
                list((image.categories or {}).get("人群") or [])
                + list(image.tags or [])
                + [image.title or ""]
            )
            band = age_band_of(tags_text)
            gender = gender_of(tags_text)
            # 缺标就不敢用：宁可纯文字，也别再把错脸当锚点
            if want_band and band != want_band:
                continue
            if want_gender and gender != want_gender:
                continue
            score = 0
            if {str(item) for item in ((image.categories or {}).get("人群") or [])} & want_people:
                score += 5
            if band and band == want_band:
                score += 3
            if gender and gender == want_gender:
                score += 3
            image_style = normalize_style_key(image.style_key) if image.style_key else ""
            if current and image_style == current:
                score += 3
            elif current and image_style:
                score -= 2
            if image.id in used:
                score -= 2
            if score > best_score:
                best_score = score
                best_id = image.id
        return best_id if best_score >= 6 else ""

    def _auto_link_cast(self, episode: dict[str, Any]) -> bool:
        """Resolve existing cards + their canonical reference without generating."""
        changed = False
        all_ready = True
        current_style = _episode_style_key(episode)
        for member in episode.get("cast", []):
            character = None
            if member.get("characterId"):
                character = self.library.get_character(str(member["characterId"]))
            if character is None and member.get("existingCharacterId"):
                character = self.library.get_character(str(member["existingCharacterId"]))
            if character is None:
                character = self._existing_character(
                    str(member.get("name") or ""),
                    str(member.get("identityCode") or ""),
                )
            if character is None:
                all_ready = False
                continue
            if member.get("characterId") != character.id:
                member["characterId"] = character.id
                changed = True
            if member.get("existingCharacterId") != character.id:
                member["existingCharacterId"] = character.id
                changed = True
            if member.get("identityCode") != character.identity_code:
                member["identityCode"] = character.identity_code
                changed = True
            reference = self._reference_image(character, current_style)
            if reference:
                image_id, thumb_url = reference
                if member.get("referenceImageId") != image_id:
                    member["referenceImageId"] = image_id
                    changed = True
                if member.get("referenceThumbUrl") != thumb_url:
                    member["referenceThumbUrl"] = thumb_url
                    changed = True
                if member.get("styleKey") != current_style:
                    member["styleKey"] = current_style
                    changed = True
                if member.get("status") != "ready":
                    member["status"] = "ready"
                    changed = True
                if member.get("error"):
                    member["error"] = ""
                    changed = True
            else:
                all_ready = False
                if member.get("status") == "ready":
                    member["status"] = "draft"
                    changed = True
        if all_ready and episode.get("cast"):
            if episode.get("status") == "storyboard":
                episode["status"] = "cast_ready"
                changed = True
        return changed

    def add_cast_member(self, episode_id: str, data: dict[str, Any]) -> dict[str, Any]:
        """Append a hand-written cast entry.

        The planner can miss a character (or a whole form); this keeps the
        storyboard usable without re-running the whole analysis.
        """
        with self.lock:
            episode = self._load(episode_id)
            cast = episode.get("cast") if isinstance(episode.get("cast"), list) else []
            name = str(data.get("name") or "").strip()[:80]
            form_of = str(data.get("formOf") or "").strip()[:80]
            form_label = str(data.get("formLabel") or "").strip()[:40]
            if form_label and form_of and "·" not in name:
                name = f"{form_of}·{form_label}"
            if not name:
                raise ValueError("角色名不能为空")
            key = self._name_key(name)
            if any(self._name_key(str(member.get("name") or "")) == key for member in cast):
                raise ValueError(f"角色「{name}」已经在角色表里")
            try:
                change_at = int(data.get("formChangeAt") or 0)
            except (TypeError, ValueError):
                change_at = 0
            identity_code = str(data.get("identityCode") or "").strip()
            character: Character | None = None
            if data.get("characterId"):
                character = self.library.get_character(str(data["characterId"]))
            if character is None:
                character = self._existing_character(name, identity_code)
            face = strip_style_words(str(data.get("face") or "")).strip()[:300]
            hair = strip_style_words(str(data.get("hair") or "")).strip()[:300]
            body = strip_style_words(str(data.get("body") or "")).strip()[:300]
            outfit = strip_style_words(str(data.get("outfit") or "")).strip()[:600]
            outfit_top = strip_style_words(str(data.get("outfitTop") or "")).strip()[:300]
            outfit_bottom = strip_style_words(str(data.get("outfitBottom") or "")).strip()[:300]
            socks = strip_style_words(str(data.get("socks") or "")).strip()[:200]
            shoes = strip_style_words(str(data.get("shoes") or "")).strip()[:200]
            accessories = strip_style_words(str(data.get("accessories") or "")).strip()[:300]
            outfit = compose_outfit(
                outfit, outfit_top, outfit_bottom, socks, shoes, accessories
            )
            member = {
                "index": len(cast),
                "name": name,
                "formOf": form_of or None,
                "formLabel": form_label or None,
                "formChangeAt": max(0, change_at),
                "identityCode": identity_code or (character.identity_code if character else ""),
                "people": split_list(data.get("people")),
                "oneLiner": str(data.get("oneLiner") or "").strip()[:200],
                "face": face,
                "hair": hair,
                "body": body,
                "outfit": outfit,
                "outfitTop": outfit_top,
                "outfitBottom": outfit_bottom,
                "socks": socks,
                "shoes": shoes,
                "accessories": accessories,
                "appearance": compose_look(
                    face, hair, body, outfit, outfit_top, outfit_bottom, socks, shoes, accessories
                ) or strip_style_words(str(data.get("appearance") or "")).strip()[:1000],
                "personality": str(data.get("personality") or "").strip()[:600],
                "background": str(data.get("background") or "").strip()[:600],
                "tags": split_list(data.get("tags")),
                "existingCharacterId": character.id if character else None,
                "characterId": None,
                "referenceImageId": None,
                "status": "draft",
                "error": "",
                "manual": True,
            }
            cast.append(member)
            for position, item in enumerate(cast):
                item["index"] = position
            episode["cast"] = cast
            self._auto_link_cast(episode)
            self._save(episode)
            return self._public(episode)

    def set_cast_reference(self, episode_id: str, index: int, image_id: str) -> dict[str, Any]:
        """把项目里某一档的参考图直接换成指定影像（点图即换，不重新生成）。"""
        with self.lock:
            episode = self._load(episode_id)
            cast = episode.get("cast") if isinstance(episode.get("cast"), list) else []
            if index < 0 or index >= len(cast):
                raise ValueError("人物索引不存在")
            member = cast[index]
            image = self.library.get_image(str(image_id or "").strip())
            if not image:
                raise ValueError("影像不存在")
            if image.source == "placeholder":
                raise ValueError("占位图不能当参考图")
            if not (self.config.images_dir / image.file).exists():
                raise ValueError("影像文件缺失")
            member["referenceImageId"] = image.id
            member["referenceThumbUrl"] = f"/media/thumbs/{quote(image.thumb)}"
            member["referenceImageUrl"] = f"/media/images/{quote(image.file)}"
            if image.style_key:
                member["styleKey"] = normalize_style_key(image.style_key)
            member["styleStale"] = False
            member["status"] = "ready"
            member["error"] = ""
            # 这张图本来就属于这张卡：顺手把卡片封面也换过去，两边保持一致。
            card_id = str(member.get("characterId") or "")
            if card_id:
                card = self.library.get_character(card_id)
                if card and image.id in (card.image_ids or []):
                    image_ids = [image.id] + [item for item in card.image_ids if item != image.id]
                    try:
                        self.library.update_character(
                            card_id, {"imageIds": image_ids, "baseImageId": image.id}
                        )
                    except Exception:  # noqa: BLE001 - 同步卡片失败不影响项目绑定
                        LOGGER.warning("同步人物卡封面失败：%s", card_id)
            for scene in episode.get("scenes", []) or []:
                for ref in scene.get("castRefs", []) or []:
                    if isinstance(ref, dict) and ref.get("name") == member.get("name"):
                        ref["lookId"] = image.id
            episode["updated"] = now_iso()
            self._save(episode)
            return self._public(episode)

    def relink_cast_character(self, episode_id: str, index: int, character_id: str) -> dict[str, Any]:
        """把某档换成另一张人物卡：脸、身份码、参考图一起换，角色名保留。"""
        with self.lock:
            episode = self._load(episode_id)
            cast = episode.get("cast") if isinstance(episode.get("cast"), list) else []
            if index < 0 or index >= len(cast):
                raise ValueError("人物索引不存在")
            member = cast[index]
            character = self.library.get_character(str(character_id or "").strip())
            if not character:
                raise ValueError("人物卡不存在")
            style_key = _episode_style_key(episode)
            reference = self._reference_image(character, style_key)
            member["characterId"] = character.id
            member["existingCharacterId"] = character.id
            member["identityCode"] = character.identity_code
            member["face"] = character.face
            member["hair"] = character.hair
            member["body"] = character.body
            member["outfit"] = character.outfit
            member["outfitTop"] = character.outfit_top
            member["outfitBottom"] = character.outfit_bottom
            member["socks"] = character.socks
            member["shoes"] = character.shoes
            member["accessories"] = character.accessories
            member["appearance"] = character.appearance
            member["styleKey"] = style_key
            if reference:
                image = self.library.get_image(reference[0])
                member["referenceImageId"] = reference[0]
                member["referenceThumbUrl"] = reference[1]
                if image:
                    member["referenceImageUrl"] = f"/media/images/{quote(image.file)}"
                member["status"] = "ready"
                member["styleStale"] = False
            else:
                member["referenceImageId"] = ""
                member["referenceThumbUrl"] = ""
                member["referenceImageUrl"] = ""
                member["status"] = "draft"
            member["error"] = ""
            for scene in episode.get("scenes", []) or []:
                for ref in scene.get("castRefs", []) or []:
                    if isinstance(ref, dict) and ref.get("name") == member.get("name"):
                        ref["characterId"] = character.id
                        ref["assetId"] = member.get("assetId") or ref.get("assetId", "")
                        ref["lookId"] = member.get("referenceImageId") or ref.get("lookId", "")
            episode["updated"] = now_iso()
            self._save(episode)
            return self._public(episode)

    def remove_cast_member(self, episode_id: str, index: int) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            cast = episode.get("cast") if isinstance(episode.get("cast"), list) else []
            if index < 0 or index >= len(cast):
                raise ValueError("人物索引不存在")
            removed = cast.pop(index)
            removed_name = str(removed.get("name") or "")
            for position, item in enumerate(cast):
                item["index"] = position
            episode["cast"] = cast
            if removed_name:
                # Drop dangling references so generation never asks for a card
                # that no longer exists.
                for beat in episode.get("beats", []) or []:
                    beat["characters"] = [
                        name for name in (beat.get("characters") or []) if name != removed_name
                    ]
                for scene in episode.get("scenes", []) or []:
                    scene["characters"] = [
                        name for name in (scene.get("characters") or []) if name != removed_name
                    ]
                    scene["dialogue"] = [
                        line for line in (scene.get("dialogue") or [])
                        if str(line.get("speaker") or "") != removed_name
                    ]
            if not cast:
                episode["status"] = "plan"
            self._save(episode)
            return self._public(episode)

    def prepare_cast_member(self, episode_id: str, index: int, force: bool = False) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            self._ensure_asset_ids(episode)
            self._auto_link_cast(episode)
            cast = episode.get("cast", [])
            if index < 0 or index >= len(cast):
                raise ValueError("人物索引不存在")
            member = cast[index]
            style_key = _episode_style_key(episode)
            preset = resolve_style(style_key)
            character: Character | None = None
            if member.get("characterId"):
                character = self.library.get_character(str(member["characterId"]))
            if character is None and member.get("existingCharacterId"):
                character = self.library.get_character(str(member["existingCharacterId"]))
            if character is None:
                character = self._existing_character(str(member.get("name") or ""))
            if character is None:
                form_label = str(member.get("formLabel") or "").strip()
                form_of = str(member.get("formOf") or "").strip()
                card_tags = [str(tag) for tag in (member.get("tags") or []) if str(tag).strip()]
                if form_label and f"形态:{form_label}" not in card_tags:
                    card_tags.append(f"形态:{form_label}")
                card_notes = "由漫剧流水线从章节中提取"
                if str(member.get("inference") or "").strip():
                    card_notes += f"｜推定依据：{str(member.get('inference'))[:200]}"
                if form_label:
                    card_notes += f"｜形态：{form_label}" + (f"（本名：{form_of}）" if form_of else "")
                character_data = self.library.create_character(
                    {
                        "name": member.get("name") or "未命名角色",
                        "people": member.get("people") or [],
                        "tags": card_tags,
                        "favorite": False,
                        "oneLiner": member.get("oneLiner") or "",
                        "face": member.get("face") or "",
                        "hair": member.get("hair") or "",
                        "body": member.get("body") or "",
                        "outfit": member.get("outfit") or "",
                        "outfitTop": member.get("outfitTop") or "",
                        "outfitBottom": member.get("outfitBottom") or "",
                        "socks": member.get("socks") or "",
                        "shoes": member.get("shoes") or "",
                        "accessories": member.get("accessories") or "",
                        "appearance": member.get("appearance") or "",
                        "personality": member.get("personality") or "",
                        "background": member.get("background") or "",
                        "notes": card_notes,
                        "styleKey": style_key,
                    }
                )
                character = self.library.get_character(character_data["id"])
            if character is None:
                raise ValueError("人物卡创建失败")
            member["characterId"] = character.id
            member["existingCharacterId"] = character.id

            reference = self._reference_image(character, style_key)
            if (
                reference
                and not force
                and member.get("status") == "ready"
                and member.get("referenceImageId") == reference[0]
            ):
                member["styleKey"] = style_key
                self._save(episode)
                return self._public(episode)

            appearance = str(member.get("appearance") or character.appearance or "")
            pending = (
                str(member.get("designStatus") or "") == "placeholder"
                or "原文未描写" in appearance
                or "待补" in appearance
            )
            if pending and reference is None:
                raise ValueError(
                    f"「{member.get('name') or character.name}」的外形还没定（原文未描写）。"
                    "先在人物卡里补外观，或按季书里的暂定设计填好，再生成参考图；"
                    "现在生成会编出一张脸，后面对不上。"
                )

            if reference is not None and not force:
                member["referenceImageId"], member["referenceThumbUrl"] = reference
                image = self.library.get_image(member["referenceImageId"])
                if image:
                    member["referenceImageUrl"] = f"/media/images/{quote(image.file)}"
            else:
                # A new style is a new 定妆, not a style transfer: feeding the
                # old realistic portrait as an image reference would pull the
                # output back toward photorealism.  Only re-rolls inside the
                # same style use the current look as the identity anchor.
                old_style = (
                    normalize_style_key(character.style_key)
                    if character.style_key
                    else ""
                )
                if old_style and old_style != style_key:
                    self.library.tag_character_untagged_images(character.id, old_style)
                identity_refs = [reference[0]] if reference else []
                seed_id = ""
                if not identity_refs:
                    # 新建卡、原文又没写长相：先找一张同年龄带同性别的现有立绘当种子，
                    # 用「图 + 提示词」生成，比纯文字猜脸稳定得多。
                    # 同集其它角色的脸必须排除，否则报童会长成面包贩。
                    banned: set[str] = {str(item) for item in (character.image_ids or []) if item}
                    other_characters = {
                        str(item.get("characterId"))
                        for item in cast
                        if item.get("characterId")
                        and str(item.get("characterId")) != str(character.id)
                    }
                    for item in cast:
                        if str(item.get("characterId") or "") == str(character.id):
                            continue
                        for key in ("referenceImageId", "referenceSeedId"):
                            if item.get(key):
                                banned.add(str(item[key]))
                        for image_id in item.get("referenceImageIds") or []:
                            if image_id:
                                banned.add(str(image_id))
                    for image in (self.library.images or {}).values():
                        meta = getattr(image, "provider_meta", {}) or {}
                        owner = str(meta.get("characterId") or "")
                        if owner and owner == str(character.id):
                            banned.add(image.id)  # 自己的旧图（含被换掉的那张）不当种子
                        elif owner in other_characters:
                            banned.add(image.id)
                    seed_id = self._seed_reference_image(
                        character, style_key, exclude_image_ids=banned
                    )
                    if seed_id:
                        identity_refs = [seed_id]
                        member["referenceSeedId"] = seed_id
                gallery_path = None
                if not identity_refs:
                    # 大素材库兜底：按年龄带/性别挑一张三视图/立绘当参考图，
                    # 先「借脸」再换装，比凭空生成稳定。
                    hint = " ".join(
                        part
                        for part in (
                            character.one_liner,
                            character.face,
                            character.hair,
                            character.body,
                            character.outfit,
                        )
                        if part
                    )
                    scope = " ".join([character.name] + list(character.people or []) + [hint])
                    picks = self.gallery.search(
                        hint,
                        band=age_band_of(scope),
                        gender=gender_of(scope),
                        limit=5,
                    )
                    library_hint = ""
                    for picked in picks:
                        candidate = self.gallery.materialize(picked)
                        if candidate:
                            gallery_path = candidate
                            member["galleryReferenceId"] = picked.get("id")
                            break
                    if not gallery_path and picks:
                        # 只有文字素材（提示词包）时：把抽出来的外形当参考写进提示词。
                        best = picks[0].get("look") or {}
                        parts = [
                            str(best.get(key) or "").strip()
                            for key in ("face", "hair", "body", "outfitTop", "accessories")
                        ]
                        library_hint = "；".join(part for part in parts if part)[:300]
                        if library_hint:
                            member["galleryPromptId"] = picks[0].get("id")
                prompt = self._character_image_prompt(character, style_key)
                if seed_id or gallery_path:
                    prompt += (
                        "参考图只取五官与脸型作为身份锚点；发型、服装、年龄感和背景按本卡片重画，"
                        "不要照搬参考图的造型。"
                    )
                elif library_hint:
                    prompt += f"外形参考（素材库同人群性格）：{library_hint}。"
                settings = self.config.load_settings()
                result = ImageGenerationService(self.library, self.config).generate(
                    prompt=prompt,
                    prompt_id=None,
                    model=str(settings["image_model"]),
                    size="1728x2304",
                    watermark=False,
                    character_id=character.id,
                    reference_image_ids=identity_refs,
                    reference_image_paths=[gallery_path] if gallery_path else None,
                    title_suffix=f"{preset['label']}定妆",
                    extra_tags=[f"画风:{preset['label']}", "定妆"],
                    style_key=style_key,
                )
                images = result.get("images", [])
                if not images:
                    raise ValueError("角色参考图生成失败")
                image = images[-1]
                try:
                    saved = self.library.get_image(str(image.get("id") or ""))
                    if saved:
                        self.gallery.add_generated(
                            path=self.config.images_dir / saved.file,
                            look={
                                "face": character.face,
                                "hair": character.hair,
                                "body": character.body,
                                "outfitTop": character.outfit_top,
                                "outfitBottom": character.outfit_bottom,
                                "socks": character.socks,
                                "shoes": character.shoes,
                                "accessories": character.accessories,
                            },
                            character_id=character.id,
                            character_name=character.name,
                            style_key=style_key,
                        )
                except Exception:  # noqa: BLE001 - 入库失败不该拖垮定妆
                    LOGGER.warning("新定妆入素材库失败，跳过：%s", image.get("id"))
                self.costs.record(
                    "image",
                    provider="ark",
                    model=str(settings["image_model"]),
                    units=len(images),
                    episode_id=str(episode.get("id") or ""),
                    label="cast-reference",
                )
                member["referenceImageId"] = image["id"]
                member["referenceImageUrl"] = image.get("imageUrl")
                member["referenceThumbUrl"] = image.get("thumbUrl")
                patch: dict[str, Any] = {"styleKey": style_key, "baseImageId": image["id"]}
                self.library.update_character(character.id, patch)
                character = self.library.get_character(character.id) or character
            member["styleKey"] = style_key
            try:
                member["referenceImageIds"] = self.bibles.reference_ids(character)
            except Exception:
                member["referenceImageIds"] = [member["referenceImageId"]] if member.get("referenceImageId") else []
            member["status"] = "ready"
            member["error"] = ""
            for scene in episode.get("scenes", []):
                for ref in scene.get("castRefs", []):
                    if isinstance(ref, dict) and ref.get("name") == member.get("name"):
                        ref["assetId"] = member.get("assetId") or ref.get("assetId", "")
                        ref["characterId"] = member.get("characterId") or ref.get("characterId", "")
                        ref["lookId"] = member.get("referenceImageId") or ref.get("lookId", "")
            all_ready = True
            for item in cast:
                item_style = (
                    normalize_style_key(item.get("styleKey"))
                    if str(item.get("styleKey") or "").strip()
                    else ""
                )
                if item.get("status") != "ready" or (item_style and item_style != style_key):
                    all_ready = False
                    break
            if all_ready:
                episode["status"] = "cast_ready"
            self._save(episode)
            return self._public(episode)

    @staticmethod
    def _chinese_age(text: str) -> int:
        """Read 十八岁 / 二十岁 as well as 18岁; cards are written by hand."""
        match = re.search(r"([一二三四五六七八九十百]+)\s*岁", str(text or ""))
        if not match:
            return 0
        raw = match.group(1)
        digits = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
        if raw == "十":
            return 10
        if "十" in raw:
            tens, _, units = raw.partition("十")
            value = (digits.get(tens, 1) if tens else 1) * 10
            if units:
                value += digits.get(units, 0)
            return value
        return digits.get(raw, 0)

    @staticmethod
    def _gender_guard(character: Character) -> str:
        """Keep a pretty 3D look from turning a male lead into a girl."""
        text = " ".join(
            part
            for part in (
                character.name,
                character.face,
                character.appearance,
                " ".join(character.people or []),
                " ".join(character.tags or []),
            )
            if part
        )
        explicit = re.search(r"LAB性别[:：]([男女])", text)
        if explicit:
            return (
                "性别按卡片：男性。男性面部骨骼、肩颈与身体结构；不要女性化、不要胸部、不要女性妆容。"
                if explicit.group(1) == "男"
                else "性别按卡片：女性。女性面部与身体结构，不要男性化。"
            )
        if any(word in text for word in ("变身后", "女体", "萝莉", "少女形态", "女装")):
            return "性别按卡片：女性形态。女性面部与身体结构，不要男性化。"
        gender = gender_of(text)
        if gender == "male":
            return "性别按卡片：男性。男性面部骨骼、肩颈与身体结构；不要女性化、不要胸部、不要女性妆容。"
        if gender == "female":
            return "性别按卡片：女性。女性面部与身体结构，不要男性化。"
        return ""

    def _age_guard(self, character: Character) -> str:
        """Keep a 3D/anime style from turning an adult card into a child.

        Big eyes and a small nose are exactly what the target 3D 漫剧 look
        uses, but the same words can make Seedream return a Pixar toddler.
        The card's age/people decide which way the proportions must go.
        """
        text = " ".join(
            part
            for part in (
                character.face,
                character.appearance,
                character.body,
                character.one_liner,
                " ".join(character.people or []),
            )
            if part
        )
        age = 0
        match = re.search(r"(\d{1,2})\s*岁", text)
        if match:
            try:
                age = int(match.group(1))
            except ValueError:
                age = 0
        if not age:
            age = self._chinese_age(text)
        band = age_band_of(text)
        if "萝莉" in text or "幼女" in text:
            return "年龄与形态按卡片：少女/萝莉形态，保持少女比例，五官精致，不要成年化，也不要幼儿化或玩具化。"
        if band == "elder":
            return "年龄与体型按卡片：老年（60 岁以上），老年面部骨骼、皱纹、皮肤松弛、白发或银发；不要青年化或儿童化。"
        if band == "middle":
            return "年龄与体型按卡片：中年（35–50 岁），成熟面部骨骼与纹路；不要青年化或儿童化。"
        if age >= 18 or band == "adult":
            return "年龄与体型按卡片：成年/青年，必须使用成年面部骨骼与身高比例；不要儿童脸、幼儿体型、娃娃脸、圆脸、短下巴、矮小或大眼萌娃。"
        if band == "child":
            return "年龄与体型按卡片：儿童，保持儿童比例，不要成年化。"
        if age or band == "teen":
            return "年龄与体型按卡片：青少年，保持青少年比例，不要幼儿化，也不要成年化。"
        return ""

    def _character_image_prompt(self, character: Character, style_key: str = "") -> str:
        preset = resolve_style(style_key or character.style_key)
        asset_text = self.asset_service.describe_character(character.assets)
        look = look_text(character)
        style_suffix = self.style_bible.prompt_suffix()
        style_negative = self.style_bible.negative_suffix()
        taste_hint, taste_bans = self._taste_hints()
        negative = "；".join(
            part.strip("；;。 ")
            for part in (str(preset.get("negative") or ""), style_negative, taste_bans)
            if part.strip()
        )
        style_character_text = str(preset.get("character") or "").strip()
        # 小配角（报童/路人）常常只有「人群」没有外形描写；这时绝不能只发风格词，
        # 否则模型会自由发挥（曾经把「男童报童」画成中年女性）。至少带上名字/人群/一句话。
        identity_fallback = ""
        if not look and not asset_text:
            who = "、".join(
                str(item).strip() for item in (character.people or []) if str(item).strip()
            )
            one_liner = str(character.one_liner or "").strip()
            identity_fallback = f"角色：{character.name}" + (f"（{who}）" if who else "")
            identity_fallback += (f"；{one_liner}" if one_liner else "") + "。"
        return "".join(
            part for part in (
                identity_fallback,
                f"{look}。" if look else "",
                asset_text if asset_text and not (character.face or character.hair or character.body) else "",
                self._age_guard(character),
                self._gender_guard(character),
                f"{style_character_text}。" if style_character_text else "",
                f"习惯偏好（保留这些细节）：{taste_hint}。" if taste_hint else "",
                f"{style_suffix}。" if style_suffix else "",
                PROPORTION_HALF,
                CHARACTER_SHEET_TAIL,
                f"反向约束（画面不要出现）：{negative}。" if negative else "",
            ) if part
        )

    def _character_reference_prompt(
        self,
        character: Character,
        style_key: str = "",
        *,
        reference_count: int = 1,
        extra_negative: str = "",
    ) -> str:
        """Img2img character-card prompt: identity + style, no txt2img staging.

        A reference-image generation must not receive the text-to-image
        boilerplate ("半身像 / 中性灰背景 / 棚拍光"), which competes with the
        supplied image.  Keep only the parts that describe what must stay the
        same, and let the style preset (or the original image) define the look.
        """
        preset = resolve_style(style_key or character.style_key)
        key = str(preset.get("key") or "")
        look = look_text(character)
        taste_hint, taste_bans = self._taste_hints()
        negative = "；".join(
            part.strip("；;。 ")
            for part in (
                str(preset.get("negative") or ""),
                taste_bans,
                extra_negative,
            )
            if part.strip()
        )
        parts = [
            f"图生图角色卡：以参考图（{max(1, int(reference_count))} 张）为身份与画风的唯一锚点。",
            f"形象：{look}。" if look else "",
            self._age_guard(character),
            self._gender_guard(character),
            "保持参考图的脸型、五官比例、年龄感、体型、发色与基础发型一致；"
            "不要复制参考图的姿势、构图、背景、文字或水印。",
        ]
        if key == "original":
            parts.append(
                "画风：完全跟随参考图，保持原图的线条、上色、材质、光影和渲染方式；"
                "不要添加、替换或升级成别的画风（例如不要把原图改成写实照片、"
                "另一种 3D 渲染或扁平 2D）。"
            )
        else:
            style_text = strip_composition(str(preset.get("character") or "")).strip()
            if style_text:
                parts.append(f"画风：{style_text}。")
            if negative:
                parts.append(f"反向约束（画面不要出现）：{negative}。")
        if taste_hint:
            parts.append(f"习惯偏好（保留这些细节）：{taste_hint}。")
        parts.append("只生成这一个角色；不要签名或多余人物。")
        return "".join(part for part in parts if part)

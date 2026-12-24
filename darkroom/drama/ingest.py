"""Pipeline stage: ingest.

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


class IngestMixin:
    def _text_llm(self, settings: dict[str, Any]) -> tuple[Any, str, str]:
        return build_text_provider(self.config, settings)

    def analyze(
        self,
        *,
        title: str,
        chapter: str,
        novel_title: str = "",
        target_seconds: int = 120,
        duration: int = 5,
        ratio: str = "16:9",
        style: str = "",
        style_key: str = "",
        generate_audio: bool = False,
        gag_enabled: bool = False,
        tone_key: str = "",
        tone: dict[str, Any] | None = None,
        notes: str = "",
        chapters: list[dict[str, Any]] | None = None,
        season_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        chapters = [
            item for item in (chapters or [])
            if isinstance(item, dict) and str(item.get("text") or "").strip()
        ]
        if chapters:
            joined = "\n\n".join(str(item.get("text")).strip() for item in chapters)
            if len(chapters) > 1 or not str(chapter or "").strip():
                chapter = joined
        chapter = str(chapter or "").strip()
        novel_title = re.sub(r"\s+", " ", str(novel_title or "")).strip()[:80]
        if len(chapter) < 80:
            raise ValueError("章节正文太短，至少需要 80 个字符")
        if len(chapter) > 30000:
            raise ValueError("章节正文超过 30,000 字符，请先拆成单章再分析")
        notes = str(notes or "").strip()[:2000]
        target_seconds = max(30, min(300, int(target_seconds or 120)))
        if len(chapters) > 1:
            sentences = self._split_chapters(chapters)
            chapter_ranges = self._chapter_ranges(sentences)
        else:
            chapters = []
            chapter_ranges = []
            sentences = self._split_sentences(chapter)
        duration = _clamp_scene_duration(duration)
        if ratio not in {"16:9", "9:16", "1:1", "4:3", "3:4"}:
            ratio = "16:9"
        resolved_key = (
            normalize_style_key(style_key) if str(style_key or "").strip()
            else infer_style_key(style)
        )
        extra_style = str(style or "").strip()
        base_style = style_visual(resolved_key)
        style = f"{base_style}；{extra_style}" if extra_style else base_style
        settings = self.config.load_settings()
        tone_data = tone_layer.coerce_tone(tone, tone_key) if (tone or tone_key) else None
        if not tone_data and isinstance(season_context, dict):
            tone_data = tone_layer.coerce_tone(
                season_context.get("tone") or season_context.get("toneKey")
            )
        # 空项目优先：默认不把资产库里的旧人物喂给模型，否则同一本小说开新项目时，
        # 模型会返回旧的 identityCode，_existing_character 直接命中旧卡 = 自动继承。
        # 需要继承时在 settings.json 里开 "characterAutoReuse": true。
        reuse_library = bool(settings.get("characterAutoReuse"))
        known = [] if not reuse_library else [
            {
                "identity_code": character.identity_code,
                "name": character.name,
                "people": character.people,
                "appearance": clip_text(look_text(character), 180),
                "outfit": clip_text(character.outfit, 180),
            }
            for character in list(self.library.characters.values())[:20]
        ]
        instruction = (
            f"标题：{str(title or '').strip() or '未命名章节'}\n"
            f"目标成片总时长约 {target_seconds} 秒；单镜头基准 {duration} 秒；画幅 {ratio}。\n"
            f"节拍预算：事件节拍约 {max(3, round(target_seconds / 12))} 个（±2）；纯环境/人物/道具/过场不单独成拍；所有节拍 targetDuration 之和接近 {target_seconds} 秒。\n"
            "请按内容密度规划叙事节拍，不要固定节拍数量。节拍数量、每节拍 estimatedShots 与 targetDuration 由你根据本章事件密度决定；总时长尽量贴近目标但不硬凑。\n"
            f"统一视觉风格偏好：{style}\n"
            "同时输出 worldCulture：从原文推断世界文化基线（叙述语言是中文不代表世界是中式；看音译名/政体/技术/组织/货币/建筑），字段见 schema。\n"
            + (
                f"{tone_layer.season_block(tone_data)}\n"
                if tone_data and not (isinstance(season_context, dict) and season_context.get("tone"))
                else ""
            )
            + f"改编设定（用户提供，必须遵守；角色形态/变身/伪装写在这里，没有就不要凭空造）：{notes or '无'}\n"
            + (f"{_season_prompt_block(season_context)}\n" if season_context else "")
            + f"章节结构（多章合一集时必须遵守章界）：{json.dumps(chapter_ranges, ensure_ascii=False) if chapter_ranges else '单章'}\n"
            + (
                "不同章节的句子不得并入同一节拍；每个节拍必须完整落在一章之内。\n"
                if chapter_ranges else ""
            )
            + f"已有角色卡（如姓名或 identity_code 匹配请优先复用，不要重复造人）：{json.dumps(known, ensure_ascii=False)}\n\n"
            "逐句素材（只能按这些句子范围分组，不得改写或遗漏）：\n"
            + "\n".join(f"S{sentence['index']}: {sentence['text']}" for sentence in sentences)
        )
        client, text_model, provider = self._text_llm(settings)
        raw = client.chat_json(
            [
                {"role": "system", "content": PLAN_SYSTEM_PROMPT},
                {"role": "user", "content": instruction},
            ],
            model=text_model,
            temperature=0.3,
            max_tokens=int(settings.get("analyzeMaxTokens") or 32000),
        )
        if not isinstance(raw.get("worldCulture"), dict) or not raw.get("worldCulture"):
            try:
                raw["worldCulture"] = world_culture_layer.detect(chapter, self.config)
            except Exception:  # noqa: BLE001 - 识别失败不拖垮整章分析
                LOGGER.warning("世界文化自动识别失败，本章不带文化锁", exc_info=True)
        result = self._normalize_analysis(
            raw,
            title=title,
            chapter=chapter,
            sentences=sentences,
            target_seconds=target_seconds,
            duration=duration,
            ratio=ratio,
            style=style,
            chapters=chapter_ranges,
            season_context=season_context,
        )
        self._auto_link_cast(result)
        with self.lock:
            episode_id = self._next_id()
            now = now_iso()
            chapter_file = self._chapter_path(episode_id)
            atomic_write_text(chapter_file, chapter)
            result.update(
                {
                    "id": episode_id,
                    "created": now,
                    "updated": now,
                    "status": "plan",
                    "novelTitle": novel_title,
                    "projectNo": self._next_project_no(novel_title),
                    "variant": "",
                    "chapterFile": f"chapters/{chapter_file.name}",
                    "audio": bool(generate_audio),
                    "adaptationNotes": notes,
                    "seasonContext": season_context or {},
                    "sentences": sentences,
                    "takes": [],
                    "settings": {
                        "targetSeconds": target_seconds,
                        "duration": duration,
                        "ratio": ratio,
                        "generateAudio": bool(generate_audio),
                        "audioMode": "native",
                        "gagEnabled": bool(gag_enabled),
                        "toneKey": (tone_data or {}).get("key") or "",
                        "style": style.strip(),
                        "styleKey": resolved_key,
                        "textProvider": provider,
                        "textModel": str(settings["deepseek_model"] if provider == "deepseek" else settings["text_model"]),
                        "deepseekModel": settings["deepseek_model"],
                        "imageModel": settings["image_model"],
                        "videoModel": settings["video_model"],
                    },
                    "finalVideoFile": None,
                    "finalDuration": 0,
                }
            )
            if tone_data:
                result["tone"] = tone_data
            self._save(result)
            return self._public(result)

    def replan(self, episode_id: str, *, title: str | None = None) -> dict[str, Any]:
        """Re-plan an existing episode from its saved chapter, without re-upload."""
        old = self._load(episode_id)
        chapter = self.chapter_text(episode_id)
        if len(chapter) < 80:
            raise ValueError("这个项目没有可用的已保存章节原文")
        settings = old.get("settings") if isinstance(old.get("settings"), dict) else {}
        base_title = str(old.get("title") or "未命名章节").strip()
        new_title = str(title or f"{base_title} · 重制").strip()[:80]
        backup = self.config.episodes_dir / f"{episode_id}.before-replan-{time.strftime('%Y%m%d-%H%M%S')}.bak"
        try:
            shutil.copy2(self._path(episode_id), backup)
        except OSError:
            LOGGER.warning("无法备份重制前的项目：%s", episode_id)
        result = self.analyze(
            title=new_title,
            chapter=chapter,
            novel_title=str(old.get("novelTitle") or ""),
            target_seconds=int(old.get("targetSeconds") or settings.get("targetSeconds") or 120),
            duration=int(settings.get("duration") or 5),
            ratio=str(old.get("ratio") or settings.get("ratio") or "16:9"),
            style=str(old.get("visualStyle") or settings.get("style") or ""),
            style_key=str(settings.get("styleKey") or ""),
            generate_audio=bool(old.get("audio") or settings.get("generateAudio")),
            gag_enabled=bool(settings.get("gagEnabled")),
            tone_key=str(settings.get("toneKey") or ""),
            tone=old.get("tone") if isinstance(old.get("tone"), dict) else None,
            season_context=old.get("seasonContext") if isinstance(old.get("seasonContext"), dict) else None,
            notes=str(old.get("adaptationNotes") or ""),
        )
        new_id = str(result.get("id") or "")
        if new_id:
            with self.lock:
                episode = self._load(new_id)
                episode["basedOn"] = episode_id
                episode["variant"] = new_title.split(" · ")[-1][:40] if " · " in new_title else ""
                if settings.get("directorStyle"):
                    episode.setdefault("settings", {})["directorStyle"] = str(settings["directorStyle"])
                if not str(episode.get("title") or "").endswith("· 重制"):
                    episode["title"] = new_title
                self._save(episode)
                result = self._public(episode)
        return result

    def replan_in_place(self, episode_id: str, *, force: bool = False) -> dict[str, Any]:
        """按当前画风原地重排节拍：项目 id 不变，旧的镜头进回收站。

        和 replan() 的区别是"不搬家"——文本层重排不需要新建项目，
        对只有节拍/没有出图的项目来说，切换画风就应该是这一条路径。
        """
        old = self._load(episode_id)
        chapter = self.chapter_text(episode_id)
        if len(chapter) < 80:
            raise ValueError("这个项目没有可用的已保存章节原文")
        live_scenes = [
            item for item in (old.get("scenes") or [])
            if isinstance(item, dict) and not item.get("trashed")
        ]
        if live_scenes and not force:
            raise ValueError(
                f"这一集还有 {len(live_scenes)} 个镜头，原地重排会让它们失效；确认要重排请带 force"
            )
        settings = old.get("settings") if isinstance(old.get("settings"), dict) else {}
        backup = self.config.episodes_dir / (
            f"{episode_id}.before-inplace-{time.strftime('%Y%m%d-%H%M%S')}.bak"
        )
        try:
            shutil.copy2(self._path(episode_id), backup)
        except OSError:
            LOGGER.warning("无法备份原地重排前的项目：%s", episode_id)
        result = self.analyze(
            title=str(old.get("title") or "未命名章节")[:80],
            chapter=chapter,
            novel_title=str(old.get("novelTitle") or ""),
            target_seconds=int(old.get("targetSeconds") or settings.get("targetSeconds") or 120),
            duration=int(settings.get("duration") or 5),
            ratio=str(old.get("ratio") or settings.get("ratio") or "16:9"),
            style=str(settings.get("style") or ""),
            style_key=str(settings.get("styleKey") or ""),
            generate_audio=bool(old.get("audio") or settings.get("generateAudio")),
            gag_enabled=bool(settings.get("gagEnabled")),
            tone_key=str(settings.get("toneKey") or ""),
            tone=old.get("tone") if isinstance(old.get("tone"), dict) else None,
            season_context=old.get("seasonContext") if isinstance(old.get("seasonContext"), dict) else None,
            notes=str(old.get("adaptationNotes") or ""),
        )
        temp_id = str(result.get("id") or "")
        if not temp_id:
            raise ValueError("重排没有返回可用项目")
        fresh = self._load(temp_id)
        with self.lock:
            episode = self._load(episode_id)
            for key in (
                "summary", "sentences", "beats", "cast", "locations", "props",
                "worldCulture", "tone", "adaptationNotes",
            ):
                if key in fresh:
                    episode[key] = fresh[key]
            episode["status"] = "plan"
            episode["replannedAt"] = now_iso()
            episode.pop("styleStaleSince", None)
            episode.pop("styleStaleFrom", None)
            for item in episode.get("scenes") or []:
                if isinstance(item, dict) and not item.get("trashed"):
                    item["trashed"] = True
                    item["primaryTakeId"] = None
                    item["videoFile"] = None
            self._save(episode)
            public = self._public(episode)
        # 临时项目只是 analyze 的载体，搬完就删，别在列表里留两份。
        for path in (self._path(temp_id), self.config.chapters_dir / f"{temp_id}.md"):
            try:
                path.unlink()
            except OSError:
                pass
        return public

    def split_episode(
        self,
        episode_id: str,
        *,
        episodes: int = 0,
        beat_ranges: list[list[int]] | None = None,
        titles: list[str] | None = None,
        series_title: str = "",
    ) -> dict[str, Any]:
        """Cut one planned project into several episode projects.

        This is the 一章多集 path: the plan (beats, cast, director notes) is
        already paid for, so splitting only partitions it — no new LLM call.
        Every slice is a normal project that can be directed, shot, generated
        and composed on its own; the source is kept as the series master.
        """
        with self.lock:
            source = self._load(episode_id)
            raw = [beat for beat in (source.get("beats") or []) if isinstance(beat, dict)]
            raw.sort(key=lambda beat: int(beat.get("index") or 0))
            if len(raw) < 2:
                raise ValueError("至少需要 2 个节拍才能切集")
            ranges = self._normalize_split_ranges(raw, episodes, beat_ranges)
            series_id = str(source.get("seriesId") or f"se-{source.get('id')}")
            series_title = (
                series_title
                or str(source.get("seriesTitle") or source.get("title") or "")
            ).strip()[:80] or "未命名系列"
            siblings = [
                item for item in self._all_episodes_raw()
                if str(item.get("seriesId") or "") == series_id
            ]
            next_no = max([int(item.get("episodeNo") or 0) for item in siblings], default=0) + 1
            source["seriesId"] = series_id
            source["seriesTitle"] = series_title
            if not any(item.get("seriesMaster") for item in siblings):
                # First split: the project being cut is the series master.
                source["episodeNo"] = 0
                source["seriesMaster"] = True
            self._save(source)
            created: list[dict[str, Any]] = []
            wanted_titles = titles if isinstance(titles, list) else []
            base_project_no = self._next_project_no(str(source.get("novelTitle") or ""))
            for offset, (start, end) in enumerate(ranges):
                wanted = str(wanted_titles[offset]).strip() if offset < len(wanted_titles) else ""
                episode = self._slice_episode(
                    source,
                    start,
                    end,
                    title=wanted,
                    series_id=series_id,
                    series_title=series_title,
                    episode_no=next_no + offset,
                )
                episode["projectNo"] = base_project_no + offset
                episode["updated"] = now_iso()
                self._save(episode)
                created.append(self._public(episode))
            return {
                "seriesId": series_id,
                "seriesTitle": series_title,
                "episodes": created,
                "source": self._public(source),
            }

    def _all_episodes_raw(self) -> list[dict[str, Any]]:
        items = []
        for path in self._episode_files():
            data = read_json(path, None)
            if isinstance(data, dict):
                items.append(data)
        return items

    @staticmethod
    def _normalize_split_ranges(
        beats: list[dict[str, Any]],
        episodes: int,
        beat_ranges: list[list[int]] | None,
    ) -> list[tuple[int, int]]:
        lowest = int(beats[0].get("index") or 1)
        highest = int(beats[-1].get("index") or len(beats))
        if beat_ranges:
            cleaned: list[tuple[int, int]] = []
            for pair in beat_ranges:
                if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                    raise ValueError("切集区间必须是 [起始拍, 结束拍]")
                try:
                    start, end = int(pair[0]), int(pair[1])
                except (TypeError, ValueError) as exc:
                    raise ValueError("切集区间必须是整数节拍号") from exc
                if start < lowest or end > highest or start > end:
                    raise ValueError(f"切集区间 {start}–{end} 超出节拍范围 {lowest}–{highest}")
                cleaned.append((start, end))
            cleaned.sort()
            for previous, current in zip(cleaned, cleaned[1:]):
                if current[0] <= previous[1]:
                    raise ValueError("切集区间不能重叠")
            return cleaned
        count = max(2, min(8, int(episodes or 3)))
        count = min(count, len(beats))
        # Even split by beat position; the plan already weights beats with
        # targetDuration, so a fixed cut keeps the UI predictable.  Callers
        # that want exact episode budgets can pass beat_ranges.
        positions = [round(index * len(beats) / count) for index in range(count + 1)]
        ranges = []
        for index in range(count):
            start_beat = beats[positions[index]]
            end_beat = beats[max(positions[index], positions[index + 1] - 1)]
            ranges.append((int(start_beat.get("index") or 1), int(end_beat.get("index") or 1)))
        return ranges

    def _slice_episode(
        self,
        source: dict[str, Any],
        start: int,
        end: int,
        *,
        title: str,
        series_id: str,
        series_title: str,
        episode_no: int,
    ) -> dict[str, Any]:
        beats = [
            beat for beat in (source.get("beats") or [])
            if isinstance(beat, dict) and start <= int(beat.get("index") or 0) <= end
        ]
        if not beats:
            raise ValueError("切集区间内没有节拍")
        sentences = source.get("sentences") if isinstance(source.get("sentences"), list) else []
        if not sentences:
            sentences = self._split_sentences(source.get("chapter") or "")
        spans = [
            (int(beat.get("sentenceStart") or 0), int(beat.get("sentenceEnd") or 0))
            for beat in beats
            if int(beat.get("sentenceStart") or 0)
        ]
        if spans:
            first_sentence = min(item[0] for item in spans)
            last_sentence = max(item[1] for item in spans)
        else:
            first_sentence, last_sentence = 1, len(sentences)
        first_sentence = max(1, min(first_sentence, len(sentences))) if sentences else 0
        last_sentence = max(first_sentence, min(last_sentence, len(sentences))) if sentences else 0
        offset = first_sentence - 1
        sliced_sentences: list[dict[str, Any]] = []
        for position, sentence in enumerate(sentences[offset:last_sentence], start=1):
            item = dict(sentence)
            item["index"] = position
            sliced_sentences.append(item)
        chapter_text = "".join(str(item.get("text") or "") for item in sliced_sentences)
        if not chapter_text:
            chapter_text = "".join(str(beat.get("sourceText") or "") for beat in beats)
        chapter_ranges = self._chapter_ranges(sliced_sentences)
        cast = json.loads(json.dumps(source.get("cast") or [], ensure_ascii=False))
        for member in cast:
            change_at = int(member.get("formChangeAt") or 0)
            if change_at:
                member["formChangeAt"] = max(
                    0, min(len(sliced_sentences) + 1, change_at - offset)
                )
        new_beats: list[dict[str, Any]] = []
        for position, beat in enumerate(beats, start=1):
            item = json.loads(json.dumps(beat, ensure_ascii=False))
            for key in ("actualSeconds", "budgetDrift", "budgetClamped", "chainId", "sceneIds"):
                item.pop(key, None)
            item["index"] = position
            item["id"] = f"b{position}"
            if item.get("sentenceStart"):
                item["sentenceStart"] = max(1, int(item["sentenceStart"]) - offset)
            if item.get("sentenceEnd"):
                item["sentenceEnd"] = max(
                    int(item.get("sentenceStart") or 1),
                    int(item["sentenceEnd"]) - offset,
                )
            item["sceneIds"] = []
            item["status"] = "directed" if item.get("director") else "planned"
            item["error"] = ""
            new_beats.append(item)
        planned_seconds = sum(int(item.get("targetDuration") or 5) for item in new_beats)
        target_seconds = max(30, min(300, planned_seconds))
        settings = dict(source.get("settings") or {})
        settings["targetSeconds"] = target_seconds
        now = now_iso()
        episode_id = self._next_id()
        episode: dict[str, Any] = {
            "id": episode_id,
            "title": (title or f"{source.get('title') or '未命名'} · 第 {episode_no} 集")[:80],
            "chapter": chapter_text,
            "chapters": chapter_ranges,
            "summary": f"{source.get('title') or ''} B.{start}–B.{end}",
            "visualStyle": source.get("visualStyle") or "",
            "novelTitle": str(source.get("novelTitle") or ""),
            "variant": str(source.get("variant") or ""),
            "ratio": source.get("ratio") or settings.get("ratio") or "16:9",
            "targetSeconds": target_seconds,
            "cast": cast,
            "beats": new_beats,
            "scenes": [],
            "takes": [],
            "sentences": sliced_sentences,
            "warnings": [
                f"由母版 {source.get('id')} 的 B.{start}–B.{end} 切出；角色卡与参考图沿用母版。"
            ],
            "settings": settings,
            "tone": (tone_layer.tone_for_episode(source) or {}),
            "audio": bool(source.get("audio")),
            "adaptationNotes": source.get("adaptationNotes") or "",
            "status": "plan",
            "seriesId": series_id,
            "seriesTitle": series_title,
            "episodeNo": episode_no,
            "slice": {
                "sourceEpisodeId": source.get("id"),
                "beatStart": start,
                "beatEnd": end,
                "sentenceStart": first_sentence,
                "sentenceEnd": last_sentence,
            },
            "chapterFile": f"chapters/{episode_id}.md",
            "finalVideoFile": None,
            "finalDuration": 0,
            "created": now,
            "updated": now,
        }
        for beat in episode["beats"]:
            beat["serial"] = self._new_numeric_id(episode)
        atomic_write_text(self._chapter_path(episode_id), chapter_text)
        self._save(episode)
        return episode

    def _normalize_analysis(
        self,
        raw: dict[str, Any],
        *,
        title: str,
        chapter: str,
        sentences: list[dict[str, str]],
        target_seconds: int,
        duration: int,
        ratio: str,
        style: str,
        chapters: list[dict[str, Any]] | None = None,
        season_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        chapters = chapters if isinstance(chapters, list) else []
        characters_raw = raw.get("characters") if isinstance(raw.get("characters"), list) else []
        scenes_raw = raw.get("scenes") if isinstance(raw.get("scenes"), list) else []
        beats_raw = raw.get("beats") if isinstance(raw.get("beats"), list) else []
        if not characters_raw:
            raise ValueError("文本模型没有提取到人物")
        if not beats_raw and not scenes_raw:
            raise ValueError("文本模型没有生成节拍或分镜")
        cast: list[dict[str, Any]] = []
        seen_names: set[str] = set()
        # v1: a character may change shape inside one chapter (gender swap,
        # transformation, disguise).  Each form is its own cast entry so it can
        # get its own card, identity code and reference image.
        for item in characters_raw[:16]:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            form_of = str(item.get("formOf") or "").strip()
            form_label = str(item.get("formLabel") or "").strip()
            if form_label and form_of and "·" not in name:
                name = f"{form_of}·{form_label}"
            key = re.sub(r"\s+", "", name).casefold()
            if not name or key in seen_names:
                continue
            seen_names.add(key)
            try:
                change_at = int(item.get("formChangeAt") or 0)
            except (TypeError, ValueError):
                change_at = 0
            change_at = max(0, min(change_at, len(sentences)))
            people = split_list(item.get("people"))
            identity_code = str(item.get("identityCode") or "").strip()
            existing = self._existing_character(name, identity_code)
            face = strip_style_words(str(item.get("face") or "")).strip()
            hair = strip_style_words(str(item.get("hair") or "")).strip()
            body = strip_style_words(str(item.get("body") or "")).strip()
            face, body = normalize_face_body(face, body)
            outfit = strip_style_words(str(item.get("outfit") or "")).strip()
            outfit_top = strip_style_words(str(item.get("outfitTop") or "")).strip()
            outfit_bottom = strip_style_words(str(item.get("outfitBottom") or "")).strip()
            socks = strip_style_words(str(item.get("socks") or "")).strip()
            shoes = strip_style_words(str(item.get("shoes") or "")).strip()
            accessories = strip_style_words(str(item.get("accessories") or "")).strip()
            outfit = compose_outfit(
                outfit, outfit_top, outfit_bottom, socks, shoes, accessories
            )
            # The original prose is kept for human review only; it is never
            # concatenated with the decomposed fields in an image prompt.
            legacy_appearance = str(item.get("appearance") or "").strip()[:1200]
            cast.append(
                {
                    "index": len(cast),
                    "name": name,
                    "formOf": form_of or None,
                    "formLabel": form_label or None,
                    "formChangeAt": change_at if (form_of or form_label) else 0,
                    "identityCode": identity_code or (existing.identity_code if existing else ""),
                    "people": people,
                    "oneLiner": str(item.get("oneLiner") or "").strip(),
                    "face": face,
                    "hair": hair,
                    "body": body,
                    "outfit": outfit,
                    "outfitTop": outfit_top,
                    "outfitBottom": outfit_bottom,
                    "socks": socks,
                    "shoes": shoes,
                    "accessories": accessories,
                    "appearance": legacy_appearance or compose_look(
                        face, hair, body, outfit, outfit_top, outfit_bottom, socks, shoes, accessories
                    ),
                    "personality": str(item.get("personality") or "").strip(),
                    "background": str(item.get("background") or "").strip(),
                    "inference": str(item.get("inference") or "").strip()[:600],
                    "inferred": bool(str(item.get("inference") or "").strip()),
                    "tags": split_list(item.get("tags")),
                    "evidence": _evidence(item.get("evidence"), len(sentences)),
                    "existingCharacterId": existing.id if existing else None,
                    "characterId": None,
                    "referenceImageId": None,
                    "status": "draft",
                    "error": "",
                }
            )
        if not cast:
            raise ValueError("文本模型没有提取到可用人物")
        form_groups = self._form_groups(cast)
        if not beats_raw:
            # Compatibility fallback for older text models: turn each old
            # scene into a one-shot beat rather than silently dropping it.
            beats_raw = [
                {
                    "title": item.get("title"),
                    "summary": item.get("prompt"),
                    "characters": item.get("characters"),
                    "estimatedShots": 1,
                    "targetDuration": duration,
                }
                for item in scenes_raw[:12]
                if isinstance(item, dict)
            ]
            if not beats_raw:
                raise ValueError("文本模型没有生成可用节拍")
        beats = []
        for item in beats_raw:
            if not isinstance(item, dict):
                continue
            try:
                sentence_start = int(item.get("sentenceStart") or 0)
                sentence_end = int(item.get("sentenceEnd") or 0)
            except (TypeError, ValueError):
                sentence_start = sentence_end = 0
            if sentence_start < 1 or sentence_end < sentence_start:
                sentence_start = sentence_end = 0
            sentence_start = min(sentence_start, len(sentences)) if sentence_start else 0
            sentence_end = min(sentence_end, len(sentences)) if sentence_end else 0
            beat_characters = self._resolve_cast_names(
                cast, item.get("characters"), sentence_start, sentence_end, groups=form_groups
            )
            if not beat_characters and cast:
                first = cast[0]
                members = form_groups.get(self._name_key(str(first.get("formOf") or first.get("name")))) or [first]
                picked = self._pick_form_for_span(members, sentence_start, sentence_end)
                beat_characters = [str((picked or first).get("name") or first["name"])]
            try:
                estimated_shots = int(item.get("estimatedShots") or 1)
            except (TypeError, ValueError):
                estimated_shots = 1
            estimated_shots = max(1, min(8, estimated_shots))
            try:
                target_duration = int(item.get("targetDuration") or duration)
            except (TypeError, ValueError):
                target_duration = duration
            target_duration = max(5, min(60, round(target_duration / 5) * 5))
            summary = str(item.get("summary") or "").strip()
            title_text = str(item.get("title") or f"节拍 {len(beats) + 1}").strip()[:40]
            if not summary:
                summary = title_text
            source_text = ""
            if sentence_start and sentence_end:
                source_text = "".join(
                    sentence.get("text", "")
                    for sentence in sentences[sentence_start - 1:sentence_end]
                )
            if not source_text:
                source_text = str(item.get("sourceText") or "").strip()
            dialogue = _normalize_dialogue(item.get("dialogue"), source_text)
            intent = str(item.get("intent") or "").strip()[:500] or summary
            location_name = str(item.get("location") or "").strip()[:80]
            prop_names = split_list(item.get("props"))
            setting = str(item.get("setting") or "").strip()[:300]
            chapter_no = 0
            chapter_title = ""
            for chapter_item in chapters:
                span_start = int(chapter_item.get("startSentence") or 0)
                span_end = int(chapter_item.get("endSentence") or 0)
                if span_start and span_start <= sentence_start <= span_end:
                    chapter_no = int(chapter_item.get("index") or 0)
                    chapter_title = str(chapter_item.get("title") or "")
                    break
            beat = {
                "id": f"b{len(beats) + 1}",
                "index": len(beats) + 1,
                "title": title_text,
                "summary": summary[:500],
                "intent": intent,
                "dialogue": dialogue,
                "characters": beat_characters,
                "location": location_name,
                "props": prop_names,
                "sentenceStart": sentence_start,
                "sentenceEnd": sentence_end,
                "chapter": chapter_no,
                "chapterTitle": chapter_title,
                "sourceText": source_text[:4000],
                "setting": setting,
                "estimatedShots": estimated_shots,
                "targetDuration": target_duration,
                "productionMode": str(item.get("productionMode") or "standard").strip().lower(),
                "modeTags": item.get("modeTags") if isinstance(item.get("modeTags"), list) else [],
                "dialogueTurns": item.get("dialogueTurns") or 0,
                "continuousTime": item.get("continuousTime", True),
                "locationChanges": item.get("locationChanges") or 0,
                "status": "planned",
                "sceneIds": [],
                "serial": self._new_numeric_id({"beats": beats}),
                "error": "",
            }
            semantic_beats = semantic_layer.normalize_semantic_beats(item.get("semanticBeats"))
            if semantic_beats:
                beat["semanticBeats"] = semantic_beats
            _normalize_production(beat, source_text)
            beats.append(beat)
        if not beats:
            raise ValueError("文本模型没有生成可用节拍")
        warnings = []
        if any(not beat.get("sourceText") for beat in beats) and sentences:
            # The planner sometimes omits sentence ranges.  Never leave the
            # beat editor without source text: allocate contiguous sentence
            # ranges by planned duration as a deterministic fallback.
            weights = [max(1.0, float(beat.get("targetDuration") or 5) / 5.0) for beat in beats]
            total_weight = sum(weights) or 1.0
            count = len(sentences)
            if count >= len(beats):
                cursor = 1
                cumulative = 0.0
                for index, beat in enumerate(beats):
                    cumulative += weights[index]
                    if index == len(beats) - 1:
                        end = count
                    else:
                        remaining_beats = len(beats) - index - 1
                        end = max(cursor, min(count - remaining_beats, round(count * cumulative / total_weight)))
                    beat["sentenceStart"] = cursor
                    beat["sentenceEnd"] = end
                    beat["sourceText"] = "".join(
                        sentence.get("text", "") for sentence in sentences[cursor - 1:end]
                    )[:4000]
                    beat["sourceEstimated"] = True
                    cursor = end + 1
                warnings.append("原文段落由章节句子按节拍时长比例自动分配；可点“展开原文 / 编辑节拍”校正。")
            else:
                for index, beat in enumerate(beats):
                    if index < count:
                        sentence = sentences[index]
                        beat["sentenceStart"] = sentence.get("index", index + 1)
                        beat["sentenceEnd"] = beat["sentenceStart"]
                        beat["sourceText"] = sentence.get("text", "")
                        beat["sourceEstimated"] = True
                warnings.append("句子数量少于节拍数量，部分节拍没有原文；可手动补充或重新规划。")
        planned_total = sum(int(beat.get("targetDuration") or duration) for beat in beats)
        expected_beats = max(3, round(target_seconds / 12))
        if len(beats) > expected_beats + 3:
            warnings.append(
                f"节拍数 {len(beats)} 超过事件预算约 {expected_beats} 个（目标 {target_seconds}s）："
                "纯环境/人物外形/过场不应单独成拍；建议把建立镜头并入首拍，重新规划事件节拍。"
            )
        planned_total, speech_total = plan_beat_durations(
            beats, target_seconds, duration=duration, warnings=warnings
        )
        locations = _normalize_locations(raw.get("locations"), len(sentences))
        props = _normalize_props(raw.get("props"), len(sentences))
        if isinstance(season_context, dict):
            known_locations = {item["name"] for item in locations}
            for item in season_context.get("locations") or []:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or "").strip()
                if name and name not in known_locations:
                    locations.append(
                        {
                            "name": name[:80],
                            "time": "",
                            "interiorExterior": "",
                            "description": str(item.get("note") or "").strip()[:600],
                            "light": "",
                            "setDressing": "",
                            "evidence": [],
                        }
                    )
                    known_locations.add(name)
            known_props = {item["name"] for item in props}
            for item in season_context.get("props") or []:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or "").strip()
                if name and name not in known_props:
                    props.append(
                        {
                            "name": name[:80],
                            "description": str(item.get("description") or "").strip()[:600],
                            "material": "",
                            "color": "",
                            "state": str(item.get("designStatus") or "").strip()[:200],
                            "evidence": [],
                        }
                    )
                    known_props.add(name)
        _recompute_location_reuse(locations, beats)
        return {
            "title": str(raw.get("episodeTitle") or title or "未命名漫剧").strip()[:60],
            "chapter": chapter,
            "summary": str(raw.get("summary") or "").strip()[:240],
            "visualStyle": style,
            "ratio": ratio,
            "targetSeconds": target_seconds,
            "chapters": chapters,
            "cast": cast,
            "locations": locations,
            "props": props,
            "worldCulture": world_culture_layer.normalize(raw.get("worldCulture")),
            "beats": beats,
            "scenes": [],
            "warnings": warnings,
            "speechPlan": {
                "targetSeconds": target_seconds,
                "spokenSeconds": speech_total,
                "plannedSeconds": planned_total,
            },
        }

    @staticmethod
    def _split_chapters(chapters: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Split several chapters into one numbered sentence stream.

        Each sentence keeps its chapter number and title so the planner can
        respect chapter boundaries when several chapters become one episode.
        """
        sentences: list[dict[str, Any]] = []
        for chapter_index, item in enumerate(chapters, start=1):
            title = str(item.get("title") or f"第 {chapter_index} 章").strip()[:80]
            for sentence in IngestMixin._split_sentences(str(item.get("text") or "")):
                sentences.append(
                    {
                        "index": len(sentences) + 1,
                        "text": sentence["text"],
                        "chapter": chapter_index,
                        "chapterTitle": title,
                    }
                )
        return sentences

    @staticmethod
    def _chapter_ranges(sentences: list[dict[str, Any]]) -> list[dict[str, Any]]:
        ranges: list[dict[str, Any]] = []
        for sentence in sentences:
            number = int(sentence.get("chapter") or 0)
            if not number:
                continue
            text = str(sentence.get("text") or "")
            if ranges and int(ranges[-1].get("index") or 0) == number:
                ranges[-1]["endSentence"] = sentence["index"]
                ranges[-1]["chars"] = int(ranges[-1].get("chars") or 0) + len(text)
            else:
                ranges.append(
                    {
                        "index": number,
                        "title": str(sentence.get("chapterTitle") or f"第 {number} 章"),
                        "startSentence": sentence["index"],
                        "endSentence": sentence["index"],
                        "chars": len(text),
                    }
                )
        return ranges

    @staticmethod
    def _split_sentences(text: str) -> list[dict[str, str]]:
        cleaned = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        parts = re.split(r"(?<=[。！？!?；;])\s*|\n+", cleaned)
        sentences = []
        for part in parts:
            value = part.strip()
            if not value:
                continue
            sentences.append({"index": len(sentences) + 1, "text": value})
        if not sentences and cleaned:
            sentences = [{"index": 1, "text": cleaned}]
        return sentences

    def _beat_context(self, episode: dict[str, Any], beat_index: int) -> dict[str, Any]:
        beats = episode.get("beats") if isinstance(episode.get("beats"), list) else []
        position = next((idx for idx, item in enumerate(beats) if int(item.get("index") or 0) == int(beat_index)), -1)
        previous = beats[position - 1] if position > 0 else None
        following = beats[position + 1] if 0 <= position < len(beats) - 1 else None
        scenes = episode.get("scenes") if isinstance(episode.get("scenes"), list) else []
        prior = [scene for scene in scenes if int(scene.get("index") or 0) < 1_000_000]
        last_scene = prior[-1] if prior else None
        return {
            "position": position,
            "is_first": position == 0,
            "previous": previous,
            "following": following,
            "lastScene": last_scene,
            "usedActions": [
                {
                    "actionKey": scene.get("actionKey"),
                    "function": scene.get("function"),
                    "action": scene.get("action"),
                    "beatIndex": scene.get("beatIndex"),
                }
                for scene in scenes
                if scene.get("actionKey") or scene.get("action")
            ],
        }

    def _normalize_director(self, raw: dict[str, Any], beat: dict[str, Any], is_first: bool) -> dict[str, Any]:
        functions = {"establishing", "insert", "action", "reaction", "dialogue", "transition", "climax"}
        purpose = str(raw.get("purpose") or ("establishing" if is_first else "action")).strip()
        if purpose not in functions:
            purpose = "establishing" if is_first else "action"
        coverage_raw = raw.get("coverage") if isinstance(raw.get("coverage"), list) else []
        coverage: list[dict[str, Any]] = []
        for item in coverage_raw[:8]:
            if not isinstance(item, dict):
                continue
            function = str(item.get("function") or purpose).strip()
            if function not in functions:
                function = "action"
            content = str(item.get("content") or "").strip()
            if not content:
                continue
            try:
                duration = int(item.get("duration") or 5)
            except (TypeError, ValueError):
                duration = 5
            duration = _clamp_scene_duration(duration)
            entry = {
                "function": function,
                "content": content[:800],
                "actionKey": str(item.get("actionKey") or f"{beat.get('id')}_{len(coverage) + 1}").strip()[:60],
                "duration": duration,
                "shotSize": str(item.get("shotSize") or "").strip()[:60],
                "camera": str(item.get("camera") or "").strip()[:240],
                "performance": str(item.get("performance") or "").strip()[:400],
                "lighting": str(item.get("lighting") or "").strip()[:240],
                "foreground": str(item.get("foreground") or "").strip()[:240],
                "text": str(item.get("text") or "").strip()[:80],
                "sound": str(item.get("sound") or "").strip()[:200],
                "transition": str(item.get("transition") or "").strip()[:200],
            }
            covers = semantic_layer.normalize_covers(
                item.get("covers") if item.get("covers") is not None else item.get("semanticBeats"),
                beat,
            )
            if covers:
                entry["covers"] = covers
            bearer = semantic_layer.normalize_bearer(
                item.get("bearer") if item.get("bearer") is not None else item.get("承担")
            )
            if bearer:
                entry["bearer"] = bearer
            head_plan = semantic_layer.normalize_head_plan(
                item.get("headPlan") if item.get("headPlan") is not None else item.get("头部方案")
            )
            if head_plan:
                entry["headPlan"] = head_plan
            coverage.append(entry)
        if not coverage:
            raise ValueError("导演层没有返回可用 coverage")
        if is_first and coverage[0].get("function") != "establishing":
            # Deterministic guard: an opening beat must first establish space.
            coverage.insert(
                0,
                {
                    "function": "establishing",
                    "content": (
                        "开场镜头（不单独给环境一镜）：起幅航拍/大远景俯瞰这一场的时间、空间、"
                        "人流与光，镜头俯冲或下降，让前景（布棚、木柱、蒸汽、屋檐、人流）扫过画面做擦镜，"
                        "落幅到在场人物身上，并在落幅后带出这一拍的第一句台词。"
                        "第一帧看不到主角，但整镜同时承担环境、转场、人物和信息。"
                    ),
                    "actionKey": "establish_opening",
                    "duration": 5,
                    "shotSize": "全景",
                    "camera": "缓慢横移后停稳",
                    "performance": "",
                    "lighting": "按节拍 setting 的光线",
                    "foreground": "环境前景层次",
                    "sound": "环境声与画外动作声",
                    "transition": "声音先入，切人物镜头",
                },
            )
            coverage = coverage[:8]
            purpose = "establishing"
        # The plan layer owns the seconds; the director only decides how to
        # split them.  Reconcile so a 10s beat cannot silently become 20s.
        # 但台词是硬下限：30 个字的反驳按语速要 6.5 秒，不能压进 4 秒镜头。
        budget, speech_need = effective_beat_budget(beat)
        semantic_total = semantic_layer.total_seconds(beat)
        if semantic_total:
            budget = max(budget, int(math.ceil(semantic_total)))
        if not budget:
            budget = sum(item["duration"] for item in coverage)
        if speech_need and budget > int(beat.get("targetDuration") or 0):
            beat["durationPlanned"] = int(beat.get("targetDuration") or 0)
            beat["targetDuration"] = budget
        beat["speechSeconds"] = speech_need
        cap = shot_cap_for_budget(budget)
        merged_count = max(0, len(coverage) - cap)
        if merged_count:
            coverage = merge_coverage_to_cap(coverage, cap)
        reconciled = reconcile_durations([item["duration"] for item in coverage], budget)
        for item, seconds in zip(coverage, reconciled):
            item["duration"] = seconds
        planned_seconds = sum(reconciled)
        beat["budgetDrift"] = planned_seconds - budget
        beat["budgetClamped"] = planned_seconds != budget
        beat["coverageCap"] = cap
        if merged_count:
            beat["coverageMerged"] = merged_count
        director = {
            "purpose": purpose,
            "durationBudget": budget,
            "plannedSeconds": planned_seconds,
            "shotCap": cap,
            "audienceTakeaway": str(raw.get("audienceTakeaway") or "").strip()[:300],
            "visualThesis": str(raw.get("visualThesis") or "").strip()[:300],
            "subtext": str(raw.get("subtext") or "").strip()[:400],
            "performanceNotes": str(raw.get("performanceNotes") or "").strip()[:500],
            "continuity": str(raw.get("continuity") or "").strip()[:400],
            "revealOrder": [str(item).strip()[:120] for item in (raw.get("revealOrder") or []) if str(item).strip()][:6],
            "focusObject": str(raw.get("focusObject") or "").strip()[:160],
            "mustShow": [str(item).strip()[:120] for item in (raw.get("mustShow") or []) if str(item).strip()][:8],
            "mustNotDo": [str(item).strip()[:120] for item in (raw.get("mustNotDo") or []) if str(item).strip()][:8],
            "coverage": coverage,
            "provider": "director",
            "updated": now_iso(),
        }
        semantic_layer.ensure_pause_bearer(director, beat)
        return director

    def _ensure_action_coverage(
        self,
        director: dict[str, Any],
        plan: dict[str, Any],
        beat: dict[str, Any],
    ) -> dict[str, Any]:
        """A deterministic safety net for physical action sequences.

        If the LLM under-splits a recognised pattern (for example one shot that
        both breaches a door and carries two people out), replace/add the
        minimum coverage from the pattern.  The breakdown pass still writes the
        actual visual prose; this only guarantees the structure.
        """
        coverage = director.get("coverage") if isinstance(director.get("coverage"), list) else []
        minimum = int(plan.get("minCoverage") or 3)
        template = plan.get("coverage") or []
        if len(coverage) >= minimum:
            if coverage and coverage[0].get("function") != "establishing" and template:
                first = template[0]
                coverage.insert(
                    0,
                    {
                        "function": "establishing",
                        "content": str(first.get("content") or "建立空间与角色初始位置。")[:800],
                        "actionKey": str(first.get("actionKey") or "pattern_establish")[:60],
                        "duration": 5,
                        "shotSize": str(first.get("shotSize") or "全景")[:60],
                        "camera": str(first.get("camera") or "固定机位")[:240],
                        "performance": "",
                        "lighting": "按节拍 setting 的光线",
                        "foreground": "",
                        "text": "",
                        "sound": "环境声/门外声",
                        "transition": "切入门内动作",
                    },
                )
                budget = int(beat.get("targetDuration") or 0) or sum(item.get("duration", 5) for item in coverage)
                coverage = merge_coverage_to_cap(coverage, shot_cap_for_budget(budget))
                director["coverage"] = coverage
                reconciled = reconcile_durations([int(item.get("duration") or 5) for item in coverage], budget)
                for item, seconds in zip(coverage, reconciled):
                    item["duration"] = seconds
                director["plannedSeconds"] = sum(reconciled)
                director["durationBudget"] = budget
                director["budgetDrift"] = sum(reconciled) - budget
                director["budgetClamped"] = sum(reconciled) != budget
            semantic_layer.ensure_pause_bearer(director, beat)
            return director
        rebuilt: list[dict[str, Any]] = []
        for item in template[:8]:
            rebuilt.append(
                {
                    "function": str(item.get("function") or "action"),
                    "content": str(item.get("content") or "")[:800],
                    "actionKey": str(item.get("actionKey") or f"{plan.get('id')}_{len(rebuilt) + 1}")[:60],
                    "duration": 5,
                    "shotSize": str(item.get("shotSize") or "")[:60],
                    "camera": str(item.get("camera") or "")[:240],
                    "performance": "",
                    "lighting": "按节拍 setting 的光线",
                    "foreground": "",
                    "text": "",
                    "sound": "环境声、动作声、门外声",
                    "transition": "动作接/声音先入",
                }
            )
        if not rebuilt:
            return director
        budget = int(beat.get("targetDuration") or 0) or sum(item["duration"] for item in rebuilt)
        rebuilt = merge_coverage_to_cap(rebuilt, shot_cap_for_budget(budget))
        reconciled = reconcile_durations([item["duration"] for item in rebuilt], budget)
        for item, seconds in zip(rebuilt, reconciled):
            item["duration"] = seconds
        director["coverage"] = rebuilt
        director["plannedSeconds"] = sum(reconciled)
        director["durationBudget"] = budget
        director["budgetDrift"] = sum(reconciled) - budget
        director["budgetClamped"] = sum(reconciled) != budget
        semantic_layer.ensure_pause_bearer(director, beat)
        return director

    def scan_sources(self, episode_id: str) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            beats = episode.get("beats") if isinstance(episode.get("beats"), list) else []
            if not beats:
                raise ValueError("当前项目没有节拍")
            sentences = episode.get("sentences") if isinstance(episode.get("sentences"), list) else []
            if not sentences:
                sentences = self._split_sentences(episode.get("chapter") or "")
            if not sentences:
                raise ValueError("章节没有可扫描的句子")
            settings = self.config.load_settings()
            client, text_model, provider = self._text_llm(settings)
            beat_payload = [
                {
                    "index": beat.get("index"),
                    "title": beat.get("title"),
                    "summary": beat.get("summary"),
                }
                for beat in beats
            ]
            instruction = (
                f"已有节拍（不可改动）：{json.dumps(beat_payload, ensure_ascii=False)}\n\n"
                "逐句素材：\n"
                + "\n".join(f"S{sentence['index']}: {sentence['text']}" for sentence in sentences)
                + "\n\n请把全部句子按顺序分配给这些节拍，只输出 JSON。"
            )
            raw = client.chat_json(
                [
                    {"role": "system", "content": SOURCE_SCAN_SYSTEM_PROMPT},
                    {"role": "user", "content": instruction},
                ],
                model=text_model,
                temperature=0.15,
                max_tokens=10000,
            )
            items = raw.get("beats") if isinstance(raw.get("beats"), list) else []
            by_index = {int(item.get("index") or 0): item for item in items if isinstance(item, dict)}
            updated = 0
            for beat in beats:
                item = by_index.get(int(beat.get("index") or 0))
                if not item:
                    continue
                try:
                    start = int(item.get("sentenceStart") or 0)
                    end = int(item.get("sentenceEnd") or 0)
                except (TypeError, ValueError):
                    continue
                if start < 1 or end < start or start > len(sentences):
                    continue
                end = min(end, len(sentences))
                beat["sentenceStart"] = start
                beat["sentenceEnd"] = end
                beat["sourceText"] = "".join(sentence.get("text", "") for sentence in sentences[start - 1:end])[:4000]
                beat["sourceEstimated"] = False
                if item.get("setting"):
                    beat["setting"] = str(item.get("setting") or "").strip()[:300]
                updated += 1
            if not updated:
                raise ValueError("文本模型没有返回可用的原文段落分配")
            episode["sentenceScanProvider"] = provider
            episode["sentenceScanModel"] = text_model
            episode["sentenceScannedAt"] = now_iso()
            episode["updated"] = now_iso()
            self._save(episode)
            return self._public(episode)

    def update_beat(self, episode_id: str, beat_index: int, data: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            beats = episode.get("beats") if isinstance(episode.get("beats"), list) else []
            beat = next((item for item in beats if int(item.get("index") or 0) == int(beat_index)), None)
            if not beat:
                raise ValueError("节拍不存在")
            if "title" in data:
                beat["title"] = str(data.get("title") or beat.get("title") or "未命名节拍").strip()[:40]
            if "summary" in data:
                beat["summary"] = str(data.get("summary") or "").strip()[:500]
            if "intent" in data:
                beat["intent"] = str(data.get("intent") or "").strip()[:500]
            if "location" in data:
                beat["location"] = str(data.get("location") or "").strip()[:80]
            if "props" in data:
                beat["props"] = split_list(data.get("props"))[:8]
            if "dialogue" in data:
                beat["dialogue"] = _normalize_dialogue(data.get("dialogue"), "")
            if "semanticBeats" in data:
                semantic_beats = semantic_layer.normalize_semantic_beats(data.get("semanticBeats"))
                if semantic_beats:
                    beat["semanticBeats"] = semantic_beats
                else:
                    beat.pop("semanticBeats", None)
            if "sourceText" in data:
                beat["sourceText"] = str(data.get("sourceText") or "").strip()[:4000]
                beat["sourceEdited"] = True
            if "setting" in data:
                beat["setting"] = str(data.get("setting") or "").strip()[:300]
            if "characters" in data:
                beat["characters"] = self._resolve_cast_names(
                    episode.get("cast"),
                    data.get("characters"),
                    int(beat.get("sentenceStart") or 0),
                    int(beat.get("sentenceEnd") or 0),
                )
            if "estimatedShots" in data:
                try:
                    value = int(data.get("estimatedShots") or 1)
                except (TypeError, ValueError):
                    value = 1
                beat["estimatedShots"] = max(1, min(8, value))
            if "targetDuration" in data:
                try:
                    value = int(data.get("targetDuration") or 5)
                except (TypeError, ValueError):
                    value = 5
                beat["targetDuration"] = max(5, min(60, round(value / 5) * 5))
            if "productionMode" in data:
                mode = str(data.get("productionMode") or "").strip().lower()
                beat["productionMode"] = mode if mode in PRODUCTION_MODES else "standard"
            if "modeTags" in data:
                raw_tags = data.get("modeTags")
                tags = split_list(raw_tags) if isinstance(raw_tags, str) else raw_tags
                beat["modeTags"] = [
                    str(tag).strip()
                    for tag in (tags or [])
                    if str(tag).strip() in PRODUCTION_TAGS
                ]
            if "director" in data:
                # 人工改导演计划：只接可读字段，模型标记（model/provider/规则 id）原样保留。
                patched = _patch_director(beat.get("director") or {}, data.get("director"))
                if patched:
                    beat["director"] = patched
            _normalize_production(beat, str(beat.get("sourceText") or ""))
            scenes = episode.get("scenes") if isinstance(episode.get("scenes"), list) else []
            owned = [
                int(scene.get("duration") or 5)
                for scene in scenes
                if scene.get("beatId") == beat.get("id") and not scene.get("trashed")
            ]
            if owned:
                beat["actualSeconds"] = sum(owned)
                beat["budgetDrift"] = beat["actualSeconds"] - int(beat.get("targetDuration") or 5)
                beat["budgetClamped"] = beat["budgetDrift"] != 0
            episode["updated"] = now_iso()
            self._save(episode)
            return self._public(episode)

    @staticmethod
    def _beat_by_index(episode: dict[str, Any], beat_index: int) -> dict[str, Any] | None:
        beats = episode.get("beats") if isinstance(episode.get("beats"), list) else []
        return next((item for item in beats if int(item.get("index") or 0) == int(beat_index)), None)

    def triage_narration(self, episode_id: str, beat_index: int, force: bool = False) -> dict[str, Any]:
        """叙述分诊：把这一拍的原文句子分到 画面/台词/画面文字/旁白/可删 五个载体。

        一次只处理一拍（输出小、稳定），结果落到 ``beat.narration``，给导演、
        拆镜头和剧本化当硬约束用。模型调用同样放在锁外。
        """
        with self.lock:
            episode = self._load(episode_id)
            beat = self._beat_by_index(episode, beat_index)
            if not beat:
                raise ValueError("节拍不存在")
            if not force and isinstance(beat.get("narration"), dict) and beat["narration"].get("lines"):
                return self._public(episode)
            sentences = _beat_sentences(episode, beat)
            if not sentences:
                raise ValueError("这一拍没有可用的原文句子")
            settings = self.config.load_settings()
            client, text_model, provider = self._text_llm(settings)
            brief = _beat_brief(beat)
            cast_names = [
                str(member.get("name") or "")
                for member in episode.get("cast", [])
                if isinstance(member, dict) and member.get("name")
            ]
            graphic_blocks, graphic_map = _graphic_candidates(sentences)
            hint = _graphic_hint(graphic_blocks, sentences)
            instruction = (
                f"章节标题：{episode.get('title') or '未命名'}\n"
                f"当前节拍：{json.dumps({key: brief[key] for key in ('title', 'summary', 'intent', 'setting')}, ensure_ascii=False)}\n"
                f"在场角色（判断交给谁来说）：{json.dumps(cast_names, ensure_ascii=False)}\n"
                + (hint + "\n" if hint else "")
                + "这一拍的逐句原文（只能对下面这些 s 编号输出，不要改写句子）：\n"
                + "\n".join(f"S{item['index']}: {item['text']}" for item in sentences)
                + "\n\n只输出 JSON。"
            )

        raw = client.chat_json(
            [
                {"role": "system", "content": NARRATION_SYSTEM_PROMPT},
                {"role": "user", "content": instruction},
            ],
            model=text_model,
            temperature=0.2,
            max_tokens=12000,
        )

        lines = _normalize_narration(raw, sentences)
        if not lines:
            raise ValueError("叙述分诊没有返回可用结果，请重试")
        forced = _force_graphic(lines, graphic_map)
        if forced:
            LOGGER.info("叙述分诊：规则预判纠正 %d 句为 graphic", forced)

        # 门禁一：每拍最多 1 句旁白。先带着提醒重跑一次，仍超标就降级成画面。
        if sum(1 for item in lines if item["kind"] == "voiceover") > 1:
            LOGGER.info("叙述分诊：这一拍给了多句旁白，自动重跑一次")
            retry_instruction = instruction + (
                "\n\n注意：上一版给本拍分了不止 1 句旁白。硬性要求：本拍 voiceover 最多 1 句，"
                "其余句子请改判 visual / text / cut。"
            )
            try:
                raw = client.chat_json(
                    [
                        {"role": "system", "content": NARRATION_SYSTEM_PROMPT},
                        {"role": "user", "content": retry_instruction},
                    ],
                    model=text_model,
                    temperature=0.2,
                    max_tokens=12000,
                )
                retried = _normalize_narration(raw, sentences)
                if retried:
                    lines = retried
            except Exception as exc:
                LOGGER.warning("叙述分诊重跑失败，保留首版：%s", exc)
        lines = _cap_voiceover(lines, 1)
        _force_graphic(lines, graphic_map)

        with self.lock:
            episode = self._load(episode_id)
            beat = self._beat_by_index(episode, beat_index)
            if not beat:
                raise ValueError("节拍不存在")
            beat["narration"] = {
                "updated": now_iso(),
                "model": text_model,
                "provider": provider,
                "lines": lines,
                "counts": _narration_counts(lines),
                "graphicBlocks": [
                    {
                        "type": block["type"],
                        "range": [
                            sentences[block["start"]]["index"],
                            sentences[block["end"]]["index"],
                        ],
                        "confidence": block["confidence"],
                        "signals": block["signals"],
                    }
                    for block in graphic_blocks
                ],
            }
            # 门禁二：全片旁白预算 ≈ 每 45 秒成片最多 1 句。
            used = sum(
                int(((item.get("narration") or {}).get("counts") or {}).get("voiceover") or 0)
                for item in (episode.get("beats") or [])
                if isinstance(item, dict)
            )
            budget = max(1, round(int(episode.get("targetSeconds") or 120) / 45))
            episode["narrationBudget"] = {"budget": budget, "used": used}
            if used > budget:
                LOGGER.warning(
                    "叙述分诊：全片旁白 %d 句，超过预算 %d 句（约每 45 秒 1 句）", used, budget
                )
            episode["updated"] = now_iso()
            self._save(episode)
            return self._public(episode)

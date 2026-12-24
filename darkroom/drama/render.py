"""Pipeline stage: render.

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
from .. import motion as motion_layer
from .. import keyframe_chain
from .. import shot_contract as shot_contract_layer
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


def _pipeline_live():
    """Late-binding hook so tests patching darkroom.pipeline.* keep working."""
    from .. import pipeline as module
    return module


class RenderMixin:
    @staticmethod
    def _speech_rate_for(rate: float) -> int:
        """把 1.25× 这种倍率换成 Seed-Audio 的 speech_rate。

        API 用的是整数档，具体刻度没有公开文档，先按「每 1% 记 1」线性映射，
        再用实测时长回读校准（见 tools/voice_first.py）。
        """
        try:
            value = float(rate)
        except (TypeError, ValueError):
            value = 1.0
        return int(max(-60, min(80, round((value - 1.0) * 100))))

    def _ffmpeg(self) -> str:
        binary = shutil.which("ffmpeg")
        if not binary:
            raise ValueError("找不到 ffmpeg，无法拼接语音")
        return binary

    def _merge_audio(self, parts: list[Path], target: Path, gap: float = 0.06) -> Path:
        """把分句音频拼成一条，句间留一点点气口。"""
        if not parts:
            raise ValueError("没有可拼接的音频")
        target.parent.mkdir(parents=True, exist_ok=True)
        if len(parts) == 1:
            shutil.copy2(parts[0], target)
            return target
        ffmpeg = self._ffmpeg()
        silence = target.with_name(f".silence-{secrets.token_hex(4)}.wav")
        subprocess.run(
            [ffmpeg, "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
             "-t", f"{gap:.3f}", str(silence)],
            capture_output=True,
        )
        list_file = target.with_name(f".concat-{secrets.token_hex(4)}.txt")
        lines = []
        for index, part in enumerate(parts):
            lines.append(f"file '{part.as_posix()}'")
            if index < len(parts) - 1:
                lines.append(f"file '{silence.as_posix()}'")
        list_file.write_text("\n".join(lines), encoding="utf-8")
        subprocess.run(
            [ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(list_file),
             "-ar", "44100", "-ac", "1", str(target)],
            capture_output=True,
        )
        for temp in (silence, list_file):
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
        if not target.exists():
            raise ValueError("语音拼接失败")
        return target

    @staticmethod
    def _director_voice_prompt(
        *,
        setting: str,
        role: str,
        emotion: str,
        tone: str,
        line_text: str,
        performance: str = "像真的在跟对面的人吵架，说给对方听，不是念给观众听",
        forbidden: list[str] | None = None,
    ) -> str:
        """导演式配音提示词（v3 模板）。

        Seed-Audio 没有情绪参数，表演只能靠 prompt；实测把"场景/角色/情绪/语气/表演"
        分开写，比堆形容词管用得多——尤其是「说给对面的人听，不是念给观众听」这句，
        它把"朗读腔"按下去，语气才立得住。
        """
        parts = [
            f"场景：{str(setting or '室内')[:120]}",
            f"角色：{str(role or '成年女性，声音中性')[:120]}",
            f"情绪：{str(emotion or '平静')[:80]}",
            f"语气：{str(tone or '自然说话')[:160]}",
            f"表演：{str(performance or '像真的在说话，不是念稿')[:160]}",
            f"台词只说这一段：「{line_text}」。不得增删台词。",
        ]
        bans = [str(item).strip() for item in (forbidden or []) if str(item).strip()]
        parts.append("禁止：" + "、".join(bans[:8]) + "。")
        parts.append("不得添加背景音乐或其他人声。")
        return "".join(parts)

    def _apply_voice_fx(self, path: Path, semitones: float = 0.0, compress: bool = False) -> Path:

        """给整句语音做后处理：降/升调 + 压缩。

        模型对"年轻女声"的先验偏甜，光靠提示词压不住；降 2–3 个半音 + 压缩
        能立刻把"娇"削掉，而且不改变时长（asetrate + atempo 抵消）。
        """
        try:
            semitones_value = float(semitones)
        except (TypeError, ValueError):
            semitones_value = 0.0
        if not semitones_value and not compress:
            return path
        ffmpeg = self._ffmpeg()
        ratio = 2.0 ** (semitones_value / 12.0)
        tempo = 1.0 / ratio
        filters = []
        if semitones_value:
            filters.append(f"asetrate=44100*{ratio:.6f},aresample=44100,atempo={tempo:.6f}")
        if compress:
            filters.append("acompressor=threshold=-20dB:ratio=3:attack=5:release=120")
        if not filters:
            return path
        target = path.with_name(path.stem + "-fx.wav")
        result = subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(path),
             "-af", ",".join(filters), "-ar", "44100", "-ac", "1", str(target)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode != 0 or not target.exists():
            LOGGER.warning("语音后处理失败，保留原声：%s", (result.stderr or "")[:200])
            return path
        return target

    @staticmethod
    def _wav_seconds(path: Path) -> float:

        import wave

        with wave.open(str(path), "rb") as handle:
            return round(handle.getnframes() / float(handle.getframerate() or 1), 3)

    def synthesize_dialogue(
        self,
        episode_id: str,
        scene_ids: list[str] | None = None,
        *,
        force: bool = False,
        voice_hint: str = "",
    ) -> dict[str, Any]:
        """语音先行：把台词念出来，量出真实时长，写回镜头时长。

        顺序是「先声音、后画面」：镜头时长不再靠估，而是这条语音真有多长。
        分句倍率会换算成 speech_rate 分别合成，再拼成整句。
        """
        with self.lock:
            episode = self._load(episode_id)
            selected = {str(value) for value in (scene_ids or [])}
            jobs: list[dict[str, Any]] = []
            for scene in episode.get("scenes") or []:
                if not isinstance(scene, dict) or scene.get("trashed"):
                    continue
                if selected and str(scene.get("id")) not in selected:
                    continue
                for index, line in enumerate(scene.get("dialogue") or []):
                    if not isinstance(line, dict):
                        continue
                    text_value = str(line.get("line") or "").strip()
                    if not text_value:
                        continue
                    if line.get("audioFile") and not force:
                        continue
                    segments = [
                        seg for seg in (line.get("segments") or [])
                        if isinstance(seg, dict) and str(seg.get("text") or "").strip()
                    ] or [{"text": text_value, "rate": 1.0}]
                    intent = ""
                    for beat in episode.get("beats") or []:
                        if str(beat.get("id")) == str(scene.get("beatId")):
                            intent = str(beat.get("intent") or "")
                            break
                    jobs.append(
                        {
                            "sceneId": str(scene.get("id")),
                            "index": index,
                            "segments": segments,
                            "speaker": str(line.get("speaker") or ""),
                            "delivery": str(line.get("delivery") or ""),
                            "setting": str(scene.get("setting") or ""),
                            "intent": intent[:120],
                            "sceneStyle": str(scene.get("voiceStyle") or ""),
                            "lineStyle": str(line.get("voiceStyle") or ""),
                        }
                    )
            if not jobs:
                return self._public(episode)
            audio_dir = self.config.episodes_dir / str(episode.get("id") or episode_id) / "audio"
            audio_dir.mkdir(parents=True, exist_ok=True)
            # 角色音色卡：cast[].voice = {refAudio, hint}；没有就用全局 voice_hint
            voice_by_speaker: dict[str, dict[str, Any]] = {}
            for member in episode.get("cast") or []:
                if not isinstance(member, dict):
                    continue
                card = member.get("voice") if isinstance(member.get("voice"), dict) else None
                if not card:
                    continue
                ref_path = None
                ref_value = str(card.get("refAudio") or "").strip()
                if ref_value:
                    candidate = self.config.vault_dir / ref_value
                    if candidate.exists():
                        ref_path = candidate
                post = card.get("postProcess") if isinstance(card.get("postProcess"), dict) else {}
                base = card.get("base") if isinstance(card.get("base"), dict) else {}
                voice_by_speaker[str(member.get("name") or "")] = {
                    "ref": ref_path,
                    # 基本音色：这个人是谁，不随场景变
                    "role": str(base.get("role") or card.get("role") or card.get("hint") or ""),
                    "defaultStyle": str(base.get("defaultStyle") or card.get("defaultStyle") or "daily"),
                    "semitones": float(post.get("semitones") or 0),
                    "compress": bool(post.get("compress")),
                }

        from ..seed_audio import SeedAudioClient

        client = SeedAudioClient(self.config)
        results: list[dict[str, Any]] = []
        for job in jobs:
            parts: list[Path] = []
            segment_seconds: list[float] = []
            tag = f"{job['sceneId']}-{job['index']}"
            for seg_index, segment in enumerate(job["segments"]):
                target = audio_dir / f"line-{tag}-{seg_index}.wav"
                rate = self._speech_rate_for(segment.get("rate") or 1.0)
                try:
                    speaker_voice = voice_by_speaker.get(job.get("speaker") or "", {})
                    # 风格：这一句指定的 > 这一场指定的 > 从语气/意图推断 > 角色的默认
                    style_id = (
                        job.get("lineStyle")
                        or job.get("sceneStyle")
                        or voice_style.infer(job.get("delivery"), job.get("intent"))
                        or speaker_voice.get("defaultStyle")
                        or voice_style.DEFAULT_STYLE
                    )
                    style = voice_style.resolve(style_id)
                    director_prompt = voice_style.build_prompt(
                        setting=job.get("setting") or "",
                        role=str(speaker_voice.get("role") or voice_hint),
                        style=style,
                        line_text=str(segment["text"]),
                    )
                    client.generate(
                        str(segment["text"]),
                        target,
                        speech_rate=rate,
                        ref_audio=speaker_voice.get("ref"),
                        raw_prompt=director_prompt,
                    )
                except Exception as exc:
                    results.append({"job": job, "error": f"{type(exc).__name__}: {exc}"})
                    break
                parts.append(target)
                segment_seconds.append(self._wav_seconds(target))
            else:
                merged = self._merge_audio(parts, audio_dir / f"line-{tag}.wav")
                speaker_voice = voice_by_speaker.get(job.get("speaker") or "", {})
                if speaker_voice.get("semitones") or speaker_voice.get("compress"):
                    merged = self._apply_voice_fx(
                        merged,
                        semitones=float(speaker_voice.get("semitones") or 0),
                        compress=bool(speaker_voice.get("compress")),
                    )
                results.append(
                    {
                        "job": job,
                        "path": merged,
                        "seconds": self._wav_seconds(merged),
                        "segments": segment_seconds,
                    }
                )

        written = 0
        with self.lock:
            episode = self._load(episode_id)
            by_id = {
                str(scene.get("id")): scene
                for scene in (episode.get("scenes") or [])
                if isinstance(scene, dict)
            }
            for result in results:
                if result.get("error"):
                    continue
                scene = by_id.get(result["job"]["sceneId"])
                if not scene:
                    continue
                dialogue = scene.get("dialogue") or []
                index = result["job"]["index"]
                if index >= len(dialogue) or not isinstance(dialogue[index], dict):
                    continue
                line = dialogue[index]
                line["audioFile"] = str(result["path"].relative_to(self.config.vault_dir)).replace("\\", "/")
                line["audioSeconds"] = result["seconds"]
                line["audioSegments"] = result["segments"]
                written += 1
            # 用真实语音重排镜头时长：语音 + 0.6s 表演留白，夹在 4–15 秒
            for scene in episode.get("scenes") or []:
                audio_total = round(
                    sum(
                        float(line.get("audioSeconds") or 0)
                        for line in (scene.get("dialogue") or [])
                        if isinstance(line, dict)
                    ),
                    2,
                )
                if not audio_total:
                    continue
                scene["audioSeconds"] = audio_total
                # 语音只是下限之一：航拍落幅、动作链、读图需要的秒数同样不能砍
                floor = int(timing_layer.shot_floor(scene).get("floor") or SCENE_MIN_DURATION)
                desired = max(
                    SCENE_MIN_DURATION,
                    min(SCENE_MAX_DURATION, max(floor, int(math.ceil(audio_total + 0.6)))),
                )
                if int(scene.get("duration") or 0) != desired:
                    scene["durationPlanned"] = int(scene.get("duration") or 0)
                    scene["duration"] = desired
                    scene["durationSource"] = "voice"
                    scene["durationReason"] = f"{desired}s = 实测语音 {audio_total}s + 0.6s 表演留白"
                if audio_total + 0.6 > SCENE_MAX_DURATION:
                    _warn_once(
                        episode,
                        f"{scene.get('id')}：语音超长",
                        f"{scene.get('id')}「{scene.get('title') or ''}」的语音实测 {audio_total}s，"
                        f"超过单镜 {SCENE_MAX_DURATION}s 上限，需要拆镜或删句。",
                    )
            # 节拍跟着镜头走
            for beat in episode.get("beats") or []:
                rows = [
                    scene for scene in (episode.get("scenes") or [])
                    if str(scene.get("beatId")) == str(beat.get("id")) and not scene.get("trashed")
                ]
                if not rows:
                    continue
                total = sum(int(scene.get("duration") or 0) for scene in rows)
                beat["durationPlanned"] = int(beat.get("targetDuration") or 0)
                beat["targetDuration"] = total
                beat["actualSeconds"] = total
                beat["audioSeconds"] = round(
                    sum(float(scene.get("audioSeconds") or 0) for scene in rows), 2
                )
                if beat["audioSeconds"]:
                    beat["speechSeconds"] = beat["audioSeconds"]
            episode["measuredSeconds"] = sum(
                int(scene.get("duration") or 0)
                for scene in (episode.get("scenes") or [])
                if isinstance(scene, dict) and not scene.get("trashed")
            )
            episode["measuredSpeechSeconds"] = round(
                sum(float(beat.get("audioSeconds") or 0) for beat in (episode.get("beats") or [])), 2
            )
            episode["updated"] = now_iso()
            self._save(episode)
            payload = self._public(episode)
            payload["voiceFirst"] = {
                "written": written,
                "failed": [
                    {"scene": item["job"]["sceneId"], "error": item["error"]}
                    for item in results if item.get("error")
                ],
                "measuredSeconds": episode["measuredSeconds"],
                "speechSeconds": episode["measuredSpeechSeconds"],
            }
            return payload

    @staticmethod
    def _voice_srt_time(seconds: float) -> str:
        seconds = max(0.0, float(seconds))
        hours = int(seconds // 3600)
        minutes = int((seconds % 3600) // 60)
        secs = int(seconds % 60)
        millis = int(round((seconds - int(seconds)) * 1000))
        if millis >= 1000:
            secs += 1
            millis -= 1000
        return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"

    def _voice_srt_by_segment(self, episode: dict[str, Any], scenes: list[dict[str, Any]]) -> str:
        """按分句写字幕：每段一条，时间用实测的分段时长。

        真人一句话里节奏是变的，字幕跟着句子走，读起来才不像一块砖。
        """
        cues: list[tuple[float, float, str]] = []
        cursor = 0.0
        for scene in scenes:
            duration = float(scene.get("duration") or 5)
            playhead = cursor + 0.15
            for line in scene.get("dialogue") or []:
                if not isinstance(line, dict):
                    continue
                segments = [
                    seg for seg in (line.get("segments") or [])
                    if isinstance(seg, dict) and str(seg.get("text") or "").strip()
                ]
                durations = [float(value) for value in (line.get("audioSegments") or [])]
                speaker = str(line.get("speaker") or "").strip()
                if segments and len(durations) == len(segments):
                    for index, segment in enumerate(segments):
                        text_value = str(segment.get("text") or "").strip()
                        span = max(0.4, durations[index])
                        start = playhead
                        end = min(cursor + duration - 0.03, start + max(0.35, span - 0.02))
                        if end > start:
                            cues.append((start, end, f"{speaker}：{text_value}" if speaker else text_value))
                        playhead += span + 0.06
                else:
                    text_value = str(line.get("line") or "").strip()
                    span = float(line.get("audioSeconds") or 0) or max(0.8, len(text_value) * 0.18)
                    start = playhead
                    end = min(cursor + duration - 0.03, start + span)
                    if end > start and text_value:
                        cues.append((start, end, f"{speaker}：{text_value}" if speaker else text_value))
                    playhead += span + 0.12
            cursor += duration
        if not cues:
            return ""
        blocks = []
        for index, (start, end, text_value) in enumerate(cues, start=1):
            blocks.append(f"{index}\n{self._voice_srt_time(start)} --> {self._voice_srt_time(end)}\n{text_value}\n")
        return "\n".join(blocks)

    def build_dialogue_track(self, episode_id: str) -> dict[str, Any]:

        """把已合成的台词按镜头排成一条对白轨，并出字幕。

        不重生成视频：原声在**合成时**关掉（audioMode=tts_post），已生成的镜头
        原文件不动，想回退成原声只改一个开关。
        """
        import wave

        with self.lock:
            episode = self._load(episode_id)
            scenes = [
                scene for scene in (episode.get("scenes") or [])
                if isinstance(scene, dict) and not scene.get("trashed")
            ]
            audio_dir = self.config.episodes_dir / str(episode.get("id") or episode_id) / "audio"
            audio_dir.mkdir(parents=True, exist_ok=True)
            plan_lines: list[dict[str, Any]] = []
            missing: list[str] = []
            for scene in scenes:
                for index, line in enumerate(scene.get("dialogue") or []):
                    if not isinstance(line, dict):
                        continue
                    wav_value = str(line.get("audioFile") or "").strip()
                    if not wav_value:
                        continue
                    source = self.config.vault_dir / wav_value
                    if not source.exists():
                        missing.append(f"{scene.get('id')}-{index}")
                        continue
                    target = audio_dir / f"line-{scene.get('id')}-{index}-24k.wav"
                    result = subprocess.run(
                        [self._ffmpeg(), "-hide_banner", "-loglevel", "error", "-y",
                         "-i", str(source), "-ar", "24000", "-ac", "1",
                         "-c:a", "pcm_s16le", str(target)],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    if result.returncode != 0 or not target.exists():
                        missing.append(f"{scene.get('id')}-{index}(转码)")
                        continue
                    plan_lines.append(
                        {
                            "sceneId": str(scene.get("id")),
                            "index": index,
                            "text": str(line.get("line") or ""),
                            "speaker": str(line.get("speaker") or ""),
                            "status": "ready",
                            "wav": str(target.relative_to(self.config.vault_dir)).replace("\\", "/"),
                            "duration": float(line.get("audioSeconds") or 0)
                            or round(self._wav_seconds(target), 3),
                            "voiceStyle": str(line.get("voiceStyle") or scene.get("voiceStyle") or ""),
                        }
                    )
            if not plan_lines:
                raise ValueError("还没有合成好的台词音频；先跑「语音先行」")
            episode["voicePlan"] = {
                "engine": "seed-audio",
                "model": "doubao-seed-audio-1-5-261128",
                "lines": plan_lines,
            }
            settings = episode.get("settings") if isinstance(episode.get("settings"), dict) else {}
            settings["audioMode"] = "tts_post"   # 合成时关掉镜头原声，只留对白轨
            episode["settings"] = settings
            episode["updated"] = now_iso()
            self._save(episode)

            from .. import voice as voice_layer

            track = None
            try:
                track = voice_layer.build_episode_voice_track(episode, self.config, scenes=scenes)
            except Exception as exc:
                LOGGER.warning("对白轨生成失败：%s", exc)
            subtitle_text = self._voice_srt_by_segment(episode, scenes)
            if not subtitle_text:
                subtitle_text = voice_layer.build_voice_subtitles(episode, scenes, self.config)
            srt_path = None
            if subtitle_text:
                media_dir = self._media_dir(str(episode.get("id") or episode_id))
                media_dir.mkdir(parents=True, exist_ok=True)
                srt_path = media_dir / "subtitles-voice.srt"
                srt_path.write_text(subtitle_text, encoding="utf-8-sig")
            episode = self._load(episode_id)
            episode["voiceTrackFile"] = str(track.name) if track else None
            episode["voiceSubtitlesFile"] = str(srt_path.name) if srt_path else None
            self._save(episode)
            payload = self._public(episode)
            payload["dialogueTrack"] = {
                "track": str(track) if track else None,
                "subtitles": str(srt_path) if srt_path else None,
                "lines": len(plan_lines),
                "missing": missing,
                "audioMode": "tts_post",
            }
            return payload

    def _auto_pacing_enabled(self) -> bool:


        """设置里的 autoVoicePacing（默认开）：拆完镜头自动给台词断句配速。"""
        try:
            settings = self.config.load_settings()
        except Exception:
            return True
        value = settings.get("autoVoicePacing")
        return True if value is None else bool(value)

    def plan_line_pacing(self, episode_id: str, scene_ids: list[str] | None = None, force: bool = False) -> dict[str, Any]:
        """让文本模型给台词断句 + 配速（分句倍率），写回 dialogue[].segments。

        只改语速提示，不改台词原文：切完必须能拼回原句，拼不回就整句丢弃。
        """
        with self.lock:
            episode = self._load(episode_id)
            selected = {str(value) for value in (scene_ids or [])}
            payload = []
            for scene in episode.get("scenes") or []:
                if not isinstance(scene, dict) or scene.get("trashed"):
                    continue
                if selected and str(scene.get("id")) not in selected:
                    continue
                dialogue = scene.get("dialogue") or []
                if not dialogue:
                    continue
                intent = ""
                for beat in episode.get("beats") or []:
                    if str(beat.get("id")) == str(scene.get("beatId")):
                        intent = str(beat.get("intent") or "")
                        break
                for index, line in enumerate(dialogue):
                    if not isinstance(line, dict) or not str(line.get("line") or "").strip():
                        continue
                    if line.get("segments") and line.get("pacingSource") == "ai" and not force:
                        continue
                    payload.append(
                        {
                            "scene": str(scene.get("id")),
                            "index": index,
                            "speaker": str(line.get("speaker") or ""),
                            "line": str(line.get("line") or ""),
                            "delivery": str(line.get("delivery") or ""),
                            "intent": intent[:160],
                        }
                    )
            if not payload:
                return self._public(episode)
            settings = self.config.load_settings()
            client, text_model, provider = self._text_llm(settings)
            originals = {(item["scene"], item["index"]): item["line"] for item in payload}

        raw = client.chat_json(
            [
                {"role": "system", "content": PACING_SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps({"lines": payload}, ensure_ascii=False)},
            ],
            model=text_model,
            temperature=0.2,
            max_tokens=4000,
        )
        written = 0
        rejected = 0
        with self.lock:
            episode = self._load(episode_id)
            by_id = {
                str(scene.get("id")): scene
                for scene in (episode.get("scenes") or [])
                if isinstance(scene, dict)
            }
            for item in raw.get("lines") or []:
                if not isinstance(item, dict):
                    continue
                scene = by_id.get(str(item.get("scene") or ""))
                if not scene:
                    continue
                try:
                    index = int(item.get("index"))
                except (TypeError, ValueError):
                    continue
                dialogue = scene.get("dialogue") or []
                if index < 0 or index >= len(dialogue) or not isinstance(dialogue[index], dict):
                    continue
                original = originals.get((str(scene.get("id")), index), "")
                segments = speech_layer.normalize_segments(original, item.get("segments"))
                if not segments:
                    rejected += 1
                    continue
                dialogue[index]["segments"] = segments
                style_id = str(item.get("style") or "").strip().lower()
                if style_id in voice_style.STYLES:
                    dialogue[index]["voiceStyle"] = style_id
                dialogue[index]["pacingSource"] = "ai"
                dialogue[index]["pacingModel"] = text_model
                written += 1
            episode["updated"] = now_iso()
            self._save(episode)
            result = self._public(episode)
            if rejected:
                result.setdefault("warnings", []).append(
                    f"分句配速：{rejected} 句切完拼不回原句，已丢弃（保留整句倍率）。"
                )
            return result

    def generate_scenes(
        self,
        episode_id: str,
        scene_ids: list[str] | None = None,
        force: bool = False,
        allow_missing_frames: bool = False,
    ) -> dict[str, Any]:
        """给分镜建 Seedance 任务。

        建任务的 HTTP 调用要几秒到几十秒，**不能占着 self.lock**：占着的话，
        「正在生成」时任何别的操作（改首尾帧、删锁定、切页）都要排队等到这一批
        任务全部建完——实测要卡 30 秒。所以拆成三段：
        锁内算每镜要发什么 → 锁外发请求 → 锁内落盘。
        """
        settings = self.config.load_settings()
        client = _pipeline_live().ArkClient(self.config)
        model = str(settings["video_model"])
        jobs: list[dict[str, Any]] = []
        prep_errors: list[str] = []
        with self.lock:
            episode = self._load(episode_id)
            self.guard_animatic(episode, action="生成视频")
            report = self.validate_scenes(episode, scene_ids or None)
            errors = [
                str(item["message"]) for item in report["issues"] if item["level"] == "error"
            ]
            if errors:
                raise ValueError(
                    "生成前检查未通过：" + "；".join(dict.fromkeys(errors))[:600]
                )
            cast_by_name = {member["name"]: member for member in episode.get("cast", [])}
            selected = set(scene_ids or [])
            scenes = [scene for scene in episode.get("scenes", []) if not scene.get("trashed")]
            # 主线硬闸：视频要靠首帧图驱动。没有首帧的镜头直接拦住，并点名是哪几镜。
            if not allow_missing_frames:
                pending: list[dict[str, Any]] = []
                for scene in scenes:
                    if selected and scene["id"] not in selected:
                        continue
                    if not scene.get("selected", True) and not selected:
                        continue
                    if scene.get("chainId"):
                        continue
                    if scene.get("segments"):
                        # 一镜多段走 generate_scene_segments，按段生成后按帧距剪窗
                        continue
                    if scene.get("status") in {"queued", "running"}:
                        continue
                    if scene.get("status") == "succeeded" and not force:
                        continue
                    has_frame = bool(
                        str(scene.get("firstFrameImageId") or "").strip()
                        or str(scene.get("keyframeImageId") or "").strip()
                    )
                    if not has_frame:
                        pending.append(scene)
                if pending:
                    labels = "、".join(
                        f"S.{int(float(item.get('index') or 0)):02d}「{item.get('title') or '未命名'}」"
                        for item in pending[:6]
                    )
                    more = f" 等 {len(pending)} 个镜头" if len(pending) > 6 else ""
                    raise ValueError(
                        f"生成前检查未通过：{labels}{more}还没有锁首帧。"
                        "先到「05 分镜」给这些镜头锁一张关键帧（或关掉「视频」卡的直出），再回来生成视频。"
                    )
            for scene in scenes:
                if selected and scene["id"] not in selected:
                    continue
                if not scene.get("selected", True) and not selected:
                    continue
                # 长镜头链由 generate_chain 顺序驱动（上一段末帧接下一段首帧）
                if scene.get("chainId"):
                    continue
                # 一镜多段由 generate_scene_segments 按段生成（共享关键帧链）
                if scene.get("segments"):
                    continue
                if scene.get("status") in {"queued", "running"}:
                    continue
                if scene.get("status") == "succeeded" and not force:
                    continue
                if force:
                    scene["videoFile"] = None
                    scene["providerTaskId"] = None
                    scene["providerChannel"] = None
                    scene["providerStatus"] = ""
                    scene["status"] = "draft"
                try:
                    references: list[Path] = []
                    bindings: list[str] = []
                    for name in scene.get("characters", []):
                        member = cast_by_name.get(name)
                        if not member or not member.get("referenceImageId"):
                            raise ValueError(f"角色「{name}」还没有准备参考图")
                        for image_id in self._reference_ids_for_scene(scene, member):
                            image = self.library.get_image(str(image_id))
                            if not image:
                                raise ValueError(f"角色「{name}」的参考图不存在")
                            if len(references) >= 4:
                                raise ValueError("单场分镜最多使用 4 个角色参考图")
                            references.append(self.config.images_dir / image.file)
                            bindings.append(f"图片{len(references)} 是角色「{name}」的参考组")
                    if not references:
                        raise ValueError("分镜没有可用的角色参考图")
                    first_frame_path: Path | None = None
                    first_frame_id = str(scene.get("firstFrameImageId") or "")
                    if first_frame_id:
                        first_image = self.library.get_image(first_frame_id)
                        if not first_image:
                            raise ValueError("首帧图不存在")
                        first_frame_path = self.config.images_dir / first_image.file
                    last_frame_path: Path | None = None
                    last_frame_id = str(scene.get("lastFrameImageId") or "")
                    if last_frame_id:
                        last_image = self.library.get_image(last_frame_id)
                        if last_image:
                            candidate = self.config.images_dir / last_image.file
                            if candidate.exists():
                                last_frame_path = candidate
                    if first_frame_path is not None:
                        # Seedance 2.5 拒绝「首帧 + 参考图」混用：
                        # first/last frame content cannot be mixed with reference media content。
                        # 首帧本来就锁住了人物与空间，这里只发首帧。
                        references = []
                        bindings = ["首帧图已锁定人物、服装与空间；本镜不再追加角色参考图"]
                    if last_frame_path is not None:
                        # 跨景别的首尾帧一起送，模型要在中途同时缩放、换角度、重建细节，
                        # 十有八九中途变形。这里只报警，不替作者改（有人确实能用好）。
                        pass
                    prompt = self._scene_prompt(episode, scene, bindings)
                    jobs.append(
                        {
                            "sceneId": str(scene.get("id") or ""),
                            "title": str(scene.get("title") or ""),
                            "prompt": prompt,
                            "image_path": first_frame_path,
                            "last_frame_path": last_frame_path,
                            "references": references,
                            "duration": int(scene.get("duration") or settings["default_video_duration"]),
                            "resolution": str(
                                episode.get("videoResolution")
                                or settings.get("default_video_resolution")
                                or "720p"
                            ),
                            "ratio": str(episode.get("ratio") or "16:9"),
                            "audio": bool(episode.get("audio")),
                            "referenceImageIds": [
                                member["referenceImageId"]
                                for member in (
                                    cast_by_name.get(name) for name in scene.get("characters", [])
                                )
                                if member
                            ],
                        }
                    )
                except Exception as exc:  # 参考图/首帧缺失等：整批失败，和以前一样报出来
                    prep_errors.append(str(exc))
                    scene["status"] = "failed"
                    scene["error"] = str(exc)[:600]
            if prep_errors:
                self._save(episode)
                raise ValueError("；".join(dict.fromkeys(prep_errors))[:600])

        # ---- 锁外：逐个建任务（网络，慢）
        started: list[dict[str, Any]] = []
        for job in jobs:
            record = dict(job)
            try:
                record["provider"] = client.create_video_task(
                    job["prompt"],
                    model=model,
                    image_path=job["image_path"],
                    last_frame_path=job["last_frame_path"],
                    reference_image_paths=job["references"],
                    duration=job["duration"],
                    resolution=job["resolution"],
                    ratio=job["ratio"],
                    generate_audio=job["audio"],
                )
            except ProviderError as exc:
                record["error"] = exc.message
            except Exception as exc:  # 网络/参数错误：单镜失败，不拖累其它镜
                record["error"] = str(exc)[:600]
            started.append(record)

        # ---- 锁内：落盘
        with self.lock:
            episode = self._load(episode_id)
            by_id = {
                str(scene.get("id")): scene for scene in (episode.get("scenes") or [])
            }
            created_any = False
            for record in started:
                scene = by_id.get(record["sceneId"])
                if not scene:
                    continue
                if record.get("error"):
                    scene["status"] = "failed"
                    scene["error"] = str(record["error"])[:600]
                    continue
                provider = record.get("provider") or {}
                scene["status"] = "queued"
                scene["providerTaskId"] = str(provider.get("id") or "")
                scene["providerChannel"] = str(provider.get("_channel") or "ark")
                scene["providerStatus"] = provider.get("status")
                scene["promptSent"] = record["prompt"]
                self.costs.record(
                    "video",
                    provider=str(provider.get("_channel") or "ark"),
                    model=model,
                    units=1,
                    episode_id=str(episode.get("id") or ""),
                    scene_id=str(record["sceneId"]),
                    label=str(record.get("title") or ""),
                    seconds=int(record.get("duration") or 5),
                )
                scene["referenceImageIds"] = record["referenceImageIds"]
                scene["error"] = ""
                scene["created"] = now_iso()
                created_any = True
            if created_any:
                # 新任务让上一版成片作废；下载完再合成
                episode["finalVideoFile"] = None
                episode["finalDuration"] = 0
            # 跨景别 + 首尾帧：只报警，不改用户的决定
            for record in started:
                if record.get("error"):
                    continue
                scene = by_id.get(record["sceneId"])
                if not scene or not scene.get("lastFrameImageId"):
                    continue
                frame_mode = self._frame_mode(scene)
                if frame_mode.get("mode") == "cross_scale":
                    _warn_once(
                        episode,
                        f"{scene.get('id')}：跨景别首尾帧",
                        f"{scene.get('id')}「{scene.get('title') or ''}」是跨景别运镜"
                        f"（{scene.get('shotSize') or ''}），首尾帧一起送视频容易中途变形；"
                        "建议只用首帧 + 运镜提示，或把这一镜拆成两段硬切。",
                    )
            if any(
                scene.get("status") in {"queued", "running"}
                for scene in (episode.get("scenes") or [])
            ):
                episode["status"] = "generating"
            self._save(episode)
            return self._public(episode)

    def _reference_ids_for_scene(self, scene: dict[str, Any], member: dict[str, Any]) -> list[str]:
        """Canonical first; for a single-character shot, add Bible views."""
        values: list[str] = []
        canonical = str(member.get("referenceImageId") or "")
        if canonical:
            values.append(canonical)
        if len(scene.get("characters") or []) == 1:
            for image_id in member.get("referenceImageIds") or []:
                value = str(image_id or "")
                if value and value not in values:
                    values.append(value)
        return values[:4]

    def _scene_prompt_lean(
        self,
        episode: dict[str, Any],
        scene: dict[str, Any],
        bindings: list[str],
    ) -> str:
        """Lean 模式：只写这一镜需要的几行。

        实测（ep0002，17 镜）：完整模式平均每镜 2032 字，其中约 2/3 是所有
        镜头共用的固定条款，平均还带 26 条「不许/必须」。lean 把它压到
        ~500 字，让模型主要看画面而不是看禁令。只读数据，不改任何字段。
        """
        tone_data = tone_layer.tone_for_episode(episode)
        lines: list[str] = []
        if bindings:
            lines.append(
                "素材绑定：" + "；".join(bindings) + "。只锁人脸、发型、体型与固定服装。"
            )
        if scene.get("firstFrameImageId"):
            chained = (
                str(scene.get("firstFrameKind") or "").strip().lower() == "chain"
                or bool(scene.get("chainId"))
                or bool(scene.get("chainFromExitState"))
            )
            if chained:
                exit_state = str(scene.get("chainFromExitState") or "").strip()
                tail = f"上一镜停在：{exit_state[:120]}。" if exit_state else ""
                lines.append(
                    "首帧是上一镜末帧：顺着它的位置、朝向、构图和光线继续拍，不要重置。" + tail
                )
            else:
                lines.append("首帧已锁定空间、构图与光线：从这张图自然往下演，不要静止复刻。")
            names = [str(n) for n in scene.get("characters") or []]
            lines.append(
                "首帧锁：画面里的人、位置、坐站关系、朝向和机位必须与首帧一致；"
                "只允许首帧里已经出现的动作继续推进。不得把站着的人改成坐下，"
                "不得把两人改成面对面，不得让角色转身正对镜头，"
                "过肩镜头里前景的后脑/肩线属于画面已有角色本人，不要当成第二个人；台词只说给画面里的人听。"
            )
            lines.append("构图：保持首帧的景别、头高比例与人数，不要重新构图。")
        else:
            names = []
            setting = str(scene.get("setting") or "").strip()
            if setting:
                lines.append(f"场景：{setting[:120]}")
            stage_lock = staging_framing_lock(staging_from_scene(scene, episode))
            if stage_lock:
                lines.append(stage_lock)
        body = str(scene.get("videoPrompt") or scene.get("prompt") or "").strip()
        if body:
            lines.append("本镜：" + _inline_offscreen(body, names))
        contract_block = shot_contract_layer.prompt_block(
            shot_contract_layer.contract_of(scene, episode)
        )
        if contract_block:
            lines.append(contract_block)
        # 道具必须写死外形：lean 模式以前完全不带道具卡，模型只看到"面包"两个字，
        # 就按常识画成金黄法棍——中世纪黑面包在它的先验里不存在。
        prop_locks, prop_banned = prop_lock_lines(episode, scene)
        lines.extend(prop_locks)
        speech: list[str] = []
        for item in scene.get("dialogue") or []:
            if not isinstance(item, dict) or len(speech) >= 4:
                continue
            speaker = str(item.get("speaker") or "").strip()
            line_text = str(item.get("line") or "").strip()
            delivery = (
                tone_layer.delivery_for(tone_data, scene, item)
                if tone_data
                else str(item.get("delivery") or "").strip()
            )
            if speaker and line_text:
                clean_delivery = delivery.replace("“", "").replace("”", "").strip()
                suffix = f"（{clean_delivery[:24]}）" if clean_delivery else ""
                speech.append(f"{speaker}「{line_text}」{suffix}")
        if speech:
            lines.append("对白（只为口型和语气，画面上不出现文字）：" + "；".join(speech))
            for item in scene.get("dialogue") or []:
                note = speech_layer.segment_note(item) if isinstance(item, dict) else ""
                if note:
                    lines.append(note)
                    break
        rules = []
        if scene.get("characters"):
            rules.append("人物第一帧就在画面里（剧本写明从画外进入的除外）")
        rules.append("一镜只完成一个主动作")
        lines.append("约束：" + "；".join(rules) + "。")
        tone_scene = tone_layer.scene_block(tone_data, scene, compact=True) if tone_data else ""
        if tone_scene:
            lines.append(tone_scene)
        style_key = _episode_style_key(episode)
        if gag_enabled(episode):
            lines.append(gag_performance_clause())
            lines.extend(
                gag_video_lines(scene, style_key, seconds=int(scene.get("duration") or 5), enabled=True)
            )
        elif tone_data:
            lines.append(tone_layer.performance_clause(tone_data, scene))
        style_line = style_scene_line(style_key)
        if style_line:
            lines.append(f"画风：{style_line[:110]}；不要字幕、水印、签名、UI 文字。")
        director_video = self._director_video_block(episode)
        if director_video:
            lines.append(f"导演风格：{director_video[:110]}。")
        world_line = self._world_culture_line(episode)
        if world_line:
            lines.append(world_line[:180])
        if prop_banned:
            lines.append("反向约束（画面不要出现）：" + "；".join(prop_banned) + "。")
        return "\n".join(line for line in lines if line.strip())

    def _lean_prompt(self) -> bool:
        """设置里的 prompt_mode 是否为 lean（短提示词）。"""
        return str(self.config.load_settings().get("prompt_mode") or "full").strip().lower() == "lean"

    def _scene_prompt(
        self,
        episode: dict[str, Any],
        scene: dict[str, Any],
        bindings: list[str],
        *,
        lean: bool | None = None,
    ) -> str:
        if lean is None:
            lean = self._lean_prompt()
        if lean:
            return self._scene_prompt_lean(episode, scene, bindings)
        style_key = _episode_style_key(episode)
        comedy = gag_enabled(episode)
        tone_data = tone_layer.tone_for_episode(episode)
        binding_text = "；".join(bindings)
        has_first_frame = bool(scene.get("firstFrameImageId"))
        lines = [
            f"素材绑定：{binding_text}。参考图只用于保持每个角色各自的面部结构、五官比例、肤色、发型与发色、体型以及固定服装特征一致。",
        ]
        style_suffix = self.style_bible.prompt_suffix(label="项目风格圣经")
        if style_suffix:
            lines.append(f"{style_suffix}。所有镜头必须使用同一套色板、光线与材质。")
        style_negative = self.style_bible.negative_suffix()
        if style_negative:
            lines.append(f"项目反向补充（画面不要出现）：{style_negative}。")
        asset_refs = scene.get("assetRefs") if isinstance(scene.get("assetRefs"), dict) else {}
        if asset_refs:
            asset_bits = []
            if scene.get("sceneAssetId"):
                asset_bits.append(f"场景 {scene.get('sceneAssetId')}")
            for ref in scene.get("castRefs") or []:
                if isinstance(ref, dict) and ref.get("characterId"):
                    asset_bits.append(f"角色 {ref.get('characterId')}（{ref.get('name')}）")
            for prop_id in scene.get("propAssetIds") or []:
                asset_bits.append(f"道具 {prop_id}")
            if asset_bits:
                lines.append("镜头资产快照：" + "；".join(asset_bits) + "。只允许这些资产出现，不要新增未登记的角色或道具。")
        if has_first_frame:
            first_kind = str(scene.get("firstFrameKind") or "").strip().lower()
            is_chain_frame = (
                first_kind == "chain"
                or bool(scene.get("chainFromExitState"))
                or bool(scene.get("chainId"))
            )
            if is_chain_frame:
                lines.extend([
                    "首帧图是上一镜视频的最后一帧；必须从这张图的人物位置、姿态、朝向、构图、光线和动作惯性无缝继续，不能当作新场景重新开始。",
                    f"上一镜结束状态：{str(scene.get('chainFromExitState') or '')[:300]}",
                    f"上一镜运镜：{str(scene.get('chainFromCamera') or '')[:200]}",
                    "镜头语言：保持同一空间和轴线，只完成这一段连续运动；不要切镜、不要重置人物位置、不要改变服装和光线方向。",
                ])
            else:
                lines.extend([
                    "首帧图是本镜已选关键帧；从这张图的人物、服装、构图、空间和光线开始，保持身份一致，但不要静止复刻，按下面的动作描述自然推进。",
                    "镜头语言：不要切到新场景、不要换人、不要改变固定服装；关键帧只锁定起始画面，不锁死后续动作。",
                ])
        else:
            lines.append("参考图不是视频首帧，不要求复刻参考图的姿势、构图、背景或光线；视频必须从下面描述的新场景自然开始。")
            stage_lock = staging_framing_lock(staging_from_scene(scene, episode))
            if stage_lock:
                lines.append(stage_lock)
        entry_state = str(scene.get("entryState") or "").strip()
        if entry_state:
            lines.append(f"本镜起始状态（第一帧必须成立）：{entry_state[:300]}")
        scene_names = [str(n) for n in scene.get("characters") or []]
        shot_body = _inline_offscreen(scene.get("videoPrompt") or scene.get("prompt") or "", scene_names)
        lines.append(f"新场景与动作：{shot_body}")
        contract_block = shot_contract_layer.prompt_block(
            shot_contract_layer.contract_of(scene, episode)
        )
        if contract_block:
            lines.append(contract_block)
        if has_first_frame:
            lines.append(
                "首帧锁：画面里的人、位置、坐站关系、朝向和机位必须与首帧一致；只允许首帧里已经出现的动作继续推进。"
                "不得把站着的人改成坐下，不得把两人改成面对面，不得让角色转身正对镜头，"
                "过肩镜头里前景的后脑/肩线属于画面已有角色本人，不要当成第二个人；台词只说给画面里的人听。"
            )
            lines.append(
                "构图与景别锁定：保持首帧的头高比例、人物在画面里的位置和画幅宽窄，不要推近、拉远或重新构图；"
                "本镜明确写了运镜时只允许该运镜，不得中途改变景别、人数或裁切位置。"
            )
        lines.extend([
            # 这四条曾经写死了上一个项目的剧情（老师/报名表/被抱走/扛在肩上），
            # 结果每一部剧的每一镜都在被「抱起空气」这种条款牵着走。只留通用规则。
            "角色出入规则：除明确从门外/画面外进入的角色外，本镜需要的角色必须从第一帧起就可见，并处在彼此可交互、可被注视的合理位置；"
            "不允许先出现空椅、空房间或空荡画面，再凭空生成角色；也不允许把角色直接画在画面中央当补丁。",
            "空间布局锁定：门、桌、椅、窗、楼道和家具位置在本镜内固定；不要新增、移走或替换家具；空椅只能对应本镜角色原本坐的那把椅子，人离开后才空出来。",
            "室内生活场景必须有生活痕迹：桌面上的文件与水杯、门边的鞋、椅背的衣物、墙上的便签等；不要只放一把孤立空椅和空墙。",
            "一镜一主动作：一个镜头只完成一个主动作；破门、抓人、扛人、冲出等多步骤动作必须拆成多个镜头或明确的连续动作链，不要在一个 5 秒镜头里硬塞。",
            "物理机位：机位必须有真实落脚点和可行运动路径；住宅/楼道/室内不要航拍、高位俯压、穿墙、穿门或隔墙看见室内。门外到门内要通过开门/门缝/人物进入或切镜完成；安静空镜优先固定机位、轻微手持或滑轨。",
        ])
        cast_by_name = {str(member.get("name")): member for member in episode.get("cast") or []}
        for name in scene.get("characters") or []:
            member = cast_by_name.get(str(name)) or {}
            character_id = member.get("characterId")
            character = self.library.get_character(str(character_id)) if character_id else None
            if not character:
                continue
            desc = self.asset_service.describe_character(character.assets)
            if desc:
                lines.append(f"角色资产（{name}）：{desc}")
            # 同上：锁的是「长什么样」，不是「往哪看 / 什么表情」。
            look = strip_pose(look_text(character))
            if look:
                lines.append(f"角色视觉锁定（{name}）：{look}。整镜不许换脸、换发型或改固定服装。")
            ability = gag_ability_line(str(name), character)
            if ability:
                lines.append(ability)
        beat = next(
            (
                item
                for item in (episode.get("beats") or [])
                if isinstance(item, dict) and item.get("id") == scene.get("beatId")
            ),
            {},
        )
        location_name = str(beat.get("location") or "").strip()
        location = next(
            (
                item
                for item in (episode.get("locations") or [])
                if isinstance(item, dict) and item.get("name") == location_name
            ),
            None,
        )
        if location and location.get("reuse", True) is not False:
            scene_bits = "；".join(
                part
                for part in (
                    f"时间：{location.get('time')}" if location.get("time") else "",
                    f"内外景：{location.get('interiorExterior')}" if location.get("interiorExterior") else "",
                    f"空间与陈设：{_strip_staging_words(location.get('description'))}" if location.get("description") else "",
                    f"光线：{location.get('light')}" if location.get("light") else "",
                    f"细节道具：{_strip_staging_words(location.get('setDressing'))}" if location.get("setDressing") else "",
                )
                if part and not part.endswith("：")
            )
            if scene_bits:
                lines.append(f"场景卡（{location_name}）：{scene_bits}。同一场景的空间、光线和陈设必须保持一致。")
        narrative = beat.get("narrative") if isinstance(beat.get("narrative"), dict) else {}
        narrative_mode = str(narrative.get("mode") or "")
        if narrative_mode:
            mode_label = {"present": "现在线", "flashback": "回忆线", "mixed": "现在/回忆混合", "voiceover": "旁白线"}.get(
                narrative_mode, narrative_mode
            )
            treatment = str(narrative.get("treatment") or "")
            lines.append(
                f"时间线：这是{mode_label}；{treatment or '与另一条时间线要有清楚的视觉区分'}。"
                "回忆/现在不要只靠字幕区分；用色温、饱和度、画幅、颗粒或转场让观众一眼认出时间层。"
            )
        prop_names = [str(name) for name in (beat.get("props") or []) if str(name).strip()]
        prop_cards = {
            str(item.get("name")): item
            for item in (episode.get("props") or [])
            if isinstance(item, dict)
        }
        for name in prop_names[:4]:
            item = prop_cards.get(name)
            if not item:
                continue
            prop_bits = "；".join(
                part
                for part in (
                    f"外形：{item.get('description')}" if item.get("description") else "",
                    f"材质：{item.get('material')}" if item.get("material") else "",
                    f"颜色：{item.get('color')}" if item.get("color") else "",
                    f"状态：{item.get('state')}" if item.get("state") else "",
                )
                if part
            )
            if prop_bits:
                lines.append(f"道具卡（{name}）：{prop_bits}。同一道具的外形和颜色不能漂移。")
        prop_locks, prop_banned = prop_lock_lines(episode, scene)
        lines.extend(prop_locks)
        if scene.get("sound"):
            lines.append(f"声音设计：{str(scene.get('sound'))[:240]}")
        if scene.get("transition"):
            lines.append(f"与下一镜的衔接：{str(scene.get('transition'))[:240]}")
        readable_text = [
            str(value).strip()
            for value in (scene.get("readableText") or [])
            if str(value).strip()
        ][:2]
        if readable_text:
            lines.append(
                "剧情内实景文字：" + "、".join(f"「{value}」" for value in readable_text)
                + "。只允许这些文字出现在匾额/石碑/招牌上，保持清晰、静止；不要字幕、水印、签名、UI 文字或额外乱码。"
            )
        else:
            lines.append("画面不要出现字幕、UI 文字或额外乱码；剧情内匾额可以留白。")
        dialogue = scene.get("dialogue") if isinstance(scene.get("dialogue"), list) else []
        if dialogue:
            tone_dialogue = tone_layer.dialogue_clause(tone_data, scene) if tone_data else ""
            lines.append(
                tone_dialogue
                or (
                    "这一镜的对白（只用于角色口型、语气和发声；不要在画面中显示文字、字幕或台词字卡）："
                    "用生活化、接近日常说话的方式说，不要播音腔、舞台腔、朗诵腔；不要吼叫、哭喊、拖长音或抢台词；"
                    "口型幅度小，句间有自然呼吸和停顿；情绪靠眼神、呼吸和微小动作，不靠瞪眼、皱眉、挥手。"
                )
            )
            for item in dialogue[:4]:
                if not isinstance(item, dict):
                    continue
                speaker = str(item.get("speaker") or "").strip()
                line_text = str(item.get("line") or "").strip()
                delivery = (
                    tone_layer.delivery_for(tone_data, scene, item)
                    if tone_data
                    else str(item.get("delivery") or "").strip()
                )
                if speaker and line_text:
                    lines.append(f"- {speaker}（{delivery or '自然、轻声'}）说：「{line_text}」")
            lines.append(
                "只让绑定的角色说出各自那一句，不要换人，不要添加旁白或画外音。"
                + (
                    gag_performance_clause()
                    if comedy
                    else (
                        tone_layer.performance_clause(tone_data, scene)
                        if tone_data
                        else "整场表演收着演：不要用力过猛，不要用夸张表情和大动作解释情绪。"
                    )
                )
            )
        performance = str(scene.get("performance") or "").strip()
        if performance:
            if comedy:
                lines.append(f"表演提示（喜剧，允许夸张）：{performance[:500]}")
            elif tone_data:
                lines.append(f"表演提示（按本场基调）：{performance[:500]}。")
            else:
                lines.append(
                    f"表演提示（以克制、生活化为准）：{performance[:500]}"
                    "。不要演成舞台剧或广播剧；停顿、气口和眼神比大动作更重要。"
                )
        tone_scene_block = tone_layer.scene_block(tone_data, scene) if tone_data else ""
        if tone_scene_block:
            lines.append(tone_scene_block)
        if comedy:
            seconds = int(scene.get("duration") or 5)
            lines.extend(gag_video_lines(scene, style_key, seconds=seconds, enabled=comedy))
        style_line = style_scene_line(style_key)
        director_video = self._director_video_block(episode)
        world_line = self._world_culture_line(episode)
        negative_line = str(resolve_style(style_key).get("negative") or "").strip()
        comedy_negative = gag_negative_extra(scene, style_key, enabled=comedy) if comedy else ""
        if comedy_negative:
            negative_line = gag_merge_negative(negative_line, comedy_negative)
        tone_negative = tone_layer.negative_for(tone_data, scene) if tone_data else ""
        if tone_negative:
            negative_line = "；".join(part for part in (negative_line, tone_negative) if part)
        if style_line:
            lines.append(f"画风：{style_line}。")
        if director_video:
            lines.append(f"导演风格（只影响光影与色彩，不改变画风）：{director_video}")
        if world_line:
            lines.append(world_line)
        if negative_line:
            lines.append(f"反向约束（画面不要出现）：{negative_line}。")
        lines.append("约束：每个角色全程身份一致，不换人、不改变发型和固定服装；不出现未绑定的额外人物；动作自然连贯。")
        return "\n".join(lines)

    def _start_scene_task(
        self,
        episode: dict[str, Any],
        scene: dict[str, Any],
        settings: dict[str, Any],
        client: ArkClient,
    ) -> dict[str, Any]:
        contract_check = shot_contract_layer.preflight_scene(
            scene, episode, include_staging=False
        )
        if contract_check["errors"]:
            raise ValueError(
                shot_contract_layer.blocking_message(contract_check["issues"], "生成视频")
            )
        cast_by_name = {member["name"]: member for member in episode.get("cast", [])}
        references: list[Path] = []
        bindings: list[str] = []
        for name in scene.get("characters", []):
            member = cast_by_name.get(name)
            if not member or not member.get("referenceImageId"):
                raise ValueError(f"角色「{name}」还没有准备参考图")
            for image_id in self._reference_ids_for_scene(scene, member):
                image = self.library.get_image(str(image_id))
                if not image:
                    raise ValueError(f"角色「{name}」的参考图不存在")
                if len(references) >= 4:
                    raise ValueError("单场分镜最多使用 4 个角色参考图")
                references.append(self.config.images_dir / image.file)
                bindings.append(f"图片{len(references)} 是角色「{name}」的参考组")
        first_frame_path: Path | None = None
        first_frame_id = str(scene.get("firstFrameImageId") or "")
        if first_frame_id:
            first_image = self.library.get_image(first_frame_id)
            if not first_image:
                raise ValueError("长镜头衔接首帧不存在")
            first_frame_path = self.config.images_dir / first_image.file
        last_frame_path: Path | None = None
        last_frame_id = str(scene.get("lastFrameImageId") or "")
        if last_frame_id:
            last_image = self.library.get_image(last_frame_id)
            if last_image:
                candidate = self.config.images_dir / last_image.file
                if candidate.exists():
                    last_frame_path = candidate
        if not references and first_frame_path is None:
            raise ValueError("分镜没有可用的角色参考图或首帧")
        if first_frame_path is not None:
            # 同上：首帧与参考图不能混发，首帧已经锁住人物与空间。
            references = []
            bindings = ["首帧图已锁定人物、服装与空间；本镜不再追加角色参考图"]
        prompt = self._scene_prompt(episode, scene, bindings)
        provider = client.create_video_task(
            prompt,
            model=str(settings["video_model"]),
            image_path=first_frame_path,
            last_frame_path=last_frame_path,
            reference_image_paths=references,
            duration=int(scene.get("duration") or settings["default_video_duration"]),
            resolution=str(episode.get("videoResolution") or settings.get("default_video_resolution") or "720p"),
            ratio=str(episode.get("ratio") or "16:9"),
            generate_audio=bool(episode.get("audio")),
        )
        scene["status"] = "queued"
        scene["providerTaskId"] = str(provider.get("id") or "")
        scene["providerChannel"] = str(provider.get("_channel") or "ark")
        scene["providerStatus"] = provider.get("status")
        scene["promptSent"] = prompt
        self.costs.record(
            "video",
            provider=str(provider.get("_channel") or "ark"),
            model=str(settings["video_model"]),
            units=1,
            episode_id=str(episode.get("id") or ""),
            scene_id=str(scene.get("id") or ""),
            label=str(scene.get("title") or ""),
            seconds=int(scene.get("duration") or settings["default_video_duration"]),
        )
        scene["referenceImageIds"] = [
            member["referenceImageId"]
            for member in (cast_by_name.get(name) for name in scene.get("characters", []))
            if member
        ]
        scene["error"] = ""
        scene["created"] = now_iso()
        provider_task_id = str(provider.get("id") or "")
        jobs = getattr(self, "jobs", None)
        if jobs is not None and provider_task_id:
            jobs.enqueue(
                "episode_scene",
                {"episodeId": str(episode.get("id") or ""), "sceneId": str(scene.get("id") or "")},
                idempotency_key=(
                    f"episode:{episode.get('id')}:{scene.get('id')}:{provider_task_id}"
                ),
                provider_task_id=provider_task_id,
            )
        return provider

    def _extract_last_frame(self, episode: dict[str, Any], scene: dict[str, Any]) -> str:
        video = self._media_dir(str(episode["id"])) / str(scene.get("videoFile") or "")
        if not video.exists():
            raise ValueError("上一镜视频不存在，无法提取衔接帧")
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise ValueError("找不到 ffmpeg，无法提取长镜头衔接帧")
        temp = self.config.images_dir / f".chain-{scene.get('id')}-{secrets.token_hex(4)}.png"
        result = subprocess.run(
            [
                ffmpeg, "-y", "-sseof", "-0.25", "-i", str(video),
                "-frames:v", "1", "-q:v", "2", str(temp),
            ],
            capture_output=True,
            text=True,
            timeout=60,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode != 0 or not temp.exists():
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
            raise ValueError(f"提取长镜头衔接帧失败：{clip_text(result.stderr or '', 300)}")
        data = temp.read_bytes()
        temp.unlink(missing_ok=True)
        asset = self.library.add_image_bytes(
            data,
            title=f"长镜头衔接 · {scene.get('title') or scene.get('id')}",
            source="chain",
            model="ffmpeg-last-frame",
            categories={"用途": ["分镜衔接"]},
            tags=["长镜头", "衔接帧", str(scene.get("chainId") or "")],
            provider_meta={
                "kind": "chain_last_frame",
                "sceneId": scene.get("id"),
                "chainId": scene.get("chainId"),
                "chainIndex": scene.get("chainIndex"),
            },
        )
        scene["lastFrameImageId"] = asset["id"]
        return str(asset["id"])

    def _advance_chain(
        self,
        episode: dict[str, Any],
        current: dict[str, Any],
        settings: dict[str, Any],
        client: ArkClient,
    ) -> None:
        chain_id = str(current.get("chainId") or "")
        if not chain_id:
            return
        try:
            if not current.get("lastFrameImageId"):
                self._extract_last_frame(episode, current)
        except Exception as exc:
            LOGGER.warning("长镜头衔接帧提取失败：%s", exc)
            for candidate in episode.get("scenes", []):
                if candidate.get("chainId") == chain_id and int(candidate.get("chainIndex") or 0) == int(current.get("chainIndex") or 0) + 1:
                    candidate["status"] = "failed"
                    candidate["error"] = str(exc)[:600]
            return
        next_scene = next(
            (
                candidate for candidate in episode.get("scenes", [])
                if candidate.get("chainId") == chain_id
                and int(candidate.get("chainIndex") or 0) == int(current.get("chainIndex") or 0) + 1
            ),
            None,
        )
        if not next_scene or next_scene.get("status") in {"queued", "running", "succeeded"}:
            return
        next_scene["firstFrameImageId"] = current.get("lastFrameImageId")
        next_scene["firstFrameKind"] = "chain"
        next_scene["chainFromExitState"] = current.get("exitState", "")
        next_scene["chainFromCamera"] = current.get("camera", "")
        try:
            self._start_scene_task(episode, next_scene, settings, client)
            episode["status"] = "generating"
            LOGGER.info("长镜头链继续：%s -> %s", current.get("id"), next_scene.get("id"))
        except Exception as exc:
            next_scene["status"] = "failed"
            next_scene["error"] = str(exc)[:600]

    def generate_chain(self, episode_id: str, chain_id: str) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            self.guard_animatic(episode, action="生成长镜头视频")
            settings = self.config.load_settings()
            client = _pipeline_live().ArkClient(self.config)
            chain = sorted(
                [
                    scene for scene in episode.get("scenes", [])
                    if scene.get("chainId") == chain_id and not scene.get("trashed")
                ],
                key=lambda item: int(item.get("chainIndex") or 0),
            )
            if not chain:
                raise ValueError("长镜头链不存在")
            current = next((scene for scene in chain if scene.get("status") not in {"succeeded", "queued", "running"}), None)
            if current is None:
                return self._public(episode)
            if int(current.get("chainIndex") or 1) > 1:
                previous = next(
                    (scene for scene in chain if int(scene.get("chainIndex") or 0) == int(current.get("chainIndex") or 0) - 1),
                    None,
                )
                if not previous or previous.get("status") != "succeeded":
                    raise ValueError("上一段长镜头还没有生成完成")
                if not previous.get("lastFrameImageId"):
                    self._extract_last_frame(episode, previous)
                current["firstFrameImageId"] = previous.get("lastFrameImageId")
                current["firstFrameKind"] = "chain"
                current["chainFromExitState"] = previous.get("exitState", "")
                current["chainFromCamera"] = previous.get("camera", "")
            self._start_scene_task(episode, current, settings, client)
            episode["finalVideoFile"] = None
            episode["finalDuration"] = 0
            episode["status"] = "generating"
            self._save(episode)
            return self._public(episode)

    def _segment_prompt(
        self,
        episode: dict[str, Any],
        scene: dict[str, Any],
        segment: dict[str, Any],
    ) -> str:
        """单段视频提示词：镜头/角色/画风底座 + 本段动作 + 帧距说明。"""
        bindings = ["首帧与尾帧已锁定人物、服装与空间；本段不再追加角色参考图"]
        base = self._scene_prompt(episode, scene, bindings)
        seg_id = str(segment.get("segmentId") or "")
        frame_seconds = keyframe_chain.resolve_frame_seconds(segment)
        lines = [
            base,
            f"本段（{seg_id}）：只演起始关键帧到目标关键帧之间的这一小段动作，不要演后面的情节。",
        ]
        prompt = str(segment.get("prompt") or "").strip()
        if prompt:
            lines.append(f"本段动作与运镜：{prompt}")
        lines.append(
            f"帧距定时：本段成片只剪约 {frame_seconds:.1f} 秒，动作结果必须落在结尾的目标关键帧上；"
            f"生成 {int(segment.get('duration') or keyframe_chain.DEFAULT_DURATION)} 秒素材供剪辑。"
        )
        return "\n".join(lines)

    def generate_scene_segments(
        self,
        episode_id: str,
        scene_id: str,
        *,
        force: bool = False,
    ) -> dict[str, Any]:
        """给一镜的关键帧链分段建视频任务。

        每段用 ``fromKeyframeId`` / ``toKeyframeId`` 对应的关键帧图片做首尾帧驱动；
        相邻段共享同一个中间关键帧（FB 同时是上一段尾帧与下一段首帧），不重复出图。
        每段生成 4–15 秒，成片按帧距（``frameSeconds``）或显式 ``useWindow`` 剪窗。
        """
        settings = self.config.load_settings()
        client = _pipeline_live().ArkClient(self.config)
        model = str(settings["video_model"])
        jobs: list[dict[str, Any]] = []

        with self.lock:
            episode = self._load(episode_id)
            self.guard_animatic(episode, action="生成分段视频")
            scene = next(
                (
                    item
                    for item in (episode.get("scenes") or [])
                    if isinstance(item, dict) and str(item.get("id")) == str(scene_id)
                ),
                None,
            )
            if scene is None:
                raise KeyError("分镜不存在")
            if scene.get("trashed"):
                raise ValueError("分镜已删除，不能生成")
            contract_check = shot_contract_layer.preflight_scene(
                scene, episode, include_staging=False
            )
            if contract_check["errors"]:
                raise ValueError(
                    shot_contract_layer.blocking_message(contract_check["issues"], "生成分段视频")
                )
            raw_segments = [item for item in (scene.get("segments") or []) if isinstance(item, dict)]
            if not raw_segments:
                raise ValueError("这一镜还没有关键帧链分段，先配置 segments（fromKeyframeId/toKeyframeId）")
            mapping = keyframe_chain.keyframe_map(scene)
            segments = keyframe_chain.normalize_segments(
                raw_segments, keyframes=mapping, existing=raw_segments
            )
            blockers = keyframe_chain.generation_blockers(scene, segments)
            if blockers:
                raise ValueError("关键帧链检查未通过：" + "；".join(dict.fromkeys(blockers))[:600])
            frame_images: dict[str, Path] = {}
            for segment in segments:
                for key in ("fromKeyframeId", "toKeyframeId"):
                    ref = str(segment.get(key) or "")
                    if ref in frame_images:
                        continue
                    keyframe = mapping.get(ref) or {}
                    image_id = str(keyframe.get("imageId") or "")
                    image = self.library.get_image(image_id) if image_id else None
                    if not image:
                        raise ValueError(f"关键帧 {ref} 的图片不存在")
                    frame_images[ref] = self.config.images_dir / image.file
            for segment in segments:
                seg_id = str(segment.get("segmentId") or "")
                status = str(segment.get("status") or "draft")
                if not force and status in {"queued", "running"}:
                    continue
                if not force and status == "succeeded" and segment.get("videoFile"):
                    continue
                if force:
                    for key in (
                        "providerTaskId",
                        "providerChannel",
                        "providerStatus",
                        "videoFile",
                        "takeId",
                        "error",
                        "promptSent",
                        "motionCurve",
                        "motionWindow",
                    ):
                        segment.pop(key, None)
                    segment["status"] = "draft"
                jobs.append(
                    {
                        "segmentId": seg_id,
                        "title": str(scene.get("title") or ""),
                        "prompt": self._segment_prompt(episode, scene, segment),
                        "image_path": frame_images[str(segment.get("fromKeyframeId") or "")],
                        "last_frame_path": frame_images[str(segment.get("toKeyframeId") or "")],
                        "duration": int(segment.get("duration") or keyframe_chain.DEFAULT_DURATION),
                        "resolution": str(
                            episode.get("videoResolution")
                            or settings.get("default_video_resolution")
                            or "720p"
                        ),
                        "ratio": str(episode.get("ratio") or "16:9"),
                        "audio": bool(episode.get("audio")),
                    }
                )
            scene["segments"] = segments
            if not jobs:
                self._save(episode)
                return self._public(episode)

        # ---- 锁外建任务（网络慢）
        started: list[dict[str, Any]] = []
        for job in jobs:
            record = dict(job)
            try:
                record["provider"] = client.create_video_task(
                    job["prompt"],
                    model=model,
                    image_path=job["image_path"],
                    last_frame_path=job["last_frame_path"],
                    reference_image_paths=[],
                    duration=job["duration"],
                    resolution=job["resolution"],
                    ratio=job["ratio"],
                    generate_audio=job["audio"],
                )
            except ProviderError as exc:
                record["error"] = exc.message
            except Exception as exc:  # 网络/参数错误：单段失败，不拖累其它段
                record["error"] = str(exc)[:600]
            started.append(record)

        with self.lock:
            episode = self._load(episode_id)
            scene = next(
                (
                    item
                    for item in (episode.get("scenes") or [])
                    if isinstance(item, dict) and str(item.get("id")) == str(scene_id)
                ),
                None,
            )
            if scene is None:
                return self._public(episode)
            segments = [item for item in (scene.get("segments") or []) if isinstance(item, dict)]
            by_segment = {str(item.get("segmentId") or ""): item for item in segments}
            for record in started:
                segment = by_segment.get(str(record.get("segmentId") or ""))
                if segment is None:
                    continue
                if record.get("error"):
                    segment["status"] = "failed"
                    segment["error"] = str(record["error"])[:600]
                    continue
                provider = record.get("provider") or {}
                segment["status"] = "queued"
                segment["providerTaskId"] = str(provider.get("id") or "")
                segment["providerChannel"] = str(provider.get("_channel") or "ark")
                segment["providerStatus"] = provider.get("status")
                segment["promptSent"] = record["prompt"]
                segment["error"] = ""
                segment["created"] = now_iso()
                self.costs.record(
                    "video",
                    provider=str(provider.get("_channel") or "ark"),
                    model=model,
                    units=1,
                    episode_id=str(episode.get("id") or ""),
                    scene_id=f"{scene.get('id')}:{record.get('segmentId')}",
                    label=f"{record.get('title') or ''} {record.get('segmentId')}",
                    seconds=int(record.get("duration") or keyframe_chain.DEFAULT_DURATION),
                )
                jobs_queue = getattr(self, "jobs", None)
                provider_task_id = str(provider.get("id") or "")
                if jobs_queue is not None and provider_task_id:
                    jobs_queue.enqueue(
                        "episode_scene",
                        {
                            "episodeId": str(episode.get("id") or ""),
                            "sceneId": str(scene.get("id") or ""),
                            "segmentId": str(record.get("segmentId") or ""),
                        },
                        idempotency_key=(
                            f"episode:{episode.get('id')}:{scene.get('id')}:"
                            f"{record.get('segmentId')}:{provider_task_id}"
                        ),
                        provider_task_id=provider_task_id,
                    )
            statuses = [str(item.get("status") or "draft") for item in segments]
            if any(status in {"queued", "running"} for status in statuses):
                scene["status"] = "queued"
            elif statuses and all(status == "succeeded" for status in statuses):
                scene["status"] = "succeeded"
            elif any(status in {"failed", "expired"} for status in statuses):
                scene["status"] = "failed"
                first_error = next(
                    (str(item.get("error") or "") for item in segments if item.get("error")), ""
                )
                scene["error"] = (first_error or "关键帧链分段生成失败")[:600]
            scene["error"] = "" if scene.get("status") != "failed" else scene.get("error", "")
            if started:
                episode["finalVideoFile"] = None
                episode["finalDuration"] = 0
                if scene.get("status") == "queued":
                    episode["status"] = "generating"
            self._save(episode)
            return self._public(episode)

    def poll_scenes(self, episode_id: str) -> dict[str, Any]:
        """查视频任务进度。

        查询和下载都是网络调用，**必须在锁外跑**：以前整段都在锁里，
        生成过程中每 2 秒一次的轮询会把锁占住，别的操作（改首尾帧、删锁定）
        就得排队等一次轮询——这就是"点一下等 30 秒"的来源。
        """
        with self.lock:
            episode = self._load(episode_id)
            pending: list[dict[str, Any]] = []
            for scene in episode.get("scenes") or []:
                if not isinstance(scene, dict):
                    continue
                scene_id = str(scene.get("id") or "")
                segments = [item for item in (scene.get("segments") or []) if isinstance(item, dict)]
                if segments:
                    # 一镜多段：每段一个上游任务，分别轮询
                    for segment in segments:
                        if str(segment.get("status") or "") not in {"queued", "running"}:
                            continue
                        pending.append(
                            {
                                "id": scene_id,
                                "segmentId": str(segment.get("segmentId") or ""),
                                "task": str(segment.get("providerTaskId") or ""),
                                "channel": str(segment.get("providerChannel") or "ark"),
                            }
                        )
                    continue
                if str(scene.get("status") or "") in {"queued", "running"}:
                    pending.append(
                        {
                            "id": scene_id,
                            "task": str(scene.get("providerTaskId") or ""),
                            "channel": str(scene.get("providerChannel") or "ark"),
                        }
                    )
        if not pending:
            with self.lock:
                return self._public(self._load(episode_id))

        settings = self.config.load_settings()
        client = _pipeline_live().ArkClient(self.config)
        results: list[dict[str, Any]] = []
        for item in pending:
            segment_id = str(item.get("segmentId") or "")
            if not item["task"]:
                record = {"id": item["id"], "status": "failed", "error": "任务缺少上游编号"}
                if segment_id:
                    record["segmentId"] = segment_id
                results.append(record)
                continue
            try:
                payload = client.get_video_task(item["task"], channel=item["channel"])
            except ProviderError as exc:
                message = str(exc.message)
                lower = message.casefold()
                if "copyright" in lower or "版权" in message:
                    message = (
                        "Seedance 内容审核拦截：输出可能被认为与版权/可识别 IP 有关。"
                        "请改写动作、镜头或特效，删除作品名、标志性台词和过度具体的设定后重试。"
                        f" 原始信息：{message}"
                    )
                failure = {
                    "id": item["id"],
                    "status": "failed",
                    "providerStatus": "failed",
                    "error": message,
                }
                if segment_id:
                    failure["segmentId"] = segment_id
                results.append(failure)
                continue
            status = _normalize_status(payload)
            record: dict[str, Any] = {
                "id": item["id"],
                "status": status,
                "providerStatus": payload.get("status"),
            }
            if segment_id:
                record["segmentId"] = segment_id
            if status == "succeeded":
                url = _extract_video_url(payload)
                if not url:
                    record["status"] = "failed"
                    record["error"] = "上游已完成，但没有返回视频地址"
                else:
                    try:
                        record["data"] = client.download_video(url)
                    except Exception as exc:
                        record["status"] = "failed"
                        record["error"] = f"视频下载失败：{exc}"
            elif status in {"failed", "expired"}:
                error = payload.get("error")
                if isinstance(error, dict):
                    error = error.get("message") or error.get("code")
                record["error"] = str(error or "视频生成失败")[:600]
            results.append(record)

        with self.lock:
            episode = self._load(episode_id)
            media_dir = self._media_dir(episode_id)
            motion_targets: list[tuple[str, Path, float]] = []
            by_id = {
                str(scene.get("id")): scene for scene in (episode.get("scenes") or [])
            }
            for record in results:
                scene = by_id.get(record["id"])
                if scene is None:
                    continue
                if record.get("segmentId"):
                    segment = next(
                        (
                            item
                            for item in (scene.get("segments") or [])
                            if isinstance(item, dict)
                            and str(item.get("segmentId") or "") == str(record.get("segmentId"))
                        ),
                        None,
                    )
                    if segment is None:
                        continue
                    seg_status = record["status"]
                    segment["providerStatus"] = record.get("providerStatus")
                    segment["status"] = seg_status
                    if seg_status == "succeeded" and record.get("data") is not None:
                        take_id = self._new_numeric_id(episode)
                        safe_seg = re.sub(
                            r"[^A-Za-z0-9_-]", "-", str(segment.get("segmentId") or "seg")
                        )[:24] or "seg"
                        filename = (
                            f"segment-{int(scene.get('index') or 0):02d}-{safe_seg}-{take_id}.mp4"
                        )
                        (media_dir / filename).write_bytes(record["data"])
                        take = {
                            "id": take_id,
                            "file": filename,
                            "sceneId": scene.get("id"),
                            "segmentId": segment.get("segmentId"),
                            "status": "active",
                            "created": now_iso(),
                            "sourceTaskId": segment.get("providerTaskId"),
                        }
                        episode.setdefault("takes", []).append(take)
                        scene.setdefault("takeIds", []).append(str(take_id))
                        segment["takeId"] = str(take_id)
                        segment["videoFile"] = filename
                        segment["error"] = ""
                    elif seg_status in {"failed", "expired"}:
                        segment["error"] = str(record.get("error") or "视频生成失败")[:600]
                    segment_items = [item for item in (scene.get("segments") or []) if isinstance(item, dict)]
                    seg_states = [str(item.get("status") or "draft") for item in segment_items]
                    if segment_items and all(
                        state == "succeeded" and item.get("videoFile")
                        for state, item in zip(seg_states, segment_items)
                    ):
                        scene["status"] = "succeeded"
                        scene["error"] = ""
                    elif any(state in {"queued", "running"} for state in seg_states):
                        scene["status"] = "queued"
                    elif any(state in {"failed", "expired"} for state in seg_states):
                        scene["status"] = "failed"
                        scene["error"] = next(
                            (str(item.get("error") or "") for item in segment_items if item.get("error")),
                            "关键帧链分段生成失败",
                        )[:600]
                    continue
                status = record["status"]
                scene["providerStatus"] = record.get("providerStatus")
                scene["status"] = status
                if status == "succeeded" and record.get("data") is not None:
                    take_id = self._new_numeric_id(episode)
                    filename = f"scene-{int(scene.get('index') or 0):02d}-{take_id}.mp4"
                    (media_dir / filename).write_bytes(record["data"])
                    take = {
                        "id": take_id,
                        "file": filename,
                        "sceneId": scene.get("id"),
                        "status": "active",
                        "created": now_iso(),
                        "sourceTaskId": scene.get("providerTaskId"),
                    }
                    take_list = episode.setdefault("takes", [])
                    take_list.append(take)
                    scene.setdefault("takeIds", [])
                    scene["takeIds"].append(str(take_id))
                    scene["primaryTakeId"] = str(take_id)
                    scene["videoFile"] = filename
                    scene["error"] = ""
                    motion_targets.append(
                        (
                            str(scene.get("id") or ""),
                            media_dir / filename,
                            float(scene.get("duration") or 0),
                        )
                    )
                    if scene.get("chainId"):
                        try:
                            self._advance_chain(episode, scene, settings, client)
                        except Exception as exc:  # 链式衔接失败不该打断这一场
                            LOGGER.warning("长镜头衔接失败：%s", exc)
                elif status in {"failed", "expired"}:
                    scene["error"] = str(record.get("error") or "视频生成失败")[:600]
            scenes = episode.get("scenes", [])
            active = [scene for scene in scenes if scene.get("selected", True)]
            if active and all(scene.get("status") == "succeeded" for scene in active):
                episode["status"] = "scenes_ready"
            elif (
                active
                and any(scene.get("status") == "failed" for scene in active)
                and not any(scene.get("status") in {"queued", "running"} for scene in active)
            ):
                episode["status"] = "scene_error"
            self._save(episode)
        # 运动曲线量窗放在锁外：抽帧是本地 ffmpeg 活，慢但不该占住整个项目。
        if motion_targets:
            try:
                self._attach_motion_windows(
                    episode_id,
                    motion_targets,
                    auto=bool(settings.get("motionAutoWindow")),
                )
            except Exception as exc:  # 量窗失败不能拖垮生成结果
                LOGGER.warning("运动曲线量窗失败：%s", exc)
        with self.lock:
            return self._public(self._load(episode_id))

    def _attach_motion_windows(
        self,
        episode_id: str,
        targets: list[tuple[str, Path, float]],
        *,
        auto: bool = False,
    ) -> dict[str, Any]:
        """给刚生成完的分镜量运动曲线，写入 ``motionCurve`` / ``motionWindow``。

        建议窗口只记录、不直接改 ``useWindow``；只有设置里打开
        ``motionAutoWindow`` 且这一镜没有手工窗口时才自动采用。
        没有 ffmpeg 或测量失败时静默跳过，不影响生成状态。
        """
        if not targets or not shutil.which("ffmpeg"):
            return {}
        measured: dict[str, tuple[dict[str, Any], float]] = {}
        for scene_id, path, duration in targets:
            try:
                result = motion_layer.motion_curve(path)
            except Exception as exc:  # 单镜失败不影响其他镜
                LOGGER.warning("运动曲线测量失败 %s：%s", scene_id, exc)
                continue
            measured[scene_id] = (result, duration)
        if not measured:
            return {}
        touched: dict[str, Any] = {}
        with self.lock:
            episode = self._load(episode_id)
            scenes = [scene for scene in (episode.get("scenes") or []) if isinstance(scene, dict)]
            selected_ids = [
                str(scene.get("id") or "")
                for scene in scenes
                if scene.get("selected", True) and not scene.get("trashed")
            ]
            last_id = selected_ids[-1] if selected_ids else ""
            for scene in scenes:
                scene_id = str(scene.get("id") or "")
                if scene_id not in measured:
                    continue
                result, duration = measured[scene_id]
                fields = motion_layer.scene_motion_fields(
                    result, duration=duration or None, settle=(scene_id == last_id)
                )
                scene.update(fields)
                suggestion = fields.get("motionWindow") or {}
                source = str(scene.get("useWindowSource") or "")
                if auto and source != "manual" and suggestion.get("source") == "auto":
                    scene["useWindow"] = {
                        "start": float(suggestion["start"]),
                        "end": float(suggestion["end"]),
                    }
                    scene["useWindowSource"] = "motion"
                elif source == "motion":
                    # 之前是自动窗口，这次设置关了或量不出来：不要留着过期窗口。
                    scene.pop("useWindow", None)
                    scene.pop("useWindowSource", None)
                touched[scene_id] = fields
            self._save(episode)
        return touched

    def _probe_media(self, path: Path) -> tuple[bool, float]:
        ffprobe = shutil.which("ffprobe")
        if not ffprobe:
            # Portable builds ship only ffmpeg.  `ffmpeg -i` still exposes
            # duration and audio/video stream headers on stderr.
            ffmpeg = shutil.which("ffmpeg")
            if not ffmpeg:
                return False, 0.0
            result = subprocess.run(
                [ffmpeg, "-hide_banner", "-i", str(path)],
                capture_output=True,
                text=True,
                timeout=30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            text = result.stderr or ""
            has_audio = "Audio:" in text
            match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
            duration = 0.0
            if match:
                hours, minutes, seconds = match.groups()
                duration = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
            return has_audio, duration
        result = subprocess.run(
            [
                ffprobe, "-v", "error",
                "-show_entries", "stream=codec_type",
                "-show_entries", "format=duration",
                "-of", "json",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode != 0:
            return False, 0.0
        try:
            payload = json.loads(result.stdout or "{}")
        except json.JSONDecodeError:
            return False, 0.0
        has_audio = any(
            isinstance(stream, dict) and stream.get("codec_type") == "audio"
            for stream in payload.get("streams", [])
        )
        try:
            duration = float((payload.get("format") or {}).get("duration") or 0)
        except (TypeError, ValueError):
            duration = 0.0
        return has_audio, duration

    def voice_plan(self, episode_id: str) -> dict[str, Any]:
        # 内化：缺性别/缺声线的角色先让模型补一次，再建计划（失败也不挡计划）。
        auto = self._auto_casting(episode_id, self.config.load_settings())
        with self.lock:
            episode = self._load(episode_id)
            episode["voicePlan"] = voice_layer.build_plan(episode, self.config)
            # 计划一变，旧的 QC 就是错的（面板会显示「就绪 1/1」但其实有 25 句）。
            voice_layer.qc(episode, self.config)
            episode["voicePlan"]["checks"] = voice_layer.plan_checks(episode)
            self._save(episode)
            payload = self._public(episode)
        if auto["inferred"]:
            payload["autoInferred"] = auto["inferred"]
        if auto["error"]:
            payload.setdefault("warnings", []).append(f"自动推断声线失败：{auto['error']}")
        return payload

    def voice_performance(self, episode_id: str, lines: list[dict[str, Any]]) -> dict[str, Any]:
        """Update acting notes on existing voice-plan lines and mirror them to scenes."""
        with self.lock:
            episode = self._load(episode_id)
            plan = episode.get("voicePlan") if isinstance(episode.get("voicePlan"), dict) else {}
            plan_lines = [line for line in plan.get("lines") or [] if isinstance(line, dict)]
            by_id = {str(line.get("id")): line for line in plan_lines}
            scenes = [scene for scene in episode.get("scenes") or [] if isinstance(scene, dict)]
            by_scene = {str(scene.get("id")): scene for scene in scenes}
            for patch in lines if isinstance(lines, list) else []:
                if not isinstance(patch, dict):
                    continue
                line = by_id.get(str(patch.get("id") or ""))
                if not line:
                    continue
                previous = line.get("performance") if isinstance(line.get("performance"), dict) else {}
                merged = dict(previous)
                for key in ("intent", "listener", "subtext", "direction", "pace", "volume", "emphasis", "nonverbal", "breath"):
                    if key in patch:
                        merged[key] = patch[key]
                if "delivery" in patch and "direction" not in patch:
                    merged["direction"] = patch.get("delivery")
                for key in ("pauseBefore", "pauseAfter", "overlap"):
                    if key in patch:
                        merged[key] = patch[key]
                normalized = voice_layer.normalize_performance(
                    merged,
                    rate=float(line.get("rate") or 1.0),
                    volume_db=0.0,
                )
                line["performance"] = normalized
                line["pauseBefore"] = normalized["pauseBefore"]
                line["pauseAfter"] = normalized["pauseAfter"]
                line["overlap"] = normalized["overlap"]
                # 句内语速分段：只接受能拼回原句的方案（speech.normalize_segments 把关）
                if "segments" in patch:
                    raw_segments = patch.get("segments")
                    segments = speech_layer.normalize_segments(str(line.get("text") or ""), raw_segments)
                    line["segments"] = segments
                    direction = str(normalized.get("direction") or "")
                    line["estimate"] = {
                        "seconds": round(
                            sum(
                                row["seconds"]
                                for row in speech_layer.segment_durations(
                                    str(line.get("text") or ""), direction, segments
                                )
                            ),
                            2,
                        ),
                        "cps": round(speech_layer.cps_for(direction), 2),
                        "segments": speech_layer.segment_durations(
                            str(line.get("text") or ""), direction, segments
                        ),
                    }
                selected_id = str(patch.get("selectedTakeId") or "")
                if selected_id:
                    selected = next(
                        (take for take in line.get("takes") or [] if isinstance(take, dict) and take.get("id") == selected_id),
                        None,
                    )
                    if selected and selected.get("status") == "ready" and selected.get("wav"):
                        for take in line.get("takes") or []:
                            if isinstance(take, dict):
                                take["selected"] = take.get("id") == selected_id
                        line["selectedTakeId"] = selected_id
                        line["wav"] = selected.get("wav")
                        line["duration"] = float(selected.get("duration") or 0)
                scene = by_scene.get(str(line.get("sceneId") or ""))
                if scene and isinstance(scene.get("dialogue"), list):
                    raw_index = line.get("lineIndex")
                    line_index = int(raw_index) if raw_index is not None else -1
                    if 0 <= line_index < len(scene["dialogue"]) and isinstance(scene["dialogue"][line_index], dict):
                        scene["dialogue"][line_index]["performance"] = normalized
                        if "segments" in patch:
                            scene["dialogue"][line_index]["segments"] = line.get("segments") or []
                            scene["dialogue"][line_index]["pacingSource"] = "manual"
            plan["lines"] = plan_lines
            plan["updated"] = now_iso()
            # 改了表演/分段就不再算定稿：合成前要重新确认。
            plan["locked"] = False
            plan["lockedAt"] = ""
            episode["voicePlan"] = plan
            plan["checks"] = voice_layer.plan_checks(episode)
            self._save(episode)
            return self._public(episode)

    def voice_pacing(
        self,
        episode_id: str,
        *,
        scene_ids: list[str] | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """让文本模型给台词分句 + 配速，然后重建计划。

        写的是 ``scene.dialogue[].segments``（和 Seedance 原生配音那条路共用），
        重建计划后每句就带上分段倍率与预计时长。
        """
        # 内化：先补缺性别/缺声线的角色，再排语速（推断失败不挡排语速）。
        auto = self._auto_casting(episode_id, self.config.load_settings())
        result = self.plan_line_pacing(episode_id, scene_ids=scene_ids, force=force)
        with self.lock:
            episode = self._load(episode_id)
            episode["voicePlan"] = voice_layer.build_plan(episode, self.config)
            voice_layer.qc(episode, self.config)
            episode["voicePlan"]["checks"] = voice_layer.plan_checks(episode)
            self._save(episode)
            payload = self._public(episode)
        if auto["inferred"]:
            payload["autoInferred"] = auto["inferred"]
        if auto["error"]:
            payload.setdefault("warnings", []).append(f"自动推断声线失败：{auto['error']}")
        warnings = result.get("warnings") if isinstance(result, dict) else None
        if warnings:
            payload.setdefault("warnings", []).extend(warnings)
        return payload

    def voice_lock(self, episode_id: str, locked: bool = True, *, force: bool = False) -> dict[str, Any]:
        """定稿闸门：定稿之后才允许整集配音。

        硬拦项（缺声音/性别不符）没解决时拒绝定稿；``force=True`` 可以强行定稿。
        定稿前会先跑一次自动推断（缺性别的角色），人不用再手动去查。
        """
        auto = {"inferred": [], "error": ""}
        if locked:
            auto = self._auto_casting(episode_id, self.config.load_settings())
        with self.lock:
            episode = self._load(episode_id)
            plan = episode.get("voicePlan") if isinstance(episode.get("voicePlan"), dict) else {}
            if locked and (not plan.get("lines") or auto["inferred"]):
                episode["voicePlan"] = voice_layer.build_plan(episode, self.config)
                voice_layer.qc(episode, self.config)
                plan = episode["voicePlan"]
            checks = voice_layer.plan_checks(episode)
            if locked and checks["blockers"] and not force:
                raise ValueError("还有没解决的声音问题：" + "；".join(checks["blockers"][:3]))
            plan["locked"] = bool(locked)
            plan["lockedAt"] = now_iso() if locked else ""
            plan["checks"] = checks
            episode["voicePlan"] = plan
            self._save(episode)
            payload = self._public(episode)
        if auto["inferred"]:
            payload["autoInferred"] = auto["inferred"]
        if auto["error"]:
            payload.setdefault("warnings", []).append(f"自动推断声线失败：{auto['error']}")
        return payload

    def voice_infer(
        self,
        episode_id: str,
        *,
        names: list[str] | None = None,
        force: bool = False,
        rebuild: bool = True,
    ) -> dict[str, Any]:
        """把声音卡里**还空着的字段**交给文本模型推断（性别/年龄/类型/声线/默认情绪）。

        只补空字段，不覆盖人工填过的内容；只写声音卡，不动 cast。
        推断不出的字段留空——音色 ID、参考音频、口头禅不会被编造。
        角色多的时候按 6 个一批调用，避免一次输出被截断。
        """
        settings = self.config.load_settings()
        wanted = {str(item).strip() for item in (names or []) if str(item).strip()}
        with self.lock:
            episode = self._load(episode_id)
            plan = episode.get("voicePlan") if isinstance(episode.get("voicePlan"), dict) else {}
            lines = [line for line in plan.get("lines") or [] if isinstance(line, dict)]
            if not lines:
                episode["voicePlan"] = voice_layer.build_plan(episode, self.config)
                lines = [line for line in episode["voicePlan"].get("lines") or [] if isinstance(line, dict)]
            targets: dict[str, dict[str, Any]] = {}
            for line in lines:
                speaker = str(line.get("speaker") or "").strip()
                if not speaker:
                    continue
                character_id = str(line.get("characterId") or speaker)
                if wanted and speaker not in wanted and character_id not in wanted:
                    continue
                member = voice_layer._character_for_speaker(episode, speaker)
                existing = voice_layer.load_card(self.config, character_id, speaker)
                card = existing or voice_layer.default_card(
                    character_id,
                    speaker,
                    engine=str(settings.get("voiceEngine") or voice_layer.DEFAULT_ENGINE),
                )
                missing_fields = voice_layer.missing_card_fields(card)
                if not missing_fields:
                    continue
                inference = card.get("voiceInference") if isinstance(card.get("voiceInference"), dict) else {}
                if inference.get("version") == voice_layer.VOICE_INFER_VERSION and not force:
                    continue
                entry = targets.setdefault(
                    character_id,
                    {
                        "key": character_id,
                        "name": speaker,
                        "lines": [],
                        "member": member or {},
                        "hasCard": bool(existing),
                        "missing": missing_fields,
                        "current": {
                            key: card.get(key)
                            for key in ("voiceGender", "voiceAgeBand", "voiceType", "defaultEmotion")
                            if str(card.get(key) or "").strip()
                        },
                        "currentProfile": {
                            key: value
                            for key, value in (card.get("voiceProfile") or {}).items()
                            if key != "baseRate" and str(value or "").strip()
                        },
                    },
                )
                text = str(line.get("text") or "").strip()
                if text and text not in entry["lines"] and len(entry["lines"]) < 5:
                    entry["lines"].append(text)
            if not targets:
                return {"episode": self._public(episode), "inferred": [], "unresolved": [], "model": ""}
            tone = episode.get("toneSummary") if isinstance(episode.get("toneSummary"), dict) else {}
            work_payload = {
                "title": str(episode.get("title") or ""),
                "novel": str(episode.get("novelTitle") or ""),
                "style": str((episode.get("settings") or {}).get("styleKey") or ""),
                "tone": str(tone.get("label") or ""),
            }
            character_payloads = [
                {
                    "key": item["key"],
                    "name": item["name"],
                    "lines": item["lines"],
                    "tags": (item["member"].get("tags") or [])[:8],
                    "people": item["member"].get("people") or [],
                    "oneLiner": str(item["member"].get("oneLiner") or ""),
                    "background": str(item["member"].get("background") or "")[:200],
                    "personality": str(item["member"].get("personality") or "")[:200],
                    "missing": item["missing"],
                    "current": {**item["current"], **item["currentProfile"]},
                }
                for item in targets.values()
            ]
        client, text_model, _provider = self._text_llm(settings)
        raw_characters: list[dict[str, Any]] = []
        for start in range(0, len(character_payloads), 6):
            chunk = character_payloads[start : start + 6]
            try:
                raw = client.chat_json(
                    [
                        {"role": "system", "content": VOICE_CASTING_SYSTEM_PROMPT},
                        {"role": "user", "content": json.dumps({"work": work_payload, "characters": chunk}, ensure_ascii=False)},
                    ],
                    model=text_model,
                    temperature=0.2,
                    max_tokens=2400,
                )
            except Exception:  # noqa: BLE001 - 一批失败不影响其它批
                continue
            raw_characters.extend(item for item in (raw.get("characters") or []) if isinstance(item, dict))
        inferred: list[dict[str, Any]] = []
        with self.lock:
            episode = self._load(episode_id)
            known = {str(item.get("name") or ""): item for item in targets.values()}
            for item in raw_characters:
                key = str(item.get("key") or "").strip()
                target = targets.get(key) or known.get(str(item.get("name") or "").strip())
                if not target:
                    continue
                card = voice_layer.load_card(self.config, target["key"], target["name"]) or voice_layer.default_card(
                    target["key"],
                    target["name"],
                    engine=str(settings.get("voiceEngine") or voice_layer.DEFAULT_ENGINE),
                )
                previous = card.get("voiceInference") if isinstance(card.get("voiceInference"), dict) else {}
                filled: list[str] = []
                gender = str(item.get("gender") or "").strip().lower()
                if gender in {"male", "female", "neutral"} and not str(card.get("voiceGender") or "").strip():
                    card["voiceGender"] = gender
                    filled.append("voiceGender")
                age_band = str(item.get("ageBand") or "").strip().lower()
                if age_band in {"child", "teen", "adult", "middle", "elder"} and not str(
                    card.get("voiceAgeBand") or ""
                ).strip():
                    card["voiceAgeBand"] = age_band
                    filled.append("voiceAgeBand")
                archetype = clip_text(item.get("archetype"), 40)
                if archetype and not str(card.get("voiceType") or "").strip():
                    card["voiceType"] = archetype
                    filled.append("voiceType")
                profile = dict(card.get("voiceProfile") or {})
                for field in ("pitch", "texture", "energy", "accent"):
                    value = clip_text(item.get(field), 40)
                    if value and not str(profile.get(field) or "").strip():
                        profile[field] = value
                        filled.append(f"voiceProfile.{field}")
                card["voiceProfile"] = profile
                default_emotion = clip_text(item.get("defaultEmotion"), 80)
                if default_emotion and not str(card.get("defaultEmotion") or "").strip():
                    card["defaultEmotion"] = default_emotion
                    filled.append("defaultEmotion")
                # 上一轮的提示/原因不丢：新结果为空时沿用旧的。
                voice_hint = clip_text(item.get("voiceHint"), 200) or str(previous.get("voiceHint") or "")
                reason = clip_text(item.get("reason"), 300) or str(previous.get("reason") or "")
                confidence = clip_text(item.get("confidence"), 20) or str(previous.get("confidence") or "")
                card["voiceInference"] = {
                    "source": "ai",
                    "version": voice_layer.VOICE_INFER_VERSION,
                    "at": now_iso(),
                    "model": text_model,
                    "confidence": confidence,
                    "reason": reason,
                    "voiceHint": voice_hint,
                    "fields": sorted(set(list(previous.get("fields") or []) + filled)),
                }
                preset = voice_layer.detect_voice_preset(
                    target["name"],
                    card.get("voiceType"),
                    " ".join(target["member"].get("tags") or []),
                    str(target["member"].get("oneLiner") or ""),
                    gender=str(card.get("voiceGender") or voice_layer.character_gender(target["member"], card) or ""),
                )
                if preset and not card.get("voicePreset"):
                    # 首次套用（AI 刚推断出来的）时允许覆盖：把「低/气定神闲」这类泛值
                    # 升成原型的「中低/气声/收着说」，避免越配越像退休大爷。
                    # 只覆盖这次推断补过的字段，人工填过的保持不动。
                    voice_layer.apply_voice_preset(
                        card,
                        preset,
                        overwrite_fields=set(filled) | set(target["missing"]),
                    )
                if not card.get("voiceVariant"):
                    # 原型决定「像哪一类」，个体差异决定「这一类里的哪一个人」。
                    voice_layer.apply_voice_variant(
                        card, voice_layer.voice_variant(target["key"], preset)
                    )
                voice_layer.save_card(self.config, target["key"], card)
                if filled:
                    inferred.append(
                        {
                            "key": target["key"],
                            "name": target["name"],
                            "fields": filled,
                            "gender": str(card.get("voiceGender") or ""),
                            "ageBand": str(card.get("voiceAgeBand") or ""),
                            "archetype": str(card.get("voiceType") or ""),
                            "confidence": confidence,
                            "voiceHint": voice_hint,
                            "reason": reason,
                        }
                    )
            if rebuild:
                episode["voicePlan"] = voice_layer.build_plan(episode, self.config)
                voice_layer.qc(episode, self.config)
                episode["voicePlan"]["checks"] = voice_layer.plan_checks(episode)
            self._save(episode)
            public = self._public(episode)
        by_name = {str(row["name"]): row for row in inferred}
        unresolved: list[str] = []
        if rebuild:
            for line in (public.get("voicePlan") or {}).get("lines") or []:
                if not isinstance(line, dict):
                    continue
                row = by_name.get(str(line.get("speaker") or ""))
                if not row:
                    continue
                row["needsVoice"] = bool(line.get("status") == "missing_voice" and not line.get("voiceId"))
                if row["needsVoice"]:
                    unresolved.append(str(row["name"]))
        return {
            "episode": public,
            "inferred": inferred,
            "unresolved": list(dict.fromkeys(unresolved)),
            "model": text_model,
        }

    def voice_design(self, episode_id: str, character_id: str, *, sample_text: str = "") -> dict[str, Any]:
        """用提示词设计一把音色，落成 WAV 作为自建音色资产，写回声音卡。

        方舟没有「注册新 speaker ID」的接口，但文生语音可以按角色画像生成一段声音；
        把这段 WAV 存进 vault，之后每句都用它做参考音频（模仿 @音频1 的音色和说话方式），
        就不再依赖官方的 ``speaker://`` 列表。
        """
        settings = self.config.load_settings()
        character = str(character_id or "").strip()
        if not character:
            raise ValueError("缺少角色")
        # 卡上空着的字段先让模型补齐（性别/年龄/声线描述决定设计提示词）。
        try:
            self.voice_infer(episode_id, names=[character], rebuild=False)
        except Exception:  # noqa: BLE001 - 推断失败不挡设计，用现有信息
            pass
        with self.lock:
            episode = self._load(episode_id)
            plan = episode.get("voicePlan") if isinstance(episode.get("voicePlan"), dict) else {}
            lines = [line for line in plan.get("lines") or [] if isinstance(line, dict)]
            mine = [
                line for line in lines
                if str(line.get("characterId") or "") == character or str(line.get("speaker") or "") == character
            ]
            name = str(mine[0].get("speaker") or character) if mine else character
            member = voice_layer._character_for_speaker(episode, name)
            card = voice_layer.load_card(self.config, character, name) or voice_layer.default_card(
                character, name, engine="doubao-api"
            )
            hint = voice_layer.card_voice_hint(card)
            tone = episode.get("toneSummary") if isinstance(episode.get("toneSummary"), dict) else {}
            world = "，".join(
                part for part in (
                    str(episode.get("novelTitle") or "").strip(),
                    str((episode.get("settings") or {}).get("styleKey") or "").strip(),
                    str(tone.get("label") or "").strip(),
                )
                # styleKey 常是 "realistic" 这类内部代号，对音色设计没意义，只送中文语境。
                if part and any("\u4e00" <= ch <= "\u9fff" for ch in part)
            )
            preset = voice_layer.preset_by_label(card.get("voicePreset")) or voice_layer.detect_voice_preset(
                name,
                card.get("voiceType"),
                " ".join(member.get("tags") or []) if isinstance(member, dict) else "",
                gender=str(
                    card.get("voiceGender")
                    or voice_layer.character_gender(member if isinstance(member, dict) else {}, card)
                    or ""
                ),
            )
            if preset:
                voice_layer.apply_voice_preset(
                    card,
                    preset,
                    overwrite=str((card.get("voiceInference") or {}).get("source") or "") == "ai"
                    and not card.get("voicePreset"),
                )
            if not card.get("voiceVariant"):
                voice_layer.apply_voice_variant(
                    card, voice_layer.voice_variant(character, preset)
                )
            voice_layer.save_card(self.config, character, card)
            hint = voice_layer.voice_design_prompt(card, preset, world)
            if not preset and not voice_layer.card_voice_hint(card):
                # 只有个体差异、没有可描述的音色：不能拿去设计，先补卡。
                raise ValueError("声音卡还没有可用于设计的描述：先补性别/声线，或让模型推断一次")
            chosen = str(sample_text or "").strip()
            if not chosen:
                candidates = [str(line.get("text") or "").strip() for line in mine]
                candidates = [text for text in candidates if text]
                chosen = max(candidates, key=len) if candidates else ""
            if not chosen:
                chosen = "此名太平要术。汝得之，当代天宣化，普救世人。"
            chosen = chosen[:60]
            preset_key = voice_layer.preset_id_of(preset)
            pool_key = voice_layer.pool_key(
                preset_key, str(card.get("voiceGender") or ""), str(card.get("voiceAgeBand") or "")
            )
            major = len(mine) >= int(settings.get("voiceMajorLines") or 8)
            reuse = int(settings.get("voicePoolReuse") or 3)
            # 主要角色独立设计；次要/龙套优先复用群演音色池，避免几千人各生成一把。
            pooled = None if major else voice_layer.assign_pool_voice(self.config, pool_key, character, reuse)
        if pooled:
            ref_value = str(pooled.get("wav") or "")
            with self.lock:
                episode = self._load(episode_id)
                card = voice_layer.load_card(self.config, character, name) or voice_layer.default_card(
                    character, name, engine="doubao-api"
                )
                card["engine"] = "doubao-api"
                card["doubaoVoice"] = ""
                card["refAudio"] = ref_value
                card["voicePool"] = {
                    "key": pool_key,
                    "wav": ref_value,
                    "users": list(pooled.get("users") or [character]),
                }
                voice_layer.save_card(self.config, character, card)
                episode["voicePlan"] = voice_layer.build_plan(episode, self.config)
                voice_layer.qc(episode, self.config)
                episode["voicePlan"]["checks"] = voice_layer.plan_checks(episode)
                self._save(episode)
                payload = self._public(episode)
            return {
                "episode": payload,
                "design": {
                    "characterId": character,
                    "name": name,
                    "wav": ref_value,
                    "seconds": pooled.get("seconds") or 0,
                    "hint": hint,
                    "sampleText": chosen,
                    "shared": True,
                    "pool": {
                        "key": pool_key,
                        "users": list(pooled.get("users") or [character]),
                    },
                },
            }
        from ..seed_audio import SeedAudioClient

        designs_dir = self.config.voices_dir / "refs" / "designs"
        designs_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        out_path = designs_dir / f"{voice_layer._safe_id(character)}-{stamp}.wav"
        SeedAudioClient(self.config).generate(
            text=chosen,
            out_path=out_path,
            voice_hint=hint,
            style_hint=str((preset or {}).get("styleHint") or card.get("defaultEmotion") or "")[:200],
            speech_rate=0,
        )
        voice_layer.normalize_wav(out_path)
        seconds = voice_layer.audio_duration(out_path)
        try:
            ref_value = str(out_path.relative_to(self.config.vault_dir))
        except ValueError:
            ref_value = str(out_path)
        with self.lock:
            episode = self._load(episode_id)
            card = voice_layer.load_card(self.config, character, name) or voice_layer.default_card(
                character, name, engine="doubao-api"
            )
            card["engine"] = "doubao-api"
            previous_speaker = str(card.get("doubaoVoice") or "")
            if previous_speaker:
                card["voiceDesign"] = {"previousSpeaker": previous_speaker}
            card["doubaoVoice"] = ""
            card["refAudio"] = ref_value
            design_meta = {
                "at": now_iso(),
                "wav": ref_value,
                "seconds": round(seconds, 2),
                "hint": clip_text(hint, 300),
                "sampleText": chosen,
                "model": str(settings.get("doubaoAudioModel") or "doubao-seed-audio-1-5-261128"),
            }
            card["voiceDesign"] = {**card.get("voiceDesign", {}), **design_meta}
            if major:
                card["voicePool"] = {}
            else:
                asset = voice_layer.register_pool_voice(
                    self.config, pool_key, ref_value, character, seconds
                )
                card["voicePool"] = {
                    "key": pool_key,
                    "wav": ref_value,
                    "users": list(asset.get("users") or [character]),
                }
            voice_layer.save_card(self.config, character, card)
            episode["voicePlan"] = voice_layer.build_plan(episode, self.config)
            voice_layer.qc(episode, self.config)
            episode["voicePlan"]["checks"] = voice_layer.plan_checks(episode)
            self._save(episode)
            payload = self._public(episode)
        return {
            "episode": payload,
            "design": {
                "characterId": character,
                "name": name,
                "wav": ref_value,
                "seconds": round(seconds, 2),
                "hint": hint,
                "sampleText": chosen,
                "shared": False,
                "pool": card.get("voicePool") or {},
            },
        }

    def voice_apply_preset(self, episode_id: str, character_id: str, preset_id: str) -> dict[str, Any]:
        """把一张音色卡（帝王/武将/少女…）套到某个角色声音卡上。

        只改声线设定（类型/音高/质感/能量/口音/情绪/语速基线），不动性别、年龄、
        已选的 speaker ID 或参考音频；套完要重新「设计音色」才会换掉自建音色的音质。
        """
        character = str(character_id or "").strip()
        if not character:
            raise ValueError("缺少角色")
        preset = voice_layer.preset_by_id(preset_id)
        if not preset:
            raise ValueError("没有这张音色卡")
        with self.lock:
            episode = self._load(episode_id)
            plan = episode.get("voicePlan") if isinstance(episode.get("voicePlan"), dict) else {}
            lines = [line for line in plan.get("lines") or [] if isinstance(line, dict)]
            mine = [
                line for line in lines
                if str(line.get("characterId") or "") == character or str(line.get("speaker") or "") == character
            ]
            name = str(mine[0].get("speaker") or character) if mine else character
            card = voice_layer.load_card(self.config, character, name) or voice_layer.default_card(
                character,
                name,
                engine=str(self.config.load_settings().get("voiceEngine") or voice_layer.DEFAULT_ENGINE),
            )
            applied = voice_layer.apply_voice_preset(card, preset, overwrite=True)
            # 套新卡要重新算个体差异：原型变了解释也不同，旧的「偏低半档」不能留着。
            applied += voice_layer.apply_voice_variant(
                card, voice_layer.voice_variant(character, preset)
            )
            voice_layer.save_card(self.config, character, card)
            episode["voicePlan"] = voice_layer.build_plan(episode, self.config)
            voice_layer.qc(episode, self.config)
            episode["voicePlan"]["checks"] = voice_layer.plan_checks(episode)
            self._save(episode)
            payload = self._public(episode)
        return {
            "episode": payload,
            "card": card,
            "applied": applied,
            "preset": {
                "id": str(preset_id),
                "label": preset["label"],
                "summary": preset.get("summary") or "",
                "baseRate": preset.get("baseRate"),
            },
        }

    def voice_cast_plan(self, episode_id: str) -> dict[str, Any]:
        """给整集每个说话角色分配：「原型 + 个体差异」，主要角色独立、次要进群演池。

        不生成音频、不花钱：只算层级、分配现成池资产、把个体差异写进卡。
        """
        settings = self.config.load_settings()
        major_lines = int(settings.get("voiceMajorLines") or 8)
        reuse = int(settings.get("voicePoolReuse") or 3)
        with self.lock:
            episode = self._load(episode_id)
            plan = episode.get("voicePlan") if isinstance(episode.get("voicePlan"), dict) else {}
            lines = [line for line in plan.get("lines") or [] if isinstance(line, dict)]
            groups: dict[str, dict[str, Any]] = {}
            for line in lines:
                speaker = str(line.get("speaker") or "").strip()
                if not speaker:
                    continue
                character = str(line.get("characterId") or speaker)
                entry = groups.setdefault(
                    character,
                    {"characterId": character, "name": speaker, "count": 0},
                )
                entry["count"] += 1
            rows: list[dict[str, Any]] = []
            for character, info in groups.items():
                name = info["name"]
                count = int(info["count"])
                member = voice_layer._character_for_speaker(episode, name)
                card = voice_layer.load_card(self.config, character, name) or voice_layer.default_card(
                    character,
                    name,
                    engine=str(settings.get("voiceEngine") or voice_layer.DEFAULT_ENGINE),
                )
                gender = voice_layer.character_gender(member, card)
                age_band = voice_layer.character_age_band(member, card)
                preset = voice_layer.preset_by_label(card.get("voicePreset")) or voice_layer.detect_voice_preset(
                    name,
                    card.get("voiceType"),
                    " ".join((member or {}).get("tags") or []),
                    str((member or {}).get("oneLiner") or ""),
                    gender=gender,
                )
                if preset and not card.get("voicePreset"):
                    voice_layer.apply_voice_preset(card, preset, overwrite_fields=set())
                if not card.get("voiceVariant"):
                    voice_layer.apply_voice_variant(card, voice_layer.voice_variant(character, preset))
                pkey = voice_layer.pool_key(
                    voice_layer.preset_id_of(preset), gender, age_band
                )
                major = count >= major_lines
                designed = bool((card.get("voiceDesign") or {}).get("wav"))
                status = "unique"
                if major or designed:
                    status = "unique"
                elif card.get("voicePool", {}).get("wav") and card.get("refAudio") == card["voicePool"]["wav"]:
                    status = "pool"
                else:
                    pooled = voice_layer.assign_pool_voice(self.config, pkey, character, reuse)
                    if pooled:
                        card["engine"] = "doubao-api"
                        card["refAudio"] = str(pooled.get("wav") or "")
                        card["voicePool"] = {
                            "key": pkey,
                            "wav": str(pooled.get("wav") or ""),
                            "users": list(pooled.get("users") or [character]),
                        }
                        status = "pool"
                    else:
                        status = "pool-new"
                card = voice_layer.save_card(self.config, character, card)
                rows.append(
                    {
                        "characterId": character,
                        "name": name,
                        "lines": count,
                        "tier": "主要" if major else "次要",
                        "preset": card.get("voicePreset") or "",
                        "variant": voice_layer.voice_variant_prompt(card),
                        "status": status,
                        "poolUsers": list((card.get("voicePool") or {}).get("users") or []),
                        "card": card,
                    }
                )
            episode["voicePlan"] = voice_layer.build_plan(episode, self.config)
            voice_layer.qc(episode, self.config)
            episode["voicePlan"]["checks"] = voice_layer.plan_checks(episode)
            self._save(episode)
            payload = self._public(episode)
        summary = {
            "total": len(rows),
            "major": sum(1 for row in rows if row["tier"] == "主要"),
            "pool": sum(1 for row in rows if row["status"] == "pool"),
            "poolNew": sum(1 for row in rows if row["status"] == "pool-new"),
            "unique": sum(1 for row in rows if row["status"] == "unique"),
            "majorLines": major_lines,
            "poolReuse": reuse,
        }
        return {"episode": payload, "rows": rows, "summary": summary}

    def _auto_casting(self, episode_id: str, settings: dict[str, Any]) -> dict[str, Any]:
        """开写计划前先把「没有性别的角色」交给文本模型推断一次。

        内化进流程：不需要人手动点。已经推断过的角色有卡/有性别，会直接跳过；
        推断失败不阻塞计划生成，只把原因挂到 warnings 上。
        """
        if not bool(settings.get("autoVoiceCasting", True)):
            return {"inferred": [], "error": ""}
        # 没有文本模型 Key 时静默跳过：不要为了推断去发一个注定失败的请求。
        try:
            provider = str(settings.get("text_provider") or "deepseek")
            has_key = (
                bool(self.config.api_key()[0]) if provider == "ark" else bool(self.config.deepseek_api_key()[0])
            )
        except Exception:  # noqa: BLE001
            has_key = False
        if not has_key:
            return {"inferred": [], "error": ""}
        try:
            result = self.voice_infer(episode_id, rebuild=False)
            return {"inferred": result.get("inferred") or [], "error": ""}
        except Exception as exc:  # noqa: BLE001 - 推断失败不能连累计划
            return {"inferred": [], "error": clip_text(str(exc), 300)}

    def voice_synthesize(
        self,
        episode_id: str,
        *,
        engine: str = "",
        only_missing: bool = True,
    ) -> dict[str, Any]:
        """Start the dubbing pass in the background and return its progress牌."""
        with self.lock:
            job = self._voice_jobs.get(episode_id)
            if job and job.get("status") == "running":
                return dict(job)
            episode = self._load(episode_id)
            plan = episode.get("voicePlan") if isinstance(episode.get("voicePlan"), dict) else {}
            if not plan.get("lines"):
                episode["voicePlan"] = voice_layer.build_plan(episode, self.config)
                voice_layer.qc(episode, self.config)
                self._save(episode)
                raise ValueError("还没有声音计划：先「生成计划」→「重排语速」→「确认定稿」，再整集配音")
            if not plan.get("locked"):
                raise ValueError("声音计划还没定稿：到「定稿」页确认后再整集配音（单句试配不受限制）")
            total = len([line for line in plan.get("lines") or [] if isinstance(line, dict)])
            job = {
                "status": "running",
                "done": 0,
                "total": total,
                "engine": engine or str((self.config.load_settings().get("voiceEngine") or "")),
                "started": now_iso(),
                "startedTs": time.time(),
                "updated": now_iso(),
                "error": "",
                "stop": False,
                "stopped": False,
                "lineId": "",
                "speaker": "",
            }
            self._voice_jobs[episode_id] = job
        threading.Thread(
            target=self._voice_run,
            args=(episode_id, engine, only_missing),
            daemon=True,
            name=f"voice-{episode_id}",
        ).start()
        return dict(job)

    def voice_stop(self, episode_id: str) -> dict[str, Any]:
        """「跑完这一句就停」：不再开新句，正在合成的那句照常收尾。"""
        with self.lock:
            job = self._voice_jobs.get(episode_id)
            if not job or job.get("status") != "running":
                return dict(job or {"status": "idle"})
            job["stop"] = True
            job["updated"] = now_iso()
            return dict(job)

    def _voice_run(self, episode_id: str, engine: str, only_missing: bool) -> None:
        job = self._voice_jobs.setdefault(episode_id, {})

        def progress(info: dict[str, Any]) -> None:
            for key in ("done", "total"):
                if key in info:
                    job[key] = info[key]
            job["lineId"] = info.get("lineId") or ""
            job["speaker"] = info.get("speaker") or ""
            job["updated"] = now_iso()

        def should_stop() -> bool:
            return bool(job.get("stop"))

        try:
            episode = self._load(episode_id)
            selected = voice_layer.get_engine(self.config, engine) if engine else None
            plan = voice_layer.synthesize_plan(
                episode,
                self.config,
                engine=selected,
                only_missing=only_missing,
                progress=progress,
                should_stop=should_stop,
            )
            with self.lock:
                episode["voicePlan"] = plan
                voice_layer.qc(episode, self.config)
                self._save(episode)
            stopped = bool(plan.get("stopped"))
            job["stopped"] = stopped
            job["status"] = "stopped" if stopped else "done"
            job["summary"] = voice_layer.plan_summary(episode)
            job["warnings"] = list(episode.get("voiceTimingWarnings") or [])[:8]
        except Exception as exc:  # noqa: BLE001 - surface it in the job, not as a crash
            job["status"] = "failed"
            job["error"] = str(exc)[:600]
        finally:
            job["finished"] = now_iso()
            job["updated"] = now_iso()

    def voice_status(self, episode_id: str) -> dict[str, Any]:
        job = self._voice_jobs.get(episode_id) or {"status": "idle", "done": 0, "total": 0}
        payload = dict(job)
        episode = self._load(episode_id)
        payload["plan"] = voice_layer.plan_summary(episode)
        payload["qc"] = episode.get("voiceQc") or {}
        payload["checks"] = voice_layer.plan_checks(episode)
        payload["fit"] = {
            key: (episode.get("voiceFit") or {}).get(key)
            for key in ("overflow", "speedMax", "updated")
        }
        return payload

    def separate_stems(
        self,
        episode_id: str,
        *,
        scene_ids: list[str] | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """Split each finished shot's audio into speaker / sfx / bgm stems.

        The speaker stem is what makes ``tts_post_keep_bed`` possible: keep the
        room, footsteps and score, replace only the dialogue.

        Network calls run **outside** ``self.lock`` (每个镜头 30–60 秒), and stems
        are stored vault-relative, so the ready check resolves them against the
        vault root rather than the episode folder.
        """
        episode = self._load(episode_id)
        media = self._media_dir(episode_id)
        stems_dir = media / "stems"
        work_dir = stems_dir / "_work"
        stems_dir.mkdir(parents=True, exist_ok=True)
        work_dir.mkdir(parents=True, exist_ok=True)
        selected = set(scene_ids or [])
        done = 0
        skipped = 0
        failed: list[str] = []
        touched: dict[str, dict[str, Any]] = {}
        for scene in episode.get("scenes") or []:
            if not isinstance(scene, dict) or scene.get("trashed"):
                continue
            if selected and str(scene.get("id")) not in selected:
                continue
            clip_name = str(scene.get("videoFile") or "").strip()
            if not clip_name:
                continue
            scene_id = str(scene.get("id") or "")
            stems = scene.get("stems") if isinstance(scene.get("stems"), dict) else {}
            ready = (
                bool(stems.get("sfx"))
                and bool(stems.get("bgm"))
                and (self.config.vault_dir / str(stems["sfx"])).is_file()
                and (self.config.vault_dir / str(stems["bgm"])).is_file()
            )
            if ready and not force:
                skipped += 1
                continue
            clip = media / clip_name
            if not clip.is_file():
                failed.append(f"{scene_id}: 片段文件缺失")
                continue
            try:
                source = extract_audio(clip, work_dir / f"{scene_id}.wav")
                result = self.seed_audio.separate(source, stems_dir, prefix=f"{scene_id}_")
            except Exception as exc:  # noqa: BLE001 - one shot must not kill the batch
                failed.append(f"{scene_id}: {str(exc)[:160]}")
                continue
            stored: dict[str, Any] = {}
            for kind, path in (result.get("stems") or {}).items():
                try:
                    stored[kind] = str(path.relative_to(self.config.vault_dir))
                except ValueError:
                    stored[kind] = str(path)
            stored["updated"] = now_iso()
            touched[scene_id] = stored
            scene["stems"] = stored
            self.costs.record(
                "audio",
                provider="seed-audio",
                model="doubao-seed-audio-1-5-261128",
                units=1,
                episode_id=episode_id,
                scene_id=scene_id,
                label="分轨",
            )
            done += 1
        if touched:
            with self.lock:
                current = self._load(episode_id)
                for scene in current.get("scenes") or []:
                    if isinstance(scene, dict) and str(scene.get("id")) in touched:
                        scene["stems"] = touched[str(scene.get("id"))]
                self._save(current)
        with self.lock:
            fresh = self._load(episode_id)
        return {
            "episode": self._public(fresh),
            "separated": done,
            "skipped": skipped,
            "failed": failed[:12],
        }

    def voice_audio(self, episode_id: str, line_id: str, *, take_id: str = "", raw: bool = False) -> Path | None:
        """The WAV a line currently uses (fitted copy first), for preview.

        ``take_id`` picks one specific take (A/B without changing what the mix
        uses); ``raw=True`` returns the take before the atempo fit.
        """
        episode = self._load(episode_id)
        plan = episode.get("voicePlan") if isinstance(episode.get("voicePlan"), dict) else {}
        line = next(
            (item for item in plan.get("lines") or [] if isinstance(item, dict) and str(item.get("id")) == line_id),
            None,
        )
        if not line:
            return None
        path: Path | None
        if take_id:
            take = next(
                (
                    item for item in line.get("takes") or []
                    if isinstance(item, dict) and str(item.get("id")) == str(take_id)
                ),
                None,
            )
            value = str((take or {}).get("wav") or "")
            candidate = Path(value)
            if not candidate.is_absolute():
                candidate = self.config.vault_dir / candidate
            path = candidate if value and candidate.is_file() else None
        elif raw:
            value = str(line.get("wav") or "")
            candidate = Path(value)
            if not candidate.is_absolute():
                candidate = self.config.vault_dir / candidate
            path = candidate if value and candidate.is_file() else None
        else:
            path = voice_layer.line_wav(line, self.config)
        if path is None:
            return None
        try:
            path.resolve().relative_to(self.config.vault_dir.resolve())
        except ValueError:
            return None
        return path

    def voice_preview_line(self, episode_id: str, line_id: str, *, split: bool = False) -> dict[str, Any]:
        """只合成这一句，用来试听音色；不跑整集，也不改别的句子。

        ``split=True`` 是单句精修：按台词分段分别合成再按倍率拼接，只影响
        这一句。整集配音永远不启用分段合成，避免请求数失控。
        """
        with self.lock:
            episode = self._load(episode_id)
            plan = episode.get("voicePlan") if isinstance(episode.get("voicePlan"), dict) else None
            if not plan or not plan.get("lines"):
                episode["voicePlan"] = voice_layer.build_plan(episode, self.config)
                plan = episode["voicePlan"]
            line = next(
                (
                    item
                    for item in plan.get("lines") or []
                    if isinstance(item, dict) and str(item.get("id")) == str(line_id)
                ),
                None,
            )
            if not line:
                raise KeyError("这句台词不在声音计划里")
            engine_name = str(line.get("engine") or self.config.load_settings().get("voiceEngine") or "")
        selected_engine = voice_layer.get_engine(self.config, engine_name) if engine_name else None
        plan = voice_layer.synthesize_plan(
            episode,
            self.config,
            engine=selected_engine,
            only_missing=False,
            line_ids=[str(line_id)],
            split_line_ids=[str(line_id)] if split else None,
        )
        with self.lock:
            fresh = self._load(episode_id)
            fresh["voicePlan"] = plan
            # 试配完就要刷新 QC：否则面板还挂着上一版时长/超镜头数。
            voice_layer.qc(fresh, self.config)
            self._save(fresh)
            public = self._public(fresh)
        return {
            "episode": public,
            "lineId": str(line_id),
            "audioUrl": f"/api/episodes/{episode_id}/voice/audio?line={line_id}",
        }

    def voice_fit(self, episode_id: str) -> dict[str, Any]:
        """Re-run the picture-fit pass (cheap: ffprobe + atempo only)."""
        with self.lock:
            episode = self._load(episode_id)
            fit = voice_layer.fit_plan(episode, self.config)
            warnings = voice_layer.apply_timing(episode, self.config)
            report = voice_layer.qc(episode, self.config)
            self._save(episode)
            return {
                "episode": self._public(episode),
                "fit": fit,
                "qc": report,
                "warnings": warnings,
            }

    def voice_mode(self, episode_id: str, mode: str) -> dict[str, Any]:
        """Choose what compose does with sound: keep the clip's audio or the TTS track."""
        value = str(mode or "").strip().lower()
        if value not in {"native", "tts_post", "tts_post_keep_bed"}:
            raise ValueError("audioMode 只能是 native / tts_post / tts_post_keep_bed")
        with self.lock:
            episode = self._load(episode_id)
            settings = episode.get("settings") if isinstance(episode.get("settings"), dict) else {}
            settings["audioMode"] = value
            episode["settings"] = settings
            self._save(episode)
            return self._public(episode)

    def _music_path(self, episode: dict[str, Any]) -> Path | None:
        """Resolve an optional background-music file inside the vault.

        Music is intentionally a local asset, not an upload through the
        browser: the episode JSON stores a vault-relative path and compose
        validates it stays under the vault root.
        """
        value = str(episode.get("musicFile") or "").strip()
        if not value:
            return None
        root = self.config.vault_dir.resolve()
        candidate = (root / value).resolve()
        if candidate != root and root not in candidate.parents:
            raise ValueError("BGM 路径必须位于 vault 内")
        if not candidate.is_file():
            raise ValueError(f"BGM 文件不存在：{value}")
        return candidate

    def _beat_for_scene(self, episode: dict[str, Any], scene: dict[str, Any]) -> dict[str, Any] | None:
        scene_id = str(scene.get("id") or "")
        if not scene_id:
            return None
        for beat in episode.get("beats") or []:
            if not isinstance(beat, dict):
                continue
            if scene_id in [str(item) for item in (beat.get("sceneIds") or [])]:
                return beat
        return None

    def list_graphic_blocks(self, episode_id: str, scene_id: str) -> dict[str, Any]:
        """列出这一镜所属节拍里所有可程序制图的块，供界面上挑。

        一拍里经常同时有「面板 + 通告 + 报纸」，不能默认只给第一块。
        """
        with self.lock:
            episode = self._load(episode_id)
            scene = next((item for item in episode.get("scenes", []) if item.get("id") == scene_id), None)
            if not scene:
                raise ValueError("镜头不存在")
            beat = self._beat_for_scene(episode, scene)
            if not beat:
                raise ValueError("这一镜没有归属节拍，找不到原文")
            sentences = _beat_sentences(episode, beat)
            if not sentences:
                raise ValueError("这一拍没有可用的原文句子")
            texts = [str(item.get("text") or "") for item in sentences]
            blocks = graphic_layer.detect(texts)
            current = scene.get("graphicLayer") if isinstance(scene.get("graphicLayer"), dict) else {}
            return {
                "sceneId": scene_id,
                "beatIndex": beat.get("index"),
                "current": current.get("blockIndex"),
                "blocks": [
                    {
                        "index": index,
                        "type": block["type"],
                        "range": [sentences[block["start"]].get("index"), sentences[block["end"]].get("index")],
                        "confidence": block.get("confidence"),
                        "signals": block.get("signals") or [],
                        "preview": self._graphic_preview(graphic_layer.build_graphic(block, texts)),
                    }
                    for index, block in enumerate(blocks)
                ],
            }

    @staticmethod
    def _graphic_preview(spec: dict[str, Any]) -> str:
        kind = str(spec.get("kind") or "panel")
        if kind == "panel":
            title = str((spec.get("title") or ("", ""))[1] or "")
            rows = len(spec.get("identity") or []) + len(spec.get("stats") or []) + (1 if spec.get("rank", ("",))[0] else 0)
            return f"{title or '未命名'} · {rows} 组字段"
        if kind == "notice":
            body = str(spec.get("body") or "")
            return f"{spec.get('headline') or '通告'}：{body[:46]}{'…' if len(body) > 46 else ''}"
        heads = spec.get("headlines") or []
        return f"{len(heads)} 条头条：{heads[0][:32] if heads else '（空）'}"

    def attach_graphic_layer(
        self,
        episode_id: str,
        scene_id: str,
        *,
        block_index: int | None = None,
        x: float | None = None,
        y: float | None = None,
        width: float | None = None,
        mode: str | None = None,
        from_seconds: float | None = None,
        to_seconds: float | None = None,
    ) -> dict[str, Any]:
        """给这一镜挂一个程序绘制的图形层（面板/通告/报纸）。

        只读原文、只调本地渲染，不产生生图费用。图层存进图片库，scene 上记的是
        相对摆位，合成分辨率变了也不会跑位。
        """
        with self.lock:
            episode = self._load(episode_id)
            scene = next((item for item in episode.get("scenes", []) if item.get("id") == scene_id), None)
            if not scene:
                raise ValueError("镜头不存在")
            beat = self._beat_for_scene(episode, scene)
            if not beat:
                raise ValueError("这一镜没有归属节拍，找不到原文")
            sentences = _beat_sentences(episode, beat)
            if not sentences:
                raise ValueError("这一拍没有可用的原文句子")
            texts = [str(item.get("text") or "") for item in sentences]
            blocks = graphic_layer.detect(texts)
            if not blocks:
                raise ValueError("这一拍的原文里没有可程序制图的内容（字段块/公文/头条）")

            # 选块：显式指定优先；否则按镜头在节拍里的序位取
            order = [str(item) for item in (beat.get("sceneIds") or [])]
            position = order.index(scene_id) if scene_id in order else 0
            if block_index is not None and 0 <= int(block_index) < len(blocks):
                chosen = int(block_index)
            else:
                chosen = min(position, len(blocks) - 1)
            block = blocks[chosen]
            spec = graphic_layer.build_graphic(block, texts)
            kind = str(spec.get("kind") or "panel")
            renderer = graphic_layer.RENDERERS.get(kind, graphic_layer.render_panel)
            image = renderer(spec, style_key=self._GRAPHIC_STYLE.get(kind, "cold_hud"))

            buffer = BytesIO()
            image.save(buffer, format="PNG")
            asset = self.library.add_image_bytes(
                buffer.getvalue(),
                title=f"图形层 · {kind} · {scene.get('title') or scene_id}",
                source="generated",
                model="darkroom.graphic",
                categories={"用途": ["分镜图层"]},
                tags=["graphic", kind, str(episode.get("id") or "")],
                provider_meta={"kind": "graphic_layer", "graphicType": kind, "sceneId": scene_id},
            )

            defaults = dict(self._GRAPHIC_PLACEMENT.get(kind) or {"x": 0.02, "y": 0.12, "width": 0.5, "mode": "alpha"})
            layer = {
                "imageId": asset["id"],
                "type": kind,
                "blockIndex": chosen,
                "range": [sentences[block["start"]].get("index"), sentences[block["end"]].get("index")],
                "confidence": block.get("confidence"),
                "x": float(defaults["x"] if x is None else x),
                "y": float(defaults["y"] if y is None else y),
                "width": float(defaults["width"] if width is None else width),
                "mode": str(mode or defaults["mode"]),
                "from": float(0.0 if from_seconds is None else from_seconds),
                "to": None if to_seconds is None else float(to_seconds),
                "fade": 0.2,
                "created": now_iso(),
            }
            scene["graphicLayer"] = layer
            episode["updated"] = now_iso()
            self._save(episode)
            return self._public(episode)

    def detach_graphic_layer(self, episode_id: str, scene_id: str) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            scene = next((item for item in episode.get("scenes", []) if item.get("id") == scene_id), None)
            if not scene:
                raise ValueError("镜头不存在")
            scene.pop("graphicLayer", None)
            episode["updated"] = now_iso()
            self._save(episode)
            return self._public(episode)

    def _overlay_graphic(self, scene: dict[str, Any], path: Path, media_dir: Path) -> Path:
        """合成前把图形层叠进这一镜；任何一步失败都退回原片，不能让整集合不出来。"""
        layer = scene.get("graphicLayer")
        if not isinstance(layer, dict) or not layer.get("imageId"):
            return path
        image = self.library.get_image(str(layer["imageId"]))
        if not image:
            LOGGER.warning("图形层图片不存在，跳过：%s", layer.get("imageId"))
            return path
        layer_path = self.config.images_dir / image.file
        if not layer_path.exists():
            LOGGER.warning("图形层文件缺失，跳过：%s", layer_path.name)
            return path
        target = media_dir / f"graphic-{scene.get('id')}.mp4"
        try:
            composite_layer.overlay_layer_on_video(path, layer_path, layer, out_path=target)
            return target
        except Exception as exc:  # 叠层不该拖垮合成
            LOGGER.warning("图形层叠加失败，用原片：%s", exc)
            return path

    def set_scene_window(
        self, episode_id: str, scene_id: str, *, start: Any = None, end: Any = None
    ) -> dict[str, Any]:
        """设置或清除一镜的剪辑窗口（``scene.useWindow``）。

        生成时长和剪辑时长是两件事：模型给 4–15 秒素材，成片里可能只播
        0.4–2.5 秒。``start`` / ``end`` 都传空 = 清除窗口、整段播放。
        这里只查最基本的合法性；越界会在合成与配音计时时夹到素材实际长度内
        （素材到底几秒，要生成完才知道）。
        """
        with self.lock:
            episode = self._load(episode_id)
            scene = next(
                (
                    item
                    for item in episode.get("scenes") or []
                    if isinstance(item, dict) and str(item.get("id")) == str(scene_id)
                ),
                None,
            )
            if scene is None:
                raise ValueError("分镜不存在")
            if start is None and end is None:
                scene.pop("useWindow", None)
                scene.pop("useWindowSource", None)
            else:
                window = timing_layer.normalize_use_window({"start": start, "end": end})
                if window is None:
                    raise ValueError("剪辑窗口无效：需要 0 ≤ start < end，且不短于 0.2 秒")
                scene["useWindow"] = window
                scene["useWindowSource"] = "manual"
            self._save(episode)
            return self._public(episode)

    def compose(
        self,
        episode_id: str,
        *,
        only_ready: bool = False,
        subtitles: bool | None = None,
    ) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            scenes = [
                scene for scene in episode.get("scenes", [])
                if scene.get("selected", True) and not scene.get("trashed")
            ]
            if not scenes:
                raise ValueError("没有选中分镜")
            if only_ready:
                scenes = [
                    scene for scene in scenes
                    if scene.get("status") == "succeeded"
                    and keyframe_chain.scene_has_clip(scene)
                ]
                if not scenes:
                    raise ValueError("没有已经生成完成的分镜可合成")
            else:
                for scene in scenes:
                    if scene.get("status") != "succeeded" or not keyframe_chain.scene_has_clip(scene):
                        raise ValueError("还有分镜没有生成完成，不能合成")
            ffmpeg = shutil.which("ffmpeg")
            if not ffmpeg:
                raise ValueError("没有找到 ffmpeg，请先安装并加入 PATH")
            settings = episode.get("settings") if isinstance(episode.get("settings"), dict) else {}
            audio_mode = str(settings.get("audioMode") or "native").strip().lower()
            voice_track_path = None
            sfx_bed_path = None
            bgm_bed_path = None
            try:
                sfx_gain = max(-30.0, min(12.0, float(episode.get("sfxGainDb", 0))))
            except (TypeError, ValueError):
                sfx_gain = 0.0
            if audio_mode in {"tts_post", "tts_post_keep_bed"}:
                voice_track_path = voice_layer.build_episode_voice_track(episode, self.config, scenes=scenes)
                if voice_track_path is None:
                    raise ValueError("tts_post 模式还没有可用的配音；先在「配音」里生成全部台词")
            if audio_mode == "tts_post_keep_bed":
                # 保留每一镜拆出来的环境声/音乐，只换对白。
                sfx_bed_path = voice_layer.build_scene_bed(
                    episode, self.config, scenes, kind="sfx", gain_db=sfx_gain
                )
                bgm_bed_path = voice_layer.build_scene_bed(
                    episode, self.config, scenes, kind="bgm",
                    gain_db=max(-40.0, min(0.0, float(episode.get("bedMusicGainDb", -10)))),
                )
                if not sfx_bed_path or not bgm_bed_path:
                    raise ValueError("还有镜头没有分轨；先在配音面板里点「分轨」")
            ratio = str(episode.get("ratio") or "16:9")
            resolution = str(episode.get("videoResolution") or "720p").lower()
            if resolution == "1080p":
                width, height = (1080, 1920) if ratio == "9:16" else (1920, 1080)
            elif resolution == "480p":
                width, height = (480, 854) if ratio == "9:16" else (854, 480)
            else:
                width, height = (720, 1280) if ratio == "9:16" else (1280, 720)
            media_dir = self._media_dir(episode_id)
            lut_path = self.style_bible.lut_path(episode_id)
            lut_enabled = bool(self.style_bible.load(episode_id).get("lutEnabled", True))
            lut_arg = ""
            if lut_path and lut_enabled:
                lut_arg = f",lut3d=file={self.style_bible.ffmpeg_path(lut_path)}:interp=trilinear"
            inputs: list[str] = []
            filters: list[str] = []
            probe: list[tuple[Path, bool, float]] = []
            # 每一镜的剪辑窗口：生成 4–15 秒，成片里可能只播其中 0.4–2.5 秒。
            # 没有 useWindow 时窗口为 None，行为和以前一样（整段都播）。
            windows: list[dict[str, float] | None] = []
            # 一镜多段：把每段当成一个独立片段，按帧距/useWindow 剪窗后拼进成片；
            # 没分段的镜头仍是一条视频。clip_specs 之后所有下标都以片段为准。
            clip_specs: list[dict[str, Any]] = []
            for scene in scenes:
                segment_items = [
                    item for item in (scene.get("segments") or []) if isinstance(item, dict)
                ]
                if segment_items and all(str(item.get("videoFile") or "").strip() for item in segment_items):
                    for segment in segment_items:
                        clip_specs.append(
                            {"scene": scene, "segment": segment, "file": str(segment["videoFile"])}
                        )
                else:
                    clip_specs.append(
                        {"scene": scene, "segment": None, "file": str(scene.get("videoFile") or "")}
                    )
            clip_count = len(clip_specs)
            for index, spec in enumerate(clip_specs):
                scene = spec["scene"]
                segment = spec["segment"]
                path = media_dir / str(spec["file"])
                if not path.exists():
                    if segment is not None:
                        raise ValueError(
                            f"分段文件缺失：{path.name}（{segment.get('segmentId') or ''}）"
                        )
                    raise ValueError(f"分镜文件缺失：{path.name}")
                if segment is None:
                    # 程序图形层（面板/通告/报纸）：先烘进这一镜，再进总图
                    path = self._overlay_graphic(scene, path, media_dir)
                has_audio, raw_duration = self._probe_media(path)
                if raw_duration <= 0:
                    raw_duration = float(
                        (segment or {}).get("duration") or scene.get("duration") or 5
                    )
                if segment is not None:
                    window = keyframe_chain.segment_window(
                        segment, raw_duration, keyframes=keyframe_chain.keyframe_map(scene)
                    )
                else:
                    window = timing_layer.normalize_use_window(scene.get("useWindow"), raw_duration)
                windows.append(window)
                duration = (
                    round(window["end"] - window["start"], 3) if window else raw_duration
                )
                probe.append((path, has_audio, duration))
                inputs.extend(["-i", str(path)])
                trim_video = ""
                if window:
                    trim_video = (
                        f"trim=start={window['start']:.3f}:end={window['end']:.3f},"
                        "setpts=PTS-STARTPTS,"
                    )
                filters.append(
                    f"[{index}:v]{trim_video}scale={width}:{height}:force_original_aspect_ratio=decrease,"
                    f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=24"
                    f"{lut_arg}[v{index}]"
                )
            any_audio = any(item[1] for item in probe)
            total_duration = sum(item[2] for item in probe)
            music_path = self._music_path(episode)
            voice_index = clip_count if voice_track_path else -1
            if voice_track_path:
                inputs.extend(["-i", str(voice_track_path)])
            sfx_index = -1
            bgm_bed_index = -1
            if sfx_bed_path:
                sfx_index = clip_count + (1 if voice_track_path else 0)
                inputs.extend(["-i", str(sfx_bed_path)])
            if bgm_bed_path:
                bgm_bed_index = (sfx_index if sfx_index >= 0 else clip_count) + 1
                inputs.extend(["-i", str(bgm_bed_path)])
            music_index = clip_count + (1 if voice_track_path else 0) + (1 if sfx_bed_path else 0) + (1 if bgm_bed_path else 0)
            if music_path:
                inputs.extend(["-stream_loop", "-1", "-i", str(music_path)])
            try:
                music_gain = float(episode.get("musicGainDb", -18))
            except (TypeError, ValueError):
                music_gain = -18.0
            music_gain = max(-40.0, min(0.0, music_gain))
            music_ducking = bool(episode.get("musicDucking", True))
            if voice_track_path and sfx_bed_path and bgm_bed_path:
                concat_inputs = "".join(f"[v{index}]" for index in range(clip_count))
                filters.append(f"{concat_inputs}concat=n={clip_count}:v=1:a=0[outv]")
                filters.append(
                    f"[{voice_index}:a]aresample=48000,"
                    f"aformat=sample_fmts=fltp:channel_layouts=stereo[voice]"
                )
                filters.append(
                    f"[{sfx_index}:a]aresample=48000,"
                    f"aformat=sample_fmts=fltp:channel_layouts=stereo[sfx]"
                )
                filters.append(
                    f"[{bgm_bed_index}:a]aresample=48000,"
                    f"aformat=sample_fmts=fltp:channel_layouts=stereo[bgmbed]"
                )
                filters.append("[voice]asplit=2[voicea][voicesc]")
                filters.append(
                    "[bgmbed][voicesc]sidechaincompress=threshold=0.01:ratio=8:attack=20:release=500[bgmduck]"
                )
                filters.append(
                    "[voicea][sfx][bgmduck]amix=inputs=3:duration=first:dropout_transition=0:normalize=0[premix]"
                )
                filters.append(f"[premix]volume=1.2dB,{MIX_MASTER_CHAIN},aresample=48000[aout]")
                map_args = ["-map", "[outv]", "-map", "[aout]", "-c:a", "aac", "-b:a", "192k"]
            elif voice_track_path:
                concat_inputs = "".join(f"[v{index}]" for index in range(clip_count))
                filters.append(f"{concat_inputs}concat=n={clip_count}:v=1:a=0[outv]")
                # 对白轨已经在 voice.build_episode_voice_track 里做过「高通 + 压缩 + 限幅 +
                # 静态响度归一」，这里只做格式对齐，避免二次动态处理吃掉 BGM ducking。
                filters.append(
                    f"[{voice_index}:a]aresample=48000,"
                    f"aformat=sample_fmts=fltp:channel_layouts=stereo[voice]"
                )
                if music_path:
                    filters.append(
                        f"[{music_index}:a]atrim=duration={total_duration:.3f},asetpts=PTS-STARTPTS,"
                        f"aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                        f"volume={music_gain:g}dB[bgm]"
                    )
                    if music_ducking:
                        filters.append("[voice]asplit=2[voicea][voicesc]")
                        filters.append(
                            "[bgm][voicesc]sidechaincompress=threshold=0.01:ratio=8:attack=20:release=500[bgmduck]"
                        )
                        filters.append(
                            "[voicea][bgmduck]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[premix]"
                        )
                    else:
                        filters.append(
                            "[voice][bgm]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[premix]"
                        )
                    filters.append(f"[premix]{MIX_MASTER_CHAIN},aresample=48000[aout]")
                    map_args = ["-map", "[outv]", "-map", "[aout]", "-c:a", "aac", "-b:a", "192k"]
                else:
                    filters.append(f"[voice]{MIX_MASTER_CHAIN},aresample=48000[aout]")
                    map_args = ["-map", "[outv]", "-map", "[aout]", "-c:a", "aac", "-b:a", "192k"]
            elif any_audio:
                for index, (_, has_audio, duration) in enumerate(probe):
                    window = windows[index] if index < len(windows) else None
                    trim_audio = ""
                    if window:
                        trim_audio = (
                            f"atrim=start={window['start']:.3f}:end={window['end']:.3f},"
                            "asetpts=PTS-STARTPTS,"
                        )
                    if has_audio:
                        filters.append(
                            f"[{index}:a]{trim_audio}aresample=48000,"
                            "aformat=sample_fmts=fltp:channel_layouts=stereo[a"
                            f"{index}]"
                        )
                    else:
                        filters.append(
                            f"anullsrc=channel_layout=stereo:sample_rate=48000,"
                            f"atrim=duration={duration:.3f},asetpts=PTS-STARTPTS[a{index}]"
                        )
                concat_inputs = "".join(
                    f"[v{index}][a{index}]" for index in range(clip_count)
                )
                filters.append(f"{concat_inputs}concat=n={clip_count}:v=1:a=1[outv][outa]")
                if music_path:
                    filters.append(
                        f"[{music_index}:a]atrim=duration={total_duration:.3f},asetpts=PTS-STARTPTS,"
                        f"aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                        f"volume={music_gain:g}dB[bgm]"
                    )
                    if music_ducking:
                        filters.append("[outa]asplit=2[voice][sc]")
                        filters.append(
                            "[bgm][sc]sidechaincompress=threshold=0.01:ratio=8:attack=20:release=500[bgmduck]"
                        )
                        filters.append(
                            "[voice][bgmduck]amix=inputs=2:duration=first:dropout_transition=0[finala]"
                        )
                    else:
                        filters.append(
                            "[outa][bgm]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[finala]"
                        )
                    map_args = ["-map", "[outv]", "-map", "[finala]", "-c:a", "aac", "-b:a", "192k"]
                else:
                    map_args = ["-map", "[outv]", "-map", "[outa]", "-c:a", "aac", "-b:a", "192k"]
            else:
                concat_inputs = "".join(f"[v{index}]" for index in range(clip_count))
                filters.append(f"{concat_inputs}concat=n={clip_count}:v=1:a=0[outv]")
                if music_path:
                    filters.append(
                        f"[{music_index}:a]atrim=duration={total_duration:.3f},asetpts=PTS-STARTPTS,"
                        f"aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                        f"volume={music_gain:g}dB[bgm]"
                    )
                    map_args = ["-map", "[outv]", "-map", "[bgm]", "-c:a", "aac", "-b:a", "192k"]
                else:
                    map_args = ["-map", "[outv]", "-an"]
            output = media_dir / "final.mp4"
            temp = media_dir / ".final.tmp.mp4"
            command = [
                ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                *inputs,
                "-filter_complex",
                ";".join(filters),
                *map_args,
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "20",
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                str(temp),
            ]
            try:
                result = subprocess.run(
                    command,
                    capture_output=True,
                    text=True,
                    timeout=900,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except subprocess.TimeoutExpired as exc:
                raise ValueError("ffmpeg 合成超时") from exc
            if result.returncode != 0 or not temp.exists():
                raise ValueError(f"ffmpeg 合成失败：{clip_text(result.stderr or '未知错误', 500)}")
            want_subtitles = bool(episode.get("subtitles", True)) if subtitles is None else bool(subtitles)
            subtitle_text = build_subtitles(episode, scenes, self.config) if want_subtitles else ""
            episode["subtitles"] = want_subtitles
            episode["subtitleError"] = ""
            subtitled = False
            if subtitle_text:
                srt_path = media_dir / "subtitles.srt"
                srt_path.write_text(subtitle_text, encoding="utf-8-sig")
                if output.exists():
                    output.unlink()
                style = (
                    "subtitles=subtitles.srt:force_style='"
                    f"FontName={SUBTITLE_FONT},FontSize=22,"
                    "PrimaryColour=&H00FFFFFF,OutlineColour=&H80000000,"
                    "BackColour=&H80000000,Outline=2,Shadow=0,MarginV=36,Alignment=2'"
                )
                burn = [
                    ffmpeg,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-i",
                    str(temp),
                    "-vf",
                    style,
                    "-c:v",
                    "libx264",
                    "-preset",
                    "veryfast",
                    "-crf",
                    "20",
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "192k",
                    "-movflags",
                    "+faststart",
                    str(output),
                ]
                burned = None
                try:
                    burned = subprocess.run(
                        burn,
                        cwd=str(media_dir),
                        capture_output=True,
                        text=True,
                        timeout=900,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                except subprocess.TimeoutExpired:
                    burned = None
                if burned is not None and burned.returncode == 0 and output.exists():
                    subtitled = True
                    try:
                        temp.unlink()
                    except OSError:
                        pass
                else:
                    episode["subtitleError"] = clip_text(
                        (burned.stderr if burned is not None else "") or "字幕烧录超时",
                        300,
                    )
            if not subtitled:
                os.replace(temp, output)
            episode["subtitled"] = subtitled
            episode["finalVideoFile"] = "final.mp4"
            episode["finalDuration"] = round(total_duration, 2)
            episode["finalHasAudio"] = bool(any_audio or music_path or voice_track_path)
            episode["status"] = "composed"
            self._save(episode)
            return self._public(episode)

    def restyle_impact(self, episode_id: str, style_key: str) -> dict[str, Any]:
        """切画风之前先算账：哪些资产能留、哪些要重做、大概多少量。只读不写。"""
        with self.lock:
            episode = self._load(episode_id)
        current = _episode_style_key(episode)
        target = normalize_style_key(style_key or current)
        counts = visual_asset_counts(episode)
        levels = [
            {
                "key": "text",
                "label": "节拍 / 导演计划 / 镜头提示词",
                "count": counts["beats"],
                "reusable": True,
                "note": "纯文本，重排一次就换过来，不花钱",
            },
            {
                "key": "cast",
                "label": "人物卡参考图",
                "count": counts["castRefs"],
                "reusable": counts["castRefs"] == 0,
                "note": "每张都要按新画风重出，不然人物会是旧画风的脸",
            },
            {
                "key": "keyframe",
                "label": "分镜关键帧",
                "count": counts["keyframes"],
                "reusable": counts["keyframes"] == 0,
                "note": "每镜一张图，重出才跟新画风一致",
            },
            {
                "key": "video",
                "label": "已生成视频",
                "count": counts["videos"],
                "reusable": counts["videos"] == 0,
                "note": "最贵的一层，重做等于重新生成",
            },
        ]
        seamless = not (counts["castRefs"] or counts["keyframes"] or counts["videos"])
        return {
            "episodeId": episode_id,
            "current": current,
            "target": target,
            "identical": bool(current) and current == target,
            "seamless": seamless,
            "counts": counts,
            "levels": levels,
            "staleSince": str(episode.get("styleStaleSince") or ""),
            "staleFrom": str(episode.get("styleStaleFrom") or ""),
        }

    def restyle_apply(self, episode_id: str, style_key: str) -> dict[str, Any]:
        """一键切画风：文本层抠掉旧风格词，视觉层全部撤下，回到"没出图"的状态。

        这是唯一应该被用来换画风的入口——避免出现"前面换了、后面还用旧画风"。
        """
        with self.lock:
            episode = self._load(episode_id)
            previous = _episode_style_key(episode)
            target = normalize_style_key(style_key)
            if target == previous:
                return {"episode": self._public(episode), "identical": True, "dropped": {}}
            old_visual = str(episode.get("visualStyle") or "") or style_visual(previous)
            dropped = {"director": 0, "castRefs": 0, "keyframes": 0, "videos": 0, "scenes": 0, "locations": 0}
            for beat in episode.get("beats") or []:
                if not isinstance(beat, dict):
                    continue
                if beat.get("director"):
                    beat["director"] = None
                    beat["status"] = "planned"
                    dropped["director"] += 1
                for key in ("setting", "summary", "intent", "visualDetail"):
                    if beat.get(key):
                        beat[key] = _strip_style_phrase(beat[key], old_visual)
                for shot in beat.get("shots") or []:
                    if isinstance(shot, dict) and shot.get("prompt"):
                        shot["prompt"] = _strip_style_phrase(shot["prompt"], old_visual)
            for scene in episode.get("scenes") or []:
                if not isinstance(scene, dict) or scene.get("trashed"):
                    continue
                dropped["scenes"] += 1
                for key in ("prompt", "script", "videoPrompt", "keyframePrompt", "setting"):
                    if scene.get(key):
                        scene[key] = _strip_style_phrase(scene[key], old_visual)
                if scene.get("keyframeImageId") or (scene.get("keyframeImageIds") or []) or (scene.get("keyframes") or []):
                    dropped["keyframes"] += 1
                if scene.get("videoFile") or scene.get("primaryTakeId"):
                    dropped["videos"] += 1
                scene["keyframeImageId"] = ""
                scene["keyframeImageIds"] = []
                scene["keyframes"] = []
                scene["firstFrameImageId"] = ""
                scene["lastFrameImageId"] = ""
                scene["lastFrameImageIds"] = []
                scene["firstFrameKind"] = ""
                scene["autoPickedFrame"] = ""
                scene["videoFile"] = None
                scene["primaryTakeId"] = None
                scene["keyframeStatus"] = ""
                scene["lastFrameStatus"] = ""
                scene["status"] = "draft"
                scene["styleStale"] = False
                scene["error"] = ""
                # 镜头本身是按旧画风设计的：整条撤下（JSON 还在，可还原），
                # 让导演计划→拆镜重新长出新画风的镜头。
                scene["trashed"] = True
                scene["primaryTakeId"] = None
                scene["videoFile"] = None
            for member in episode.get("cast") or []:
                if not isinstance(member, dict):
                    continue
                if member.get("referenceImageId") or member.get("referenceThumbUrl"):
                    dropped["castRefs"] += 1
                member["referenceImageId"] = ""
                member["referenceThumbUrl"] = ""
                member["referenceImageUrl"] = ""
                member["styleKey"] = ""
                member["styleStale"] = False
                member["status"] = "draft"
            for take in episode.get("takes") or []:
                if isinstance(take, dict) and take.get("status") == "active":
                    take["status"] = "trash"
            for location in episode.get("locations") or []:
                if not isinstance(location, dict):
                    continue
                if location.get("imageIds") or location.get("imageId"):
                    dropped["locations"] += 1
                location["imageIds"] = []
                location["imageId"] = ""
            settings = episode.get("settings") if isinstance(episode.get("settings"), dict) else {}
            settings["styleKey"] = target
            episode["settings"] = settings
            episode["visualStyle"] = style_visual(target)
            episode["status"] = "plan"
            episode["styleSwitchedAt"] = now_iso()
            episode.pop("styleStaleSince", None)
            episode.pop("styleStaleFrom", None)
            self._save(episode)
            public = self._public(episode)
        return {"episode": public, "identical": False, "dropped": dropped, "from": previous, "to": target}

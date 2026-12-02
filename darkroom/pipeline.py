"""Chapter → storyboard → character cards → scene videos → one episode.

The pipeline deliberately pauses between costly stages.  Analysis is text-model
only; character images are generated on request; scene videos are generated on
request; final assembly is local ffmpeg work.
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

from . import tone as tone_layer
from . import voice as voice_layer
from .config import Config
from .assets import AssetService
from .bible import CharacterBibleService
from .cost import CostService
from .director import action_plan_for_beat, format_action_plan, format_rules, rules_for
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
    DEFAULT_STYLE_KEY,
    PROPORTION_HALF,
    infer_style_key,
    normalize_style_key,
    resolve_style,
    strip_composition,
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

LOGGER = logging.getLogger("darkroom.pipeline")

PRODUCTION_MODES = {
    "standard", "dialogue", "oner", "action", "montage", "atmosphere",
}
PRODUCTION_TAGS = {
    "verbatim_dialogue", "long_scene", "continuity_chain", "crowd", "voiceover",
}


def _quoted_dialogue(text: str) -> list[str]:
    """Extract quoted spoken lines without paraphrasing them."""
    source = str(text or "")
    found: list[str] = []
    for pattern in (r"“([^”]{1,400})”", r"「([^」]{1,400})」", r'"([^"]{1,400})"'):
        for match in re.finditer(pattern, source):
            line = match.group(1).strip()
            if line and line not in found:
                found.append(line)
    return found


def _normalize_dialogue(value: Any, source_text: str = "") -> list[dict[str, str]]:
    """Keep only verbatim spoken lines; never invent dialogue.

    The planner may return structured dialogue; old projects only have quoted
    lines inside ``sourceText``.  Both end up in the same shape so the shot
    prompts never need the original prose again.
    """
    clean: list[dict[str, str]] = []
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                line = str(item.get("line") or item.get("text") or "").strip()
                speaker = str(item.get("speaker") or "").strip()[:40]
                delivery = str(item.get("delivery") or "").strip()[:60]
                performance = item.get("performance") or item.get("direction") or ""
            else:
                line = str(item or "").strip()
                speaker = delivery = ""
                performance = ""
            if line and not any(entry["line"] == line for entry in clean):
                entry = {"speaker": speaker, "line": line[:400], "delivery": delivery}
                if performance:
                    entry["performance"] = performance
                clean.append(entry)
    if not clean:
        for line in _quoted_dialogue(source_text):
            if line and not any(entry["line"] == line for entry in clean):
                clean.append({"speaker": "", "line": line[:400], "delivery": ""})
    return clean[:12]


# 场景卡里有些词是「舞台指示」而不是「空间描述」：模型会把它们当成走位命令。
# 「客舱座椅两两相对」会被读成「让两个人面对面坐」，和镜头语言里「老师站着俯身」打架。
_STAGING_WORDS = ("两两相对", "相对而坐", "面对面坐着", "面对面坐", "对坐", "对向而坐")


def _strip_staging_words(text: Any) -> str:
    out = str(text or "")
    for word in _STAGING_WORDS:
        out = out.replace(word, "")
    return out


def _inline_offscreen(text: Any, names: list[str]) -> str:
    """首帧里看得见的人，不能在提示词里写「画外X」——那会让角色转头对着镜头说话。"""
    out = str(text or "")
    for name in names:
        clean = str(name or "").strip()
        if not clean:
            continue
        out = out.replace(f"画外{clean}", f"画面里的{clean}")
        out = out.replace(f"{clean}（画外）", clean)
        out = out.replace(f"{clean}(画外)", clean)
    return out


def _beat_brief(beat: dict[str, Any]) -> dict[str, Any]:
    """The only beat fields shot-language prompts may see.

    ``sourceText`` and sentence ranges stay on the stored beat for human
    traceability, but they must never be forwarded: the director and the shot
    designer work from intent / summary / dialogue / setting, not from a
    paragraph of novel prose.
    """
    dialogue = beat.get("dialogue")
    if not dialogue:
        dialogue = _normalize_dialogue([], str(beat.get("sourceText") or ""))
    return {
        "title": beat.get("title") or "",
        "summary": beat.get("summary") or "",
        "intent": beat.get("intent") or beat.get("summary") or "",
        "dialogue": dialogue or [],
        "characters": beat.get("characters") or [],
        "location": beat.get("location") or "",
        "props": beat.get("props") or [],
        "setting": beat.get("setting") or "",
        "targetDuration": beat.get("targetDuration") or 5,
        "estimatedShots": beat.get("estimatedShots") or 1,
        "productionMode": beat.get("productionMode") or "standard",
        "modeTags": beat.get("modeTags") or [],
        "continuousTime": beat.get("continuousTime", True),
        "locationChanges": beat.get("locationChanges") or 0,
        "timeline": beat.get("narrative") or {},
    }


def _cast_brief(member: dict[str, Any]) -> dict[str, Any]:
    """Visual identity + performance notes for shot-language prompts."""
    return {
        "identityCode": member.get("identityCode") or "",
        "name": member.get("name") or "",
        "people": member.get("people") or [],
        "look": look_text(member),
        "face": member.get("face") or "",
        "hair": member.get("hair") or "",
        "body": member.get("body") or "",
        "outfit": member.get("outfit") or "",
        "outfitTop": member.get("outfitTop") or "",
        "outfitBottom": member.get("outfitBottom") or "",
        "socks": member.get("socks") or "",
        "shoes": member.get("shoes") or "",
        "accessories": member.get("accessories") or "",
        "performance": member.get("personality") or "",
    }


def _evidence(value: Any, sentence_count: int = 0) -> list[int]:
    """Sentence numbers that support an entity card; traceability only."""
    result: list[int] = []
    for item in value if isinstance(value, list) else []:
        try:
            number = int(item)
        except (TypeError, ValueError):
            continue
        if number > 0 and number not in result:
            result.append(number)
    if sentence_count:
        result = [number for number in result if number <= sentence_count]
    return sorted(result)[:80]


def _normalize_locations(value: Any, sentence_count: int = 0) -> list[dict[str, Any]]:
    clean: list[dict[str, Any]] = []
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        clean.append(
            {
                "name": name[:80],
                "time": str(item.get("time") or "").strip()[:80],
                "interiorExterior": str(item.get("interiorExterior") or "").strip()[:40],
                "description": str(item.get("description") or "").strip()[:600],
                "light": str(item.get("light") or "").strip()[:300],
                "setDressing": str(item.get("setDressing") or "").strip()[:600],
                # 这个地点后面还会不会再出现？只出现一次的不做一致性场景卡。
                "reuse": bool(item.get("reuse", True)),
                "evidence": _evidence(item.get("evidence"), sentence_count),
            }
        )
    return clean[:40]


def _normalize_props(value: Any, sentence_count: int = 0) -> list[dict[str, Any]]:
    clean: list[dict[str, Any]] = []
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        clean.append(
            {
                "name": name[:80],
                "description": str(item.get("description") or "").strip()[:600],
                "material": str(item.get("material") or "").strip()[:200],
                "color": str(item.get("color") or "").strip()[:120],
                "state": str(item.get("state") or "").strip()[:200],
                "reuse": bool(item.get("reuse", True)),
                "evidence": _evidence(item.get("evidence"), sentence_count),
            }
        )
    return clean[:60]


def _patch_director(current: Any, patch: Any) -> dict[str, Any]:
    """人工改导演计划：只接可读字段与 coverage，模型标记（model / provider / 规则 id）原样保留。"""
    merged = dict(current or {}) if isinstance(current, dict) else {}
    if not isinstance(patch, dict):
        return merged
    for key in ("purpose", "audienceTakeaway", "subtext", "performanceNotes"):
        if key in patch:
            merged[key] = str(patch.get(key) or "").strip()[:600]
    for key in ("revealOrder", "mustNotDo"):
        if key not in patch:
            continue
        values = patch.get(key)
        if isinstance(values, str):
            values = [item for item in re.split(r"[\n,，、]+", values) if item.strip()]
        if not isinstance(values, list):
            values = []
        merged[key] = [str(item).strip()[:200] for item in values if str(item).strip()][:12]
    if isinstance(patch.get("coverage"), list):
        coverage: list[dict[str, Any]] = []
        for item in patch["coverage"][:20]:
            if not isinstance(item, dict):
                continue
            content = str(item.get("content") or "").strip()
            if not content:
                continue
            entry: dict[str, Any] = {
                "function": str(item.get("function") or "action").strip()[:40] or "action",
                "content": content[:800],
            }
            for key in (
                "actionKey",
                "shotSize",
                "camera",
                "performance",
                "lighting",
                "foreground",
                "text",
                "sound",
                "transition",
            ):
                value = str(item.get(key) or "").strip()
                if value:
                    entry[key] = value[:400]
            coverage.append(entry)
        if coverage:
            merged["coverage"] = coverage
    merged["humanEdited"] = True
    return merged


def _normalize_production(beat: dict[str, Any], source_text: str) -> None:
    """Fill deterministic production metadata when the planner is incomplete."""
    raw_mode = str(beat.get("productionMode") or "").strip().lower()
    if raw_mode not in PRODUCTION_MODES:
        raw_mode = "standard"
    tags = [
        str(tag).strip()
        for tag in (beat.get("modeTags") or [])
        if str(tag).strip() in PRODUCTION_TAGS
    ]
    dialogue_lines = [
        str(item.get("line") or "")
        for item in (beat.get("dialogue") or [])
        if isinstance(item, dict) and str(item.get("line") or "").strip()
    ] or _quoted_dialogue(source_text)
    try:
        turns = int(beat.get("dialogueTurns") or 0)
    except (TypeError, ValueError):
        turns = 0
    turns = max(turns, len(dialogue_lines))
    dialogue_chars = sum(len(line) for line in dialogue_lines)
    if turns >= 8 or dialogue_chars >= 400:
        if raw_mode == "standard":
            raw_mode = "dialogue"
        if "verbatim_dialogue" not in tags:
            tags.append("verbatim_dialogue")
    try:
        duration = int(beat.get("targetDuration") or 5)
    except (TypeError, ValueError):
        duration = 5
    if duration > 40 or int(beat.get("estimatedShots") or 1) > 4:
        if "long_scene" not in tags:
            tags.append("long_scene")
    if raw_mode == "oner" and "continuity_chain" not in tags:
        tags.append("continuity_chain")
    beat["productionMode"] = raw_mode
    beat["modeTags"] = list(dict.fromkeys(tags))
    beat["dialogueTurns"] = turns
    beat["dialogueChars"] = dialogue_chars
    beat["continuousTime"] = bool(beat.get("continuousTime", True))
    try:
        beat["locationChanges"] = int(beat.get("locationChanges") or 0)
    except (TypeError, ValueError):
        beat["locationChanges"] = 0


SUBTITLE_FONT = "Microsoft YaHei"

# Seedance 2.5 accepts 4–30s.  The pipeline stays conservative: long shots
# cost more and drift faster, and 15s is what most 漫剧 workflows cap at.
SCENE_MIN_DURATION = 4
SCENE_MAX_DURATION = 15

# Rough order of magnitude for the pre-flight cost estimate: Ark 720p,
# no video input, about CNY 7.56 per 5s as of the 2026-10 price list.
# The real bill depends on the channel (plan/API), resolution and usage.
VIDEO_PRICE_PER_SECOND_YUAN = 1.5


def _clamp_scene_duration(value: Any, default: int = 5) -> int:
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        return default
    return max(SCENE_MIN_DURATION, min(SCENE_MAX_DURATION, seconds))


def _episode_style_key(episode: dict[str, Any]) -> str:
    settings = episode.get("settings") if isinstance(episode.get("settings"), dict) else {}
    context = episode.get("seasonContext") if isinstance(episode.get("seasonContext"), dict) else {}
    stored = settings.get("styleKey") or context.get("styleKey")
    if stored:
        return normalize_style_key(stored)
    return infer_style_key(episode.get("visualStyle") or "")


def _episode_visual(episode: dict[str, Any]) -> str:
    text = str(episode.get("visualStyle") or "").strip()
    return text or style_visual(_episode_style_key(episode))


def reconcile_durations(
    values: list[Any],
    total: Any,
    *,
    minimum: int = SCENE_MIN_DURATION,
    maximum: int = SCENE_MAX_DURATION,
) -> list[int]:
    """Scale shot durations so they add up to the beat's time budget.

    The plan layer decides how many seconds a beat deserves; the director and
    the shot designer decide how those seconds are split.  Without this step
    the two layers drift apart (a 10s beat quietly becomes 20s) and "important
    scenes" only ever get more shots, never more screen time.  We keep each
    shot inside the provider's 4–15s window and preserve the relative weights
    the model already gave, then repair the rounding remainder.
    """
    if not values:
        return []
    count = len(values)
    try:
        budget = int(total)
    except (TypeError, ValueError):
        budget = minimum * count
    budget = max(minimum * count, min(maximum * count, budget))
    cleaned: list[int] = []
    for value in values:
        try:
            seconds = int(value)
        except (TypeError, ValueError):
            seconds = minimum
        cleaned.append(max(minimum, min(maximum, seconds)))
    current = sum(cleaned)
    if current == budget:
        return cleaned
    scale = budget / float(current) if current else 1.0
    scaled = [
        max(minimum, min(maximum, int(round(seconds * scale))))
        for seconds in cleaned
    ]
    diff = budget - sum(scaled)
    # Move the rounding remainder one second at a time, largest deviation
    # first, so the result stays as close to the model's weights as possible.
    order = sorted(
        range(count),
        key=lambda index: (abs(cleaned[index] * scale - scaled[index]), cleaned[index]),
        reverse=True,
    )
    guard = 0
    while diff and guard < 10000:
        moved = False
        for index in order:
            if diff > 0 and scaled[index] < maximum:
                scaled[index] += 1
                diff -= 1
                moved = True
            elif diff < 0 and scaled[index] > minimum:
                scaled[index] -= 1
                diff += 1
                moved = True
            guard += 1
            if not diff:
                break
            if guard >= 10000:
                break
        if not moved:
            break
    return scaled


def _format_srt_time(seconds: float) -> str:
    total_ms = max(0, int(round(float(seconds) * 1000)))
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def build_subtitles(
    episode: dict[str, Any],
    scenes: list[dict[str, Any]] | None = None,
) -> str:
    """Turn per-shot dialogue into an SRT for the composed episode.

    Seedance renders the actual speech, so timing here is an estimate: each
    shot gets its own window and the lines inside it are split by character
    count (about 3 chars/second).  Only shots carrying dialogue contribute.
    """
    if scenes is None:
        scenes = [
            scene for scene in (episode.get("scenes") or [])
            if isinstance(scene, dict) and scene.get("selected", True) and not scene.get("trashed")
        ]
    voice_srt = voice_layer.build_voice_subtitles(episode, scenes)
    if voice_srt:
        return voice_srt
    cues: list[tuple[float, float, str]] = []
    cursor = 0.0
    for scene in scenes:
        duration = max(1.0, float(scene.get("duration") or 5))
        lines = [
            line for line in (scene.get("dialogue") or [])
            if isinstance(line, dict) and str(line.get("line") or "").strip()
        ]
        if lines:
            texts = [str(line.get("line") or "").strip().replace("\n", " ") for line in lines]
            weights = [max(1.0, float(len(text))) for text in texts]
            total_weight = sum(weights) or 1.0
            usable = max(0.5, duration - 0.35)
            offset = 0.0
            for line, text, weight in zip(lines, texts, weights):
                span = usable * weight / total_weight
                cue_start = cursor + 0.2 + offset
                offset += span
                if cue_start >= cursor + duration - 0.1:
                    continue
                cue_end = min(cursor + duration - 0.05, cue_start + max(0.6, span))
                speaker = str(line.get("speaker") or "").strip()
                display = f"{speaker}：{text}" if speaker else text
                cues.append((cue_start, max(cue_start + 0.4, cue_end), display))
        cursor += duration
    if not cues:
        return ""
    blocks = []
    for index, (start, end, text) in enumerate(cues, start=1):
        blocks.append(
            f"{index}\n{_format_srt_time(start)} --> {_format_srt_time(end)}\n{text}\n"
        )
    return "\n".join(blocks)


def _season_prompt_block(context: Any, *, compact: bool = False) -> str:
    """Turn a season bible snapshot into a prompt section.

    Placeholder characters are the important part: the planner is told they
    exist, but their face is explicitly off-limits until the text (or the
    showrunner) reveals it.
    """
    if not isinstance(context, dict) or not context:
        return ""
    lines = ["【季设定（必须遵守）】"]
    tone_value = context.get("tone")
    tone_data = tone_layer.coerce_tone(tone_value) if tone_value else None
    if tone_data:
        block = tone_layer.season_block(tone_data, compact=compact)
        if block:
            lines.append(block)
    if isinstance(tone_value, dict):
        if tone_value.get("visual"):
            lines.append(f"视觉基调：{tone_value['visual']}")
        if tone_value.get("pace"):
            lines.append(f"节奏：{tone_value['pace']}")
    cast = [item for item in context.get("cast") or [] if isinstance(item, dict)]
    if cast:
        parts = []
        for item in cast[:16]:
            status = str(item.get("designStatus") or "confirmed")
            desc = look_text(item)
            parts.append(f"{item.get('name')}（{status}{'：' + clip_text(desc, 60) if desc else ''}）")
        lines.append("人物造型：" + "；".join(parts))
        pending = [
            str(item.get("name")) for item in cast
            if str(item.get("designStatus") or "") == "placeholder"
        ]
        if pending:
            lines.append(
                "未定形人物：" + "、".join(pending)
                + "。这些角色不得露正脸，只能拍背影/手/剪影/画外；不要编造五官、发色、服装细节。"
            )
    props = [item for item in context.get("props") or [] if isinstance(item, dict)]
    if props:
        lines.append(
            "贯穿道具：" + "；".join(
                f"{item.get('name')}（{item.get('designStatus') or ''}）" for item in props[:12]
            )
        )
    locations = [item for item in context.get("locations") or [] if isinstance(item, dict)]
    if locations:
        lines.append(
            "固定场景：" + "；".join(
                f"{item.get('name')}（{clip_text(str(item.get('note') or ''), 40)}）"
                for item in locations[:12]
            )
        )
    if not compact:
        reveals = [item for item in context.get("revealSchedule") or [] if isinstance(item, dict)]
        if reveals:
            lines.append(
                "揭示节奏（不得提前）：" + "；".join(
                    f"{item.get('at')}：{item.get('subject')}——{clip_text(str(item.get('what') or ''), 40)}"
                    for item in reveals[:8]
                )
            )
        risks = context.get("risks") or []
        if risks:
            lines.append("改编风险：" + "；".join(str(item)[:60] for item in risks[:5]))
    return "\n".join(lines)


def _mode_instruction(beat: dict[str, Any]) -> str:
    mode = str(beat.get("productionMode") or "standard")
    tags = set(beat.get("modeTags") or [])
    rules = [f"制作模式：{mode}；约束标签：{', '.join(sorted(tags)) or '无'}。"]
    if mode == "dialogue" or "verbatim_dialogue" in tags:
        rules.append("对白模式：按说话轮次组织 coverage；节拍 dialogue 里每一句台词都必须逐字保留，不得省略、合并或改写。")
    if mode == "oner" or "continuity_chain" in tags:
        rules.append("长镜头模式：每镜必须承接上一镜 exitState，明确起幅/落幅和运动方向；这是长镜头链的一段，不是独立切镜。")
    if "long_scene" in tags:
        rules.append("长场景模式：允许同一 setting 使用 5–8 个 coverage/镜头，不要为了 4 镜上限压缩节拍内容。")
    if mode == "action":
        rules.append("动作模式：按受力、方向、速度和新动作拆节拍；一个镜头只完成一个动作。")
    if mode == "montage":
        rules.append("蒙太奇模式：用短镜、跳切、声音/物件匹配压缩时间，避免连续长动作。")
    if mode == "atmosphere":
        rules.append("氛围模式：优先空间、材质、光影、静动关系和留白，不强行加入人物动作。")
    if "crowd" in tags:
        rules.append("群像模式：先交代群体关系和空间层次，再落到具体人物动作。")
    if "voiceover" in tags:
        rules.append("旁白模式：画面不要假装角色说出旁白；旁白只作为后期声音或字幕。")
    return "\n".join(rules)


PLAN_SYSTEM_PROMPT = """你是中文短剧/漫剧的章节策划、选角和节拍编辑。
你的任务不是直接写最终分镜，而是把一章小说规划成可确认的“叙事节拍表”。只输出一个 JSON 对象，不要解释、不要 Markdown 代码块。

规则：
1. 先逐句阅读输入句子（S1、S2…），再按**连续句子范围**划分节拍；每个句子只能属于一个节拍，必须按顺序覆盖全部句子。
2. 场景/时间/地点切换、焦点人物切换、叙事任务切换时，开新节拍。同一场景、同一焦点人物的连续描写应合并为一个节拍；例如前两句建立环境可以合并，第三至第六句转到主角可以合并，第七至第八句转到阿吉再开一个节拍。
3. 同一场景、同一焦点下，如果一段内容预计超过 40 秒或超过 4 个镜头，不要硬压成一个节拍；按“目标/动作/情绪转折”拆成连续子节拍，setting 和地点保持一致，并在标题/摘要里写明承接关系。普通短节拍仍应合并，避免碎切。
4. estimatedShots 估计这个节拍需要几个镜头（普通 1–4 个；长场景可到 8 个）；targetDuration 是该节拍的总秒数预算（5–60 秒，5 秒步进）：拆镜头时所有镜头秒数之和会按它归一（每镜 4–15 秒）。快切/蒙太奇节拍给短预算，重点叙述节拍给长预算。
5. 对话密集、动作连续或情绪转折明显的地方可以多给镜头；过渡、环境交代少给。不要把同一个动作拆成很多重复镜头。逐字保留台词时，节拍必须按说话轮次/语义完整切开，不能把后面的台词塞进摘要里。
6. 为每个节拍做制作模式分类：
   - productionMode 只能是 standard / dialogue / oner / action / montage / atmosphere
   - modeTags 只能从 verbatim_dialogue / long_scene / continuity_chain / crowd / voiceover 中选
   - dialogueTurns 是该节拍内说话轮次；dialogueChars 是引号台词总字数
   - continuousTime 表示时间是否连续；locationChanges 表示节拍内换地点次数
   - 长对话用 dialogue；连续跟随/移动长镜头用 oner；打斗追逐用 action；时间压缩/多场景跳切用 montage；环境留白用 atmosphere；其余 standard
   - 只要要求逐字保留对白，必须加 verbatim_dialogue
7. 长场景/长对话可以超过普通 4 镜，但每个镜头必须落在 4–15 秒之间；不要把长内容压成摘要。
8. 人物：只保留本章有名字或对画面有重要作用的角色，给出 people 分类。people 只能从：少女、少年、女童、男童、女性青年、男性青年、女性中年、男性中年、女性老人、男性老人 中选。
   人物卡不是原文摘抄：face / hair / body / outfit 只写能稳定出图的可见特征；原文里的动作、处境、关系、情绪、评价、比喻（如“被绑架”“被绑后衣着凌乱”“丢进人群不显眼”）不要写进这四项。性格、关系、目的、当前处境写进 personality / background。
   face **只写头面部**（脸型/五官/肤色/年龄感），body **只写身高、体型、体态**。不要把身高、肩宽、胸围、腰围、腿长、体脂写进 face；也不要反过来把五官写进 body。若原文把两者写在同一段，拆开分别填。
   另外用 appearance 保存原文外形摘录：只抄原文里关于这个角色外形的连续原句（可略去动作/处境），保留原词，供人工核对；appearance **不会进入图像提示词**，拍定妆/图生图时只读 face/hair/body/outfit。
   服装尽量按 outfitTop（上装）/ outfitBottom（下装）/ socks（袜子）/ shoes（鞋子）/ accessories（配饰）拆开写；原文没写的项直接留空，不要用“普通/不详/未描写”占位。脸、头发、身材没写也留空；只有“变化后待揭晓”的形态占位卡才允许写“原文尚未描写，待补：”。
9. 角色形态（重要）：同一个角色在本章内如果发生可见的外形变化——性转、变身、易容、年龄突变、妖化/魔化、伪装身份、换身体——必须为每个形态单独输出一条 characters，绝不能把两个形态混成一条：
   - name 用「本名·形态」，例：星瑕·变身前、星瑕·变身后；形态名取最直观的（变身前/变身后、男相/女相、人形/妖形、真容/伪装）。
   - formOf 填本名（星瑕），formLabel 填形态（变身前），formChangeAt 填该形态第一次出现的句子编号（变身前通常填 0）。
   - face / hair / body / outfit 只写这个形态自己的可见外形；不要把「平时是男、喝药后变女」写进同一条。
   - 如果原文还没描写新形态的外形，face 写「原文尚未描写，待补：」，只根据可信线索补最小信息，不要凭空编造五官、发色、服装细节。
   - 角色喝下/接触了明显带变身暗示的东西（魔法药水、变身咒、诅咒、契约、魔女/妖族转化、换身体），本章即使只写到晕倒、异变前兆或「还没醒来」，也要输出「本名·变化后（待揭晓）」占位条目，face 写「原文尚未描写，待补：」。这是性转/变身类作品最关键的一张卡，宁多勿漏。
   - 变化只发生在章末、下一章才揭晓时，仍然要输出新形态条目：它要先进角色表占位，方便确认造型。
   - face / hair / body / outfit 不要写「写实/写实电影感/二次元/赛璐璐/水墨/Q版/厚涂/画风」等风格词；画风由项目预设统一决定。
   - 节拍的 characters 必须写形态全名（如星瑕·变身后），不要只写本名；同一节拍跨越变化点时，按「变化完成后的形态」记。
10. 已有角色卡按 姓名 + 形态 复用（identity_code 对应同一形态）；同一形态不要重复造卡，不同形态必须分开建卡，不要因为「看起来是同一个人」就合并。
11. 所有未成年角色只写安全、非性化、非暴力的内容；不写露骨性、血腥细节、仇恨或真实人物。
12. 不引用真实影视、演员、品牌、标志性台词或可识别 IP。
13. 所有节拍的 targetDuration 之和，以及 estimatedShots × 单镜头时长，都应尽量贴近用户给出的目标总时长（上下浮动不超过约 20%）。如果内容不足，宁可增加节拍/镜头，不要只给两三个节拍就结束。
14. 每个节拍必须提供准确的 sentenceStart/sentenceEnd 和 summary；服务端会按句子范围自动截取连续原文作为 sourceText，不要让你重复输出原文。summary 只负责快速浏览，写清楚这一节拍“谁想要什么、发生了什么、关系/信息如何变化”，80–160 字。
15. 不允许用 summary 代替原文；sentenceStart/sentenceEnd 必须准确覆盖该节拍的连续原句。sourceText 只用于人工追溯和定位（找出问题视频对应哪段原文），**不会进入镜头语言或人物卡提示词**；镜头语言请依赖 summary / intent / dialogue / setting 来表达意图。
20. 空间与动作必须可拍：先建立房间/楼道/家具位置，再发生动作；除明确从门外/画面外进入的角色外，角色不能凭空出现。一个 5 秒镜头只完成一个主动作，破门、抓人、扛人、冲出等多步骤动作要拆成多镜或明确的长镜头链。机位必须有真实落脚点，住宅/室内不要航拍、高位俯压、穿墙或穿门。
16. 每个节拍输出 intent：写这一拍的戏眼、潜台词和关系变化——谁在掩饰、争夺、害怕或让步，观众应该感到什么。不要复述 summary，不要写镜头、景别或动作设计。
17. 每个节拍输出 dialogue：只放这一拍原文里引号内的台词，逐字保留；speaker 用角色名，判断不出就留空；没有台词就返回空数组。不要把旁白、心理活动、动作说明改写成台词。
18. 额外输出 locations 和 props：把全章**同一地点**的所有描写合并成一条 location（地点、时间、内外景、光线、陈设、材质），把**同一物品**的所有描写合并成一条 prop（外形、材质、颜色、状态）。同一实体只出现一次，不要按句子重复建卡；原文没写到的字段留空。
   每条 location / prop 必须给 reuse（true/false）：**这个地点或物品在后续是否还会重复出现**？
   - 只出现一次、纯过场的地点（一次性的走廊、门口、街角）→ reuse=false；
   - 会反复出现的（主角家、常去的教室、贯穿道具、变身信物）→ reuse=true。
   只有 reuse=true 的条目才需要写清视觉细节并生成一致性资产图；reuse=false 的条目写一句能认出它的特征即可，画面交给镜头语言临场生成。
19. characters / locations / props 都可以带 evidence：填支撑这条卡的句子编号（S 编号数组，如 [3,4,9]）。evidence 只用于人工追溯，不会进入镜头语言或人物卡提示词。

JSON schema：
{
  "episodeTitle": "不超过24字的章节视觉标题",
  "summary": "80字以内的本章摘要",
  "characters": [
    {
      "name": "角色名；形态卡用「本名·形态」，如 星瑕·变身后",
      "identityCode": "如果复用现有角色才填，否则留空",
      "formOf": "形态卡的本名；普通角色留空",
      "formLabel": "形态名，如 变身前/变身后；普通角色留空",
      "formChangeAt": 0,
      "people": ["少女"],
      "oneLiner": "一句人物钩子（可选）",
      "face": "脸型/五官/肤色/年龄感；只写可见特征，不写评价、性格、动作、处境或画风",
      "hair": "发色/长度/发型",
      "body": "身高/体型/体态",
      "outfitTop": "上装：衬衫、外套、制服等；可留空",
      "outfitBottom": "下装：长裤、裙子等；可留空",
      "socks": "袜子；原文没写就留空",
      "shoes": "鞋子；原文没写就留空",
      "accessories": "围巾、帽子、包、首饰等；原文没写就留空",
      "outfit": "可选：整套服装的补充描述；已拆成上面细项时留空",
      "appearance": "原文外形摘录：只抄原文里的连续原句，供人工核对；不进入图像提示词",
      "personality": "可见表演方式（进镜头语言，不进定妆图）",
      "background": "身份/关系/目的（理解用，不进定妆图）",
      "tags": ["标签"],
      "evidence": [1, 3]
    }
  ],
  "locations": [
    {
      "name": "牢房",
      "time": "雨夜",
      "interiorExterior": "内景",
      "description": "石墙、铁栅、潮湿地面",
      "light": "冷蓝雨光从高窗落下",
      "setDressing": "稻草、铁链、破碗",
      "reuse": false,
      "evidence": [5, 6]
    }
  ],
  "props": [
    {
      "name": "图鉴",
      "description": "青蓝色半透明书册，展开时有墨线工程图",
      "material": "半透明纸/光",
      "color": "青蓝",
      "state": "从胸口展开",
      "reuse": true,
      "evidence": [9]
    }
  ],
  "beats": [
    {
      "title": "不超过16字的节拍标题",
      "summary": "80–160字：这一节拍谁想要什么、发生什么、情绪/信息如何变化",
      "intent": "这一拍的戏眼/潜台词/关系变化：谁在掩饰、争夺、害怕或让步，观众应感到什么；不写镜头",
      "characters": ["角色名或形态全名"],
      "location": "location name（必须与 locations 里的 name 一致）",
      "props": ["prop name"],
      "dialogue": [
        {"speaker": "角色名", "line": "这一拍逐字台词", "delivery": "自然、轻声、停顿半拍"}
      ],
      "sentenceStart": 1,
      "sentenceEnd": 2,
      "setting": "黄昏·逍遥宗山门·外景，破旧山门/缺角石碑，暖橘逆光",
      "estimatedShots": 2,
      "targetDuration": 10,
      "productionMode": "standard",
      "modeTags": [],
      "dialogueTurns": 0,
      "dialogueChars": 0,
      "continuousTime": true,
      "locationChanges": 0
    }
  ]
}
"""

SOURCE_SCAN_SYSTEM_PROMPT = """SOURCE_SCAN_V1
你是小说分场的场记。输入是已经切好的编号句子，以及一份已经确认、不可改动的节拍表。你的任务只做一件事：把句子按连续区间分配给现有节拍。不要改节拍数量、标题、摘要或镜头预估。只输出 JSON。

规则：
1. 每个节拍必须得到连续句子区间；句子不能重叠、不能遗漏，按顺序覆盖全文。
2. 按场景/地点/时间/焦点人物变化分配；同一场景同一焦点的连续句子归给同一节拍。
3. 如果某些节拍已有 sourceText，仍以句子编号重新对齐为准。
4. setting 写这个节拍的地点、时间、内外景、光线和服装一致性。
5. 不引用真实影视、演员、品牌、标志性台词或可识别 IP。

JSON schema：
{
  "beats": [
    {"index": 1, "sentenceStart": 1, "sentenceEnd": 2, "setting": "外景·黄昏·山门，暖橘逆光"}
  ]
}
"""

DIRECTOR_SYSTEM_PROMPT = """DIRECTOR_V1
你是导演，不是插图师。先决定观众应该先看到什么、后看到什么，再把节拍规划成 coverage，不要直接写最终镜头提示词。只输出 JSON。

核心规则：
1. 先判断这一节拍的叙事功能（establishing/action/dialogue/reaction/transition/climax），再决定覆盖方式。
2. coverage 不是镜头清单，而是可拍的视觉段落。每个 coverage 的 content 必须写 80–180 字，包含：景别/机位、镜头运动、人物站位与走位、具体可见动作、手/肩/呼吸/眼神等微表演、前景/背景层次、光线方向与质感。禁止只写“人物看着远方”“气氛紧张”“动作很快”这类抽象总结。
3. 镜头语言表达的是这一拍的 **intent（戏眼/潜台词/关系变化）**，不是把 summary 或原文逐句翻译成画面。先问“观众要感到什么”，再设计动作、距离、姿态、权力关系和环境压迫；不要画比喻、修辞、心理活动或抽象评价的字面物体。
   例子：原文写“捆绑式招生”，不是用绳子绑人；用老师强行搂抱、扛在肩上或夹在腋下带走、学生挣扎失衡来表达受胁迫和荒诞。原文写“被绑架”，不是绳索特写，而是被控制、无法脱身的关系。
4. 每一镜只承担一个新信息，但必须把这个信息拍成具体画面。可见细节从 summary / intent / dialogue / setting 里提炼，不要复述 summary，也不要依赖原文。
5. 新地点、新组织、新时代第一次出现时，第一个 coverage 必须是 establishing：先空间/尺度/痕迹，后人物；establishing 不完成主角动作。**内部视角（机位在角色所在空间里）必须让在场角色已经在画面里**（静止、背对、虚焦或只露局部都可以）；外部视角（航拍、建筑外壳、隔窗看不到内部）可以无人。
6. 同一节拍内所有 coverage 保持节拍 setting 的地点、时间、光线和服装；只有节拍本身换场景，才允许换空间。
7. 每个镜头只承担一个新信息；每 5 秒只完成一个新动作；actionKey 必须短且全章唯一。coverage 的 duration 之和应等于节拍 targetDuration（服务端会按预算归一，重点段可给 10–15 秒，快切段给 4–6 秒）。
8. 动作必须有唯一归属：mustNotDo 中列出的动作，本 coverage 绝对不能出现。
9. revealOrder 写清观众的信息顺序；focusObject 写这一镜真正要让观众看的东西。
10. 每个 coverage 都写 subtext 和 performance：角色嘴上说什么、心里想什么、身体如何泄露；不要只写“表情复杂”。表演要生活化、克制，靠停顿/呼吸/眼神/手部小动作，不靠夸张表情和大动作；不要用“用力过猛”演情绪。
11. sound 写画外/环境/动作音；transition 写与下一镜的衔接方式（切、声音先入、动作接、视线接等）。
12. 真实影视、演员、品牌、标志性台词或可识别 IP 一律不引用。
13. 剧情内实景文字（宗门匾额、石碑、招牌、书页）可以出现；把必要文字简短写进 coverage 的 text。只禁止字幕、水印、签名、UI 文字和额外乱码。

JSON schema：
{
  "purpose": "establishing",
  "audienceTakeaway": "观众看完这一节拍必须知道的一件事",
  "visualThesis": "这一段的视觉论点",
  "revealOrder": ["先看空间", "再看痕迹", "最后看人物"],
  "focusObject": "缺角石碑",
  "subtext": "主角嘴上不耐烦，实际在确认宗门是否还记得自己",
  "performanceNotes": "陈凡的肩背先松后紧，呼吸在听到剑声时停半拍；阿吉说台词时先看人再看墙头",
  "mustShow": ["破旧山门", "黄昏空间", "缺角石碑上的旧剑痕"],
  "mustNotDo": ["收剑", "擦汗", "看掌心"],
  "coverage": [
    {
      "function": "establishing",
      "content": "大远景航拍，夕阳从山脊斜切进画面，镜头缓慢下压并向山门推进；前景是飘动的枯草，中景是缺角石碑，背景山门只剩半扇，暖橘逆光把石面照出粗糙颗粒；镜头最后停住，不出现人物。",
      "actionKey": "establish_sect_gate",
      "duration": 5,
      "shotSize": "大远景转全景",
      "camera": "航拍缓慢下压 + 前推，末段停稳",
      "performance": "",
      "lighting": "暖橘逆光，长阴影，空气中有浮尘",
      "foreground": "枯草、碎石、前景暗部",
      "text": "逍遥",
      "sound": "风声、远处剑鸣",
      "transition": "剑声先入，切下一镜"
    }
  ]
}
"""

BREAKDOWN_SYSTEM_PROMPT = """BREAKDOWN_V1
你是中文短剧的镜头设计师。把一个已成形的叙事节拍拆成可直接生成视频的镜头语言。只输出 JSON。

规则：
1. 严格按导演给到的 coverage 顺序和 function 输出镜头，不要新增 coverage 之外的镜头；普通节拍 coverage 1–4 个，长场景最多 8 个，每个镜头 4–15 秒。所有镜头 duration 之和应等于节拍的 targetDuration（服务端会归一，但请一次给准）。
2. establishing 镜头先空间/尺度/痕迹，不完成主角动作。**能不能无人出镜，取决于机位是否看得到角色所在的空间**：
   - 外部视角（航拍、大远景、建筑外壳、隔窗/隔墙看不到内部）→ 可以无人，用来交代环境与尺度；
   - 内部视角（机位就在角色所在的空间里：舱内、房间、车内、走廊、门内）→ 在场角色必须从第一帧起就在画面里（静止、背对、虚焦、只露背影或局部都可以），绝对不许"无人出镜"，也不许先拍空椅空桌、再让角色凭空出现。
   只有原文明确这一空间当时没有人，内部视角才可以拍纯空镜，且 characters 必须留空数组。mustNotDo 中的动作绝对不能在 establishing 或错误的镜头里提前发生。
3. 同一节拍内所有镜头保持 setting 的地点、时间、光线和服装一致；一个长节拍可以多镜头，但不能偷偷换场景。
4. 每个镜头只完成一个新动作；actionKey 必须与 coverage 的 actionKey 一致，且全章唯一。已使用动作不能重复。
5. 每个镜头写一个明确、可在 5 秒内开始并结束的视觉动作；只写可见内容：地点、时间/天气、人物动作、表情、景别、镜头运动、光线、质感。不要写成剧情摘要。
6. prompt 是给 Seedance 的完整视觉提示词，至少 180 字，建议 180–400 字，最多 900 字；必须包含：景别/机位、镜头运动（起幅/落幅）、构图与前景层次、人物站位/走位、具体手部或身体动作、呼吸/眼神/嘴角等微表演、服装与头发受动作影响、光线方向/色温/阴影、空气与材质质感。室内生活场景必须写生活痕迹（桌面物品、鞋架、椅背衣物、墙面便签等），不要只写一把孤立空椅和空墙。禁止只写“人物站着”“看着前方”“气氛紧张”这类空泛句。
   过肩构图要特别小心：实测“机位在X左后方、前景是X的肩线”会被模型画成**两个X**（前景一个后脑、画面中一个本人），观众读成“他跟对面的人说话”。所以：
   - 双人对话优先写“侧向双人中景/侧前方机位”，把两人的左右位置写死（X 在画面左坐，Y 在画面右站/坐）；
   - 确实要过肩时，必须写明“前景的后脑和肩膀就是X本人，不是第二个人”，并写清他的视线落在谁身上；
   - 不要让一个只露后脑的人物占据前景却不交代他是谁。
7. 镜头语言表达的是节拍的 intent（戏眼/潜台词/关系变化），不是把 summary 或原文逐句翻译成画面。从 intent / summary / dialogue / setting 提炼可见动作、距离、姿态、权力关系和环境压迫；不要画比喻、修辞、心理活动或抽象评价的字面物体。
   例子：原文写“捆绑式招生”，不是用绳子绑人；用老师强行搂抱、扛在肩上或夹在腋下带走、学生挣扎失衡来表达受胁迫和荒诞。原文写“被绑架”，不是绳索特写，而是被控制、无法脱身的关系。
8. prompt 是给 Seedance 的视觉提示词，不写“首帧/参考图/上一张图”。剧情内实景文字（匾额、石碑、招牌、书页）允许出现，用 readableText 列出最多 1–2 个短词；不要字幕、水印、签名、UI 文字或额外乱码。文字是关键剧情信息时，提示词仍可写，但建议后期叠准确字。
9. dialogue 只能来自输入的节拍 dialogue / 当前镜头已有台词，逐字保留并为每句绑定说话角色和语气；没有台词就返回空数组。不要把旁白、心理活动或动作说明硬改成台词，不要新增人物或新增台词。
10. 台词要短，控制在 5 秒内能自然说完；过长时只保留这一镜最关键的一句，其余留给后续镜头。delivery 只写具体的语速、停顿、气息、音量和轻微重音；有季设定 / 基调时按基调的配音规则写（例如「语速偏快、句尾上扬、带一点气声」），没有基调时默认收着说；任何情况下都不要写吼叫/哭喊/声嘶力竭/播音腔，不要用「开心/悲伤/愤怒」这类情绪形容词代替物理描述。
11. 严格复用输入的角色名；不新增角色，不改变身份、年龄、发型和固定服装。
12. 不引用真实影视、演员、品牌、标志性台词或可识别 IP；不使用露骨性、血腥或仇恨内容。
13. 每个镜头给出 entryState 和 exitState，下一镜必须从上一镜的 exitState 接上；sound 写清画外/环境/动作音；transition 写清与下一镜的接法。
   entryState 会被**直接用来生成这一镜的首帧图**，所以必须写成「一张照片就能成立的静止状态」：谁在画面哪一侧、坐还是站、手在哪、视线落在谁身上、身上有没有还没完成的动作。不要写成动作流程（“他推开门走进去坐下”），也不要写这一镜结束后的结果。exitState 同理，写成能画出来的静止状态。
14. 输出覆盖每个镜头；每个 prompt 不低于 180 字，不超过 900 字。缺少上述任一视觉层次时，重写到满足为止。
15. 两人以上同框必须给 staging（几何字段，服务端会拿它算合法景别，写错会拦）：
    {"distance": 机位到两人中点的米数, "separation": 两人间距米数,
     "between": none/table/desk/coffee_table/counter/rail/glass/car/bed,
     "angle": frontal/three_quarter/profile/over_shoulder}。
    shotSize 必须与它自洽：
    - 隔着餐桌/书桌对坐（间距约 1.5m、机位约 1.8m）→ 双人中近景或中景，不要用近景/特写同框；
    - 两人相距 2.5m 以上（长桌两端、隔着房间）→ 不许写中近景同框；改 ①低机位沿轴长焦压缩 ②反打单人 ③沿轴推轨；
    - 9:16 竖屏双人不要并置，改前后纵深、上下站位或过肩；
    - 中间物只吃画面下缘预算，不会让人物变小：桌子保留、头高不变。

JSON schema：
{
  "shots": [
    {
      "title": "飞行器穿云（外部视角）",
      "function": "establishing",
      "actionKey": "establish_sect_gate",
      "characters": [],
      "duration": 5,
      "readableText": ["逍遥"],
      "shotSize": "大远景转全景",
      "staging": {"distance": 1.5, "separation": 1.5, "between": "table", "angle": "three_quarter"},
      "camera": "航拍缓慢下压 + 前推，末段停稳",
      "action": "外部航拍：机位在云海上侧后方，只看到飞行器外壳与舷窗，看不到舱内，允许无人",
      "performance": "无人出镜（外部视角，看不到舱内）；云絮被尾部喷流推散，浮尘在逆光中缓慢漂移",
      "subtext": "宗门已经衰败，但黄昏仍保留最后一点体面",
      "entryState": "黄昏，宗门山门，画外剑声",
      "exitState": "镜头停在山门与石碑，剑声靠近",
      "sound": "风声、远处剑鸣",
      "transition": "剑声先入，切下一镜",
      "prompt": "可直接用于视频生成的完整视觉提示词",
      "dialogue": [
        {"speaker": "角色名", "line": "这一镜说出的台词", "delivery": "自然、轻声、收着说"}
      ]
    }
  ]
}
"""

AUDIT_SYSTEM_PROMPT = """AUDIT_V1
你是分镜审核。输入是一段小说原文，和据此拆出来的镜头。你的任务只有一个：**找出与原文不符的地方**，不评价风格、不重写镜头。只输出 JSON。

检查项：
1. 动作与结果：镜头里的动作、顺序、结果是否和原文一致；有没有把后面的动作提前，或把前面的动作拖到最后。
2. 人物位置与朝向：谁坐谁站、在画面哪一侧、谁在对谁说话、视线落在谁身上。原文没写坐下的，不要改成坐着。
3. 视角与内外景：机位是否真的在那个空间里。外景/航拍/隔窗不要写舱内陈设；内景不要航拍、不要穿墙。
4. 人数：画面里出现的角色必须是原文这一段里的人；过肩镜头的前景后脑属于本人，不能当成第二个人。
5. 道具状态：东西在谁手里、有没有被推/递/打开，不能超前于这一拍的时间点。
6. 台词：说话人、内容是否逐字、是不是这一拍该说的话。

输出：
{
  "ok": true,
  "issues": [
    {
      "shotId": "s3",
      "type": "contradiction|scene|viewpoint|staging|dialogue|timeline",
      "detail": "哪里不对，引用原文依据",
      "fix": "一句话说明怎么改"
    }
  ],
  "summary": "一句话结论"
}
没有问题时 issues 为空、ok=true。不要编造原文没有的信息；证据不足时也要写进 issues 并说明依据是什么。
"""

CRITIC_SYSTEM_PROMPT = """CRITIC_V1
你是短剧的场记、剪辑指导和镜头连续性审核。你的任务不是重新创作，而是检查并修正一组镜头。只输出 JSON。

必须检查：
1. 第一镜是否符合导演 coverage 的 function；establishing 是否先空间后人物，是否提前完成了后面 coverage 的动作。
2. actionKey 是否全章唯一；当前镜头是否重复了 alreadyUsedActions。
3. 每 5 秒是否只完成一个新动作；有没有一个镜头塞入多个动作。
4. 上一镜 exitState 是否能接上下一镜 entryState；镜头之间是否跳轴、跳空间或跳时间。
5. dialogue 是否属于该镜头、说话角色是否正确、台词是否过长、是否要求画面显示字幕文字。
6. 是否出现真实影视、演员、品牌、标志性台词或可识别 IP；是否出现不安全的未成年内容。
7. prompt 是否混入“首帧/参考图/上一张图”等无效指令；字幕、水印、签名和 UI 文字要拦，剧情内匾额/石碑文字允许。
8. prompt 是否过于摘要化、少于 180 字，是否只有“人物站着/看着/气氛紧张”这类空泛句；必须补足景别、镜头运动、走位、手部/呼吸/眼神微表演、前景层次、光线和材质。补细节时从导演 coverage、节拍 intent / summary / dialogue 中提炼，不要依赖原文，也不要把意图写成字面物体。
9. 是否缺少 performance 或 subtext；台词 delivery 是否只有“平静地说”而没有停顿、气声、重音或尾音。发现问题必须补写，不能删减细节。

输出：
{
  "ok": true,
  "issues": ["发现的问题；没有则空数组"],
  "shots": [修正后的 shots；结构与输入相同，不能漏镜头]
}

如果发现问题，必须返回修正后的完整 shots；如果没问题，原样返回 shots，ok=true。不要解释。
"""

SCRIPT_SYSTEM_PROMPT = """SCRIPTIFY_V1
你是中文短剧编剧、分镜导演和 AI 视频提示词工程师。
把已有的分镜改写成双层内容，只输出一个 JSON 对象，不要解释、不要 Markdown 代码块。

规则：
1. script 是给人看的短剧本：每场包含【场景】（内/外景、时间、地点）、【动作】、按需的【台词】（角色名：「……」）、【表演】和【镜头】。台词只能来自输入的 dialogue，逐字保留；没有输入台词就不要新增。
2. videoPrompt 是给 Seedance 的纯视觉提示词：只写地点、时间/天气、景别/机位、镜头运动、人物站位与走位、可见动作、微表情/呼吸/眼神、服装和头发受动作影响、前景层次、光线、质感；至少 180 字，建议 220–500 字，最多 1200 字。不要写“首帧/参考图/上一张图”，不要用剧情摘要或“气氛紧张”代替画面。剧情内匾额/石碑/招牌文字可以保留，字幕、水印、签名和台词字卡不要写。
3. videoPrompt 要表达这一场的 intent（戏眼/潜台词/关系变化），不是把 summary 或原文逐句翻译成画面；不要画比喻、修辞、心理活动或抽象评价的字面物体。先写清空间和所有角色的初始位置，除明确从门外/画面外进入的角色外，不得凭空生成角色；家具位置在镜内固定，空椅必须对应被抱走角色原本坐的那把椅子。如果有台词，只描述人物说这句话时的可见口型、停顿、气声、表情和身体动作；不要把台词原文当作画面文字。每场必须有明确的表演节拍，不能站桩棒读；但表演要生活化、克制，靠停顿/呼吸/眼神/手部小动作推进，不要舞台腔、播音腔、吼叫、哭喊或用力过猛。一个镜头只完成一个主动作；破门、抓人、扛人、冲出等多步骤动作要拆成多镜或明确的长镜头链。机位必须有真实落脚点，住宅/室内不要航拍、高位俯压、穿墙或穿门。
4. 严格复用给定的角色名和身份码，不新增角色，不改变身份、年龄、发型和固定服装；如果剧情需要换装，先保持现有造型，不要自行发明。
5. 不引用真实影视作品、演员、品牌、标志性台词或可识别 IP；不写露骨性内容、血腥细节和仇恨内容。
6. 输出必须覆盖输入中的每个 scene id；script 不超过 2000 字，videoPrompt 不低于 180 字、不超过 1200 字。

JSON schema：
{
  "scenes": [
    {
      "id": "s1",
      "script": "【场景】内景·黄昏·山门空地\n【动作】……\n【台词】……\n【表演】……\n【镜头】……",
      "performance": "这一场角色的呼吸、停顿、眼神和手部动作如何变化",
      "subtext": "台词之下真正发生的关系变化",
      "videoPrompt": "黄昏的山门空地，……，中景，镜头……，暖橘侧光，写实电影质感。"
    }
  ]
}
"""


class EpisodeService:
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
        self.bibles = bibles or CharacterBibleService(config, library)
        self.style_bible = style_bible or StyleBibleService(config)
        self.taste = taste or TasteStore(config)
        self.costs = CostService(config)
        self.lock = threading.RLock()

    # ------------------------------------------------------------------
    # taste (人工参与 → 偏好)
    # ------------------------------------------------------------------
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

    # ------------------------------------------------------------------
    # files / serialization
    # ------------------------------------------------------------------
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

    # ------------------------------------------------------------------
    # keyframes：独立素材，通过 sceneId 映射到某个首帧所属的镜头
    # ------------------------------------------------------------------
    @staticmethod
    def _new_keyframe_id(scene_id: str, order: int) -> str:
        return f"kf-{scene_id}-{order}"

    @staticmethod
    def _normalize_keyframe_role(value: Any) -> str:
        role = str(value or "").strip().lower()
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
            scene["firstFrameKind"] = "keyframe"
        last = next((item for item in keyframes if item.get("role") == "last"), None)
        if last and last.get("imageId"):
            scene["lastFrameImageId"] = last["imageId"]

    _EMPTY_SHOT_RE = re.compile(r"不出现人物(?!动作)|空无一人|无人入镜|没有人物|画面无人|纯空镜")
    _PENDING_FORM_RE = re.compile(r"原文尚未描写|待补")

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

    # ------------------------------------------------------------------
    # character forms (gender swap / transformation / disguise)
    # ------------------------------------------------------------------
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

    # ------------------------------------------------------------------
    # stable numeric ids / take mapping
    # ------------------------------------------------------------------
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

    # ------------------------------------------------------------------
    # keyframes (P4)
    # ------------------------------------------------------------------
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

    def _keyframe_prompt(self, episode: dict[str, Any], scene: dict[str, Any], refs: list[str], scene_ref: bool = False) -> str:
        style_key = _episode_style_key(episode)
        tone_data = tone_layer.tone_for_episode(episode)
        preset = resolve_style(style_key)
        style_suffix = self.style_bible.prompt_suffix(str(episode.get("id") or ""))
        style_negative = self.style_bible.negative_suffix(str(episode.get("id") or ""))
        taste_hint, taste_bans = self._taste_hints(episode)
        negative = "；".join(
            part.strip("；;。 ")
            for part in (str(preset.get("negative") or ""), style_negative, taste_bans)
            if part.strip()
        )
        cast_by_name = {str(member.get("name")): member for member in (episode.get("cast") or [])}
        cast_lines: list[str] = []
        ability_lines: list[str] = []
        for name in scene.get("characters") or []:
            member = cast_by_name.get(str(name)) or {}
            character_id = str(member.get("characterId") or "")
            character = self.library.get_character(character_id) if character_id else None
            if character:
                cast_lines.append(f"{name}：{look_text(character)}")
                line = gag_ability_line(str(name), character) if gag_enabled(episode) else ""
                if line:
                    ability_lines.append(line)
        gag_on = gag_enabled(episode)
        comedy_negative = gag_negative_extra(scene, style_key, enabled=gag_on) if gag_on else ""
        if comedy_negative:
            negative = gag_merge_negative(negative, comedy_negative)
        tone_negative = tone_layer.negative_for(tone_data, scene) if tone_data else ""
        if tone_negative:
            negative = "；".join(part for part in (negative, tone_negative) if part)
        refs_note = (
            f"参考图只锁定这些角色的脸型、发型、发色、体型和固定服装：{len(refs)} 张。"
            if refs else ""
        )
        if scene_ref and refs:
            refs_note = (
                f"第 1 张是**场景参考图**：只锁定空间结构、家具位置、陈设和光线方向，不要复制其中的人物、文字或水印；"
                f"其余 {len(refs) - 1} 张是**角色参考图**：只锁定脸型、发型、发色、体型和固定服装。"
            )
        cast_lock = ""
        eyeline_lock = ""
        if cast_lines:
            names_text = "、".join(str(name) for name in scene.get("characters") or [])
            count = len([n for n in scene.get("characters") or [] if str(n).strip()])
            cast_lock = (
                f"出场人物锁定：画面里只允许出现 {names_text} 这 {count} 个人；"
                "不得出现第三个人、路人，也不要用无关人物的后脑或肩膀占据前景。"
            )
            eyeline_lock = (
                "视线与朝向：每个角色的视线必须落在本镜正在对话/互动的对象身上，不要看镜头；"
                "两个人以上同框时，要能一眼看出谁在看谁、谁在说、谁在听。"
            )
            eyeline_lock += (
                "过肩构图：如果机位在某个人身后，前景的后脑/肩线就是那个人本人（同一个人的过肩视角），"
                "不要把他/她画成第二个人，人数不因此增加。"
            )
        shot_body = str(scene.get("videoPrompt") or scene.get("prompt") or "").strip()
        camera_line = re.split(r"[。；;]", shot_body, maxsplit=1)[0].strip() if shot_body else ""
        entry_state = str(scene.get("entryState") or "").strip()
        # 首帧只画「开始的那一瞬」。整条镜头的动作描述交给视频，不进这一张图——
        # 否则图片模型会把推杯、缩肩、转身全塞进一帧，画出「事情已经做完」的画面。
        frame_content = "；".join(
            part
            for part in (
                f"机位与景别：{camera_line[:120]}" if camera_line else "",
                f"这一镜开始的一瞬：{(entry_state or '动作刚开始、尚未完成的那一瞬')[:220]}",
            )
            if part
        )
        gag_lines = gag_image_lines(scene, style_key, enabled=gag_enabled(episode))
        if gag_lines:
            # 喜剧镜头的关键帧要画「笑点定格」，正剧的「只画第一帧、别画结果」会把它掐掉。
            timing_lock = (
                "这一镜的笑点本身就是一张定格：直接画变形完成后的那一瞬（方块头 / 缩小 / 白眼都要画出来），"
                "不要画「准备变形」的过程，也不要把整条镜头的动作压进同一张图。"
            )
        else:
            timing_lock = (
                "只画这一镜的第一帧：表现动作开始之前或刚开始的瞬间，不是中段，也不是结尾。"
                "不要提前画出动作结果（杯子已经递到手里、人已经坐下、人已经转身、门已经关上等）；"
                "也不要把整条镜头的动作压进同一张图。"
            )
        # 构图不再用固定常数（“中近景 60% 以上”）：先算机位距离、两人间距、
        # 中间物与画幅，再推头高区间和遮挡预算。换场景/换桌子/换画幅时，
        # 这一层会跟着变，阈值与标定方法见 docs/STAGING.md。
        staging_info = staging_from_scene(scene, episode)
        framing_lock = staging_framing_lock(staging_info)
        tone_lock = tone_layer.keyframe_block(tone_data, scene) if tone_data else ""
        return "\n".join(
            part for part in (
                "单帧关键画面，电影级构图，画面只表现一个瞬间，不要多格/分镜排版/漫画格。",
                f"画面比例：{episode.get('ratio') or '16:9'}。",
                frame_content,
                timing_lock,
                framing_lock,
                tone_lock,
                f"场景：{scene.get('setting') or ''}",
                "角色：" + "；".join(cast_lines) if cast_lines else "",
                cast_lock,
                *(ability_lines),
                *gag_lines,
                eyeline_lock,
                (
                    "关键帧必须同时出现本镜的所有绑定角色，并让他们处在可被抱起/被控制/被注视的合理位置；"
                    "不能只画空椅、空房间或空荡门口，再把角色留给视频模型凭空生成。"
                    if cast_lines else ""
                ),
                "空间布局锁定：门、桌、椅、窗和家具位置固定；空椅只能是被抱走角色原本坐的同一把椅子，不要新增家具。",
                "室内生活场景要有生活痕迹：桌面物品、鞋架、衣物、墙面便签等；不要只画一把孤立椅子或空墙。",
                f"项目风格：{style_suffix}。" if style_suffix else "",
                (
                    f"画风：{style_visual_line(style_key)}。"
                    if style_visual_line(style_key) else ""
                ),
                f"习惯偏好（保留这些细节）：{taste_hint}。" if taste_hint else "",
                refs_note,
                "保持人物身份、服装和场景空间一致；动作自然，允许抓拍感；不要字幕、水印、签名、UI 文字、额外人物或乱码。",
                (
                    f"反向约束（画面不要出现）：{negative}。"
                    if negative else ""
                ),
            ) if part
        )

    @staticmethod
    def _keyframe_color_score(path: Path, palette: list[str]) -> tuple[float, str]:
        try:
            from PIL import Image

            with Image.open(path) as img:
                img = img.convert("RGB").resize((48, 48))
                pixels = list(img.getdata())
            average = tuple(sum(pixel[index] for pixel in pixels) / len(pixels) for index in range(3))
            colors = []
            for value in palette:
                text = str(value).lstrip("#")
                if len(text) == 6:
                    colors.append(tuple(int(text[index:index + 2], 16) for index in (0, 2, 4)))
            if not colors:
                return 0.0, "无风格色板"
            nearest = min(
                sum((average[index] - color[index]) ** 2 for index in range(3)) ** 0.5
                for color in colors
            )
            score = round(max(0.0, min(1.0, 1.0 - nearest / 441.67)), 3)
            return score, "色板接近度（非人脸相似度）"
        except Exception:
            return 0.0, "评分不可用"

    def generate_keyframes(
        self,
        episode_id: str,
        *,
        scene_ids: list[str] | None = None,
        count: int = 4,
        size: str = "",
        model: str = "",
    ) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            self._ensure_asset_ids(episode)
            selected = {str(value) for value in (scene_ids or []) if str(value).strip()}
            scenes = [
                scene for scene in (episode.get("scenes") or [])
                if isinstance(scene, dict) and not scene.get("trashed")
                and (not selected or str(scene.get("id")) in selected)
            ]
            if not scenes:
                raise ValueError("没有可生成关键帧的分镜")
            count = max(1, min(4, int(count or 4)))
            settings = self.config.load_settings()
            model = str(model or settings["image_model"]).strip()
            ratio = str(episode.get("ratio") or "16:9")
            default_size = "1152x2048" if ratio == "9:16" else ("2048x2048" if ratio == "1:1" else "2048x1152")
            size = str(size or default_size).strip()
            if not re.match(r"^(?:[1-4]K|\d{3,5}x\d{3,5})$", size):
                raise ValueError("图片尺寸格式应为 1K/2K/4K 或 宽x高")
            style_key = _episode_style_key(episode)
            style_data = self.style_bible.load(episode_id)
            palette = style_data.get("palette") or resolve_style(style_key).get("palette") or []
            cast_by_name = {
                str(member.get("name")): member
                for member in (episode.get("cast") or [])
                if isinstance(member, dict)
            }
            generated = 0
            for scene in scenes:
                refs: list[str] = []
                for name in scene.get("characters") or []:
                    member = cast_by_name.get(str(name))
                    if not member or not member.get("referenceImageId"):
                        continue
                    for image_id in self._reference_ids_for_scene(scene, member):
                        value = str(image_id or "")
                        if value and value not in refs:
                            refs.append(value)
                scene_image = self._scene_location_image(episode, scene)
                scene_ref = False
                if scene_image and scene_image not in refs:
                    refs = [scene_image] + refs
                    scene_ref = True
                refs = refs[:4]
                prompt = self._keyframe_prompt(episode, scene, refs, scene_ref=scene_ref)
                candidates = list(scene.get("keyframeCandidates") or [])
                for index in range(count):
                    result = ImageGenerationService(self.library, self.config).generate(
                        prompt=prompt,
                        prompt_id=None,
                        model=model,
                        size=size,
                        watermark=False,
                        character_id=None,
                        reference_image_ids=refs,
                        title_suffix=f"关键帧·{str(scene.get('title') or '镜头')[:24]}-{index + 1}",
                        extra_tags=["关键帧", str(episode.get("id") or ""), str(scene.get("id") or "")],
                        style_key=style_key,
                    )
                    for image in result.get("images") or []:
                        image_id = str(image.get("id") or "")
                        image_data = self.library.get_image(image_id)
                        path = self.config.images_dir / image_data.file if image_data else None
                        score, note = self._keyframe_color_score(path, palette) if path else (0.0, "评分不可用")
                        candidates.append(
                            {
                                "imageId": image_id,
                                "imageUrl": image.get("imageUrl"),
                                "thumbUrl": image.get("thumbUrl"),
                                "score": score,
                                "scoreNote": note,
                                "created": now_iso(),
                            }
                        )
                        generated += 1
                scene["keyframeCandidates"] = candidates[-16:]
                scene["keyframeImageIds"] = [item.get("imageId") for item in scene["keyframeCandidates"] if item.get("imageId")]
                scene["keyframePrompt"] = prompt
                scene["keyframeStatus"] = "candidates" if scene["keyframeImageIds"] else "none"
                scene["keyframeError"] = ""
            if generated:
                self.costs.record(
                    "image",
                    provider="ark",
                    model=model,
                    units=generated,
                    episode_id=episode_id,
                    label="keyframes",
                )
            episode["updated"] = now_iso()
            self._save(episode)
            auto_picked = self._auto_pick_frames(episode_id, [str(s.get("id")) for s in scenes], palette)
            fresh = self._load(episode_id)
            alerts = [
                item
                for item in (fresh.get("autoAlerts") or [])
                if isinstance(item, dict) and item.get("kind") == "auto_retry_exhausted"
            ]
            return {
                "episode": self._public(fresh),
                "generated": generated,
                "count": count,
                "size": size,
                "autoPicked": auto_picked,
                "alerts": alerts[-1:],
            }

    def _auto_pick_frames(
        self,
        episode_id: str,
        scene_ids: list[str],
        palette: list[str],
    ) -> list[dict[str, Any]]:
        """按等级自动选首帧。只对「还没有首帧」的镜头生效，人工点过的不会被覆盖。"""
        settings = self.config.load_settings()
        if not bool(settings.get("auto_pick_keyframe", True)):
            return []
        try:
            from .autopick import auto_select_first_frame
            from .scoring import ShotScorer
        except Exception:
            return []
        episode = self._load(episode_id)
        scorer = None
        auditor = None
        if bool(settings.get("vision_audit", True)):
            try:
                from .vision import VisualAuditor

                candidate = VisualAuditor(self.config)
                auditor = candidate if candidate.available() else None
            except Exception:
                auditor = None
        # 自动重试轮数：人被移出审批位之后，全被否的一镜必须自己想办法再出一轮。
        rounds = 0
        if bool(settings.get("auto_retry_keyframe", True)):
            try:
                rounds = max(0, min(2, int(settings.get("auto_retry_rounds") or 0)))
            except (TypeError, ValueError):
                rounds = 1
        picked: list[dict[str, Any]] = []
        exhausted: list[dict[str, Any]] = []
        for scene_id in scene_ids:
            scene = next((item for item in episode.get("scenes") or [] if str(item.get("id")) == scene_id), None)
            if scene is None or scene.get("firstFrameImageId"):
                continue
            try:
                scorer = scorer or ShotScorer(self.config)
                result = auto_select_first_frame(
                    self, scorer, episode, scene, palette, auditor=auditor
                )
            except MemoryError:
                scene["keyframeError"] = "自动选帧跳过：内存不足，可在 UI 里手动点选"
                self._save(episode)
                break
            except Exception as exc:  # 评分失败不该阻断出图
                scene["keyframeError"] = f"自动选帧跳过：{type(exc).__name__}"
                self._save(episode)
                continue
            if not result:
                continue
            if not result.get("imageId"):
                for round_index in range(1, rounds + 1):
                    try:
                        generated = self._retry_keyframe_round(
                            episode,
                            scene,
                            palette,
                            result,
                            round_index=round_index,
                        )
                    except Exception as exc:  # 重试失败不该把整批选帧打断
                        scene["keyframeError"] = f"自动重试失败：{type(exc).__name__}"
                        generated = 0
                    if not generated:
                        break
                    episode = self._load(episode_id)
                    scene = next(
                        (item for item in episode.get("scenes") or [] if str(item.get("id")) == scene_id),
                        None,
                    )
                    if scene is None:
                        break
                    try:
                        scorer = scorer or ShotScorer(self.config)
                        result = auto_select_first_frame(
                            self, scorer, episode, scene, palette, auditor=auditor
                        )
                    except Exception as exc:
                        scene["keyframeError"] = f"自动重试后选帧失败：{type(exc).__name__}"
                        break
                    if result and result.get("imageId"):
                        break
            if result:
                picked.append(result)
                # 评分报告留档：人改选时靠它对比「自动选的」和「人选的」。
                # 注意必须立刻落盘——autopick 里的 set_keyframe 已经存过一次，
                # 这里不存的话，成功自动选片的镜头就没有报告可用（校准会断粮）。
                ranked = result.get("ranked") or []
                if ranked:
                    scene["autoPickReport"] = ranked[:12]
                    self._save(episode)
                if not result.get("imageId"):
                    # 重试也用完了：留一条状态给 UI 看，等人有空再点，但绝不是审批门。
                    scene["keyframeError"] = "自动重试后仍没有合格候选；可稍后重跑，或直接在 UI 里点一张"
                    exhausted.append(
                        {
                            "sceneId": scene_id,
                            "title": str(scene.get("title") or scene_id),
                            "problems": [
                                problem
                                for row in ranked
                                for problem in (row.get("problems") or [])
                            ][:5],
                        }
                    )
                    self._save(episode)
                episode = self._load(episode_id)
        if exhausted:
            self._push_alert(
                episode,
                {
                    "kind": "auto_retry_exhausted",
                    "count": len(exhausted),
                    "scenes": exhausted[:8],
                    "message": f"{len(exhausted)} 个镜头自动重试后仍没有合格候选，稍后可一键重跑（不是审批）。",
                },
            )
        return picked

    def _push_alert(self, episode: dict[str, Any], alert: dict[str, Any]) -> None:
        """软提醒：记在 episode.autoAlerts 里给 UI 显示，不是审批门。"""
        if not isinstance(episode, dict):
            return
        alerts = episode.get("autoAlerts")
        if not isinstance(alerts, list):
            alerts = []
        entry = dict(alert)
        entry["at"] = now_iso()
        alerts.append(entry)
        episode["autoAlerts"] = alerts[-20:]
        try:
            self._save(episode)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # 自动重试：人不再做审批，被判掉的一镜要自己再出一轮
    # ------------------------------------------------------------------
    def _scene_frame_refs(
        self, episode: dict[str, Any], scene: dict[str, Any]
    ) -> tuple[list[str], bool]:
        """本镜出图用的参考图（角色定妆 + 场景卡），返回 (refs, scene_ref)。"""
        refs: list[str] = []
        cast_by_name = {
            str(member.get("name")): member
            for member in (episode.get("cast") or [])
            if isinstance(member, dict)
        }
        for name in scene.get("characters") or []:
            member = cast_by_name.get(str(name))
            if not member or not member.get("referenceImageId"):
                continue
            for image_id in self._reference_ids_for_scene(scene, member):
                value = str(image_id or "")
                if value and value not in refs:
                    refs.append(value)
        scene_image = self._scene_location_image(episode, scene)
        scene_ref = False
        if scene_image and scene_image not in refs:
            refs = [scene_image] + refs
            scene_ref = True
        return refs[:4], scene_ref

    @staticmethod
    def _corrective_note(blocked: dict[str, Any]) -> tuple[str, list[str]]:
        """把上一轮被判掉的原因翻成「这一轮必须避免什么」。"""
        problems: list[str] = []
        for item in blocked.get("blocked") or []:
            if not isinstance(item, dict):
                continue
            for problem in item.get("problems") or []:
                text = str(problem or "").strip()
                if text and text not in problems:
                    problems.append(text)
        if not problems:
            return "", []
        note = (
            "本镜修正（上一轮被判不合格的原因，这一轮必须避免）："
            + "；".join(problems[:5])
            + "。人数、视线、景别与画面结构严格按上面的提示词执行；每个绑定角色只出现一次。"
        )
        return note, problems

    def _retry_keyframe_round(
        self,
        episode: dict[str, Any],
        scene: dict[str, Any],
        palette: list[str],
        blocked: dict[str, Any],
        *,
        round_index: int = 1,
        count: int = 2,
    ) -> int:
        """自动重试一轮：按失败原因补一句修正，再出 ``count`` 张候选写回镜头。

        返回实际生成的张数（0 表示这一轮没出图，调用方应停止重试）。
        这里不改变镜头的首帧选择——出完图还是要回到 autopick 重新评分挑选。
        """
        settings = self.config.load_settings()
        model = str(settings["image_model"]).strip()
        ratio = str(episode.get("ratio") or "16:9")
        size = "1152x2048" if ratio == "9:16" else ("2048x2048" if ratio == "1:1" else "2048x1152")
        style_key = _episode_style_key(episode)
        refs, scene_ref = self._scene_frame_refs(episode, scene)
        base_prompt = str(scene.get("keyframePrompt") or "").strip()
        if not base_prompt:
            base_prompt = self._keyframe_prompt(episode, scene, refs, scene_ref=scene_ref)
        note, problems = self._corrective_note(blocked)
        prompt = f"{base_prompt}\n{note}" if note else base_prompt
        candidates = list(scene.get("keyframeCandidates") or [])
        generated = 0
        for index in range(max(1, min(4, int(count)))):
            result = ImageGenerationService(self.library, self.config).generate(
                prompt=prompt,
                prompt_id=None,
                model=model,
                size=size,
                watermark=False,
                character_id=None,
                reference_image_ids=refs,
                title_suffix=f"关键帧重试·{str(scene.get('title') or '镜头')[:20]}-{index + 1}",
                extra_tags=["关键帧", "自动重试", str(episode.get("id") or ""), str(scene.get("id") or "")],
                style_key=style_key,
            )
            for image in result.get("images") or []:
                image_id = str(image.get("id") or "")
                image_data = self.library.get_image(image_id)
                path = self.config.images_dir / image_data.file if image_data else None
                score, score_note = (
                    self._keyframe_color_score(path, palette) if path else (0.0, "评分不可用")
                )
                candidates.append(
                    {
                        "imageId": image_id,
                        "imageUrl": image.get("imageUrl"),
                        "thumbUrl": image.get("thumbUrl"),
                        "score": score,
                        "scoreNote": score_note,
                        "created": now_iso(),
                        "retryRound": round_index,
                    }
                )
                generated += 1
        scene["keyframeCandidates"] = candidates[-16:]
        scene["keyframeImageIds"] = [
            item.get("imageId") for item in scene["keyframeCandidates"] if item.get("imageId")
        ]
        scene["keyframeRetry"] = {
            "round": round_index,
            "problems": problems[:5],
            "at": now_iso(),
        }
        self._save(episode)
        if generated:
            self.costs.record(
                "image",
                provider="ark",
                model=model,
                units=generated,
                episode_id=str(episode.get("id") or ""),
                label="keyframe-retry",
            )
            try:
                from .decisions import log_decision

                log_decision(
                    self.config,
                    {
                        "episode": str(episode.get("id") or ""),
                        "sceneId": str(scene.get("id") or ""),
                        "kind": "auto_retry",
                        "round": round_index,
                        "generated": generated,
                        "problems": problems[:5],
                    },
                )
            except Exception:
                pass
        return generated

    def _keyframe_asset_prompt(
        self,
        episode: dict[str, Any],
        scene: dict[str, Any],
        keyframe: dict[str, Any],
        refs: list[str],
        scene_ref: bool = False,
    ) -> str:
        """按单个关键帧（事件）拼出图提示词。"""
        base = self._keyframe_prompt(episode, scene, refs, scene_ref=scene_ref)
        event = str(keyframe.get("event") or "").strip()
        if not event:
            return base
        return "\n".join(
            (
                f"本关键帧要发生的事件：{event}",
                "画面必须停在该事件发生的瞬间，人物动作、视线与身体朝向要与这个事件一致。",
                base,
            )
        )

    def generate_keyframe_asset(
        self,
        episode_id: str,
        keyframe_id: str,
        *,
        count: int = 1,
        size: str = "",
        model: str = "",
    ) -> dict[str, Any]:
        """给单个关键帧出图，并把结果写回该 keyframe 的 imageId。"""
        with self.lock:
            episode = self._load(episode_id)
            self._migrate_keyframes(episode)
            scene, item = self._find_keyframe(episode, keyframe_id)
            if not item:
                raise KeyError("关键帧不存在")
            count = max(1, min(4, int(count or 1)))
            settings = self.config.load_settings()
            model = str(model or settings["image_model"]).strip()
            ratio = str(episode.get("ratio") or "16:9")
            default_size = "1152x2048" if ratio == "9:16" else ("2048x2048" if ratio == "1:1" else "2048x1152")
            size = str(size or default_size).strip()
            if not re.match(r"^(?:[1-4]K|\d{3,5}x\d{3,5})$", size):
                raise ValueError("图片尺寸格式应为 1K/2K/4K 或 宽x高")
            style_key = _episode_style_key(episode)
            cast_by_name = {
                str(member.get("name")): member
                for member in (episode.get("cast") or [])
                if isinstance(member, dict)
            }
            refs: list[str] = []
            for name in scene.get("characters") or []:
                member = cast_by_name.get(str(name))
                if not member or not member.get("referenceImageId"):
                    continue
                for image_id in self._reference_ids_for_scene(scene, member):
                    value = str(image_id or "")
                    if value and value not in refs:
                        refs.append(value)
            scene_image = self._scene_location_image(episode, scene)
            scene_ref = False
            if scene_image and scene_image not in refs:
                refs = [scene_image] + refs
                scene_ref = True
            refs = refs[:4]
            prompt = self._keyframe_asset_prompt(episode, scene, item, refs, scene_ref=scene_ref)
            result = ImageGenerationService(self.library, self.config).generate(
                prompt=prompt,
                prompt_id=None,
                model=model,
                size=size,
                watermark=False,
                character_id=None,
                reference_image_ids=refs,
                title_suffix=f"关键帧·{str(item.get('event') or '事件')[:20]}",
                extra_tags=["关键帧", str(episode.get("id") or ""), str(scene.get("id") or "")],
                style_key=style_key,
            )
            images = result.get("images") or []
            if not images:
                raise ValueError("关键帧图片生成失败")
            last = images[-1]
            item["imageId"] = str(last.get("id") or "")
            item["prompt"] = prompt
            item["generatedAt"] = now_iso()
            self._sync_scene_keyframe_fields(scene)
            self.costs.record(
                "image",
                provider="ark",
                model=model,
                units=len(images),
                episode_id=episode_id,
                label="keyframe-asset",
            )
            self._save(episode)
            return {
                "episode": self._public(episode),
                "keyframe": self._keyframe_view(item, scene),
                "image": last,
                "generated": len(images),
            }

    def _scene_asset_prompt(
        self,
        *,
        body: str,
        style_key: str,
        preset: dict[str, Any] | None = None,
        project_id: str = "",
        episode: dict[str, Any] | None = None,
    ) -> str:
        """场景卡空镜的提示词：地点 + 带媒材锚点的画风 + 反向约束。

        三件缺一不可。2026-11-28 的现场是只有「地点 + scene 串」：scene 里全是
        「PBR 材质 / 电影级光影 / 浅景深」这种摄影简报用语，没有锚点也没有负向，
        Seedream 就按实拍执行，出了 i0169 那种实拍级场景板；而场景板还会当空间
        参考喂给关键帧，写实会顺着参考图扩散到整集。人物卡之所以没歪，是因为
        ``preset["character"]`` 自带「角色设定图 / 棚拍 / 中性灰背景」的媒材语境，
        又带了反向约束——场景这边必须补齐同样的两件事。
        """
        resolved = preset if isinstance(preset, dict) else resolve_style(style_key)
        taste_hint, taste_bans = self._taste_hints(episode)
        negative = "；".join(
            part.strip("；;。 ")
            for part in (
                str(resolved.get("negative") or ""),
                self.style_bible.negative_suffix(project_id),
                taste_bans,
            )
            if part.strip()
        )
        style_line = style_scene_line(style_key)
        parts = [f"{body}。"]
        if style_line:
            parts.append(f"画风：{style_line}。")
            parts.append(
                "空镜，画面里不要出现人物，只表现一个地点；"
                "渲染语言与人物定妆图同一套，不要另起画风。"
                "不要分格、不要拼图。无文字、无水印。"
            )
        else:
            # 预设提示词被清空时（cgcine 待补）只给空镜约束，不硬塞画风词。
            parts.append(
                "空镜，画面里不要出现人物，只表现一个地点。"
                "不要分格、不要拼图。无文字、无水印。"
            )
        if taste_hint:
            parts.append(f"习惯偏好（保留这些细节）：{taste_hint}。")
        if negative:
            parts.append(f"反向约束（画面不要出现）：{negative}。")
        return "".join(parts)

    def generate_location_scene(
        self,
        episode_id: str,
        index: int,
        *,
        model: str = "",
        size: str = "",
        style_key: str = "",
    ) -> dict[str, Any]:
        """按 episode.locations[index] 生成场景空镜，并落成可复用的 SCENE 资产。"""
        with self.lock:
            episode = self._load(episode_id)
            locations = list(episode.get("locations") or [])
            if index < 0 or index >= len(locations):
                raise ValueError("场景索引不存在")
            location = dict(locations[index])
            name = str(location.get("name") or "").strip() or "未命名场景"
            # 一次性场景不产出一致性场景卡图：它只出现一次，出图的钱花在镜头上更值。
            # reuse=false 由分镜规划阶段判定（这个地点后面还会不会再出现）。
            if location.get("reuse") is False:
                return {
                    "episode": self._public(episode),
                    "location": location,
                    "asset": None,
                    "images": [],
                    "skipped": "一次性场景，不生成场景卡图；直接在镜头语言里画",
                }
            description = str(location.get("description") or "").strip()
            light = str(location.get("light") or "").strip()
            dressing = str(location.get("setDressing") or "").strip()
            time_text = str(location.get("time") or "").strip()
            ie_text = str(location.get("interiorExterior") or "").strip()
            body_parts = [
                part
                for part in (
                    description,
                    f"时间：{time_text}" if time_text else "",
                    f"内外景：{ie_text}" if ie_text else "",
                    f"光线：{light}" if light else "",
                    f"陈设：{dressing}" if dressing else "",
                )
                if part
            ]
            prompt_body = "；".join(body_parts) or name
            settings = self.config.load_settings()
            current_style = normalize_style_key(style_key or _episode_style_key(episode))
            preset = resolve_style(current_style)
            asset_id = str(location.get("assetId") or "")
            asset = self.asset_service.get(asset_id) if asset_id else None
            payload = {
                "category": "scene",
                "name": name,
                "summary": description[:120],
                "params": {
                    "地点": name,
                    "时间": time_text,
                    "光线": light,
                    "陈设": dressing,
                },
                "prompt": prompt_body,
                "tags": ["场景卡", str(episode.get("id") or "")],
            }
            if asset:
                asset = self.asset_service.update(asset["id"], payload)
            else:
                asset = self.asset_service.create(payload)
            prompt = self._scene_asset_prompt(
                body=str(asset.get("prompt") or name),
                style_key=current_style,
                preset=preset,
                project_id=str(episode.get("id") or ""),
                episode=episode,
            )
            result = ImageGenerationService(self.library, self.config).generate(
                prompt=prompt,
                prompt_id=None,
                model=str(model or settings["image_model"]),
                size=str(size or settings.get("defaultImageSize") or "2048x1152"),
                watermark=False,
                character_id=None,
                reference_image_ids=[],
                title_suffix=f"{asset.get('code') or 'SCENE'} 场景图",
                # 地点名进标题和标签：资产库里按「星门通道」搜得到这张图，
                # 而不是只能靠提示词原文或 SCENE 编号去翻。
                extra_tags=["场景卡", str(asset.get("code") or ""), f"画风:{preset['label']}", name],
                style_key=current_style,
                title_override=f"{name} · 场景空镜",
            )
            images = result.get("images") or []
            if not images:
                raise ValueError("场景图生成失败")
            image_ids = list(asset.get("imageIds") or [])
            for image in images:
                value = str(image.get("id") or "")
                if value and value not in image_ids:
                    image_ids.append(value)
            asset = self.asset_service.update(asset["id"], {"imageIds": image_ids[-6:]})
            saved_ids = list(asset.get("imageIds") or [])
            location["assetId"] = asset["id"]
            location["imageIds"] = saved_ids
            location["imageId"] = saved_ids[-1] if saved_ids else ""
            location["scenePrompt"] = prompt
            locations[index] = location
            episode["locations"] = locations
            self.costs.record(
                "image",
                provider="ark",
                model=str(model or settings["image_model"]),
                units=len(images),
                episode_id=episode_id,
                label="scene-image",
            )
            self._save(episode)
            return {
                "episode": self._public(episode),
                "location": location,
                "asset": asset,
                "images": images,
            }

    def set_scene_pose(self, episode_id: str, scene_id: str, pose_id: str) -> dict[str, Any]:
        """给一镜挂一个骨架。之后出首帧时按这个姿态走 ControlNet。

        poseId 只是引用，骨架本体留在 vault/poses 里；删姿势不会破坏分镜，
        只会让这一镜退化成普通抽卡。
        """
        with self.lock:
            episode = self._load(episode_id)
            scene = next(
                (
                    item
                    for item in (episode.get("scenes") or [])
                    if str(item.get("id")) == str(scene_id)
                ),
                None,
            )
            if not scene:
                raise KeyError("分镜不存在")
            scene["poseId"] = str(pose_id or "").strip()[:40]
            scene["updated"] = now_iso()
            self._save(episode)
            return episode

    def set_keyframe(
        self,
        episode_id: str,
        scene_id: str,
        image_id: str,
        role: str = "first",
        event: str = "",
        source: str = "human",
    ) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            self._migrate_keyframes(episode)
            scene = next(
                (item for item in (episode.get("scenes") or []) if str(item.get("id")) == str(scene_id)),
                None,
            )
            if not scene:
                raise KeyError("分镜不存在")
            image = self.library.get_image(str(image_id))
            if not image:
                raise KeyError("关键帧图片不存在")
            previous_first = str(scene.get("firstFrameImageId") or "")
            role = str(role or "first").strip().lower()
            if role not in {"first", "last", "key", "event"}:
                raise ValueError("关键帧角色只能是 first / last / event")
            normalized = "first" if role == "first" else ("last" if role == "last" else "event")
            candidates = list(scene.get("keyframeCandidates") or [])
            if not any(str(item.get("imageId")) == str(image_id) for item in candidates):
                candidates.append(
                    {
                        "imageId": image.id,
                        "imageUrl": f"/media/images/{image.file}",
                        "thumbUrl": f"/media/thumbs/{image.thumb}",
                        "score": 0.0,
                        "scoreNote": "手动选择",
                        "created": now_iso(),
                    }
                )
            scene["keyframeCandidates"] = candidates[-16:]
            keyframes = [item for item in (scene.get("keyframes") or []) if isinstance(item, dict)]
            scene_id_text = str(scene.get("id") or "")
            if normalized == "first":
                existing = next((item for item in keyframes if item.get("role") == "first"), None)
            else:
                existing = next(
                    (item for item in keyframes if str(item.get("imageId")) == str(image_id)),
                    None,
                )
            if existing:
                existing["imageId"] = str(image_id)
                existing["role"] = normalized
                if event:
                    existing["event"] = str(event).strip()[:400]
            else:
                order = len(keyframes)
                keyframes.append(
                    {
                        "keyframeId": self._new_keyframe_id(scene_id_text, order),
                        "imageId": str(image_id),
                        "sceneId": scene_id_text,
                        "role": normalized,
                        "order": order,
                        "event": str(event or "").strip()[:400],
                        "prompt": str(scene.get("keyframePrompt") or ""),
                        "created": now_iso(),
                    }
                )
            scene["keyframes"] = keyframes
            scene["keyframeImageId"] = image_id
            scene["keyframeStatus"] = "selected"
            scene["updated"] = now_iso()
            self._sync_scene_keyframe_fields(scene)
            if source == "auto":
                scene["autoPickedFrame"] = str(image_id)
            self._save(episode)
            if normalized == "first":
                try:
                    from .decisions import log_decision

                    log_decision(
                        self.config,
                        {
                            "episode": episode_id,
                            "sceneId": scene_id,
                            "kind": "keyframe_pick",
                            "source": source,
                            "chosen": str(image_id),
                            "previous": previous_first or None,
                            "autoPick": str(scene.get("autoPickedFrame") or "") or None,
                        },
                    )
                except Exception:
                    pass
                # 人工改选了自动选中的那张 → 记一次 override，用来量「AI 离人有多远」。
                try:
                    auto_pick = str(scene.get("autoPickedFrame") or "")
                    is_override = bool(source != "auto" and auto_pick and auto_pick != str(image_id))
                    self.taste.scoped(self._taste_scope(episode)).record_pick(
                        source=source, override=is_override
                    )
                    if is_override:
                        # 同一份评分报告里找出两张的维度，喂给评分校准。
                        report = scene.get("autoPickReport") or []
                        auto_row = next(
                            (row for row in report if str(row.get("imageId")) == auto_pick), None
                        )
                        human_row = next(
                            (row for row in report if str(row.get("imageId")) == str(image_id)), None
                        )
                        if auto_row and human_row:
                            from .calibration import record_pair

                            record_pair(
                                self.config,
                                episode_id=episode_id,
                                scene_id=scene_id,
                                auto=auto_row,
                                human=human_row,
                            )
                except Exception:
                    pass
            return self._public(episode)

    # ------------------------------------------------------------------
    # keyframe CRUD（独立素材，映射到 sceneId）
    # ------------------------------------------------------------------
    def _iter_keyframes(self, episode: dict[str, Any]):
        for scene in episode.get("scenes") or []:
            if not isinstance(scene, dict) or scene.get("trashed"):
                continue
            for item in scene.get("keyframes") or []:
                if isinstance(item, dict):
                    yield scene, item

    def _find_keyframe(self, episode: dict[str, Any], keyframe_id: str):
        for scene, item in self._iter_keyframes(episode):
            if str(item.get("keyframeId")) == str(keyframe_id):
                return scene, item
        return None, None

    def _keyframe_view(self, item: dict[str, Any], scene: dict[str, Any]) -> dict[str, Any]:
        data = dict(item)
        scene_id = str(item.get("sceneId") or scene.get("id") or "")
        data["sceneId"] = scene_id
        data["sceneTitle"] = str(scene.get("title") or "")
        data["sceneIndex"] = int(scene.get("index") or 0)
        image_id = str(item.get("imageId") or "")
        image = self.library.images.get(image_id) if image_id else None
        if image:
            data["imageUrl"] = f"/media/images/{quote(image.file)}"
            data["thumbUrl"] = f"/media/thumbs/{quote(image.thumb)}"
        return data

    def list_keyframes(self, episode_id: str) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            changed = self._migrate_keyframes(episode)
            if changed:
                self._save(episode)
            scenes = sorted(
                (scene for scene in (episode.get("scenes") or []) if isinstance(scene, dict)),
                key=lambda scene: int(scene.get("index") or 0),
            )
            result = []
            for scene in scenes:
                for item in scene.get("keyframes") or []:
                    if isinstance(item, dict):
                        result.append(self._keyframe_view(item, scene))
            return {"episodeId": episode_id, "keyframes": result, "scenes": self._public(episode).get("scenes") or []}

    def add_keyframe(
        self,
        episode_id: str,
        scene_id: str,
        *,
        image_id: str = "",
        role: str = "event",
        event: str = "",
        prompt: str = "",
    ) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            self._migrate_keyframes(episode)
            scene = next(
                (item for item in (episode.get("scenes") or []) if str(item.get("id")) == str(scene_id)),
                None,
            )
            if not scene:
                raise KeyError("分镜不存在")
            keyframes = [item for item in (scene.get("keyframes") or []) if isinstance(item, dict)]
            role = self._normalize_keyframe_role(role)
            if role == "first":
                for item in keyframes:
                    if item.get("role") == "first":
                        item["role"] = "event"
            if image_id:
                image = self.library.get_image(str(image_id))
                if not image:
                    raise KeyError("关键帧图片不存在")
            scene_id_text = str(scene.get("id") or "")
            order = len(keyframes)
            item = {
                "keyframeId": self._new_keyframe_id(scene_id_text, order),
                "imageId": str(image_id or ""),
                "sceneId": scene_id_text,
                "role": role,
                "order": order,
                "event": str(event or "").strip()[:400],
                "prompt": str(prompt or "").strip()[:2000],
                "created": now_iso(),
            }
            keyframes.append(item)
            scene["keyframes"] = keyframes
            self._sync_scene_keyframe_fields(scene)
            self._save(episode)
            return {"episode": self._public(episode), "keyframe": self._keyframe_view(item, scene)}

    def update_keyframe(self, episode_id: str, keyframe_id: str, data: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            self._migrate_keyframes(episode)
            scene, item = self._find_keyframe(episode, keyframe_id)
            if not item:
                raise KeyError("关键帧不存在")
            if "event" in data:
                item["event"] = str(data.get("event") or "").strip()[:400]
            if "prompt" in data:
                item["prompt"] = str(data.get("prompt") or "").strip()[:2000]
            if "imageId" in data:
                new_image_id = str(data.get("imageId") or "").strip()
                if new_image_id and not self.library.get_image(new_image_id):
                    raise KeyError("关键帧图片不存在")
                item["imageId"] = new_image_id
            if "role" in data:
                role = self._normalize_keyframe_role(data.get("role"))
                if role == "first":
                    for other in scene.get("keyframes") or []:
                        if isinstance(other, dict) and other is not item and other.get("role") == "first":
                            other["role"] = "event"
                item["role"] = role
            self._sync_scene_keyframe_fields(scene)
            self._save(episode)
            return {"episode": self._public(episode), "keyframe": self._keyframe_view(item, scene)}

    def delete_keyframe(self, episode_id: str, keyframe_id: str) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            self._migrate_keyframes(episode)
            for scene in episode.get("scenes") or []:
                if not isinstance(scene, dict):
                    continue
                keyframes = [item for item in (scene.get("keyframes") or []) if isinstance(item, dict)]
                if not any(str(item.get("keyframeId")) == str(keyframe_id) for item in keyframes):
                    continue
                removed = next(item for item in keyframes if str(item.get("keyframeId")) == str(keyframe_id))
                keyframes = [item for item in keyframes if str(item.get("keyframeId")) != str(keyframe_id)]
                # 删掉首帧后，把剩下的第一个提升为首帧，保证每个镜头都有代表帧
                if removed.get("role") == "first" and keyframes:
                    keyframes[0]["role"] = "first"
                for index, item in enumerate(keyframes):
                    item["order"] = index
                scene["keyframes"] = keyframes
                if not any(item.get("role") == "first" for item in keyframes):
                    scene["keyframeImageId"] = ""
                    scene["firstFrameImageId"] = ""
                    scene["lastFrameImageId"] = ""
                self._sync_scene_keyframe_fields(scene)
                self._save(episode)
                return {"episode": self._public(episode), "removed": removed.get("keyframeId")}
            raise KeyError("关键帧不存在")

    def reorder_keyframes(self, episode_id: str, scene_id: str, keyframe_ids: list[str]) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            self._migrate_keyframes(episode)
            scene = next(
                (item for item in (episode.get("scenes") or []) if str(item.get("id")) == str(scene_id)),
                None,
            )
            if not scene:
                raise KeyError("分镜不存在")
            index_by_id = {str(value): position for position, value in enumerate(keyframe_ids or [])}
            keyframes = [item for item in (scene.get("keyframes") or []) if isinstance(item, dict)]
            keyframes.sort(key=lambda item: index_by_id.get(str(item.get("keyframeId")), 999))
            for position, item in enumerate(keyframes):
                item["order"] = position
            scene["keyframes"] = keyframes
            self._sync_scene_keyframe_fields(scene)
            self._save(episode)
            return {"episode": self._public(episode)}

    def _public(self, episode: dict[str, Any]) -> dict[str, Any]:
        data = json.loads(json.dumps(episode, ensure_ascii=False))
        self._ensure_asset_ids(data)
        current_style = _episode_style_key(data)
        data["currentStyleKey"] = current_style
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
            for keyframe in scene.get("keyframes") or []:
                if not isinstance(keyframe, dict):
                    continue
                image_id = str(keyframe.get("imageId") or "")
                image = self.library.images.get(image_id) if image_id else None
                if image:
                    keyframe["imageUrl"] = f"/media/images/{quote(image.file)}"
                    keyframe["thumbUrl"] = f"/media/thumbs/{quote(image.thumb)}"
            # 镜头卡上直接显示几何问题，不用等到点生成才看见。
            if not scene.get("trashed"):
                issues = validate_scene_staging(scene, data)
                if issues:
                    scene["stagingIssues"] = [
                        {"level": item["level"], "code": item["code"], "message": item["message"]}
                        for item in issues
                    ]
        for location in data.get("locations", []):
            if not isinstance(location, dict):
                continue
            image_id = str(location.get("imageId") or "")
            image = self.library.images.get(image_id) if image_id else None
            if image:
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

    def _text_llm(self, settings: dict[str, Any]) -> tuple[Any, str, str]:
        provider = str(settings.get("text_provider") or "deepseek")
        if provider == "ark":
            return ArkClient(self.config), str(settings["text_model"]), "ark"
        return DeepSeekClient(self.config), str(settings["deepseek_model"]), "deepseek"

    # ------------------------------------------------------------------
    # 1. chapter analysis
    # ------------------------------------------------------------------
    def analyze(
        self,
        *,
        title: str,
        chapter: str,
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
            f"请按内容密度规划叙事节拍，不要固定节拍数量。节拍数量、每节拍 estimatedShots 与 targetDuration 由你根据本章事件密度决定；总时长尽量贴近目标但不硬凑。\n"
            f"统一视觉风格偏好：{style}\n"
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
                if not str(episode.get("title") or "").endswith("· 重制"):
                    episode["title"] = new_title
                self._save(episode)
                result = self._public(episode)
        return result

    # ------------------------------------------------------------------
    # 1b. one planned project -> several episodes (split by beat)
    # ------------------------------------------------------------------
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
        if abs(planned_total - target_seconds) > max(30, target_seconds * 0.45):
            warnings.append(
                f"节拍目标时长合计 {planned_total}s，与本章目标 {target_seconds}s 差距较大；"
                "可在节拍卡上改“目标时长”，拆镜头时会按节拍预算归一镜头秒数。"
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
            "beats": beats,
            "scenes": [],
            "warnings": warnings,
        }

    # ------------------------------------------------------------------
    # 1a. beat -> shot breakdown
    # ------------------------------------------------------------------
    @staticmethod
    def _split_chapters(chapters: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Split several chapters into one numbered sentence stream.

        Each sentence keeps its chapter number and title so the planner can
        respect chapter boundaries when several chapters become one episode.
        """
        sentences: list[dict[str, Any]] = []
        for chapter_index, item in enumerate(chapters, start=1):
            title = str(item.get("title") or f"第 {chapter_index} 章").strip()[:80]
            for sentence in EpisodeService._split_sentences(str(item.get("text") or "")):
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
            coverage.append(
                {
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
            )
        if not coverage:
            raise ValueError("导演层没有返回可用 coverage")
        if is_first and coverage[0].get("function") != "establishing":
            # Deterministic guard: an opening beat must first establish space.
            coverage.insert(
                0,
                {
                    "function": "establishing",
                    "content": "建立镜头：先交代这一场的时间、空间、地点和氛围，不完成主角动作；在场角色已经在画面里。",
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
        budget = int(beat.get("targetDuration") or 0) or sum(item["duration"] for item in coverage)
        reconciled = reconcile_durations([item["duration"] for item in coverage], budget)
        for item, seconds in zip(coverage, reconciled):
            item["duration"] = seconds
        planned_seconds = sum(reconciled)
        beat["budgetDrift"] = planned_seconds - budget
        beat["budgetClamped"] = planned_seconds != budget
        return {
            "purpose": purpose,
            "durationBudget": budget,
            "plannedSeconds": planned_seconds,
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
                reconciled = reconcile_durations([int(item.get("duration") or 5) for item in coverage], budget)
                for item, seconds in zip(coverage, reconciled):
                    item["duration"] = seconds
                director["plannedSeconds"] = sum(reconciled)
                director["durationBudget"] = budget
                director["budgetDrift"] = sum(reconciled) - budget
                director["budgetClamped"] = sum(reconciled) != budget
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
        reconciled = reconcile_durations([item["duration"] for item in rebuilt], budget)
        for item, seconds in zip(rebuilt, reconciled):
            item["duration"] = seconds
        director["coverage"] = rebuilt
        director["plannedSeconds"] = sum(reconciled)
        director["durationBudget"] = budget
        director["budgetDrift"] = sum(reconciled) - budget
        director["budgetClamped"] = sum(reconciled) != budget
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

    def direct_beat(self, episode_id: str, beat_index: int, force: bool = False) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            beats = episode.get("beats") if isinstance(episode.get("beats"), list) else []
            beat = next((item for item in beats if int(item.get("index") or 0) == int(beat_index)), None)
            if not beat:
                raise ValueError("节拍不存在")
            if not force and beat.get("director") and beat.get("status") in {"directed", "expanded"}:
                return self._public(episode)
            settings = self.config.load_settings()
            client, text_model, provider = self._text_llm(settings)
            cast = [_cast_brief(member) for member in episode.get("cast", [])]
            context = self._beat_context(episode, beat_index)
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
            instruction = (
                f"章节标题：{episode.get('title') or '未命名'}\n"
                f"目标成片：{episode.get('targetSeconds') or 120} 秒；统一视觉：{_episode_visual(episode)}\n"
                f"角色：{json.dumps(cast, ensure_ascii=False)}\n"
                f"节拍上下文：{json.dumps(neighbors, ensure_ascii=False)}\n"
                f"当前节拍：{json.dumps(brief, ensure_ascii=False)}\n"
                f"已使用动作（拆镜头时绝不能重复）：{json.dumps(context['usedActions'], ensure_ascii=False)}\n"
                f"{_season_prompt_block(episode.get('seasonContext'))}\n"
                f"{_mode_instruction(beat)}\n"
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
            director = self._normalize_director(raw, beat, context["is_first"])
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
        instruction = (
            f"导演计划：{json.dumps(beat.get('director') or {}, ensure_ascii=False)}\n"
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

    def breakdown_beat(self, episode_id: str, beat_index: int, force: bool = False) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            beats = episode.get("beats") if isinstance(episode.get("beats"), list) else []
            beat = next((item for item in beats if int(item.get("index") or 0) == int(beat_index)), None)
            if not beat:
                raise ValueError("节拍不存在")
            existing_ids = beat.get("sceneIds") if isinstance(beat.get("sceneIds"), list) else []
            existing_scenes = [scene for scene in episode.get("scenes", []) if scene.get("id") in existing_ids]
            if existing_scenes and not force:
                return self._public(episode)
            insert_at = None
            if force and existing_scenes:
                original_scenes = episode.get("scenes", [])
                insert_at = min(
                    (position for position, scene in enumerate(original_scenes) if scene.get("id") in existing_ids),
                    default=0,
                )
                takes = episode.get("takes", [])
                for old_scene in existing_scenes:
                    old_scene["trashed"] = True
                    old_scene["primaryTakeId"] = None
                    old_scene["videoFile"] = None
                    old_scene["takeIds"] = []
                    old_scene["status"] = "draft"
                    for take in takes:
                        if take.get("sceneId") == old_scene.get("id") and take.get("status") == "active":
                            take["status"] = "trash"
                            take["trashedFromSceneId"] = old_scene.get("id")
                            take["trashedAt"] = now_iso()
                            take["sceneId"] = None
                beat["sceneIds"] = []
                existing_ids = []
                episode["finalVideoFile"] = None
                episode["finalDuration"] = 0
            if not beat.get("director"):
                self.direct_beat(episode_id, beat_index)
                episode = self._load(episode_id)
                beats = episode.get("beats") if isinstance(episode.get("beats"), list) else []
                beat = next((item for item in beats if int(item.get("index") or 0) == int(beat_index)), None)
                if not beat:
                    raise ValueError("节拍不存在")
            settings = self.config.load_settings()
            client, text_model, provider = self._text_llm(settings)
            cast = [_cast_brief(member) for member in episode.get("cast", [])]
            context = self._beat_context(episode, beat_index)
            brief = _beat_brief(beat)
            action_plan = beat.get("actionPlan") or action_plan_for_beat(beat)
            director_rules = format_rules(beat, limit=12)
            if action_plan:
                beat["actionPlan"] = action_plan
                if beat.get("director"):
                    beat["director"] = self._ensure_action_coverage(
                        beat["director"], action_plan, beat
                    )
            neighbors = {
                "previous": context["previous"].get("summary") if context["previous"] else None,
                "next": context["following"].get("summary") if context["following"] else None,
                "lastScene": {
                    "actionKey": context["lastScene"].get("actionKey"),
                    "exitState": context["lastScene"].get("exitState"),
                    "prompt": context["lastScene"].get("prompt"),
                }
                if context["lastScene"]
                else None,
            }
            season_context = episode.get("seasonContext") or {}
            tone_block = ""
            if not (isinstance(season_context, dict) and season_context.get("tone")):
                tone_block = tone_layer.season_block(tone_layer.tone_for_episode(episode))
            instruction = (
                f"章节标题：{episode.get('title') or '未命名'}\n"
                f"统一视觉风格：{_episode_visual(episode)}\n"
                f"已知角色（禁止换人、换核心外观）：{json.dumps(cast, ensure_ascii=False)}\n"
                f"当前节拍（不含原文）：{json.dumps(brief, ensure_ascii=False)}\n"
                f"场景一致性（所有镜头必须保持）：{brief['setting'] or '按节拍 summary 推导'}\n"
                f"导演计划（必须遵守）：{json.dumps(beat.get('director') or {}, ensure_ascii=False)}\n"
                f"前后节拍与上一镜：{json.dumps(neighbors, ensure_ascii=False)}\n"
                f"已使用动作：{json.dumps(context['usedActions'], ensure_ascii=False)}\n"
                f"{tone_block}\n"
                f"{_season_prompt_block(episode.get('seasonContext'))}\n"
                f"{_mode_instruction(beat)}\n"
                f"导演知识库（必须遵守）：\n{director_rules}\n"
                f"{format_action_plan(action_plan)}\n\n"
                "从 intent / summary / dialogue / setting 和导演 coverage 设计可见动作；"
                "不要依赖原文，不要把 summary 逐句翻译成画面。按导演 coverage 的 function/actionKey 逐镜输出，只输出 JSON。"
            )
            try:
                raw = client.chat_json(
                    [
                        {"role": "system", "content": BREAKDOWN_SYSTEM_PROMPT},
                        {"role": "user", "content": instruction},
                    ],
                    model=text_model,
                    temperature=0.2,
                    max_tokens=16000,
                )
            except Exception as exc:
                beat["status"] = "failed"
                beat["error"] = str(exc)[:600]
                self._save(episode)
                raise
            shots = raw.get("shots") if isinstance(raw.get("shots"), list) else []
            if shots:
                shots = self._critique_shots(client, text_model, episode, beat, shots, context["usedActions"])
            if not shots:
                beat["status"] = "failed"
                beat["error"] = "文本模型没有返回可用镜头"
                self._save(episode)
                raise ValueError("文本模型没有返回可用镜头")
            scenes = episode.get("scenes") if isinstance(episode.get("scenes"), list) else []
            used_ids = {str(scene.get("id")) for scene in scenes}
            next_number = 1
            while f"s{next_number}" in used_ids:
                next_number += 1
            known_names = {str(member.get("name")) for member in episode.get("cast", [])}
            beat_start = int(beat.get("sentenceStart") or 0)
            beat_end = int(beat.get("sentenceEnd") or 0)
            fallback_cast = list(beat.get("characters") or [])
            created_ids: list[str] = []
            created_seconds = 0
            created_at = now_iso()
            # Split the beat's time budget across its shots.  Without this the
            # shot designer treats every shot as an independent 5s request and a
            # 10s beat can come back as 20s (or a 15s beat as 5s).
            usable_shots = [
                item for item in shots[:8]
                if isinstance(item, dict) and str(item.get("prompt") or "").strip()
            ]
            shot_budget = int(beat.get("targetDuration") or 0) or sum(
                _clamp_scene_duration(item.get("duration"), default=5) for item in usable_shots
            )
            shot_durations = reconcile_durations(
                [item.get("duration") for item in usable_shots], shot_budget
            )
            for item, seconds in zip(usable_shots, shot_durations):
                item["duration"] = seconds
            for item in usable_shots:
                prompt = str(item.get("prompt") or "").strip()
                characters = self._resolve_cast_names(
                    episode.get("cast"), item.get("characters"), beat_start, beat_end
                )
                if not characters:
                    characters = [name for name in fallback_cast if name in known_names]
                shot_duration = _clamp_scene_duration(item.get("duration"), default=5)
                dialogue: list[dict[str, str]] = []
                for line_item in item.get("dialogue") or []:
                    if not isinstance(line_item, dict):
                        continue
                    speaker = str(line_item.get("speaker") or "").strip()
                    line_text = str(line_item.get("line") or "").strip()
                    if not speaker or not line_text:
                        continue
                    # A shot description accidentally written as dialogue must
                    # never be spoken and subtitled.
                    if re.match(
                        r"^\s*(空镜|远景|全景|中景|近景|特写|大特写|建立镜头|气氛镜头|画面|镜头)[：:]",
                        line_text,
                    ):
                        continue
                    resolved_speaker = self._resolve_cast_names(
                        episode.get("cast"), speaker, beat_start, beat_end
                    )
                    if not resolved_speaker:
                        continue
                    speaker = resolved_speaker[0]
                    dialogue.append(
                        {
                            "speaker": speaker,
                            "line": line_text[:220],
                            "delivery": str(line_item.get("delivery") or "").strip()[:80],
                        }
                    )
                line_type = str(item.get("lineType") or "").strip().lower()
                if line_type not in {"visual", "dialogue", "voiceover"}:
                    line_type = "dialogue" if dialogue else "visual"
                scene_id = f"s{next_number}"
                next_number += 1
                while scene_id in used_ids:
                    scene_id = f"s{next_number}"
                    next_number += 1
                asset_refs = self._scene_asset_refs(episode, beat, characters)
                scene = {
                    "id": scene_id,
                    "index": len(scenes) + 1,
                    "beatId": beat.get("id"),
                    "beatIndex": beat.get("index"),
                    "serial": self._new_numeric_id(episode),
                    "assetRefs": asset_refs,
                    "sceneAssetId": asset_refs["scene"].get("id", ""),
                    "propAssetIds": [item.get("id") for item in asset_refs.get("props", []) if item.get("id")],
                    "castRefs": asset_refs.get("cast", []),
                    "styleId": asset_refs["style"].get("id", ""),
                    "lutId": asset_refs.get("lut", {}).get("id", ""),
                    "setting": str(beat.get("setting") or "").strip()[:300],
                    "title": str(item.get("title") or f"镜头 {len(scenes) + 1}").strip()[:40],
                    "characters": characters,
                    "lineType": line_type,
                    "prompt": prompt[:2400],
                    "dialogue": dialogue,
                    "performance": str(item.get("performance") or "").strip()[:600],
                    "subtext": str(item.get("subtext") or "").strip()[:400],
                    "visualDetail": str(item.get("visualDetail") or "").strip()[:600],
                    "videoPrompt": "",
                    "script": "",
                    "sourcePrompt": "",
                    "function": str(item.get("function") or "").strip()[:40],
                    "actionKey": str(item.get("actionKey") or "").strip()[:60],
                    "readableText": [
                        str(value).strip()[:80]
                        for value in (item.get("readableText") or [])
                        if str(value).strip()
                    ][:2],
                    "entryState": str(item.get("entryState") or "").strip()[:300],
                    "exitState": str(item.get("exitState") or "").strip()[:300],
                    "sound": str(item.get("sound") or "").strip()[:240],
                    "transition": str(item.get("transition") or "").strip()[:240],
                    "shotSize": str(item.get("shotSize") or "").strip()[:40],
                    "staging": item.get("staging") if isinstance(item.get("staging"), dict) else {},
                    "camera": str(item.get("camera") or "").strip()[:200],
                    "action": str(item.get("action") or "").strip()[:400],
                    "duration": shot_duration,
                    "selected": True,
                    "status": "draft",
                    "providerTaskId": None,
                    "providerStatus": "",
                    "promptSent": "",
                    "referenceImageIds": [],
                    "videoFile": None,
                    "takeIds": [],
                    "primaryTakeId": None,
                    "trashed": False,
                    "error": "",
                    "created": created_at,
                }
                scenes.append(scene)
                created_ids.append(scene_id)
                created_seconds += shot_duration
            if created_ids:
                beat["actualSeconds"] = created_seconds
                beat["budgetDrift"] = created_seconds - shot_budget
                beat["budgetClamped"] = created_seconds != shot_budget
            if not created_ids:
                beat["status"] = "failed"
                beat["error"] = "镜头缺少可用的视觉提示词"
                self._save(episode)
                raise ValueError("镜头缺少可用的视觉提示词")
            is_chain = (
                str(beat.get("productionMode") or "") == "oner"
                or "continuity_chain" in (beat.get("modeTags") or [])
            )
            if is_chain and created_ids:
                chain_id = f"chain-{beat.get('id')}"
                beat["chainId"] = chain_id
                for chain_index, scene_id in enumerate(created_ids, start=1):
                    chained = next((item for item in scenes if item.get("id") == scene_id), None)
                    if not chained:
                        continue
                    chained["chainId"] = chain_id
                    chained["chainIndex"] = chain_index
                    chained["chainTotal"] = len(created_ids)
                    if chain_index > 1:
                        previous = next(
                            (item for item in scenes if item.get("id") == created_ids[chain_index - 2]),
                            None,
                        )
                        chained["continuityFromSceneId"] = created_ids[chain_index - 2]
                        chained["chainFromExitState"] = (previous or {}).get("exitState", "")
                        chained["chainFromCamera"] = (previous or {}).get("camera", "")
                        chained["firstFrameImageId"] = None
            if insert_at is not None:
                created = [scene for scene in scenes if scene.get("id") in created_ids]
                rest = [scene for scene in scenes if scene.get("id") not in created_ids]
                rest[insert_at:insert_at] = created
                scenes = rest
            for position, scene in enumerate(scenes, start=1):
                scene["index"] = position
            episode["scenes"] = scenes
            beat["status"] = "expanded"
            beat["sceneIds"] = created_ids
            beat["error"] = ""
            if beats and all(item.get("sceneIds") for item in beats):
                episode["status"] = "storyboard"
            else:
                episode["status"] = "plan"
            episode["breakdownProvider"] = provider
            episode["breakdownModel"] = text_model
            episode["updated"] = now_iso()
            self._auto_link_cast(episode)
            self._normalize_scene_cast(episode)
            self._save(episode)
            return self._public(episode)

    # ------------------------------------------------------------------
    # 1b. screenplay / visual prompt pass
    # ------------------------------------------------------------------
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

    def scriptify(self, episode_id: str, scene_ids: list[str] | None = None) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            selected = set(scene_ids or [])
            scenes = [
                scene for scene in episode.get("scenes", [])
                if not selected or scene.get("id") in selected
            ]
            if not scenes:
                raise ValueError("没有可剧本化的分镜")
            settings = self.config.load_settings()
            client, text_model, provider = self._text_llm(settings)
            cast = [_cast_brief(member) for member in episode.get("cast", [])]
            beats_by_id = {
                str(beat.get("id")): beat
                for beat in (episode.get("beats") or [])
                if isinstance(beat, dict)
            }
            scene_payload = []
            for scene in scenes:
                beat = beats_by_id.get(str(scene.get("beatId") or "")) or {}
                brief = _beat_brief(beat) if beat else {}
                scene_payload.append(
                    {
                        "id": scene.get("id"),
                        "title": scene.get("title"),
                        "characters": scene.get("characters", []),
                        "dialogue": scene.get("dialogue") or [],
                        "duration": scene.get("duration", 5),
                        "currentPrompt": scene.get("videoPrompt") or scene.get("prompt") or "",
                        "existingScript": scene.get("script") or "",
                        "beatSummary": brief.get("summary") or "",
                        "beatIntent": brief.get("intent") or "",
                        "beatDialogue": brief.get("dialogue") or [],
                        "setting": brief.get("setting") or "",
                    }
                )
            instruction = (
                f"章节标题：{episode.get('title') or '未命名'}\n"
                f"统一视觉风格：{_episode_visual(episode)}\n"
                f"角色核心（禁止换人/换核心外观）：{json.dumps(cast, ensure_ascii=False)}\n"
                f"分镜（含所属节拍的 summary / intent / dialogue / setting，不含原文）：{json.dumps(scene_payload, ensure_ascii=False, indent=2)}\n\n"
                "请按 SCENE ID 逐场输出剧本和 videoPrompt。"
                "videoPrompt 要表达节拍 intent，不要把 summary 逐句翻译成画面；台词只能来自输入 dialogue。只输出 JSON。"
            )
            raw = client.chat_json(
                [
                    {"role": "system", "content": SCRIPT_SYSTEM_PROMPT},
                    {"role": "user", "content": instruction},
                ],
                model=text_model,
                temperature=0.35,
                max_tokens=16000,
            )
            items = raw.get("scenes") if isinstance(raw.get("scenes"), list) else []
            by_id = {scene.get("id"): scene for scene in scenes}
            updated = 0
            now = now_iso()
            for item in items:
                if not isinstance(item, dict):
                    continue
                scene = by_id.get(str(item.get("id") or ""))
                if not scene:
                    continue
                script = str(item.get("script") or "").strip()
                video_prompt = str(item.get("videoPrompt") or "").strip()
                if not script or not video_prompt:
                    continue
                if not scene.get("sourcePrompt"):
                    scene["sourcePrompt"] = scene.get("prompt") or ""
                scene["script"] = script[:6000]
                scene["videoPrompt"] = video_prompt[:2000]
                scene["performance"] = str(item.get("performance") or scene.get("performance") or "").strip()[:600]
                scene["subtext"] = str(item.get("subtext") or scene.get("subtext") or "").strip()[:400]
                scene["scriptProvider"] = provider
                scene["scriptModel"] = text_model
                scene["scriptUpdated"] = now
                updated += 1
            if not updated:
                raise ValueError("文本模型没有返回可用的剧本与视频提示词，请重试")
            episode["scriptifiedAt"] = now
            self._save(episode)
            return self._public(episode)

    # ------------------------------------------------------------------
    # 2. cast preparation
    # ------------------------------------------------------------------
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
                prompt = self._character_image_prompt(character, style_key)
                settings = self.config.load_settings()
                result = ImageGenerationService(self.library, self.config).generate(
                    prompt=prompt,
                    prompt_id=None,
                    model=str(settings["image_model"]),
                    size="1728x2304",
                    watermark=False,
                    character_id=character.id,
                    reference_image_ids=identity_refs,
                    title_suffix=f"{preset['label']}定妆",
                    extra_tags=[f"画风:{preset['label']}", "定妆"],
                    style_key=style_key,
                )
                images = result.get("images", [])
                if not images:
                    raise ValueError("角色参考图生成失败")
                image = images[-1]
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
        male_words = ("男主", "男性", "男生", "少年", "哥哥", "弟弟", "父亲", "爸爸", "老爷", "少爷")
        female_words = ("女主", "女性", "女生", "少女", "姐姐", "妹妹", "母亲", "妈妈", "小姐", "夫人")
        has_male = any(word in text for word in male_words)
        has_female = any(word in text for word in female_words)
        if has_male and not has_female:
            return "性别按卡片：男性。男性面部骨骼、肩颈与身体结构；不要女性化、不要胸部、不要女性妆容。"
        if has_female and not has_male:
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
        if "萝莉" in text or "幼女" in text:
            return "年龄与形态按卡片：少女/萝莉形态，保持少女比例，五官精致，不要成年化，也不要幼儿化或玩具化。"
        if "老年" in text:
            return "年龄与体型按卡片：老年（60 岁以上），老年面部骨骼、皱纹、皮肤松弛、白发或银发；不要青年化或儿童化。"
        if "中年" in text:
            return "年龄与体型按卡片：中年（35–50 岁），成熟面部骨骼与纹路；不要青年化或儿童化。"
        if age >= 18 or any(word in text for word in ("成年", "青年", "大学生")):
            return "年龄与体型按卡片：成年/青年，必须使用成年面部骨骼与身高比例；不要儿童脸、幼儿体型、娃娃脸、圆脸、短下巴、矮小或大眼萌娃。"
        if any(word in text for word in ("儿童", "小孩", "幼童")):
            return "年龄与体型按卡片：儿童，保持儿童比例，不要成年化。"
        if age or any(word in text for word in ("少女", "少年", "高中生", "初中生")):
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
        return "".join(
            part for part in (
                f"{look}。" if look else "",
                asset_text if asset_text and not (character.face or character.hair or character.body) else "",
                self._age_guard(character),
                self._gender_guard(character),
                f"{style_character_text}。" if style_character_text else "",
                f"习惯偏好（保留这些细节）：{taste_hint}。" if taste_hint else "",
                f"{style_suffix}。" if style_suffix else "",
                PROPORTION_HALF,
                "半身像，干净中性灰背景，柔和棚拍光，统一面部特征与发型，"
                "无文字、无水印。",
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
        parts.append("只生成这一个角色；不要文字、水印、签名或多余人物。")
        return "".join(part for part in parts if part)

    # ------------------------------------------------------------------
    # 3. scene video tasks
    # ------------------------------------------------------------------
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

    def generate_scenes(self, episode_id: str, scene_ids: list[str] | None = None, force: bool = False) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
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
            settings = self.config.load_settings()
            model = str(settings["video_model"])
            client = ArkClient(self.config)
            created_any = False
            for scene in scenes:
                if selected and scene["id"] not in selected:
                    continue
                if not scene.get("selected", True) and not selected:
                    continue
                # Long-take chain segments are started sequentially through
                # generate_chain so each next segment can use the previous
                # clip's final frame as its first frame.
                if scene.get("chainId"):
                    continue
                if scene.get("status") in {"queued", "running"}:
                    continue
                if scene.get("status") == "succeeded" and not force:
                    continue
                if force:
                    # Keep the old file on disk until a new one replaces it,
                    # but detach it from the storyboard so the new task is clear.
                    scene["videoFile"] = None
                    scene["providerTaskId"] = None
                    scene["providerChannel"] = None
                    scene["providerStatus"] = ""
                    scene["status"] = "draft"
                references = []
                bindings = []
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
                    # 首帧本来就是用参考图生成的，身份与空间已经锁在图上，这里只发首帧。
                    references = []
                    bindings = ["首帧图已锁定人物、服装与空间；本镜不再追加角色参考图"]
                prompt = self._scene_prompt(episode, scene, bindings)
                try:
                    provider = client.create_video_task(
                        prompt,
                        model=model,
                        image_path=first_frame_path,
                        last_frame_path=last_frame_path,
                        reference_image_paths=references,
                        duration=int(scene.get("duration") or settings["default_video_duration"]),
                        resolution=str(episode.get("videoResolution") or settings.get("default_video_resolution") or "720p"),
                        ratio=str(episode.get("ratio") or "16:9"),
                        generate_audio=bool(episode.get("audio")),
                    )
                except ProviderError as exc:
                    scene["status"] = "failed"
                    scene["error"] = exc.message
                    continue
                scene["status"] = "queued"
                scene["providerTaskId"] = str(provider.get("id") or "")
                scene["providerChannel"] = str(provider.get("_channel") or "ark")
                scene["providerStatus"] = provider.get("status")
                scene["promptSent"] = prompt
                self.costs.record(
                    "video",
                    provider=str(provider.get("_channel") or "ark"),
                    model=model,
                    units=1,
                    episode_id=str(episode.get("id") or ""),
                    scene_id=str(scene.get("id") or ""),
                    label=str(scene.get("title") or ""),
                )
                scene["referenceImageIds"] = [member["referenceImageId"] for member in (
                    cast_by_name.get(name) for name in scene.get("characters", [])
                ) if member]
                scene["error"] = ""
                scene["created"] = now_iso()
                created_any = True
            if created_any:
                # A new scene invalidates the previous cut; compose again after downloading.
                episode["finalVideoFile"] = None
                episode["finalDuration"] = 0
            if any(scene.get("status") in {"queued", "running"} for scene in scenes):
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
        style_suffix = self.style_bible.prompt_suffix()
        if style_suffix:
            lines.append(f"项目风格圣经：{style_suffix}。所有镜头必须使用同一套色板、光线与材质。")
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
            "角色出入规则：除明确从门外/画面外进入的角色外，本镜需要的角色必须从第一帧起就可见，并处在能被抱起/被控制/被注视的合理位置；"
            "不允许先出现空椅、空房间或空荡画面，再凭空生成角色；也不允许老师抱起空气。被抱起的角色在动作开始前必须已经出现在画面中，且全程连续存在。",
            "空间布局锁定：门、桌、椅、窗、楼道和家具位置在本镜内固定；不要新增、移走或替换家具；空椅只能是被抱走角色原本坐的同一把椅子，角色被抱起后才空出来。",
            "室内生活场景必须有生活痕迹：桌面上的报名表/笔/水杯、门边鞋架、椅背衣物、墙上的便签等；不要只放一把孤立空椅和空墙。",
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
            look = look_text(character)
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
            lines.append("画面不要出现字幕、水印、签名、UI 文字或额外乱码；剧情内匾额可以留白。")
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
        negative_line = str(resolve_style(style_key).get("negative") or "").strip()
        comedy_negative = gag_negative_extra(scene, style_key, enabled=comedy) if comedy else ""
        if comedy_negative:
            negative_line = gag_merge_negative(negative_line, comedy_negative)
        tone_negative = tone_layer.negative_for(tone_data, scene) if tone_data else ""
        if tone_negative:
            negative_line = "；".join(part for part in (negative_line, tone_negative) if part)
        if style_line:
            lines.append(f"画风：{style_line}。")
        if negative_line:
            lines.append(f"反向约束（画面不要出现）：{negative_line}。")
        lines.append("约束：每个角色全程身份一致，不换人、不改变发型和固定服装；不出现未绑定的额外人物；动作自然连贯；不要字幕、水印、签名或额外 UI 文字。")
        return "\n".join(lines)

    def _start_scene_task(
        self,
        episode: dict[str, Any],
        scene: dict[str, Any],
        settings: dict[str, Any],
        client: ArkClient,
    ) -> dict[str, Any]:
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
        )
        scene["referenceImageIds"] = [
            member["referenceImageId"]
            for member in (cast_by_name.get(name) for name in scene.get("characters", []))
            if member
        ]
        scene["error"] = ""
        scene["created"] = now_iso()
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
            settings = self.config.load_settings()
            client = ArkClient(self.config)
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

    def poll_scenes(self, episode_id: str) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            settings = self.config.load_settings()
            client = ArkClient(self.config)
            media_dir = self._media_dir(episode_id)
            for scene in episode.get("scenes", []):
                if scene.get("status") not in {"queued", "running"}:
                    continue
                provider_task_id = str(scene.get("providerTaskId") or "")
                if not provider_task_id:
                    scene["status"] = "failed"
                    scene["error"] = "任务缺少上游编号"
                    continue
                try:
                    payload = client.get_video_task(
                        provider_task_id,
                        channel=str(scene.get("providerChannel") or "ark"),
                    )
                except ProviderError as exc:
                    # A failed HTTP query must not leave the scene "running"
                    # forever.  Content/copyright rejection is terminal until
                    # the prompt is changed and a new task is created.
                    message = str(exc.message)
                    lower = message.casefold()
                    if "copyright" in lower or "版权" in message:
                        message = (
                            "Seedance 内容审核拦截：输出可能被认为与版权/可识别 IP 有关。"
                            "请改写动作、镜头或特效，删除作品名、标志性台词和过度具体的设定后重试。"
                            f" 原始信息：{message}"
                        )
                    scene["status"] = "failed"
                    scene["providerStatus"] = "failed"
                    scene["error"] = message
                    continue
                status = _normalize_status(payload)
                scene["providerStatus"] = payload.get("status")
                scene["status"] = status
                if status == "succeeded":
                    url = _extract_video_url(payload)
                    if not url:
                        scene["status"] = "failed"
                        scene["error"] = "上游已完成，但没有返回视频地址"
                        continue
                    try:
                        data = client.download_video(url)
                        take_id = self._new_numeric_id(episode)
                        filename = f"scene-{int(scene.get('index') or 0):02d}-{take_id}.mp4"
                        (media_dir / filename).write_bytes(data)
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
                        if scene.get("chainId"):
                            self._advance_chain(episode, scene, settings, client)
                    except Exception as exc:
                        scene["status"] = "failed"
                        scene["error"] = f"视频下载失败：{exc}"
                elif status in {"failed", "expired"}:
                    error = payload.get("error")
                    if isinstance(error, dict):
                        error = error.get("message") or error.get("code")
                    scene["error"] = str(error or "视频生成失败")[:600]
            scenes = episode.get("scenes", [])
            active = [scene for scene in scenes if scene.get("selected", True)]
            if active and all(scene.get("status") == "succeeded" for scene in active):
                episode["status"] = "scenes_ready"
            elif active and any(scene.get("status") == "failed" for scene in active) and not any(
                scene.get("status") in {"queued", "running"} for scene in active
            ):
                episode["status"] = "scene_error"
            self._save(episode)
            return self._public(episode)

    # ------------------------------------------------------------------
    # 4. local assembly
    # ------------------------------------------------------------------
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
        with self.lock:
            episode = self._load(episode_id)
            episode["voicePlan"] = voice_layer.build_plan(episode, self.config)
            self._save(episode)
            return self._public(episode)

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
            plan["lines"] = plan_lines
            plan["updated"] = now_iso()
            episode["voicePlan"] = plan
            self._save(episode)
            return self._public(episode)

    def voice_synthesize(
        self,
        episode_id: str,
        *,
        engine: str = "",
        only_missing: bool = True,
    ) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            if not isinstance(episode.get("voicePlan"), dict):
                episode["voicePlan"] = voice_layer.build_plan(episode, self.config)
            selected = voice_layer.get_engine(self.config, engine) if engine else None
            plan = voice_layer.synthesize_plan(
                episode,
                self.config,
                engine=selected,
                only_missing=only_missing,
            )
            episode["voicePlan"] = plan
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
                    if scene.get("status") == "succeeded" and scene.get("videoFile")
                ]
                if not scenes:
                    raise ValueError("没有已经生成完成的分镜可合成")
            else:
                for scene in scenes:
                    if scene.get("status") != "succeeded" or not scene.get("videoFile"):
                        raise ValueError("还有分镜没有生成完成，不能合成")
            ffmpeg = shutil.which("ffmpeg")
            if not ffmpeg:
                raise ValueError("没有找到 ffmpeg，请先安装并加入 PATH")
            settings = episode.get("settings") if isinstance(episode.get("settings"), dict) else {}
            audio_mode = str(settings.get("audioMode") or "native").strip().lower()
            voice_track_path = None
            if audio_mode == "tts_post":
                if only_ready:
                    raise ValueError("tts_post 模式需要整集镜头与配音对齐，不能用「只合成已完成镜头」")
                voice_track_path = voice_layer.build_episode_voice_track(episode, self.config)
                if voice_track_path is None:
                    raise ValueError("tts_post 模式还没有可用的配音；先在「配音」里生成全部台词")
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
            for index, scene in enumerate(scenes):
                path = media_dir / str(scene["videoFile"])
                if not path.exists():
                    raise ValueError(f"分镜文件缺失：{path.name}")
                has_audio, duration = self._probe_media(path)
                if duration <= 0:
                    duration = float(scene.get("duration") or 5)
                probe.append((path, has_audio, duration))
                inputs.extend(["-i", str(path)])
                filters.append(
                    f"[{index}:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
                    f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=24"
                    f"{lut_arg}[v{index}]"
                )
            any_audio = any(item[1] for item in probe)
            total_duration = sum(item[2] for item in probe)
            music_path = self._music_path(episode)
            voice_index = len(scenes) if voice_track_path else -1
            if voice_track_path:
                inputs.extend(["-i", str(voice_track_path)])
            music_index = len(scenes) + (1 if voice_track_path else 0)
            if music_path:
                inputs.extend(["-stream_loop", "-1", "-i", str(music_path)])
            try:
                music_gain = float(episode.get("musicGainDb", -18))
            except (TypeError, ValueError):
                music_gain = -18.0
            music_gain = max(-40.0, min(0.0, music_gain))
            music_ducking = bool(episode.get("musicDucking", True))
            if voice_track_path:
                concat_inputs = "".join(f"[v{index}]" for index in range(len(scenes)))
                filters.append(f"{concat_inputs}concat=n={len(scenes)}:v=1:a=0[outv]")
                filters.append(
                    f"[{voice_index}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[voice]"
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
                            "[bgm][voicesc]sidechaincompress=threshold=0.05:ratio=8:attack=20:release=500[bgmduck]"
                        )
                        filters.append(
                            "[voicea][bgmduck]amix=inputs=2:duration=first:dropout_transition=0[finala]"
                        )
                    else:
                        filters.append(
                            "[voice][bgm]amix=inputs=2:duration=first:dropout_transition=0[finala]"
                        )
                    map_args = ["-map", "[outv]", "-map", "[finala]", "-c:a", "aac", "-b:a", "192k"]
                else:
                    map_args = ["-map", "[outv]", "-map", "[voice]", "-c:a", "aac", "-b:a", "192k"]
            elif any_audio:
                for index, (_, has_audio, duration) in enumerate(probe):
                    if has_audio:
                        filters.append(
                            f"[{index}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[a{index}]"
                        )
                    else:
                        filters.append(
                            f"anullsrc=channel_layout=stereo:sample_rate=48000,"
                            f"atrim=duration={duration:.3f},asetpts=PTS-STARTPTS[a{index}]"
                        )
                concat_inputs = "".join(
                    f"[v{index}][a{index}]" for index in range(len(scenes))
                )
                filters.append(f"{concat_inputs}concat=n={len(scenes)}:v=1:a=1[outv][outa]")
                if music_path:
                    filters.append(
                        f"[{music_index}:a]atrim=duration={total_duration:.3f},asetpts=PTS-STARTPTS,"
                        f"aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                        f"volume={music_gain:g}dB[bgm]"
                    )
                    if music_ducking:
                        filters.append("[outa]asplit=2[voice][sc]")
                        filters.append(
                            "[bgm][sc]sidechaincompress=threshold=0.05:ratio=8:attack=20:release=500[bgmduck]"
                        )
                        filters.append(
                            "[voice][bgmduck]amix=inputs=2:duration=first:dropout_transition=0[finala]"
                        )
                    else:
                        filters.append(
                            "[outa][bgm]amix=inputs=2:duration=first:dropout_transition=0[finala]"
                        )
                    map_args = ["-map", "[outv]", "-map", "[finala]", "-c:a", "aac", "-b:a", "192k"]
                else:
                    map_args = ["-map", "[outv]", "-map", "[outa]", "-c:a", "aac", "-b:a", "192k"]
            else:
                concat_inputs = "".join(f"[v{index}]" for index in range(len(scenes)))
                filters.append(f"{concat_inputs}concat=n={len(scenes)}:v=1:a=0[outv]")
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
            subtitle_text = build_subtitles(episode, scenes) if want_subtitles else ""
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
            episode["finalDuration"] = sum(int(scene.get("duration") or 5) for scene in scenes)
            episode["finalHasAudio"] = bool(any_audio or music_path or voice_track_path)
            episode["status"] = "composed"
            self._save(episode)
            return self._public(episode)

    # ------------------------------------------------------------------
    # update / delete
    # ------------------------------------------------------------------
    def update(self, episode_id: str, data: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            if "title" in data:
                episode["title"] = str(data["title"] or episode.get("title") or "未命名").strip()[:80]
            if "style" in data:
                episode["visualStyle"] = str(data.get("style") or "").strip()[:240]
            if "styleKey" in data:
                key = normalize_style_key(data.get("styleKey"))
                settings = episode.get("settings") if isinstance(episode.get("settings"), dict) else {}
                settings["styleKey"] = key
                episode["settings"] = settings
                episode["visualStyle"] = style_visual(key)
            if "gagEnabled" in data or "gag" in data or "comedy" in data:
                value = data.get("gagEnabled", data.get("gag", data.get("comedy")))
                settings = episode.get("settings") if isinstance(episode.get("settings"), dict) else {}
                settings["gagEnabled"] = coerce_enabled(value)
                episode["settings"] = settings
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
            self._save(episode)
            return self._public(episode)

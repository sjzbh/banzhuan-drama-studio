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


NARRATION_KINDS = ("visual", "dialogue", "text", "graphic", "voiceover", "cut")
NARRATION_LABELS = {
    "visual": "画面",
    "dialogue": "台词",
    "text": "画面文字",
    "voiceover": "旁白",
    "cut": "可删",
}

# 混音末级（带配音时）：只剩限幅。
# 响度归一在「对白轨」上做（voice.master_voice_track：压缩 + 限幅 + 静态增益到 -16 LUFS），
# 这样混音阶段没有动态压/归一，BGM 的 ducking 才不会被抹平。
MIX_MASTER_CHAIN = "alimiter=limit=0.891:level=false"


def _beat_sentences(episode: dict[str, Any], beat: dict[str, Any], limit: int = 60) -> list[dict[str, Any]]:
    """这一拍覆盖的原文句子（带序号）。叙述分诊只按这些序号输出，避免改写原文。"""
    sentences = episode.get("sentences") if isinstance(episode.get("sentences"), list) else []
    try:
        start = int(beat.get("sentenceStart") or 0)
        end = int(beat.get("sentenceEnd") or 0)
    except (TypeError, ValueError):
        start = end = 0
    picked = [
        item
        for item in sentences
        if isinstance(item, dict) and start <= int(item.get("index") or 0) <= end
    ]
    if not picked:
        text = str(beat.get("sourceText") or "").strip()
        parts = [part for part in re.split(r"(?<=[。！？!?])", text) if part.strip()] if text else []
        picked = [{"index": index, "text": part.strip()} for index, part in enumerate(parts, start=1)]
    return [
        {"index": int(item.get("index") or 0), "text": str(item.get("text") or "").strip()}
        for item in picked
    ][:limit]


def _normalize_narration(raw: dict[str, Any], sentences: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把模型的分诊结果对齐到真实句子：越界序号丢掉，kind 兜底成 visual。"""
    known = {int(item["index"]): item["text"] for item in sentences}
    lines: list[dict[str, Any]] = []
    seen: set[int] = set()
    items = raw.get("lines") if isinstance(raw.get("lines"), list) else []
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            index = int(item.get("s"))
        except (TypeError, ValueError):
            continue
        text = known.get(index)
        if not text or index in seen:
            continue
        seen.add(index)
        kind = str(item.get("kind") or "").strip().lower()
        if kind not in NARRATION_KINDS:
            kind = "visual"
        entry = {
            "s": index,
            "text": str(text)[:120],
            "kind": kind,
            "note": str(item.get("note") or "").strip()[:120],
        }
        if kind == "graphic":
            # 程序制图层要留下类型和字段，下游渲染器靠它选画法。
            note = entry["note"]
            guess = ""
            for name in ("panel", "notice", "newspaper", "ledger", "letter", "sign", "scoreboard"):
                if name in note.lower():
                    guess = name
                    break
            entry["graphicType"] = str(item.get("graphicType") or guess or "panel").strip().lower()[:24]
            fields = item.get("fields")
            if isinstance(fields, list) and fields:
                entry["fields"] = [
                    [str(pair[0])[:24], str(pair[1])[:40]]
                    for pair in fields
                    if isinstance(pair, (list, tuple)) and len(pair) == 2
                ][:16]
        lines.append(entry)
    lines.sort(key=lambda item: item["s"])
    return lines


def _cap_voiceover(lines: list[dict[str, Any]], limit: int = 1) -> list[dict[str, Any]]:
    """门禁：超出预算的旁白句降级成画面，并留下降级理由。"""
    kept = 0
    capped: list[dict[str, Any]] = []
    for item in lines:
        if item.get("kind") == "voiceover":
            if kept >= limit:
                item = dict(item)
                item["kind"] = "visual"
                item["note"] = f"门禁降级：每拍最多 {limit} 句旁白。" + str(item.get("note") or "")
            else:
                kept += 1
        capped.append(item)
    return capped


def _narration_counts(lines: list[dict[str, Any]]) -> dict[str, int]:
    counts = {kind: 0 for kind in NARRATION_KINDS}
    for item in lines:
        kind = str(item.get("kind") or "")
        if kind in counts:
            counts[kind] += 1
    return counts


def _graphic_candidates(sentences: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[int, dict[str, Any]]]:
    """规则预判程序制图块：返回 (块列表, 句号→块)。

    这一层是**确定性**的：连续字段块、公文句、头条组直接判死，不靠模型自觉。
    模型漏判就在事后强制纠回来（见 triage_narration）。
    """
    texts = [str(item.get("text") or "") for item in sentences]
    try:
        blocks = detect_graphic_blocks(texts)
    except Exception as exc:  # 判定器不该拖垮分诊
        LOGGER.warning("程序制图预判失败，跳过：%s", exc)
        return [], {}
    mapping: dict[int, dict[str, Any]] = {}
    for block in blocks:
        for position in block.get("sentences") or []:
            if 0 <= position < len(sentences):
                mapping[int(sentences[position]["index"])] = block
    return blocks, mapping


def _graphic_hint(blocks: list[dict[str, Any]], sentences: list[dict[str, Any]]) -> str:
    if not blocks:
        return ""
    parts = []
    for block in blocks[:8]:
        first = sentences[block["start"]]["index"] if block["start"] < len(sentences) else "?"
        last = sentences[block["end"]]["index"] if block["end"] < len(sentences) else "?"
        parts.append(f"S{first}–S{last} → {block['type']}（{block['confidence']}）")
    return (
        "规则预判（硬性）：以下句子是程序制图候选，必须判成 graphic，不许判 visual/text：\n"
        + "；".join(parts)
    )


def _force_graphic(lines: list[dict[str, Any]], mapping: dict[int, dict[str, Any]]) -> int:
    """把模型漏判的 graphic 强制补上；返回纠正条数。"""
    fixed = 0
    for line in lines:
        block = mapping.get(int(line.get("s") or 0))
        if not block or line.get("kind") == "graphic":
            continue
        line["kind"] = "graphic"
        line["graphicType"] = block["type"]
        line["note"] = ("规则预判：" + str(block["type"]) + "；" + str(line.get("note") or ""))[:120]
        fixed += 1
    return fixed


def _narration_block(beat: dict[str, Any]) -> str:
    """把这一拍的叙述分诊写成 prompt 硬约束；没有分诊就返回空串。"""
    data = beat.get("narration") if isinstance(beat.get("narration"), dict) else None
    lines = data.get("lines") if isinstance(data, dict) else None
    if not isinstance(lines, list) or not lines:
        return ""
    buckets: dict[str, list[str]] = {}
    graphics: list[str] = []
    for item in lines:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "")
        text = str(item.get("text") or "").strip()
        if kind in NARRATION_KINDS and text:
            buckets.setdefault(kind, []).append(text[:60])
            if kind == "graphic":
                kind_tag = str(item.get("graphicType") or "panel")
                graphics.append(f"[{kind_tag}] {text[:50]}")
    if not buckets:
        return ""
    rules: list[str] = []
    if buckets.get("visual"):
        rules.append("必须拍成画面（不许写成旁白或台词）：" + " / ".join(buckets["visual"][:6]))
    if buckets.get("dialogue"):
        rules.append("交给在场角色说出来（注意知情范围）：" + " / ".join(buckets["dialogue"][:6]))
    if buckets.get("text"):
        rules.append("做成画面内文字（报纸/告示/招牌，每条 ≤12 字）：" + " / ".join(buckets["text"][:6]))
    if graphics:
        rules.append(
            "做成程序绘制的界面/文书图层（**不写进画面提示词、不交给生图模型**；"
            "镜头只拍人物看它/用它/被它影响）：" + " / ".join(graphics[:6])
        )
    if buckets.get("voiceover"):
        rules.append("只允许这些做旁白（每拍最多 1 句、≤20 字）：" + " / ".join(buckets["voiceover"][:2]))
    if buckets.get("cut"):
        rules.append("不拍、不念：" + " / ".join(buckets["cut"][:6]))
    return "叙述分诊（必须遵守）：\n" + "\n".join(rules)


def prop_lock_lines(episode: dict[str, Any], scene: dict[str, Any]) -> tuple[list[str], list[str]]:
    """把这一镜用到的道具按「必画 / 禁止画法」拆成两行提示词。

    以前只写「道具卡（黑面包棍）：外形…颜色…」，模型看到"面包"就画金黄法棍。
    现在把**禁画清单**单独列出，并塞进反向约束——这才是真正管住形状的那一句。
    """
    props = {
        str(item.get("id") or ""): item
        for item in (episode.get("props") or [])
        if isinstance(item, dict)
    }
    lines: list[str] = []
    banned: list[str] = []
    for prop_id in scene.get("propAssetIds") or []:
        prop = props.get(str(prop_id))
        if not prop:
            continue
        name = str(prop.get("name") or prop_id).strip()
        lock = str(prop.get("visualLock") or "").strip()
        if not lock:
            bits = []
            if prop.get("description"):
                bits.append(f"外形：{prop.get('description')}")
            if prop.get("material"):
                bits.append(f"材质：{prop.get('material')}")
            if prop.get("color"):
                bits.append(f"颜色：{prop.get('color')}")
            lock = "；".join(bits)
        if lock:
            lock = lock.strip().rstrip("。；;，,")
            lines.append(
                f"道具锁（{name}）：{lock[:260]}。"
                f"本镜每一帧都必须保持这个外形、颜色和材质，任何镜头都不许漂移、不许换成同类常见物。"
            )
        forbidden = [str(item).strip() for item in (prop.get("forbidden") or []) if str(item).strip()]
        if forbidden:
            banned.append(f"{name}不要画成：" + "、".join(forbidden[:6]))
    if banned:
        lines.append("道具禁止画法（最容易画错的地方）：" + "；".join(banned) + "。")
    return lines, banned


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


def _location_usage(episode: dict[str, Any], name: str) -> int:
    """这个地点在已有节拍/分镜里出现了几次。

    `reuse` 是分析模型猜的，会猜错（ep0008 的集市被 19 个镜头用到，却被标成
    reuse=false）。这个计数是确定性的兜底：用得多的场景，不该按一次性场景跳过
    场景卡图。
    """
    clean = str(name or "").strip()
    if not clean:
        return 0
    count = sum(
        1
        for beat in (episode.get("beats") or [])
        if isinstance(beat, dict) and str(beat.get("location") or "").strip() == clean
    )
    count += sum(
        1
        for scene in (episode.get("scenes") or [])
        if isinstance(scene, dict) and clean in str(scene.get("setting") or "")
    )
    return count


def _recompute_location_reuse(
    locations: list[dict[str, Any]], beats: list[dict[str, Any]]
) -> None:
    """按实际节拍用量修正 reuse：被两个以上节拍用到的地点一定不是一次性的。"""
    usage: dict[str, int] = {}
    for beat in beats:
        if not isinstance(beat, dict):
            continue
        name = str(beat.get("location") or "").strip()
        if name:
            usage[name] = usage.get(name, 0) + 1
    for location in locations:
        if not isinstance(location, dict):
            continue
        name = str(location.get("name") or "").strip()
        if name and usage.get(name, 0) > 1:
            location["reuse"] = True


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


def _strip_style_phrase(text: Any, phrase: str) -> Any:
    """把已经烤进文本里的旧画风描述抠掉，避免切完画风还残留旧风格词。"""
    if not isinstance(text, str) or not text or not phrase:
        return text
    if phrase not in text:
        return text
    cleaned = text.replace(phrase, "")
    cleaned = re.sub(r"[；;]\s*[；;]+", "；", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    return cleaned.strip(" ；;，,、")


def _beat_has_spoken_dialogue(beat: dict[str, Any]) -> bool:
    """这一拍里有没有"有人在说话"的台词。

    注意：分析模型经常把名词（十常侍、阿父）塞进 dialogue，speaker 是空的，
    那不是台词。只有带 speaker 的才算有人说话，否则照旧按原文校验人物。
    """
    for line in beat.get("dialogue") or []:
        if isinstance(line, dict) and str(line.get("speaker") or "").strip():
            return True
    return False


def visual_asset_counts(episode: dict[str, Any]) -> dict[str, int]:
    """数一遍这个项目里"带画风"的资产：参考图 / 关键帧 / 视频。

    切画风能不能无缝，取决于这些数字，而不是"有没有节拍"——节拍是纯文本，
    重排一次就换过来了，不会损失出图/出视频的钱。
    """
    scenes = [
        item for item in (episode.get("scenes") or [])
        if isinstance(item, dict) and not item.get("trashed")
    ]
    cast = [item for item in (episode.get("cast") or []) if isinstance(item, dict)]
    beats = [item for item in (episode.get("beats") or []) if isinstance(item, dict)]
    keyframes = sum(
        1 for item in scenes
        if item.get("keyframeImageId")
        or item.get("firstFrameImageId")
        or (item.get("keyframeImageIds") or [])
    )
    videos = sum(1 for item in scenes if item.get("videoFile") or item.get("primaryTakeId"))
    cast_refs = sum(
        1 for item in cast
        if item.get("referenceImageId") or item.get("referenceThumbUrl")
    )
    directed = sum(
        1 for item in beats
        if item.get("director")
        or str(item.get("status") or "") in {"directed", "expanded"}
    )
    return {
        "beats": len(beats),
        "directed": directed,
        "cast": len(cast),
        "castRefs": cast_refs,
        "scenes": len(scenes),
        "keyframes": keyframes,
        "videos": videos,
    }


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


def shot_cap_for_budget(budget: Any, minimum: int = SCENE_MIN_DURATION) -> int:
    """一个节拍最多能放几个镜头：预算 ÷ 单镜最短秒数。

    视频模型单镜下限 4 秒，所以 20 秒的节拍最多 5 镜。给 7 个 coverage 时
    ``reconcile_durations`` 只能把 20 秒悄悄撑成 28 秒——节拍预算就失效了。
    导演定 coverage、拆镜定镜头数、写盘前兜底，三处都按这个上限收口。
    """
    try:
        seconds = int(budget)
    except (TypeError, ValueError):
        seconds = 0
    return max(1, seconds // max(1, minimum))


# 合并优先级：数值越小越先被并进邻镜。过场/插入/反应本来就是短节拍，
# 先并它们，别把长台词并掉。
_COVERAGE_MERGE_PRIORITY = {
    "transition": 0,
    "insert": 1,
    "reaction": 2,
    "establishing": 3,
    "action": 4,
    "dialogue": 5,
    "climax": 6,
}


def _coverage_weight(item: dict[str, Any]) -> int:
    return _COVERAGE_MERGE_PRIORITY.get(str(item.get("function") or "action"), 4)


def _merge_coverage_pair(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    """把两个相邻 coverage 并成一个连续动作链，保留两边的可见信息。"""
    def _join(field: str, sep: str = "；") -> str:
        parts = [str(left.get(field) or "").strip(), str(right.get(field) or "").strip()]
        return sep.join(part for part in parts if part)

    merged = dict(left)
    # 保留更早的那一镜的功能与动作键，后面的内容并进同一条动作链。
    merged["content"] = _join("content")[:800]
    merged["performance"] = _join("performance")
    merged["camera"] = (str(left.get("camera") or "").strip() or str(right.get("camera") or "").strip())[:240]
    merged["shotSize"] = (str(left.get("shotSize") or "").strip() or str(right.get("shotSize") or "").strip())[:60]
    merged["lighting"] = (str(left.get("lighting") or "").strip() or str(right.get("lighting") or "").strip())[:240]
    merged["foreground"] = _join("foreground", " / ")[:240]
    merged["sound"] = _join("sound", "、")[:200]
    merged["text"] = (str(left.get("text") or "").strip() or str(right.get("text") or "").strip())[:80]
    merged["transition"] = str(right.get("transition") or left.get("transition") or "").strip()[:200]
    try:
        merged["duration"] = int(left.get("duration") or 5) + int(right.get("duration") or 5)
    except (TypeError, ValueError):
        merged["duration"] = 10
    return merged


def merge_coverage_to_cap(coverage: list[Any], cap: int) -> list[dict[str, Any]]:
    """coverage 超过节拍能放下的镜数时，按优先级合并相邻项（顺序不变）。

    这是兜底：导演按上限写就不会走到这里。真走到这里时优先并过场/插入/反应，
    再并最短的一对，尽量让长台词独占镜头；不删内容、不丢首尾。
    """
    items = [dict(item) for item in coverage if isinstance(item, dict)]
    if cap <= 0 or len(items) <= cap:
        return items
    while len(items) > cap:
        best_index = 0
        best_score: tuple[Any, ...] | None = None
        for index in range(len(items) - 1):
            left, right = items[index], items[index + 1]
            weight = max(_coverage_weight(left), _coverage_weight(right))
            try:
                seconds = int(left.get("duration") or 5) + int(right.get("duration") or 5)
            except (TypeError, ValueError):
                seconds = 10
            score = (weight, seconds, index)
            if best_score is None or score < best_score:
                best_index, best_score = index, score
        items[best_index:best_index + 2] = [
            _merge_coverage_pair(items[best_index], items[best_index + 1])
        ]
    return items


def shot_budget_line(budget: Any, speech_seconds: Any = None) -> str:
    """给导演/拆镜提示词用的预算硬约束（模型自己算不出 4 秒下限的后果）。"""
    try:
        seconds = int(budget)
    except (TypeError, ValueError):
        seconds = 0
    if seconds <= 0:
        return ""
    cap = shot_cap_for_budget(seconds)
    spoken = ""
    try:
        spoken_seconds = round(float(speech_seconds or 0), 1)
    except (TypeError, ValueError):
        spoken_seconds = 0.0
    if spoken_seconds > 0:
        spoken = (
            f"这一拍的台词按语速要念 {spoken_seconds} 秒（不是估算，是按字数和 delivery 量的）："
            "长句独占一个 6–10 秒的镜头，别把两句塞进一镜，也别把长句拆到语气断掉。"
        )
    return (
        f"本拍时长预算：{seconds} 秒；单镜 {SCENE_MIN_DURATION}–{SCENE_MAX_DURATION} 秒，"
        f"所以这一拍最多 {cap} 个镜头（{seconds}÷{SCENE_MIN_DURATION}）。{spoken}"
        "每镜的秒数要有理由：取 max(台词按语速、运镜跨度、动作段数、特写读图)；"
        "单镜最少 4 秒，所以**不要给纯环境单独一个镜头**——把它压进首镜的起幅"
        "（航拍/大远景 → 前景擦镜 → 落幅到人物，落幅后带第一句台词）；"
        "特写/插入也优先并进相邻镜头的末段，只有读图（报纸/通告/面板）才单独一镜。"
        f"所有 duration 之和必须等于 {seconds} 秒。"
    )


def allocate_shot_durations(
    items: list[dict[str, Any]],
    budget: Any,
    *,
    minimum: int = SCENE_MIN_DURATION,
    maximum: int = SCENE_MAX_DURATION,
    pad: float = 0.5,
) -> tuple[list[int], int]:
    """先让每一镜都能"成立"，再把剩下的秒数分给画面。

    每镜下限不再只看台词，而是四件事取最大（见 `timing.shot_floor`）：
    **台词 / 运镜 / 动作 / 特写读图**。所以航拍俯冲落到人物那一镜会自己挣到 5–6 秒，
    不需要再单独给环境一个 4 秒空镜；而眼睛特写、铜章、读报这些也会拿到该有的时间。

    - 预算比下限之和短时，把这一拍**加长**（返回值第二项 > 预算），不压语速、不砍动作；
    - 预算有富余时，按模型给的权重分余量，单镜不超过 15 秒。

    返回 ``(每个镜头的秒数, 实际合计)``。
    """
    if not items:
        return [], 0
    count = len(items)
    floors: list[int] = []
    for item in items:
        info = timing_layer.shot_floor(item)
        floor = int(info.get("floor") or minimum)
        floors.append(min(maximum, max(minimum, floor)))
    try:
        total = int(budget or 0)
    except (TypeError, ValueError):
        total = 0
    total = max(minimum * count, min(maximum * count, total))
    base = sum(floors)
    if total < base:
        # 内容装不下：这一拍变长，不压语速、不砍动作。
        total = base
    spare = total - base
    durations = list(floors)
    if spare > 0:
        weights: list[float] = []
        for item, floor in zip(items, floors):
            wanted = _clamp_scene_duration(item.get("duration"), default=5) if isinstance(item, dict) else 5
            if isinstance(item, dict):
                try:
                    semantic_seconds = float(item.get("semanticSeconds") or 0)
                except (TypeError, ValueError):
                    semantic_seconds = 0.0
                if semantic_seconds > 0:
                    # 语义 beat 级剪辑时长是这一镜的节奏参考（生成下限仍由 floor 决定）
                    wanted = max(wanted, int(math.ceil(min(SCENE_MAX_DURATION, semantic_seconds))))
            weights.append(max(0.0, float(wanted) - floor) + 0.5)
        weight_sum = sum(weights) or 1.0
        for index, weight in enumerate(weights):
            durations[index] = min(maximum, floors[index] + int(spare * weight / weight_sum))
        # 取整余量 + 上限回收
        diff = total - sum(durations)
        order = sorted(range(count), key=lambda i: weights[i], reverse=True)
        guard = 0
        while diff and guard < 10000:
            moved = False
            for index in order:
                if diff > 0 and durations[index] < maximum:
                    durations[index] += 1
                    diff -= 1
                    moved = True
                elif diff < 0 and durations[index] > floors[index]:
                    durations[index] -= 1
                    diff += 1
                    moved = True
                if not diff:
                    break
            guard += 1
            if not moved:
                break
    return durations, sum(durations)


ACTION_MOTIFS = (
    "敲手指", "指节敲", "敲", "点两下", "指尖点", "转笔", "搓硬币", "摸下巴",
    "推眼镜", "撩头发", "挑眉", "点头",
)


def action_motifs(episode: dict[str, Any], exclude_beat: str = "") -> list[str]:
    """这一集里已经用过的手部/表情母题。

    拆镜模型有个顽固习惯：每个对话镜头都让人物"敲两下""点两下"手指。
    把已经用过的母题列出来，明确禁止再用；通用小动作全章最多一次。
    """
    found: list[str] = []
    for scene in episode.get("scenes") or []:
        if not isinstance(scene, dict) or scene.get("trashed"):
            continue
        if exclude_beat and str(scene.get("beatId") or "") == str(exclude_beat):
            continue
        text = " ".join(
            str(scene.get(key) or "") for key in ("action", "performance", "prompt")
        )
        for motif in ACTION_MOTIFS:
            if motif in text and motif not in found:
                found.append(motif)
    return found


def _warn_once(episode: dict[str, Any], key: str, text: str) -> None:
    """同一条提醒只写一次（反复重拆不要越堆越多）。"""
    if not isinstance(episode, dict):
        return
    warnings = episode.setdefault("warnings", [])
    if any(key in str(item) for item in warnings):
        return
    warnings.append(text)


def beat_speech_seconds(beat: dict[str, Any] | None) -> float:
    """一拍里真正要开口的台词总时长（说话人为空的旁白/图形不算）。"""
    if not isinstance(beat, dict):
        return 0.0
    lines = [
        item
        for item in (beat.get("dialogue") or [])
        if isinstance(item, dict) and str(item.get("speaker") or "").strip()
    ]
    return round(speech_layer.lines_seconds(lines), 2)


def plan_beat_durations(
    beats: list[dict[str, Any]],
    target_seconds: Any,
    *,
    duration: int = 5,
    warnings: list[str] | None = None,
) -> tuple[int, float]:
    """规划层：把节拍时长归一到目标时长，但绝不压到台词秒数以下。

    返回 ``(归一后的总秒数, 台词总秒数)``。装不下目标时长时只报警，不动台词。
    """
    notes = warnings if warnings is not None else []
    try:
        target = int(target_seconds or 0)
    except (TypeError, ValueError):
        target = 0
    planned = sum(int(beat.get("targetDuration") or duration) for beat in beats)
    floors: list[int] = []
    for beat in beats:
        speech = beat_speech_seconds(beat)
        beat["speechSeconds"] = speech
        floors.append(int(math.ceil(speech + 2.0)) if speech else 0)
    speech_total = round(sum(float(beat.get("speechSeconds") or 0) for beat in beats), 2)
    if target and planned and (planned > target * 1.15 or planned < target * 0.85):
        factor = target / planned
        for beat, floor in zip(beats, floors):
            current = int(beat.get("targetDuration") or duration)
            scaled = max(5, min(60, int(round(current * factor / 5.0)) * 5))
            beat["durationPlanned"] = current
            beat["targetDuration"] = max(floor, scaled)
        planned = sum(int(beat.get("targetDuration") or duration) for beat in beats)
        notes.append(
            f"节拍目标时长已按本章目标 {target}s 归一（归一后合计 {planned}s）；"
            "如果节拍仍偏多，优先合并纯描写/过场节拍，不要靠压缩每个事件。"
        )
    # 兜底：任何情况下都不许低于台词下限
    for beat, floor in zip(beats, floors):
        if floor and int(beat.get("targetDuration") or 0) < floor:
            beat["targetDuration"] = floor
    planned = sum(int(beat.get("targetDuration") or duration) for beat in beats)
    if target and speech_total and planned > target * 1.15:
        notes.append(
            f"按语速，这些台词本身要 {speech_total}s；加上画面，{len(beats)} 拍实际需要 "
            f"{planned}s（目标 {target}s）。要压回目标只能删/合并台词，"
            "程序不会替你把台词念快。"
        )
    return planned, speech_total


def effective_beat_budget(beat: dict[str, Any] | None) -> tuple[int, float]:
    """这一拍实际该有多少秒：节拍预算 vs 台词按语速念完需要的时间，取大的。

    返回 ``(预算秒数, 台词秒数)``。台词是硬下限——预算给少了不压语速，加时长。
    """
    if not isinstance(beat, dict):
        return 0, 0.0
    try:
        budget = int(beat.get("targetDuration") or 0)
    except (TypeError, ValueError):
        budget = 0
    speech = beat_speech_seconds(beat)
    if speech:
        budget = max(budget, int(math.ceil(speech + 2.0)))
    return budget, speech


def _prompt_budget(beat: dict[str, Any] | None) -> tuple[int, float]:
    """写进提示词的 (秒数, 台词秒数)；和真正分配时长用的是同一套数。"""
    return effective_beat_budget(beat)


def _format_srt_time(seconds: float) -> str:
    total_ms = max(0, int(round(float(seconds) * 1000)))
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def build_subtitles(
    episode: dict[str, Any],
    scenes: list[dict[str, Any]] | None = None,
    config: Any = None,
) -> str:
    """Turn per-shot dialogue into an SRT for the composed episode.

    Seedance renders the actual speech, so timing here is an estimate: each
    shot gets its own window and the lines inside it are split by character
    count (about 3 chars/second).  Only shots carrying dialogue contribute.
    旁白（scene.narration）单独占本场开头一小段，前缀「旁白：」。

    有独立配音轨时以**实测音频时长**为准（``voicePlan``），并且按成片里镜头
    的实际时长推进，而不是按计划时长。
    """
    if scenes is None:
        scenes = [
            scene for scene in (episode.get("scenes") or [])
            if isinstance(scene, dict) and scene.get("selected", True) and not scene.get("trashed")
        ]
    voice_srt = voice_layer.build_voice_subtitles(episode, scenes, config)
    if voice_srt:
        return voice_srt
    # 成片按实际播放长度推进：已生成镜头按素材/useWindow，未生成才退回计划时长。
    play = voice_layer.scene_play_seconds(episode, config) if config is not None else {}
    cues: list[tuple[float, float, str]] = []
    cursor = 0.0
    for scene in scenes:
        duration = max(0.4, float(play.get(str(scene.get("id") or "")) or scene.get("duration") or 5))
        narration_text = str(scene.get("narration") or "").strip().replace("\n", " ")
        if narration_text:
            # 旁白时间按语速（含标点停顿）算，别按字数拍脑袋
            span = min(
                max(1.2, speech_layer.line_seconds(narration_text)),
                max(1.2, duration - 0.3),
            )
            cues.append(
                (
                    cursor + 0.1,
                    min(cursor + duration - 0.05, cursor + 0.1 + span),
                    f"旁白：{narration_text}",
                )
            )
        lines = [
            line for line in (scene.get("dialogue") or [])
            if isinstance(line, dict) and str(line.get("line") or "").strip()
        ]
        if lines:
            texts = [str(line.get("line") or "").strip().replace("\n", " ") for line in lines]
            # 字幕停留时间跟语速走：长句/慢语气给更长，快嘴短句压短
            weights = [
                max(0.8, speech_layer.line_seconds(text, line.get("delivery")))
                for text, line in zip(texts, lines)
            ]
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
2. 先分层再拆拍：环境/人物/道具/过场是资产，进 locations / characters / props，不占节拍时间。
   节拍只收“剧情进度”：谁想要什么、做了什么决定/动作、信息/关系/状态发生了什么变化。
   - 纯环境、纯人物出场/外形、纯心理/旁白、纯过场：不进节拍。
   - 场景/地点/焦点人物变化本身不构成新节拍；需要新场景时，把 establishing 作为该事件节拍开头的 1–2 秒插入。
   - 人物首次露脸/外形揭示，除非它改变剧情（伪装被识破、身份暴露），否则进人物卡，不单独成拍。
   - 只有“状态变化”才是事件：面包砸下、门被踹开、灯灭、雨停、人群突然安静、某人做出决定、说出关键信息。
   - 同一事件跨多句描写时合并；不同事件按“目标/阻碍/转折/结果”拆连续子节拍。
   - 前史/背景/设定说明（前世、家世、世界观、报纸内容）如果是旁白/内心/说明文字，进人物卡/旁白，不占节拍；只有本章当下发生的动作/决定/信息揭示才成拍。需要闪回时，最多给 1 个短节拍/插入，不要把整段前史逐条拍。
   - 报纸/公告/面板等信息：如果只是信息展示，进道具卡/旁白；只有“看到信息→做出决定”才成拍；信息蒙太奇压缩在 1 个短节拍内。
   - 纯描写句子可以并入相邻事件节拍的 sentence 范围（作为 setting 来源），但不得因此增加节拍或时长。
2b. 节拍的 characters 只能填**该节拍 sentenceStart–sentenceEnd 原文里点名、或明确在做动作**的角色；范围内没有角色（片头词、旁白、纯环境、群像过场）就填空数组 []。禁止为了让主角“露个脸”把主角塞进旁白/片头/环境拍——那会让导演凭空拍一个原文没有的人物镜头。
3. 同一事件预计超过 40 秒或超过 4 个镜头时，按“目标/阻碍/转折/结果”拆子节拍，不要按“换场景/换焦点”拆。普通短事件合并，避免碎切。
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
13. 节拍预算（硬约束）：目标总时长 T 秒。
   - 事件节拍数量控制在 max(3, round(T/12)) 左右（T=60 → 5 左右；T=120 → 10 左右；T=300 → 20 左右）；不要为了凑时长增加纯描写/过场节拍。
   - 所有节拍的 targetDuration 之和必须接近 T（上下浮动不超过约 15%）；estimatedShots × 单镜头时长也要接近 T。
   - 内容不够 T 时，宁可缩短总时长或让事件节拍更长，不得新增环境/人物/过场节拍来凑。
   - 纯描写 0s；establishing 1–2s 插入首拍，不单独占 5s。
14. 每个节拍必须提供准确的 sentenceStart/sentenceEnd 和 summary；服务端会按句子范围自动截取连续原文作为 sourceText，不要让你重复输出原文。summary 只负责快速浏览，写清楚这一节拍“谁想要什么、发生了什么、关系/信息如何变化”，80–160 字；**只写事件/状态变化，不写环境、外形、过场描写**，那些进 setting/locations/characters。
15. 不允许用 summary 代替原文；sentenceStart/sentenceEnd 必须准确覆盖该节拍的连续原句。sourceText 只用于人工追溯和定位（找出问题视频对应哪段原文），**不会进入镜头语言或人物卡提示词**；镜头语言请依赖 summary / intent / dialogue / setting 来表达意图。
20. 空间与动作必须可拍：先建立房间/楼道/家具位置，再发生动作；除明确从门外/画面外进入的角色外，角色不能凭空出现。一个 5 秒镜头只完成一个主动作，破门、抓人、扛人、冲出等多步骤动作要拆成多镜或明确的长镜头链。机位必须有真实落脚点，住宅/室内不要航拍、高位俯压、穿墙或穿门。
16. 每个节拍输出 intent：写这一拍的戏眼、潜台词和关系变化——谁在掩饰、争夺、害怕或让步，观众应该感到什么。不要复述 summary，不要写镜头、景别或动作设计。
17. 每个节拍输出 dialogue：只放这一拍原文里引号内的台词，逐字保留；speaker 用角色名，判断不出就留空；没有台词就返回空数组。不要把旁白、心理活动、动作说明改写成台词。
17b. 每个有台词的节拍同时输出 semanticBeats（语义 beat 表，表演/镜头层）：**一个语义 beat = 一次意图变化，不是一句话**；一句台词可拆 1–4 个，边界是破折号、转折词、反问、称呼变化、话题切换、动作插入；空台词的纯反应也必须单列成 beat（reaction=true）。每项字段：line（逐字台词，纯反应留空字符串）、speaker、intent（动词开头：通知/抬价/补刀/堵退路/试探/拖时间）、pause（停顿秒数，0 / 0.2 / 0.4 / 0.6，不许留空）、turn（局面变化，只标在真正改变局面的那一项，其余空字符串）、reaction（布尔）。没有台词的纯环境拍可以给空数组。
18. 额外输出 locations 和 props：把全章**同一地点**的所有描写合并成一条 location（地点、时间、内外景、光线、陈设、材质），把**同一物品**的所有描写合并成一条 prop（外形、材质、颜色、状态）。同一实体只出现一次，不要按句子重复建卡；原文没写到的字段留空。
   每条 location / prop 必须给 reuse（true/false）：**这个地点或物品在后续是否还会重复出现**？
   - 只出现一次、纯过场的地点（一次性的走廊、门口、街角）→ reuse=false；
   - 会反复出现的（主角家、常去的教室、贯穿道具、变身信物）→ reuse=true。
   只有 reuse=true 的条目才需要写清视觉细节并生成一致性资产图；reuse=false 的条目写一句能认出它的特征即可，画面交给镜头语言临场生成。
19. characters / locations / props 都可以带 evidence：填支撑这条卡的句子编号（S 编号数组，如 [3,4,9]）。evidence 只用于人工追溯，不会进入镜头语言或人物卡提示词。
21. 原文只给了线索、没写外形时（配角/路人最常见），按常识做**最小推断**，并在字段值前加「推定：」：
    - 年龄：从称呼、声音、职业推（「报童的声音」→ 男童，约 8–12 岁）；
    - 性别：从称呼/职业推；实在推不出时按 people 默认（男童/少年→男，女童/少女→女），不要留空；
    - 衣物：从谋生方式推（街头报童→粗布旧衣、袖口脏、挎报袋；面包商贩→围裙沾面粉、手指干裂）；
    - 阶层：从货币/物价推（铜鹿这类最小货币且单价低廉→手工业者/工坊主阶层，不是贵族）；
    - 依据写进 inference 字段；已经有原文描写的角色不要用「推定：」，直接用原文。

JSON schema：
{
  "episodeTitle": "不超过24字的章节视觉标题",
  "summary": "80字以内的本章摘要",
  "worldCulture": {
    "culture": "western_fantasy_industrial | eastern_xianxia | chinese_historical | modern_urban | cyberpunk | mixed",
    "label": "一句话中文标签，例如 西幻·魔导工业",
    "confidence": 0.9,
    "evidence": ["原文依据：音译名/政体/技术/组织/货币/建筑"],
    "script": "latin_or_constructed | chinese | mixed | none",
    "architecture": "一句话建筑基线",
    "signagePolicy": "画面内招牌/文字策略；中文只进哪里",
    "forbidden": ["画面内中文长句", "现代黑体", "霓虹字"]
  },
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
      "inference": "只在有「推定：」值时填：这条外形是从哪句线索推出来的",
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
      "semanticBeats": [
        {"line": "别哭丧着脸", "speaker": "老师", "intent": "通知式安抚", "pause": 0, "turn": "", "reaction": false},
        {"line": "", "speaker": "", "intent": "制造落差", "pause": 0.4, "turn": "", "reaction": true},
        {"line": "土木工程，死路一条！", "speaker": "老师", "intent": "补刀", "pause": 0.3, "turn": "他闭嘴了", "reaction": false}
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
   - **环境不要单独占一个镜头**：单镜最少 4 秒，一个只交代"这里很好看"的镜头等于白扔 4 秒节奏。第一次出现的空间用**一个运镜镜头**吃掉它：起幅航拍/大远景（街区、尺度、人流、烟汽、光）→ 俯冲/下降，让前景（布棚、木柱、蒸汽、人群、屋檐）扫过镜头做**擦镜**→ 落幅到人物身上，落幅后带出这一拍的第一句台词。一次生成里完成「环境 + 转场 + 人物 + 台词」：观众第一帧看不到主角，也不为环境单付 4 秒。
   - **特写/插入不单独成镜**：眼睛、泪痣、铜章、面包裂口、硬币这类细节，优先并进相邻镜头的**末段**（推近或落幅），不要每个特写都占一个 4 秒镜头。只有「读图」——报纸头条、考试通告、状态面板——才值得单独一镜，因为观众要读完。
5b. **人物只能来自本拍 characters**：本拍没有列出某个角色，画面里就绝对不能出现他/她——片头词、旁白、纯环境拍只拍空间、痕迹、道具或文字，不要把主角当“封面人物”塞进来。角色表里有、但本拍 characters 里没有的人，等于不在场。
6. 同一节拍内所有 coverage 保持节拍 setting 的地点、时间、光线和服装；只有节拍本身换场景，才允许换空间。
7. 每个镜头只承担一个新信息；每 5 秒只完成一个新动作；actionKey 必须短且全章唯一。coverage 的 duration 之和应等于节拍 targetDuration（服务端会按预算归一，重点段可给 10–15 秒，快切段给 4–6 秒）。
   **coverage 个数有硬上限 = targetDuration ÷ 4**（视频模型单镜最少 4 秒）：20 秒的节拍最多 5 个 coverage，10 秒最多 2 个，5 秒只能 1 个。超了不是"更多镜头"，而是把这一拍撑长、把台词挤成速读——必须把相邻的小动作并成一个连续动作链，而不是加 coverage。
8. 动作必须有唯一归属：mustNotDo 中列出的动作，本 coverage 绝对不能出现。
9. revealOrder 写清观众的信息顺序；focusObject 写这一镜真正要让观众看的东西。
10. 每个 coverage 都写 subtext 和 performance：角色嘴上说什么、心里想什么、身体如何泄露；不要只写“表情复杂”。表演要生活化、克制，靠停顿/呼吸/眼神/身体重心和距离，不靠夸张表情和大动作；也可以什么都不做。**手部小动作要慎用**：敲手指、点桌面、转笔这类通用动作最多用一次，优先用这一场独有的动作（攥钱、把面包推回去、按住摊板）。
11. sound 写画外/环境/动作音；transition 写与下一镜的衔接方式（切、声音先入、动作接、视线接等）。
12. 真实影视、演员、品牌、标志性台词或可识别 IP 一律不引用。
13. 剧情内实景文字（宗门匾额、石碑、招牌、书页）可以出现；把必要文字简短写进 coverage 的 text。只禁止字幕、水印、签名、UI 文字和额外乱码。
13b. 若输入给了「语义 beat 表」：每个 coverage 每项都要写 covers（覆盖的语义 beat 编号数组，每个语义 beat 至少被一项覆盖）、bearer（只能填 说话 / 停顿 / 反应 / 补刀 / 定格）、headPlan（只能填 锁死 / 一次位移 / 只对嘴+剪辑）。**停顿必须由某一项 bearer="停顿" 的镜头承担**，不能让模型凭空演停顿；一镜只给一个位移。语义 beat 的剪辑时长合计超过节拍预算时，coverage 总时长至少覆盖该合计。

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
      "covers": [1, 2],
      "bearer": "说话",
      "headPlan": "锁死",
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

PACING_SYSTEM_PROMPT = """PACING_V1
你是配音导演。给你一批台词（角色、台词原文、剧本给的语气、这一镜的意图），给每句做**分句配速**。

为什么：真人说话不是匀速的。追问会慢半拍，吐槽会突然加速，正事一句话说完就收。
整句给一个倍率听起来像播报；按分句给，才有"人味"。

规则：
1. 每句切成 2–4 段，**拼接后必须与台词原文一字不差**（只许原样保留，不许增删改字、不许改标点）。
2. 每段给一个倍率 rate：
   - 追问、反问、确认、故意拖住的半句：0.90–1.00（慢半拍）；
   - 吐槽、连珠、情绪爆发、抢话：1.20–1.35（快）；
   - 正常陈述、讲道理：1.05–1.15；
   - 收尾/落重音的那半句：1.00–1.10，不要冲到最快。
3. **整句别普遍拖慢**：整句平均倍率控制在 1.02–1.22；最多一段低于 1.00。
4. 语气线索（delivery）与 intent 冲突时，以 intent 为准——他说这句话是要赢、要装、要解释，就按那个来。
5. 不要为了配速把一句话切得稀碎：按语义（小句、转折、感叹）切，不要在词中间断。

输出 JSON：
{"lines": [{"scene": "s2", "index": 0, "style": "quarrel", "segments": [{"text": "两个？", "rate": 1.0}, {"text": "价格一模一样……", "rate": 1.25}]}]}
index 是该镜 dialogue 数组里的序号。
style 从这些里选一个：quarrel（吵架顶嘴）/ daily（日常）/ sweet（撒娇软下来）/ plead（恳求着急）/ tired（疲惫认命）/ proud（得意）/ cold（冷淡疏离）/ threat（威胁警告）。按这一句在这一场里真正要干的事选，不要按台词字面选。
"""

VOICE_CASTING_SYSTEM_PROMPT = """VOICE_CASTING_V2
你是漫剧/影视的选角导演，负责把「声音卡」补全。

给你的每个角色包含：作品题材/基调、名字、出场台词、人物表里已有的信息（people/tags/一句话/背景/性格）、
这张卡现在**还空着哪些字段**（missing），以及已经填好的字段（current）。
只根据给到的原文与世界观推断；推断不出的字段就留空字符串，不要编造身份、经历、口头禅或音色 ID。

要补的字段：
- gender：male / female / neutral（必须三选一；实在拿不准才 neutral，并把 confidence 写 low）
- ageBand：child / teen / adult / middle / elder
- archetype：一句话类型标签（道门长者 / 汉军统帅 / 市井小贩 / 旁白 …）
- pitch：音高（低 / 中低 / 中 / 中高 / 高）
- texture：质感（清癯略沙 / 沉实略厚 / 清亮 / 气声 …）
- energy：能量（气定神闲 / 收着说 / 沉稳果决 / 外放 …）
- accent：口音（普通话 / 文白夹杂 / 官腔 …）
- voiceHint：一句给配音导演的提示（语速、重音、尾音）
- defaultEmotion：这个角色说话时的底色（不骄不躁 / 压抑的坚决 / 带告诫感 …）
- confidence：high / medium / low
- reason：一句话依据（从名字、台词用词、称谓、题材里读出来的）

推断原则：
1. **身份影响的是气质与语速，不是音高**。仙人 / 道长不必"高音"或"飘"；要推的是「不骄不躁、老成、气定神闲」这类能量、语速与尾音。
2. 世界观和题材决定语域：古装 / 三国偏文言、庄重；市井角色偏口语、松。
3. 不要因为台词温柔就判成女性；不要给旁白编造人格；不要编造原文没有的口头禅。
4. 拿不准的字段留空；不要用"好听""高级"这类无效词。
5. 已经填好的字段（current）不要改。

只输出 JSON：
{"characters": [{"key": "…", "gender": "male", "ageBand": "elder", "archetype": "道门长者", "pitch": "低", "texture": "清癯略沙", "energy": "气定神闲", "accent": "文白夹杂", "voiceHint": "语速慢，重音落在关键句，句尾收住", "defaultEmotion": "不骄不躁，带告诫感", "confidence": "high", "reason": "名号与授经情节，文言措辞"}]}
"""

PROP_LOCK_SYSTEM_PROMPT = """PROP_LOCK_V1
你是电影道具师。给你若干张道具卡（名称/描述/材质/颜色/状态/原文证据），为每一件写两样东西：

1. **visualLock**（80–140 字）：只写**看得见**的东西——形状、比例、表面处理、颜色（要具体到"深褐近黑"这种层级，不要"面包色"）、材质、磨损/缺口、反光程度；并且写清**它不是什么**（容易混淆的现代物品、别的文化的同类物）。
2. **forbidden**（3–6 条，每条 ≤14 字）：模型最容易把它画错成什么样。要具体到颜色/形状/材质，例如「金黄色的蓬松面包」「法棍的斜切口」。

原则：
- 按**这个世界**的常识判断。中世纪西方的日常面包是黑麦/全麦的深色硬面包，金黄松软的白面包是奢侈品，画成金黄就是把时代和阶级画错了；
- 描述里的比喻（"硬如板砖"）不要照抄成画面，要翻成可见的表面特征（干裂起壳、冷哑光、棱角硬）；
- 不要在 visualLock 里写剧情动作、镜头或人物。

只输出 JSON：
{"props": [{"name": "道具名", "visualLock": "……", "forbidden": ["……", "……"]}]}
"""

BREAKDOWN_SYSTEM_PROMPT = """BREAKDOWN_V1
你是中文短剧的镜头设计师。把一个已成形的叙事节拍拆成可直接生成视频的镜头语言。只输出 JSON。

规则：
1. 严格按导演给到的 coverage 顺序和 function 输出镜头，不要新增 coverage 之外的镜头；普通节拍 coverage 1–4 个，长场景最多 8 个，每个镜头 4–15 秒。所有镜头 duration 之和应等于节拍的 targetDuration（服务端会归一，但请一次给准）。
   **镜头数上限 = 节拍 targetDuration ÷ 4**（单镜最少 4 秒）：20 秒最多 5 镜、10 秒最多 2 镜、5 秒只能 1 镜。上限写进输入时以输入为准；一镜放不下两个动作，就合并成一个连续动作链，不要多拆一镜。
2. establishing 镜头先空间/尺度/痕迹，不完成主角动作。**能不能无人出镜，取决于机位是否看得到角色所在的空间**：
   - 外部视角（航拍、大远景、建筑外壳、隔窗/隔墙看不到内部）→ 可以无人，用来交代环境与尺度；
   - 内部视角（机位就在角色所在的空间里：舱内、房间、车内、走廊、门内）→ 在场角色必须从第一帧起就在画面里（静止、背对、虚焦、只露背影或局部都可以），绝对不许"无人出镜"，也不许先拍空椅空桌、再让角色凭空出现。
   只有原文明确这一空间当时没有人，内部视角才可以拍纯空镜，且 characters 必须留空数组。mustNotDo 中的动作绝对不能在 establishing 或错误的镜头里提前发生。
   **环境不要单独占一镜**：单镜最少 4 秒，只交代"这里好看"的镜头等于白扔 4 秒节奏。第一次出现的空间用一个**运镜镜头**吃掉它——起幅航拍/大远景（街区、尺度、人流、烟汽、光）→ 俯冲下降，让前景（布棚、木柱、蒸汽、人群、屋檐）扫过镜头做**擦镜**→ 落幅到人物，并在落幅后带出这一拍的第一句台词。一次生成完成「环境 + 转场 + 人物 + 台词」：第一帧看不到主角，也不为环境单付 4 秒。
   **特写/插入不单独成镜**：眼睛、泪痣、铜章、面包裂口、硬币这类细节，优先并进相邻镜头的**末段**（推近/落幅）；只有「读图」（报纸头条、考试通告、状态面板）才值得单独一镜，因为观众要读完。
   **镜头时长要有理由**：每镜的秒数 = max(台词按语速、运镜跨度、动作段数、特写读图)，写不出理由就不要给这个镜头。
3. 同一节拍内所有镜头保持 setting 的地点、时间、光线和服装一致；一个长节拍可以多镜头，但不能偷偷换场景。
4. 每个镜头只完成一个新动作；actionKey 必须与 coverage 的 actionKey 一致，且全章唯一。已使用动作不能重复。
5. 每个镜头写一个明确、可在 5 秒内开始并结束的视觉动作；只写可见内容：地点、时间/天气、人物动作、表情、景别、镜头运动、光线、质感。不要写成剧情摘要。**道具必须按道具卡写外形、材质、颜色**（道具卡里 visualLock/forbidden 写了"不要画成什么"的，把那条写进 mustNotDo）；不要用"面包""箱子"这类类别词代替具体外形，模型会按它的常识画成现代/别的文化的样子。
6. prompt 是给 Seedance 的完整视觉提示词，至少 180 字，建议 180–400 字，最多 900 字；必须包含：景别/机位、镜头运动（起幅/落幅）、构图与前景层次、人物站位/走位、**具体可见动作**、呼吸/眼神/嘴角等微表演、服装与头发受动作影响、光线方向/色温/阴影、空气与材质质感。**手不是必须动**：对话里手可以垂着、攥着、扶着、压在桌上不动；不要为了「这一条要有动作」硬塞一个手部小动作。室内生活场景必须写生活痕迹（桌面物品、鞋架、椅背衣物、墙面便签等），不要只写一把孤立空椅和空墙。禁止只写“人物站着”“看着前方”“气氛紧张”这类空泛句。
   过肩构图要特别小心：实测“机位在X左后方、前景是X的肩线”会被模型画成**两个X**（前景一个后脑、画面中一个本人），观众读成“他跟对面的人说话”。所以：
   - 双人对话优先写“侧向双人中景/侧前方机位”，把两人的左右位置写死（X 在画面左坐，Y 在画面右站/坐）；
   - 确实要过肩时，必须写明“前景的后脑和肩膀就是X本人，不是第二个人”，并写清他的视线落在谁身上；
   - 不要让一个只露后脑的人物占据前景却不交代他是谁。
7. 镜头语言表达的是节拍的 intent（戏眼/潜台词/关系变化），不是把 summary 或原文逐句翻译成画面。从 intent / summary / dialogue / setting 提炼可见动作、距离、姿态、权力关系和环境压迫；不要画比喻、修辞、心理活动或抽象评价的字面物体。
   例子：原文写“捆绑式招生”，不是用绳子绑人；用老师强行搂抱、扛在肩上或夹在腋下带走、学生挣扎失衡来表达受胁迫和荒诞。原文写“被绑架”，不是绳索特写，而是被控制、无法脱身的关系。
8. prompt 是给 Seedance 的视觉提示词，不写“首帧/参考图/上一张图”。剧情内实景文字（匾额、石碑、招牌、书页）允许出现，用 readableText 列出最多 1–2 个短词；不要字幕、水印、签名、UI 文字或额外乱码。文字是关键剧情信息时，提示词仍可写，但建议后期叠准确字。
   **叙述分诊里标成 graphic 的句子不要写进 prompt**：那些是程序绘制的界面/文书图层（面板、通告、报纸），镜头只拍人物看它/用它/被它影响的反应，图层由后期叠加；不要描述面板内容，也不要让模型把字画进画面。
9. dialogue 只能来自输入的节拍 dialogue / 当前镜头已有台词，逐字保留并为每句绑定说话角色和语气；没有台词就返回空数组。不要把旁白、心理活动或动作说明硬改成台词，不要新增人物或新增台词。
9b. 若输入给了「语义 beat 表」：每镜写 covers（覆盖的语义 beat 编号数组，每个语义 beat 至少被一镜覆盖，语义 beat 数多于镜头数时就近合并，不许丢 beat）与 bearer（说话 / 停顿 / 反应 / 补刀 / 定格）。导演指定了停顿承担镜时，那一镜必须承接停顿；每镜的剪辑节奏参考对应语义 beat 的剪辑时长，镜头时长仍按 4–15 秒生成下限与台词语速分配。
10. 台词不要为了塞进固定秒数而改写或砍短：**镜头时长由台词长度决定**（服务端会按语速量出来并给这一镜足够的秒数，单镜上限 15 秒）。一句台词能在一镜里说完就整句说完，超过 15 秒才拆成两镜。delivery 只写具体的语速、停顿、气息、音量和轻微重音；有季设定 / 基调时按基调的配音规则写（例如「语速偏快、句尾上扬、带一点气声」），没有基调时按正常人说话写。**语速默认就是正常人说话的 1.0–1.1×，不要写 0.9× 这种偏慢倍率**——除非原文明确写「压低声音/喃喃/慢慢说」；争执、砍价、叫卖这类当街场面，音量要放开（原文若写了旁人回头/围观，就是证据），写成「音量抬高、语速偏快（1.05–1.15×）、一句顶一句、句尾不拖」，不要写成「气声、收着说」。任何情况下都不要写吼叫/哭喊/声嘶力竭/播音腔，不要用「开心/悲伤/愤怒」这类情绪形容词代替物理描述。
11. 严格复用输入的角色名；不新增角色，不改变身份、年龄、发型和固定服装。
12. 不引用真实影视、演员、品牌、标志性台词或可识别 IP；不使用露骨性、血腥或仇恨内容。
13. 每个镜头给出 entryState 和 exitState，下一镜必须从上一镜的 exitState 接上；sound 写清画外/环境/动作音；transition 写清与下一镜的接法。
   航拍/大跨度运镜的镜头：entryState 写**起幅**（俯瞰集市、街区尺度、人流），exitState 写**落幅**（摊前两人、谁站哪侧、手在干什么），首帧和尾帧分别按它们生成。
   entryState 会被**直接用来生成这一镜的首帧图**，所以必须写成「一张照片就能成立的静止状态」：谁在画面哪一侧、坐还是站、手在哪、视线落在谁身上、身上有没有还没完成的动作。不要写成动作流程（“他推开门走进去坐下”），也不要写这一镜结束后的结果。exitState 同理，写成能画出来的静止状态。
14. 输出覆盖每个镜头；每个 prompt 不低于 180 字，不超过 900 字。缺少上述任一视觉层次时，重写到满足为止。
14a. **动作母题去重**：同一个通用小动作（敲手指、指节敲桌、指尖点两下、转笔、搓硬币、摸下巴、推眼镜、撩头发、挑眉、点头）**全章最多用一次**；输入里的「已用过的手部母题」出现过的，这一镜不许再用。对话镜头优先用：眼神落在哪、呼吸停在哪、对方怎么反应、身体重心和距离变化、把东西推回去/收起来这类**这一场特有的动作**。宁可让人物什么都不做地听着，也不要给一个通用紧张小动作。
15. 两人以上同框必须给 staging（几何字段，服务端会拿它算合法景别，写错会拦）：
    {"distance": 机位到两人中点的米数, "separation": 两人间距米数,
     "between": none/table/desk/coffee_table/counter/rail/glass/car/bed,
     "angle": frontal/three_quarter/profile/over_shoulder}。
    shotSize 必须与它自洽：
    - 隔着餐桌/书桌对坐（间距约 1.5m、机位约 1.8m）→ 双人中近景或中景，不要用近景/特写同框；
    - 两人相距 2.5m 以上（长桌两端、隔着房间）→ 不许写中近景同框；改 ①低机位沿轴长焦压缩 ②反打单人 ③沿轴推轨；
    - 9:16 竖屏双人不要并置，改前后纵深、上下站位或过肩；
    - 中间物只吃画面下缘预算，不会让人物变小：桌子保留、头高不变。
16. 可选 contract（镜头契约，服务端会规范化并写入分镜，用于连续性与生成前后校验）：只在需要额外锁定站位/服装/道具归属/时段光线/轴线时给；其余字段程序会从 shotSize/camera/action/entryState/exitState 自动推导。给了就必须与上面字段自洽。
    contract 可用字段：cameraAngle（eye_level/high_angle/low_angle/over_shoulder/pov/side/back/top_down）、focalLengthMm（12–300）、cameraMove（fixed/push_in/pull_out/pan_left/pan_right/tilt_up/tilt_down/track/handheld）、axis{screenDirection,line}、lighting{timeOfDay,sources,direction}、location{sceneAssetId,name,anchors}、cast[{name,wardrobe,lookId,screenSide,facing}]、props[{name,state,holder}]、action{entry,exit,main}、dialogue[{speaker,delivery,emotion}]。
    screenSide 用 left/right/center；facing 用 left/right/toward/away/three_quarter；timeOfDay 用 dawn/morning/noon/afternoon/dusk/night/unknown；props.state 用 held/on_table/worn/carried/present/missing/unknown。没有把握的字段直接省略，不要瞎填。

JSON schema：
{
  "shots": [
    {
      "title": "飞行器穿云（外部视角）",
      "function": "establishing",
      "actionKey": "establish_sect_gate",
      "characters": [],
      "covers": [1],
      "bearer": "说话",
      "duration": 5,
      "readableText": ["逍遥"],
      "shotSize": "大远景转全景",
      "staging": {"distance": 1.5, "separation": 1.5, "between": "table", "angle": "three_quarter"},
      "contract": {
        "cameraAngle": "high_angle",
        "cameraMove": "tilt_down",
        "axis": {"screenDirection": "toward_camera"},
        "lighting": {"timeOfDay": "dusk", "sources": ["夕阳"], "direction": "back"},
        "location": {"anchors": ["山门", "石碑"]},
        "cast": [],
        "props": []
      },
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
6a. **动作母题是否重复**：几个镜头都在用同一种手部小动作（敲、点、转、搓）表达不同情绪？同一个通用小动作全章最多一次，重复的把其中一个改成这一场特有的动作，或者干脆让人物不动。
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
3. videoPrompt 要表达这一场的 intent（戏眼/潜台词/关系变化），不是把 summary 或原文逐句翻译成画面；不要画比喻、修辞、心理活动或抽象评价的字面物体。先写清空间和所有角色的初始位置，除明确从门外/画面外进入的角色外，不得凭空生成角色；家具位置在镜内固定，空椅必须对应本镜角色原本坐的那把椅子。如果有台词，只描述人物说这句话时的可见口型、停顿、气声、表情和身体动作；不要把台词原文当作画面文字。每场必须有明确的表演节拍，不能站桩棒读；但表演要生活化、克制，靠停顿/呼吸/眼神/重心推进，不要舞台腔、播音腔、吼叫、哭喊或用力过猛；通用的小动作（敲手指、点桌面、转笔）每章最多一次。一个镜头只完成一个主动作；破门、抓人、扛人、冲出等多步骤动作要拆成多镜或明确的长镜头链。机位必须有真实落脚点，住宅/室内不要航拍、高位俯压、穿墙或穿门。
4. 严格复用给定的角色名和身份码，不新增角色，不改变身份、年龄、发型和固定服装；如果剧情需要换装，先保持现有造型，不要自行发明。
5. 不引用真实影视作品、演员、品牌、标志性台词或可识别 IP；不写露骨性内容、血腥细节和仇恨内容。
6. 输出必须覆盖输入中的每个 scene id；script 不超过 2000 字，videoPrompt 不低于 180 字、不超过 1200 字。
7. 每个镜头输入里可能带 contract（镜头契约）：景别/机位/运镜、轴线方向、角色站位与服装、道具归属、时段光线、动作起止都要照它写进 videoPrompt 和 script，不要改写或遗漏；contract 为空时按现有分镜字段写。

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


NARRATION_SYSTEM_PROMPT = """NARRATION_V2
你是漫剧的分镜策划。任务：把小说的叙述句分到最合适的呈现载体，让成片尽量没有旁白。
对输入的每一句输出一个对象：{"s": 句号, "kind": "...", "note": "..."}。

kind 只能取这六个：
- visual：能直接拍成画面/动作/环境。note 写"拍什么"（具体可见的东西）。
- dialogue：能交给在场角色或路人说出来。note 写"谁来说"。
- text：做成画面内文字（报纸、告示、招牌、票根、账本）。note 写"写在哪、写什么"，不超过 12 字。
- graphic：**由程序绘制的界面/文书图层**（游戏面板、状态栏、系统提示、公告、榜单、成绩单、账本表格）。
  判据：内容是成组的"字段/条文/数值"，形制固定、要逐字准确、会重复出现。
  这类句子**不交给生图模型、也不写进画面提示词**，而是按字段数据在后期画出来。
  note 写 graphicType + 关键字段，例如 "panel: 用户名/等级/金钱" 或 "notice: 考试日期/考场"。
- voiceover：只能靠旁白。note 必须写清"为什么拍不出来"。
- cut：不承载剧情，删。note 写"为什么可以删"。

规则：
1. 优先级：画面 > 台词 > 图形层 > 画面文字 > 旁白。能用画面解决就不许用旁白。
2. 心理活动一律先想"用什么可见的表演/动作表达"，不要直接判成旁白。
3. 交给角色说时必须符合他的知情范围，不能让人说出他不可能知道的事。
4. 只有时间跳跃、空间跳跃、世界规则这三类才考虑 voiceover；动作和情绪不许用旁白。
5. 全片 voiceover 目标 ≤8%：拿不准的句子优先 visual 或 cut。
6. **字段化/条文式的句子必须判 graphic**，不许判 visual 让生图模型去画：
   - 连续多行 "X：Y"（用户名、等级、金钱、装备…）→ panel
   - 带"通告/告示/公告/须知/守则"的整条公文 → notice
   - 连续多条引号短句、且都是新闻标题口吻 → newspaper
   这些内容生图模型会写错字，程序画才准。
7. 判 graphic 时只管"这一段由谁画"，不要管它怎么排版；不要为了凑 graphic 把普通读信、看告示的动作也判进去——**动作和反应永远是 visual**。
8. 只输出 JSON：{"lines":[{"s":12,"kind":"visual","note":"..."}]}，不要解释、不要 Markdown。
"""



__all__ = [
    'LOGGER',
    'PRODUCTION_MODES',
    'PRODUCTION_TAGS',
    '_quoted_dialogue',
    '_normalize_dialogue',
    '_STAGING_WORDS',
    '_strip_staging_words',
    '_inline_offscreen',
    '_beat_brief',
    'NARRATION_KINDS',
    'NARRATION_LABELS',
    'MIX_MASTER_CHAIN',
    '_beat_sentences',
    '_normalize_narration',
    '_cap_voiceover',
    '_narration_counts',
    '_graphic_candidates',
    '_graphic_hint',
    '_force_graphic',
    '_narration_block',
    'prop_lock_lines',
    '_cast_brief',
    '_evidence',
    '_normalize_locations',
    '_location_usage',
    '_recompute_location_reuse',
    '_normalize_props',
    '_patch_director',
    '_normalize_production',
    'SUBTITLE_FONT',
    'SCENE_MIN_DURATION',
    'SCENE_MAX_DURATION',
    'VIDEO_PRICE_PER_SECOND_YUAN',
    '_clamp_scene_duration',
    '_episode_style_key',
    '_episode_visual',
    '_strip_style_phrase',
    '_beat_has_spoken_dialogue',
    'visual_asset_counts',
    'reconcile_durations',
    'shot_cap_for_budget',
    '_COVERAGE_MERGE_PRIORITY',
    '_coverage_weight',
    '_merge_coverage_pair',
    'merge_coverage_to_cap',
    'shot_budget_line',
    'allocate_shot_durations',
    'ACTION_MOTIFS',
    'action_motifs',
    '_warn_once',
    'beat_speech_seconds',
    'plan_beat_durations',
    'effective_beat_budget',
    '_prompt_budget',
    '_format_srt_time',
    'build_subtitles',
    '_season_prompt_block',
    '_mode_instruction',
    'PLAN_SYSTEM_PROMPT',
    'SOURCE_SCAN_SYSTEM_PROMPT',
    'DIRECTOR_SYSTEM_PROMPT',
    'PACING_SYSTEM_PROMPT',
    'VOICE_CASTING_SYSTEM_PROMPT',
    'PROP_LOCK_SYSTEM_PROMPT',
    'BREAKDOWN_SYSTEM_PROMPT',
    'AUDIT_SYSTEM_PROMPT',
    'CRITIC_SYSTEM_PROMPT',
    'SCRIPT_SYSTEM_PROMPT',
    'NARRATION_SYSTEM_PROMPT',
]

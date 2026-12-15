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
    cues: list[tuple[float, float, str]] = []
    cursor = 0.0
    for scene in scenes:
        duration = max(1.0, float(scene.get("duration") or 5))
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
            # 从上一镜末帧接过来的首帧（chain）不能被改标签，否则视频提示词会少掉衔接说明
            if str(scene.get("firstFrameKind") or "").strip().lower() != "chain":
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

    @staticmethod
    def _frame_scale_label(scale: str) -> str:
        return {
            "wide": "全景/远景（先给空间与尺度）",
            "close": "近景/特写（细节优先）",
        }.get(str(scale or ""), "中景/中近景")

    def _frame_mode(self, scene: dict[str, Any]) -> dict[str, Any]:
        """这一镜的首尾帧属于哪一类（决定尾帧该怎么出、要不要出）。

        - fixed      固定机位/只推进动作 → 尾帧用首帧派生，只改动作；
        - same_scale 同景别小运镜       → 尾帧用首帧派生，只改构图位移；
        - cross_scale 跨景别大运镜      → 首尾帧差异太大，一起送视频容易中途变形，
                                          建议只用首帧 + 运镜，或拆成两镜。
        """
        start, end = timing_layer.framing_pair(scene.get("shotSize"))
        delta = abs(end - start) if start is not None and end is not None else 0
        camera = f"{scene.get('camera') or ''} {scene.get('action') or ''}"
        if delta >= 3 or any(hint in camera for hint in ("航拍", "俯冲", "穿过", "擦过", "掠过", "钻过")):
            return {
                "mode": "cross_scale",
                "delta": delta,
                "label": "跨景别运镜",
                "hint": "起落幅差得远：首尾帧一起送视频容易中途变形。建议只用首帧 + 运镜提示，或拆成两镜硬切。",
            }
        if delta >= 1:
            return {
                "mode": "same_scale",
                "delta": delta,
                "label": "同景别运镜",
                "hint": "尾帧要以首帧为底图派生（只改构图位移），两张各自文生图一定会漂。",
            }
        return {
            "mode": "fixed",
            "delta": delta,
            "label": "固定机位 / 只推进动作",
            "hint": "尾帧要以首帧为底图派生（只改动作与道具位置），不要重新构图。",
        }

    def _frame_plan(self, scene: dict[str, Any], role: str) -> dict[str, Any]:
        """这一镜的**首帧**和**尾帧**分别画什么。

        同一镜的首帧是起幅、尾帧是落幅，景别、状态、人物是否入画都可能不同：
        航拍俯冲的开场，首帧是集市全景（人物可以完全不出现），尾帧才是摊前两人中景。
        以前两者共用一份「只画第一帧」的提示词，所以首帧和尾帧长得一样。
        """
        role = "last" if str(role or "").strip().lower() == "last" else "first"
        start, end = timing_layer.framing_pair(scene.get("shotSize"))
        depth = start if role == "first" else end
        if depth is None:
            scale = shot_lod_layer.classify(scene.get("shotSize") or scene.get("title") or "")
        elif depth <= 2:
            scale = "wide"
        elif depth <= 5:
            scale = "medium"
        else:
            scale = "close"
        state = str(
            (scene.get("exitState") if role == "last" else scene.get("entryState")) or ""
        ).strip()
        if not state:
            state = str(scene.get("prompt") or "").strip()
        names = [str(name) for name in (scene.get("characters") or []) if str(name).strip()]
        cast_in_frame = bool(names)
        if role == "first" and scale == "wide":
            # 大远景/航拍的起幅常常还没落到人：只有写明人在画面里才算入画，
            # 否则不许把主角放大成特写（这正是之前「首帧只给莉娜特写」的成因）。
            body = state + " " + str(scene.get("action") or "")
            if re.search(r"尚未|还没|未落到|还没落到|只有人流|无人|不见人|空镜|还没入画", body):
                cast_in_frame = False
            elif not any(name in body for name in names):
                cast_in_frame = False
        return {
            "role": role,
            "depth": depth,
            "scale": scale,
            "state": state,
            "castInFrame": cast_in_frame,
            "label": "尾帧（落幅）" if role == "last" else "首帧（起幅）",
        }

    def _keyframe_prompt(
        self,
        episode: dict[str, Any],
        scene: dict[str, Any],
        refs: list[str],
        scene_ref: bool = False,
        role: str = "first",
        prev_frame_note: str = "",
        anchor_note: str = "",
    ) -> str:
        plan = self._frame_plan(scene, role)
        style_key = _episode_style_key(episode)
        tone_data = tone_layer.tone_for_episode(episode)
        preset = resolve_style(style_key)
        style_suffix = self.style_bible.prompt_suffix(str(episode.get("id") or ""))
        style_negative = self.style_bible.negative_suffix(str(episode.get("id") or ""))
        director_block = self._director_image_block(episode)
        world_line = self._world_culture_line(episode)
        taste_hint, taste_bans = self._taste_hints(episode)
        negative = "；".join(
            part.strip("；;。 ")
            for part in (str(preset.get("negative") or ""), style_negative, taste_bans)
            if part.strip()
        )
        cast_by_name = {str(member.get("name")): member for member in (episode.get("cast") or [])}
        shot_scale = plan["scale"]
        cast_lines: list[str] = []
        ability_lines: list[str] = []
        lod_lines: list[str] = []
        for name in (scene.get("characters") if plan["castInFrame"] else []) or []:
            member = cast_by_name.get(str(name)) or {}
            character_id = str(member.get("characterId") or "")
            character = self.library.get_character(character_id) if character_id else None
            if character:
                # 表情/脸朝向属于「这一张怎么拍」，镜头自己有；cast 行里剥掉，
                # 否则卡片上的「正面，头部正对镜头」会和「回头看向门口」打架。
                lod = shot_lod_layer.lod_for(member, shot_scale)
                lod_text = str(lod.get("text") or "").strip()
                if lod_text:
                    cast_lines.append(f"{name}：{lod_text}")
                    if lod.get("line"):
                        lod_lines.append(str(lod["line"]))
                else:
                    cast_lines.append(f"{name}：{strip_pose(look_text(character))}")
                    lod_lines.append(shot_lod_layer.generic_line(str(name), shot_scale))
                line = gag_ability_line(str(name), character) if gag_enabled(episode) else ""
                if line:
                    ability_lines.append(line)
        visibility_text = str(scene.get("entryState") or "").strip()
        if not visibility_text:
            visibility_text = str(scene.get("prompt") or "")
        if shot_scale == "close" and re.search(r"看不到|遮住|压住|挡住|背对|只露|只剩", visibility_text):
            lod_lines.append(
                "遮挡优先：本帧被帽檐/前景遮住的细节不要强行露出；LOD 只在可见时生效，"
                "不要为了展示泪痣/眼睛把帽子掀开或改机位。"
            )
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
            blockout = str(scene.get("blockoutImageId") or "").strip()
            if blockout and blockout in refs:
                refs_note = (
                    f"第 1 张是**场景参考图**：只锁定空间结构、家具位置、陈设和光线方向，不要复制其中的人物、文字或水印；"
                    f"第 2 张是**本镜空间构图白模**：只锁定机位、景别、物件在画面里的左右/前后关系和大小比例，"
                    f"不要照搬它的方块造型和配色；"
                    f"其余 {max(0, len(refs) - 2)} 张是**角色参考图**：只锁定脸型、发型、发色、体型和固定服装。"
                )
            else:
                refs_note = (
                    f"第 1 张是**场景参考图**：只锁定空间结构、家具位置、陈设和光线方向，不要复制其中的人物、文字或水印；"
                    f"其余 {len(refs) - 1} 张是**角色参考图**：只锁定脸型、发型、发色、体型和固定服装。"
                )
        if anchor_note and refs and not scene_ref:
            refs_note = (
                "参考图就是本镜首帧：只锁定人物、服装、光线方向、背景陈设与机位，"
                "不要复刻它的动作状态；动作要往前推进一点点。"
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
        state_text = plan["state"]
        role = plan["role"]
        # 首帧只画「起幅那一瞬」，尾帧只画「落幅那一瞬」。整条镜头的动作交给视频，
        # 不进单帧图——否则一张图里会出现"事情已经做完"或"首尾帧长一样"。
        if role == "last":
            frame_content = "；".join(
                part
                for part in (
                    f"机位与景别：落幅 {self._frame_scale_label(plan['scale'])}",
                    f"这一镜结束的一瞬（落幅）：{(state_text or '动作已经完成、人物停在落幅位置')[:220]}",
                )
                if part
            )
        else:
            frame_content = "；".join(
                part
                for part in (
                    f"机位与景别：起幅 {self._frame_scale_label(plan['scale'])}"
                    + (f"（{camera_line[:100]}）" if camera_line else ""),
                    f"这一镜开始的一瞬（起幅）：{(state_text or '动作刚开始、尚未完成的那一瞬')[:220]}",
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
        elif role == "last":
            timing_lock = (
                "只画这一镜的**最后一帧**（落幅）：动作已经完成、人物已经停在该停的位置，"
                "不要画成动作刚开始的样子，也不要把整条镜头压进同一张图。"
            )
        else:
            timing_lock = (
                "只画这一镜的**第一帧**（起幅）：表现动作开始之前或刚开始的瞬间，不是中段，也不是结尾。"
                "不要提前画出动作结果（杯子已经递到手里、人已经坐下、人已经转身、门已经关上等）；"
                "也不要把整条镜头的动作压进同一张图。"
            )
        if plan["role"] == "first" and plan["scale"] == "wide" and (scene.get("characters") or []):
            # 起幅是大远景/航拍：这里是环境与尺度，不要为了"角色出场"把人放大成特写。
            lod_lines.append(
                "起幅是大远景/航拍：先给空间、尺度、人流和光；绑定角色只以剪影、局部或人群中的一小点出现，"
                "不要在这一帧给人物近景/特写，也不要为了露脸改机位。"
            )
        # 构图不再用固定常数（“中近景 60% 以上”）：先算机位距离、两人间距、
        # 中间物与画幅，再推头高区间和遮挡预算。换场景/换桌子/换画幅时，
        # 这一层会跟着变，阈值与标定方法见 docs/STAGING.md。
        staging_info = staging_from_scene(scene, episode)
        if plan["scale"] == "wide":
            # 起幅是全景/航拍：不能套用"中景 + 吧台遮挡"的人物构图锁，
            # 否则图片模型会把这一帧直接画成莉娜特写（首帧/尾帧就长一样了）。
            framing_lock = (
                "景别锁定：大远景/全景。先给空间、尺度、人流、陈设和光；"
                "绑定角色只作为环境里的小剪影、局部或人群中的一点出现，"
                "不要把任何角色放大成中景/近景，这一帧不是人物特写。"
            )
        else:
            framing_lock = staging_framing_lock(staging_info)
        tone_lock = tone_layer.keyframe_block(tone_data, scene) if tone_data else ""
        # 关键帧/尾帧以前完全不带道具卡，尾帧把黑面包画成金黄面包就是这么来的
        prop_locks, prop_banned = prop_lock_lines(episode, scene)
        if prop_banned:
            negative = "；".join(part for part in (negative, "；".join(prop_banned)) if part)
        return "\n".join(
            part for part in (
                "单帧关键画面，电影级构图，画面只表现一个瞬间，不要多格/分镜排版/漫画格。",
                f"画面比例：{episode.get('ratio') or '16:9'}。",
                (f"镜头衔接：{prev_frame_note}" if prev_frame_note else ""),
                (f"与首帧一致：{anchor_note}" if anchor_note else ""),
                frame_content,
                timing_lock,
                framing_lock,
                tone_lock,
                f"场景：{scene.get('setting') or ''}",
                *prop_locks,
                "角色：" + "；".join(cast_lines) if cast_lines else "",
                cast_lock,
                *lod_lines,
                *(ability_lines),
                *gag_lines,
                eyeline_lock,
                (
                    "关键帧必须同时出现本镜的所有绑定角色，并让他们处在彼此可交互、可被注视的合理位置；"
                    "不能只画空椅、空房间或空荡门口，再把角色留给视频模型凭空生成。"
                    if cast_lines else ""
                ),
                "空间布局锁定：门、桌、椅、窗和家具位置固定；空椅只能对应本镜角色原本坐的那把椅子，不要新增家具。",
                "室内生活场景要有生活痕迹：桌面物品、鞋架、衣物、墙面便签等；不要只画一把孤立椅子或空墙。",
                f"{style_suffix}。" if style_suffix else "",
                (
                    f"画风：{style_visual_line(style_key)}。"
                    if style_visual_line(style_key) else ""
                ),
                f"{world_line}。" if world_line else "",
                (
                    f"导演风格：\n{director_block}"
                    if director_block else ""
                ),
                f"习惯偏好（保留这些细节）：{taste_hint}。" if taste_hint else "",
                refs_note,
                "保持人物身份、服装和场景空间一致；动作自然，允许抓拍感；不要字幕、UI 文字、额外人物或乱码。",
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

    def link_prev_last_frame(self, episode_id: str, scene_id: str) -> dict[str, Any]:
        """把**上一镜的尾帧**直接接成这一镜的首帧（长镜头首尾相连，不花出图钱）。

        长镜头被拆成多段时，切点两边应该是同一帧：上一段的末帧就是下一段的首帧，
        否则接起来会跳（人物位置、构图、光位都会重来一遍）。
        """
        with self.lock:
            episode = self._load(episode_id)
            ordered = sorted(
                [s for s in (episode.get("scenes") or []) if isinstance(s, dict) and not s.get("trashed")],
                key=lambda s: int(s.get("index") or 0),
            )
            position = next(
                (index for index, scene in enumerate(ordered) if str(scene.get("id")) == str(scene_id)),
                None,
            )
            if position is None:
                raise KeyError("分镜不存在")
            if position == 0:
                raise ValueError("这是第一镜，前面没有上一镜可接")
            scene = ordered[position]
            previous = ordered[position - 1]
            image_id = str(previous.get("lastFrameImageId") or "").strip()
            if not image_id:
                raise ValueError(
                    f"上一镜（{previous.get('id')}）还没有尾帧：先给它出尾帧，"
                    "或用长镜头生成后自动提取末帧"
                )
            image = self.library.get_image(image_id)
            if not image:
                raise ValueError("上一镜尾帧的图片文件不存在")
            keyframes = [item for item in (scene.get("keyframes") or []) if isinstance(item, dict)]
            existing = next((item for item in keyframes if item.get("role") == "first"), None)
            note = f"（沿用上一镜 {previous.get('id')} 的尾帧）"
            if existing:
                existing["imageId"] = image_id
                existing["prompt"] = note
            else:
                keyframes.append(
                    {
                        "keyframeId": self._new_keyframe_id(str(scene.get("id") or ""), 0),
                        "imageId": image_id,
                        "sceneId": str(scene.get("id") or ""),
                        "role": "first",
                        "order": 0,
                        "event": "",
                        "prompt": note,
                        "created": now_iso(),
                    }
                )
            scene["keyframes"] = keyframes
            # 让这张图也出现在首帧候选里：否则弹窗里只有一行 ID，人工挑选时看不到图
            candidates = [item for item in (scene.get("keyframeCandidates") or []) if isinstance(item, dict)]
            if not any(str(item.get("imageId")) == str(image_id) for item in candidates):
                candidates.append(
                    {
                        "imageId": image_id,
                        "imageUrl": f"/media/images/{getattr(image, 'file', '')}",
                        "thumbUrl": f"/media/thumbs/{getattr(image, 'thumb', '') or ''}",
                        "score": 0.0,
                        "scoreNote": f"沿用上一镜 {previous.get('id')} 尾帧",
                        "source": "prev_last",
                        "created": now_iso(),
                    }
                )
            scene["keyframeCandidates"] = candidates[-16:]
            scene["keyframeImageIds"] = [
                str(item.get("imageId")) for item in scene["keyframeCandidates"] if item.get("imageId")
            ]
            scene["keyframeStatus"] = "selected"
            scene["firstFrameImageId"] = image_id
            scene["keyframeImageId"] = image_id
            scene["firstFrameKind"] = "chain"
            scene["firstFrameSource"] = "prev_last"
            scene["firstFrameFromSceneId"] = str(previous.get("id") or "")
            scene["firstFrameFromImageId"] = image_id
            scene["chainFromExitState"] = str(previous.get("exitState") or "")
            scene["chainFromCamera"] = str(previous.get("camera") or "")
            scene["updated"] = now_iso()
            self._sync_scene_keyframe_fields(scene)
            self._save(episode)
            return self._public(episode)

    def autofill_prop_locks(self, episode_id: str, force: bool = False) -> dict[str, Any]:
        """用文本模型给道具卡补「必画特征 + 禁画清单」。

        为什么需要：模型不认识"中世纪黑面包"，看到"面包"就画金黄法棍。
        人写一遍很累，而且每换一本书都要重来——让文本模型按道具卡 + 世界观写，
        写完存进卡片，之后每次出图/出视频都自动带上，不用再靠运气。
        """
        with self.lock:
            episode = self._load(episode_id)
            props = [item for item in (episode.get("props") or []) if isinstance(item, dict)]
            targets = [
                item for item in props
                if force or not str(item.get("visualLock") or "").strip()
            ]
            if not targets:
                return self._public(episode)
            settings = self.config.load_settings()
            client, text_model, provider = self._text_llm(settings)
            culture = episode.get("worldCulture") or {}
            payload = {
                "世界观": {
                    "label": culture.get("label") or "",
                    "script": culture.get("script") or "",
                    "signagePolicy": culture.get("signagePolicy") or "",
                },
                "道具": [
                    {
                        key: item.get(key)
                        for key in ("id", "name", "description", "material", "color", "state")
                    }
                    for item in targets
                ],
            }
        raw = client.chat_json(
            [
                {"role": "system", "content": PROP_LOCK_SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
            model=text_model,
            temperature=0.3,
            max_tokens=4000,
        )
        written = 0
        with self.lock:
            episode = self._load(episode_id)
            by_name = {
                str(item.get("name") or "").strip(): item
                for item in (episode.get("props") or [])
                if isinstance(item, dict)
            }
            by_id = {
                str(item.get("id") or "").strip(): item
                for item in (episode.get("props") or [])
                if isinstance(item, dict)
            }
            for item in raw.get("props") or []:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or "").strip()
                prop = by_name.get(name) or by_id.get(str(item.get("id") or "").strip())
                if prop is None:
                    continue
                lock = str(item.get("visualLock") or "").strip()
                forbidden = [
                    str(value).strip()[:24]
                    for value in (item.get("forbidden") or [])
                    if str(value).strip()
                ][:6]
                if lock:
                    prop["visualLock"] = lock[:400]
                    written += 1
                if forbidden:
                    prop["forbidden"] = forbidden
                prop["lockModel"] = text_model
                prop["lockProvider"] = provider
            episode["updated"] = now_iso()
            self._save(episode)
            return self._public(episode)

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

        from .seed_audio import SeedAudioClient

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

            from . import voice as voice_layer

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

    def generate_keyframes(
        self,
        episode_id: str,
        *,
        scene_ids: list[str] | None = None,
        count: int = 4,
        size: str = "",
        model: str = "",
        role: str = "first",
        use_prev_last: bool = False,
    ) -> dict[str, Any]:
        """生成关键帧候选。role=first 出首帧（起幅），role=last 出尾帧（落幅）。

        首帧按 entryState + 起幅景别，尾帧按 exitState + 落幅景别。``use_prev_last``
        只对首帧有效：把上一镜尾帧当参考图送进去续画；要完全不花钱地首尾相连，
        用 ``link_prev_last_frame()``。

        实现上是三段：锁内规划 → 锁外出图 → 锁内落盘。
        出图要几十秒到几分钟，**绝不能拿着 self.lock 调接口**：否则别人删候选、
        改镜头、切画风全被堵住，界面上就是"点了没反应"。
        """
        role = "last" if str(role or "").strip().lower() == "last" else "first"
        plans: list[dict[str, Any]] = []
        deferred_warnings: list[tuple[str, str]] = []

        # ── 1. 规划：锁内只读，把每镜要发的 prompt / 参考图先算好 ──────────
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
            ordered_scenes = sorted(
                [scene for scene in (episode.get("scenes") or [])
                 if isinstance(scene, dict) and not scene.get("trashed")],
                key=lambda item: int(item.get("index") or 0),
            )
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
                # 逐镜空间白模（构图参考）：位置在场景卡之后、人物参考之前。
                blockout = str(scene.get("blockoutImageId") or "").strip()
                if blockout and blockout not in refs:
                    refs.insert(1 if scene_ref else 0, blockout)
                prev_note = ""
                chain_patch: dict[str, Any] = {}
                if role == "first" and use_prev_last:
                    position = next(
                        (index for index, item in enumerate(ordered_scenes)
                         if str(item.get("id")) == str(scene.get("id"))),
                        None,
                    )
                    previous = ordered_scenes[position - 1] if position else None
                    prev_image = str((previous or {}).get("lastFrameImageId") or "").strip()
                    if prev_image and prev_image not in refs:
                        refs = refs[:3] + [prev_image]
                        prev_note = (
                            f"第 {len(refs)} 张是上一镜（{previous.get('id')}）的尾帧："
                            "延续它的构图轴线、人物位置、朝向和光线方向，只把动作推进半步；"
                            "不要重新构图，也不要把它当成另一场戏的人。"
                        )
                        chain_patch = {
                            "firstFrameSource": "generated_from_prev",
                            "firstFrameFromSceneId": str(previous.get("id") or ""),
                            "chainFromExitState": str(previous.get("exitState") or ""),
                            "chainFromCamera": str(previous.get("camera") or ""),
                        }
                anchor_note = ""
                if role == "last":
                    first_id = str(scene.get("firstFrameImageId") or "").strip()
                    if first_id:
                        # 尾帧必须以首帧为底图：各自文生图，脸、光、背景都会不一样。
                        refs = [first_id]
                        scene_ref = False
                        anchor_note = (
                            "第 1 张是本镜首帧：只改动作进展和道具位置，"
                            "人物、服装、光线方向、背景陈设、机位与景别必须与首帧一致；"
                            "不要重新构图、不要换角度、不要换光、不要换服装。"
                        )
                    else:
                        deferred_warnings.append(
                            (
                                f"{scene.get('id')}：还没有首帧就出尾帧",
                                f"{scene.get('id')}「{scene.get('title') or ''}」还没有首帧就出尾帧："
                                "两张图各画各的，视频中途一定会变形。建议先锁首帧，再用它派生尾帧。",
                            )
                        )
                refs = refs[:4]
                prompt = self._keyframe_prompt(
                    episode,
                    scene,
                    refs,
                    scene_ref=scene_ref,
                    role=role,
                    prev_frame_note=prev_note,
                    anchor_note=anchor_note,
                )
                plans.append(
                    {
                        "sceneId": str(scene.get("id") or ""),
                        "title": str(scene.get("title") or "镜头")[:24],
                        "prompt": prompt,
                        "refs": refs,
                        "chain": chain_patch,
                    }
                )

        # ── 2. 出图：锁外，慢；期间别的接口可以照常删候选 / 改镜头 ──────────
        batches: list[dict[str, Any]] = []
        for plan in plans:
            entries: list[dict[str, Any]] = []
            for index in range(count):
                result = ImageGenerationService(self.library, self.config).generate(
                    prompt=plan["prompt"],
                    prompt_id=None,
                    model=model,
                    size=size,
                    watermark=False,
                    character_id=None,
                    reference_image_ids=plan["refs"],
                    title_suffix=(
                        f"{'尾帧' if role == 'last' else '关键帧'}·{plan['title']}-{index + 1}"
                    ),
                    extra_tags=[
                        "关键帧",
                        "尾帧" if role == "last" else "首帧",
                        str(episode_id),
                        plan["sceneId"],
                    ],
                    style_key=style_key,
                )
                for image in result.get("images") or []:
                    image_id = str(image.get("id") or "")
                    if not image_id:
                        continue
                    image_data = self.library.get_image(image_id)
                    path = self.config.images_dir / image_data.file if image_data else None
                    score, note = self._keyframe_color_score(path, palette) if path else (0.0, "评分不可用")
                    entries.append(
                        {
                            "imageId": image_id,
                            "imageUrl": image.get("imageUrl"),
                            "thumbUrl": image.get("thumbUrl"),
                            "score": score,
                            "scoreNote": note,
                            "created": now_iso(),
                        }
                    )
            batches.append({**plan, "entries": entries})

        # ── 3. 落盘：锁内，快；重读后再"追加"，不覆盖生成期间的删除 ──────────
        with self.lock:
            episode = self._load(episode_id)
            candidate_key = "lastFrameCandidates" if role == "last" else "keyframeCandidates"
            generated = 0
            for batch in batches:
                scene = next(
                    (
                        item for item in (episode.get("scenes") or [])
                        if isinstance(item, dict) and str(item.get("id")) == batch["sceneId"]
                    ),
                    None,
                )
                if not scene or scene.get("trashed"):
                    continue
                if batch["chain"]:
                    scene.update(batch["chain"])
                candidates = list(scene.get(candidate_key) or [])
                candidates.extend(batch["entries"])
                scene[candidate_key] = candidates[-16:]
                image_ids = [item.get("imageId") for item in scene[candidate_key] if item.get("imageId")]
                generated += len(batch["entries"])
                if role == "last":
                    first_id = str(scene.get("firstFrameImageId") or "").strip()
                    first_image = self.library.get_image(first_id) if first_id else None
                    first_path = (
                        self.config.images_dir / getattr(first_image, "file", "")
                        if first_image else None
                    )
                    if first_path and first_path.exists():
                        for entry in batch["entries"]:
                            candidate_image = self.library.get_image(str(entry.get("imageId") or ""))
                            candidate_path = (
                                self.config.images_dir / getattr(candidate_image, "file", "")
                                if candidate_image else None
                            )
                            if not candidate_path or not candidate_path.exists():
                                continue
                            try:
                                result = frame_check.compare(first_path, candidate_path)
                            except Exception as exc:  # noqa: BLE001
                                LOGGER.warning("首尾帧比对失败：%s", exc)
                                continue
                            entry["similarity"] = result["score"]
                            entry["similarityNote"] = frame_check.describe(result)
                            if result["score"] < 0.62:
                                _warn_once(
                                    episode,
                                    f"{scene.get('id')}：尾帧和首帧差得多",
                                    f"{scene.get('id')}「{scene.get('title') or ''}」的尾帧候选与首帧只有 "
                                    f"{round(result['score'] * 100)}%（{result['note']}）；"
                                    "这种组合送进视频，中段只能靠变形过渡。建议改用首帧派生、或把这一镜拆开。",
                                )
                    scene["lastFrameImageIds"] = image_ids
                    scene["lastFramePrompt"] = batch["prompt"]
                    scene["lastFrameStatus"] = "candidates" if image_ids else "none"
                else:
                    scene["keyframeImageIds"] = image_ids
                    scene["keyframePrompt"] = batch["prompt"]
                    scene["keyframeStatus"] = "candidates" if image_ids else "none"
                scene["keyframeError"] = ""
            for key, message in deferred_warnings:
                _warn_once(episode, key, message)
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
            scene_id_list = [str(item["sceneId"]) for item in batches]
            auto_picked = (
                self._auto_pick_frames(episode_id, scene_id_list, palette)
                if role == "first" else []
            )
            auto_picked_last = (
                self._auto_pick_last_frames(episode_id, scene_id_list)
                if role == "last" else []
            )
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
                "autoPickedLast": auto_picked_last,
                "role": role,
                "alerts": alerts[-1:],
            }
    def _auto_pick_last_frames(
        self,
        episode_id: str,
        scene_ids: list[str],
    ) -> list[dict[str, Any]]:
        """尾帧自动选片：按色板分挑一张即可，人工点过的不会被覆盖。

        尾帧只用来兜住"落幅长什么样"，不像首帧那样要求身份一致性，
        所以不走人脸审核那一套，只挑候选里分最高的一张。
        """
        picked: list[dict[str, Any]] = []
        for scene_id in scene_ids:
            episode = self._load(episode_id)
            scene = next(
                (item for item in (episode.get("scenes") or []) if str(item.get("id")) == scene_id),
                None,
            )
            if scene is None or scene.get("lastFrameImageId"):
                continue
            candidates = [
                item for item in (scene.get("lastFrameCandidates") or [])
                if str(item.get("imageId") or "").strip()
            ]
            if not candidates:
                continue
            best = max(candidates, key=lambda item: float(item.get("score") or 0))
            try:
                self.set_keyframe(
                    episode_id, scene_id, str(best["imageId"]), role="last", source="auto"
                )
                picked.append(
                    {
                        "sceneId": scene_id,
                        "imageId": str(best["imageId"]),
                        "score": best.get("score"),
                        "scoreNote": best.get("scoreNote"),
                    }
                )
            except Exception as exc:  # 尾帧选片失败不该打断整批
                LOGGER.warning("尾帧自动选片失败 %s/%s：%s", episode_id, scene_id, exc)
        return picked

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
        # 逐镜空间白模（构图参考）：位置在场景卡之后、人物参考之前。
        blockout = str(scene.get("blockoutImageId") or "").strip()
        if blockout and blockout not in refs:
            refs.insert(1 if scene_ref else 0, blockout)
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
        world_line = self._world_culture_line(episode) if isinstance(episode, dict) else ""
        landmark_line = self._world_landmark_line(episode) if isinstance(episode, dict) else ""
        if world_line:
            # 有文化锁时，招牌/价目牌是实景资产，不能再用「无文字」一刀切；
            # 只禁字幕/标题/水印/UI。反向约束里的「画面文字」也要改成「字幕/UI文字」。
            signage_rule = (
                "不要字幕、标题、水印、UI 文字；"
                "招牌/价目牌按世界文化规则保留（拉丁/构造文字或图形），不要乱码。"
            )
            negative = negative.replace("画面文字", "字幕/UI文字")
        else:
            signage_rule = "不要字幕、标题、水印、UI 文字；招牌/价目牌做旧、不要乱码。"
        movable_rule = (
            "只表现固定陈设和建筑；不要人物、可移动载具、魔导步行机、报童、行人；"
            "这些另做资产，不要塞进空镜场景卡。"
        )
        parts = [f"{body}。"]
        if style_line:
            parts.append(f"画风：{style_line}。")
            if world_line:
                parts.append(f"{world_line}。")
            if landmark_line:
                parts.append(f"{landmark_line}。")
            director_block = self._director_image_block(episode).replace("\n", "；") if episode else ""
            if director_block:
                parts.append(f"导演风格：{director_block}。")
            parts.append(
                "空镜，画面里不要出现人物，只表现一个地点；"
                "渲染语言与人物定妆图同一套，不要另起画风。"
                "不要分格、不要拼图。"
                + movable_rule
                + signage_rule
            )
        else:
            # 预设提示词被清空时（cgcine 待补）只给空镜约束，不硬塞画风词。
            parts.append(
                "空镜，画面里不要出现人物，只表现一个地点。"
                "不要分格、不要拼图。"
                + movable_rule
                + signage_rule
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
        force: bool = False,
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
            # 但 reuse 是分析模型猜的，会猜错；先用实际用量兜底，再看是不是用户
            # 在场景卡上明确点了“生成”（force），明确点击永远优先。
            usage = _location_usage(episode, name)
            if location.get("reuse") is False and usage <= 1 and not force:
                return {
                    "episode": self._public(episode),
                    "location": location,
                    "asset": None,
                    "images": [],
                    "usage": usage,
                    "skipped": "一次性场景，不生成场景卡图；直接在镜头语言里画",
                }
            description = str(location.get("description") or "").strip()
            light = str(location.get("light") or "").strip()
            dressing = self._fixed_set_dressing(str(location.get("setDressing") or "").strip())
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
            if not asset:
                asset = self._scene_asset_for_location(str(episode.get("id") or ""), name)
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
            reference_paths: list[Path] = []
            master_id = self._world_master_image_id(str(episode.get("id") or ""))
            if master_id:
                master_image = self.library.get_image(master_id)
                if master_image:
                    reference_paths.append(self.config.images_dir / master_image.file)
            for landmark_id in [str(value) for value in (episode.get("landmarkImageIds") or []) if str(value).strip()]:
                landmark_image = self.library.get_image(landmark_id)
                if landmark_image:
                    landmark_path = self.config.images_dir / landmark_image.file
                    if landmark_path not in reference_paths:
                        reference_paths.append(landmark_path)
            result = ImageGenerationService(self.library, self.config).generate(
                prompt=prompt,
                prompt_id=None,
                model=str(model or settings["image_model"]),
                size=str(size or settings.get("defaultImageSize") or "2048x1152"),
                watermark=False,
                character_id=None,
                reference_image_paths=reference_paths,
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
            normalized_role = "first" if str(role or "first").strip().lower() == "first" else (
                "last" if str(role or "").strip().lower() == "last" else "event"
            )
            candidate_key = "lastFrameCandidates" if normalized_role == "last" else "keyframeCandidates"
            candidates = list(scene.get(candidate_key) or [])
            if not any(str(item.get("imageId")) == str(image_id) for item in candidates):
                candidates.append(
                    {
                        "imageId": image.id,
                        "imageUrl": f"/media/images/{getattr(image, 'file', '')}",
                        "thumbUrl": f"/media/thumbs/{getattr(image, 'thumb', '') or ''}",
                        "score": 0.0,
                        "scoreNote": "手动选择",
                        "created": now_iso(),
                    }
                )
            scene[candidate_key] = candidates[-16:]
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
                    scene.pop("firstFrameKind", None)
                    scene.pop("firstFrameSource", None)
                # 删掉的如果是尾帧，lastFrameImageId 也要跟着清掉，
                # 否则"删除尾帧锁定"看起来没生效，视频还会带着旧尾帧去生成。
                if removed.get("role") == "last" and str(scene.get("lastFrameImageId") or "") == str(
                    removed.get("imageId") or ""
                ):
                    scene["lastFrameImageId"] = ""
                if not any(item.get("role") == "last" for item in keyframes):
                    scene["lastFrameStatus"] = "candidates" if (scene.get("lastFrameCandidates") or []) else "none"
                self._sync_scene_keyframe_fields(scene)
                self._save(episode)
                return {"episode": self._public(episode), "removed": removed.get("keyframeId")}
            raise KeyError("关键帧不存在")

    @staticmethod
    def _frame_candidate_key(role: str) -> str:
        return "lastFrameCandidates" if str(role or "").strip().lower() == "last" else "keyframeCandidates"

    def _unlock_frame(self, scene: dict[str, Any], role: str) -> None:
        """只解除锁定，不动候选列表。"""
        if str(role or "").strip().lower() == "last":
            scene["lastFrameImageId"] = ""
            scene.pop("lastFrameKind", None)
            keyframes = [
                item for item in (scene.get("keyframes") or [])
                if not (isinstance(item, dict) and item.get("role") == "last")
            ]
            scene["keyframes"] = keyframes
            scene["lastFrameStatus"] = "candidates" if (scene.get("lastFrameCandidates") or []) else "none"
            return
        scene["firstFrameImageId"] = ""
        for key in ("firstFrameKind", "firstFrameSource", "firstFrameFromSceneId", "firstFrameFromImageId",
                    "chainFromExitState", "chainFromCamera"):
            scene.pop(key, None)
        keyframes = [
            item for item in (scene.get("keyframes") or [])
            if not (isinstance(item, dict) and item.get("role") == "first")
        ]
        scene["keyframes"] = keyframes
        scene["keyframeImageId"] = ""
        scene["keyframeStatus"] = "candidates" if (scene.get("keyframeCandidates") or []) else "none"

    def delete_frame_candidate(
        self,
        episode_id: str,
        scene_id: str,
        image_id: str,
        role: str = "first",
    ) -> dict[str, Any]:
        """删掉一张首帧/尾帧候选；如果它正锁着，顺手解锁。"""
        role = "last" if str(role or "").strip().lower() == "last" else "first"
        with self.lock:
            episode = self._load(episode_id)
            scene = next(
                (item for item in (episode.get("scenes") or []) if str(item.get("id")) == str(scene_id)),
                None,
            )
            if not scene:
                raise KeyError("分镜不存在")
            key = self._frame_candidate_key(role)
            items = [item for item in (scene.get(key) or []) if isinstance(item, dict)]
            kept = [item for item in items if str(item.get("imageId")) != str(image_id)]
            if len(kept) == len(items):
                raise KeyError("候选不存在")
            scene[key] = kept
            ids = [str(item.get("imageId")) for item in kept if item.get("imageId")]
            locked_id = str(
                (scene.get("lastFrameImageId") if role == "last" else scene.get("firstFrameImageId")) or ""
            )
            if locked_id == str(image_id):
                self._unlock_frame(scene, role)
            if role == "last":
                scene["lastFrameImageIds"] = ids
                if not scene.get("lastFrameImageId"):
                    scene["lastFrameStatus"] = "candidates" if ids else "none"
            else:
                scene["keyframeImageIds"] = ids
                if not scene.get("firstFrameImageId"):
                    scene["keyframeStatus"] = "candidates" if ids else "none"
            scene["updated"] = now_iso()
            self._save(episode)
            return self._public(episode)

    def clear_frame_candidates(
        self,
        episode_id: str,
        scene_id: str,
        role: str = "first",
        lock_only: bool = False,
    ) -> dict[str, Any]:
        """清空一类候选（lock_only=True 时只解锁、保留候选）。"""
        role = "last" if str(role or "").strip().lower() == "last" else "first"
        with self.lock:
            episode = self._load(episode_id)
            scene = next(
                (item for item in (episode.get("scenes") or []) if str(item.get("id")) == str(scene_id)),
                None,
            )
            if not scene:
                raise KeyError("分镜不存在")
            if lock_only:
                self._unlock_frame(scene, role)
            else:
                key = self._frame_candidate_key(role)
                scene[key] = []
                self._unlock_frame(scene, role)
                if role == "last":
                    scene["lastFrameImageIds"] = []
                    scene["lastFrameStatus"] = "none"
                else:
                    scene["keyframeImageIds"] = []
                    scene["keyframeStatus"] = "none"
            scene["updated"] = now_iso()
            self._save(episode)
            return self._public(episode)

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
        return {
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

    def breakdown_beat(self, episode_id: str, beat_index: int, force: bool = False) -> dict[str, Any]:
        # 和 direct_beat 同一套：读盘、拼 prompt 在锁内（毫秒级），模型调用在锁外。
        # 一次拆镜 30–40 秒，占着锁会让整页其它漫剧请求一起排队（看起来就是假死）。
        with self.lock:
            episode = self._load(episode_id)
            beat = self._beat_by_index(episode, beat_index)
            if not beat:
                raise ValueError("节拍不存在")
            existing_ids = [str(value) for value in (beat.get("sceneIds") or [])]
            existing_scenes = [
                scene for scene in (episode.get("scenes") or []) if str(scene.get("id")) in existing_ids
            ]
            if existing_scenes and not force:
                return self._public(episode)
            needs_director = not beat.get("director")

        if needs_director:
            # 补导演计划；它自己会把锁放掉再调模型，所以不能在这个锁里调。
            self.direct_beat(episode_id, beat_index)

        with self.lock:
            episode = self._load(episode_id)
            beat = self._beat_by_index(episode, beat_index)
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
            director_plan_line = self._director_plan_line(episode)
            visual_line = (
                f"{director_plan_line}\n"
                if director_plan_line
                else f"统一视觉风格：{_episode_visual(episode)}\n"
            )
            culture_line = world_culture_layer.lock_line(episode.get("worldCulture"))
            if culture_line:
                culture_line = (
                    f"世界文化锁（画面内的招牌/报头/价牌/告示文字必须遵守）：{culture_line}\n"
                    "readableText 只写拉丁字母、构造文字或图形符号；中文只能进字幕和台词，"
                    "绝不要写成画面内文字。\n"
                )
            used_motifs = action_motifs(episode, exclude_beat=str(beat.get("id") or ""))
            instruction = (
                f"章节标题：{episode.get('title') or '未命名'}\n"
                f"{visual_line}"
                f"{culture_line}"
                f"已知角色（禁止换人、换核心外观）：{json.dumps(cast, ensure_ascii=False)}\n"
                f"当前节拍（不含原文）：{json.dumps(brief, ensure_ascii=False)}\n"
                f"场景一致性（所有镜头必须保持）：{brief['setting'] or '按节拍 summary 推导'}\n"
                f"{shot_budget_line(*_prompt_budget(beat))}\n"
                f"导演计划（必须遵守）：{json.dumps(beat.get('director') or {}, ensure_ascii=False)}\n"
                f"前后节拍与上一镜：{json.dumps(neighbors, ensure_ascii=False)}\n"
                f"已使用动作：{json.dumps(context['usedActions'], ensure_ascii=False)}\n"
                f"已用过的手部母题（本镜不要再用，通用小动作全章最多一次）：{('、'.join(used_motifs) if used_motifs else '无')}\n"
                f"{tone_block}\n"
                f"{_season_prompt_block(episode.get('seasonContext'))}\n"
                f"{_mode_instruction(beat)}\n"
                f"{_narration_block(beat)}\n"
                f"导演知识库（必须遵守）：\n{director_rules}\n"
                f"{format_action_plan(action_plan)}\n\n"
                "从 intent / summary / dialogue / setting 和导演 coverage 设计可见动作；"
                "不要依赖原文，不要把 summary 逐句翻译成画面。按导演 coverage 的 function/actionKey 逐镜输出，只输出 JSON。"
            )
            used_actions = context["usedActions"]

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
            shots = raw.get("shots") if isinstance(raw.get("shots"), list) else []
            if shots:
                shots = self._critique_shots(client, text_model, episode, beat, shots, used_actions)
        except Exception as exc:
            self._mark_beat_failed(episode_id, beat_index, str(exc))
            raise
        if not shots:
            self._mark_beat_failed(episode_id, beat_index, "文本模型没有返回可用镜头")
            raise ValueError("文本模型没有返回可用镜头")

        with self.lock:
            episode = self._load(episode_id)
            beat = self._beat_by_index(episode, beat_index)
            if not beat:
                raise ValueError("节拍不存在")
            beats = episode.get("beats") if isinstance(episode.get("beats"), list) else []
            insert_at = None
            if force:
                original_scenes = episode.get("scenes") if isinstance(episode.get("scenes"), list) else []
                touched_ids = {str(value) for value in (beat.get("sceneIds") or [])}
                touched = [scene for scene in original_scenes if str(scene.get("id")) in touched_ids]
                if touched:
                    insert_at = min(
                        (
                            position
                            for position, scene in enumerate(original_scenes)
                            if str(scene.get("id")) in touched_ids
                        ),
                        default=0,
                    )
                    takes = episode.get("takes", [])
                    for old_scene in touched:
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
                    episode["finalVideoFile"] = None
                    episode["finalDuration"] = 0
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
            uncast_lines: list[str] = []
            # Split the beat's time budget across its shots.  Without this the
            # shot designer treats every shot as an independent 5s request and a
            # 10s beat can come back as 20s (or a 15s beat as 5s).
            usable_shots = [
                item for item in shots[:8]
                if isinstance(item, dict) and str(item.get("prompt") or "").strip()
            ]
            # 时长由台词决定：每镜下限 = 这一镜要说的台词按语速念完的时间，
            # 加起来超出节拍预算就加长这一拍（不压语速、不改台词）。
            budget_seconds, speech_total = effective_beat_budget(beat)
            shot_budget = budget_seconds or sum(
                _clamp_scene_duration(item.get("duration"), default=5) for item in usable_shots
            )
            # 4 秒是单镜下限：模型多给的镜头会让这一拍凭 4×N 把预算撑长，
            # 所以这里硬收口，并记一条 warning 说明砍了几个（不静默丢）。
            shot_cap = shot_cap_for_budget(shot_budget) if shot_budget else len(usable_shots)
            if len(usable_shots) > shot_cap:
                _warn_once(
                    episode,
                    f"{beat.get('title') or beat.get('id')}：拆镜给了",
                    f"{beat.get('title') or beat.get('id')}：拆镜给了 {len(usable_shots)} 镜，"
                    f"{shot_budget} 秒最多 {shot_cap} 镜，已截断多余的镜头",
                )
                usable_shots = usable_shots[:shot_cap]
            shot_durations, allocated_seconds = allocate_shot_durations(usable_shots, shot_budget)
            planned_target = int(beat.get("targetDuration") or 0)
            if allocated_seconds != planned_target:
                beat["durationPlanned"] = planned_target
                beat["targetDuration"] = allocated_seconds
                beat["speechSeconds"] = speech_total or round(
                    sum(speech_layer.shot_seconds(item) for item in usable_shots), 2
                )
                beat["durationSource"] = (
                    "speech"
                    if speech_total and allocated_seconds > planned_target
                    else "minimum"
                )
                if speech_total and allocated_seconds > planned_target:
                    _warn_once(
                        episode,
                        f"{beat.get('title') or beat.get('id')}：台词按语速要",
                        f"{beat.get('title') or beat.get('id')}：台词按语速要 {beat['speechSeconds']}s，"
                        f"原预算 {planned_target}s 装不下，这一拍已加到 {allocated_seconds}s"
                        "（要压回原时长只能删/砍台词，程序不会替你把台词念快）。",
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
                timing_info = timing_layer.shot_floor(item)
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
                        # 不在 cast 里的说话人（围观者、画外人声、群像）不能静默丢掉：
                        # 台词丢了观众就听不到这一拍的信息。留成画外音，字幕照出，
                        # 不进 characters（不给它生成定妆图）。
                        uncast_lines.append(f"{speaker}：{line_text[:40]}")
                        dialogue.append(
                            {
                                "speaker": speaker[:20],
                                "line": line_text[:220],
                                "delivery": str(line_item.get("delivery") or "").strip()[:80],
                                "uncast": True,
                            }
                        )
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
                    # 这一镜为什么是这么多秒：台词/运镜/动作/特写各占多少
                    "timing": timing_info,
                    "durationReason": timing_layer.describe(timing_info),
                    "needsLastFrame": bool(timing_info.get("needsLastFrame")),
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
                if uncast_lines:
                    beat["uncastLines"] = uncast_lines[:8]
                    _warn_once(
                        episode,
                        f"{beat.get('title') or beat.get('id')}：说话人不在 cast 里",
                        f"{beat.get('title') or beat.get('id')}：{len(uncast_lines)} 句说话人不在 cast 里"
                        "（群像/画外）。台词照念、字幕照出，但不生成定妆图；"
                        "要给他们定妆就先把群像登记成 cast——" + " / ".join(uncast_lines[:3]),
                    )
                # 台词落镜检查：节拍里的每一句都必须出现在某个镜头里，丢了要报出来。
                spoken = [
                    (str(line.get("speaker") or ""), str(line.get("line") or ""))
                    for line in (beat.get("dialogue") or [])
                    if isinstance(line, dict) and str(line.get("speaker") or "").strip()
                ]
                landed = [line for scene in scenes if str(scene.get("beatId")) == str(beat.get("id"))
                          for line in (scene.get("dialogue") or [])]
                missing = [
                    f"{speaker}：{line[:30]}"
                    for speaker, line in spoken
                    if not any(line and (line in str(item.get("line") or "")
                                         or str(item.get("line") or "") in line)
                               for item in landed)
                ]
                motif_counts = {}
                for scene in scenes:
                    if str(scene.get("beatId")) != str(beat.get("id")):
                        continue
                    body = " ".join(str(scene.get(key) or "") for key in ("action", "performance"))
                    for motif in ACTION_MOTIFS:
                        if motif in body:
                            motif_counts[motif] = motif_counts.get(motif, 0) + 1
                repeated = [name for name, count in motif_counts.items() if count >= 2]
                if repeated:
                    _warn_once(
                        episode,
                        f"{beat.get('title') or beat.get('id')}：动作母题重复",
                        f"{beat.get('title') or beat.get('id')}：这一拍里「{'、'.join(repeated)}」用了不止一次，"
                        "同一种小动作全章最多一次；把多余的那次改成这一场特有的动作，或者让人物不动。",
                    )
                if missing:
                    beat["missingLines"] = missing[:8]
                    _warn_once(
                        episode,
                        f"{beat.get('title') or beat.get('id')}：有 {len(missing)} 句台词没落进",
                        f"{beat.get('title') or beat.get('id')}：有 {len(missing)} 句台词没落进任何镜头："
                        + " / ".join(missing[:3]),
                    )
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
            # force 重拆：这一拍的旧镜头要从流水线撤下（进回收站），否则新旧同时挂在
            # 页面上，看起来就像"重拆没生效"，而且越拆越多。
            old_ids = {
                str(value) for value in (beat.get("sceneIds") or [])
            } - set(created_ids)
            if old_ids:
                for old_scene in scenes:
                    if isinstance(old_scene, dict) and str(old_scene.get("id")) in old_ids:
                        old_scene["trashed"] = True
                        old_scene["primaryTakeId"] = None
                        old_scene["videoFile"] = None
                for take in episode.get("takes") or []:
                    if not isinstance(take, dict):
                        continue
                    if str(take.get("sceneId") or "") in old_ids:
                        if str(take.get("status") or "") == "active":
                            take["status"] = "trash"
                            take["trashedFromSceneId"] = take.get("sceneId")
                            take["sceneId"] = None
            beat["status"] = "expanded"
            beat["sceneIds"] = created_ids
            beat["error"] = ""
            if beats and all(item.get("sceneIds") for item in beats):
                episode["status"] = "storyboard"
            else:
                episode["status"] = "plan"
            # 成片实际时长（按语速定出来的镜头时长之和），和 targetSeconds 分开记：
            # 「按台词算出来要多久」和「原本想做多长」是两件事。
            episode["measuredSeconds"] = sum(
                int(scene.get("duration") or 0)
                for scene in scenes
                if isinstance(scene, dict) and not scene.get("trashed")
            )
            episode["measuredSpeechSeconds"] = round(
                sum(float(item.get("speechSeconds") or 0) for item in beats), 2
            )
            target_seconds = int(episode.get("targetSeconds") or 0)
            if target_seconds and episode["measuredSeconds"] > target_seconds * 1.05:
                _warn_once(
                    episode,
                    f"按语速成片 {episode['measuredSeconds']}s",
                    f"按语速，这 {len(beats)} 拍成片 {episode['measuredSeconds']}s，超过目标 "
                    f"{target_seconds}s（台词本身 {episode['measuredSpeechSeconds']}s）。"
                    "程序不会为了凑目标把台词念快：要缩短只能删/合并台词，或减少事件节拍。",
                )
            episode["breakdownProvider"] = provider
            episode["breakdownModel"] = text_model
            episode["updated"] = now_iso()
            self._auto_link_cast(episode)
            self._normalize_scene_cast(episode)
            self._save(episode)
            new_scene_ids = list(created_ids)
            has_dialogue = any(
                (scene.get("dialogue") or [])
                for scene in scenes
                if str(scene.get("id")) in set(created_ids)
            )
        # 锁外：让文本模型给新镜头的台词断句配速（一次小调用；失败不影响拆镜）
        if self._auto_pacing_enabled() and has_dialogue:
            try:
                self.plan_line_pacing(episode_id, new_scene_ids)
            except Exception as exc:
                LOGGER.warning("分句配速失败（保留整句倍率）：%s", exc)
        with self.lock:
            return self._public(self._load(episode_id))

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

    @staticmethod
    def _scriptify_batches(
        episode: dict[str, Any], scenes: list[dict[str, Any]]
    ) -> list[list[dict[str, Any]]]:
        """按所属节拍把镜头分批：一批就是一个节拍的那 2–3 个镜头。

        一次把整集三十多个镜头塞进一次调用，输出长、解析脆、失败全丢；
        按拍拆开后单批输出小得多，坏一批只重跑那一批。
        """
        order = {
            str(beat.get("id")): position
            for position, beat in enumerate(episode.get("beats") or [])
            if isinstance(beat, dict)
        }
        buckets: dict[str, list[dict[str, Any]]] = {}
        for scene in scenes:
            buckets.setdefault(str(scene.get("beatId") or ""), []).append(scene)
        keys = sorted(buckets, key=lambda key: (order.get(key, len(order)), key))
        return [buckets[key] for key in keys]

    def scriptify(self, episode_id: str, scene_ids: list[str] | None = None) -> dict[str, Any]:
        """剧本化：按节拍分批调用，一批只喂该拍的那几个镜头。

        每批写完立刻落盘：中途某批失败不会丢掉前面已经生成好的场次，
        再点一次只会重算这些场次（幂等覆盖）。
        """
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
            batches = self._scriptify_batches(episode, scenes)
            header = (
                f"章节标题：{episode.get('title') or '未命名'}\n"
                f"统一视觉风格：{_episode_visual(episode)}\n"
                f"角色核心（禁止换人/换核心外观）：{json.dumps(cast, ensure_ascii=False)}\n"
            )

        updated_total = 0
        failures: list[str] = []
        previous_scene: dict[str, Any] | None = None
        for position, batch in enumerate(batches, start=1):
            beat = beats_by_id.get(str(batch[0].get("beatId") or "")) or {}
            brief = _beat_brief(beat) if beat else {}
            scene_payload = [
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
                for scene in batch
            ]
            narration_block = _narration_block(beat)
            instruction = (
                header
                + f"本批是第 {position}/{len(batches)} 批，只包含节拍「{beat.get('title') or '未标注'}」"
                f"的 {len(batch)} 个镜头。\n"
                + "上一镜（只用来延续空间、服装和光线，不是本批内容）："
                + (json.dumps(previous_scene, ensure_ascii=False) if previous_scene else "无")
                + "\n"
                + f"分镜（含所属节拍的 summary / intent / dialogue / setting，不含原文）：{json.dumps(scene_payload, ensure_ascii=False, indent=2)}\n\n"
                + (f"{narration_block}\n" if narration_block else "")
                + "只输出本批这几个 SCENE ID 的结果，按 SCENE ID 逐场输出剧本和 videoPrompt。"
                "videoPrompt 要表达节拍 intent，不要把 summary 逐句翻译成画面；台词只能来自输入 dialogue。只输出 JSON。\n"
                "叙述规则（硬约束）：\n"
                "1. 剧本里不许出现【旁白】/画外音/OS 段落；没有输入台词就只写【动作】【表演】【镜头】。\n"
                "2. 画面内文字（招牌/报纸/告示/票根）每场最多 1 条、每条 ≤12 字，写进【镜头】或【动作】，不要写成台词。\n"
                "3. 不要用「气氛紧张」「内心复杂」这类评价代替可见动作；心理活动一律转成停顿、呼吸、手部动作、眼神。\n"
                "4. 拍不出来的背景信息，宁可留到下一镜用画面交代，也不要写进旁白。\n"
                "5. 只有「叙述分诊」里点名允许的旁白，才能写进场次的 narration 字段（≤40 字）；没有分诊就不要给 narration。\n"
                "6. narration 是后期配音/字幕，不是画面：不要把它写进 videoPrompt 或【镜头】。"
            )
            try:
                raw = client.chat_json(
                    [
                        {"role": "system", "content": SCRIPT_SYSTEM_PROMPT},
                        {"role": "user", "content": instruction},
                    ],
                    model=text_model,
                    temperature=0.35,
                    max_tokens=16000,
                )
            except Exception as exc:  # 单批失败不拖垮整集
                failures.append(f"B{position:02d}「{beat.get('title') or '未标注'}」{str(exc)[:160]}")
                LOGGER.warning("剧本化第 %d/%d 批失败：%s", position, len(batches), exc)
                continue
            items = raw.get("scenes") if isinstance(raw.get("scenes"), list) else []
            with self.lock:
                episode = self._load(episode_id)
                by_id = {
                    str(scene.get("id")): scene
                    for scene in episode.get("scenes", [])
                    if isinstance(scene, dict)
                }
                now = now_iso()
                updated = 0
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
                    narration_text = str(item.get("narration") or "").strip()[:80]
                    if narration_text:
                        scene["narration"] = narration_text
                    else:
                        scene.pop("narration", None)
                    scene["scriptProvider"] = provider
                    scene["scriptModel"] = text_model
                    scene["scriptUpdated"] = now
                    updated += 1
                if updated:
                    episode["scriptifiedAt"] = now
                    self._save(episode)
                    updated_total += updated
                tail = by_id.get(str(batch[-1].get("id"))) or batch[-1]
                previous_scene = {
                    "title": tail.get("title"),
                    "videoPrompt": str(tail.get("videoPrompt") or tail.get("prompt") or "")[:300],
                }

        if not updated_total:
            detail = failures[0] if failures else "文本模型没有返回可用的剧本与视频提示词"
            raise ValueError(f"{detail}，请重试")
        if failures:
            LOGGER.warning(
                "剧本化完成 %d 场，但 %d 批失败：%s",
                updated_total,
                len(failures),
                "；".join(failures)[:600],
            )
        with self.lock:
            episode = self._load(episode_id)
            public = self._public(episode)
        report = self._scriptify_report(public, [str(scene.get("id") or "") for scene in scenes])
        if report["narrationHits"]:
            LOGGER.warning(
                "剧本化产出里仍有 %d 处旁白段，建议改成画面或画面文字", report["narrationHits"]
            )
        public["scriptifyReport"] = report
        return public

    @staticmethod
    def _scriptify_report(episode: dict[str, Any], wanted: list[str]) -> dict[str, Any]:
        """剧本化的体检数字：多少场没台词、有没有旁白段落。给前端提示和日志用。"""
        wanted_ids = {str(item) for item in wanted if item}
        scenes = [
            scene
            for scene in (episode.get("scenes") or [])
            if isinstance(scene, dict) and (not wanted_ids or str(scene.get("id")) in wanted_ids)
        ]
        scripted = [scene for scene in scenes if str(scene.get("script") or "").strip()]
        no_dialogue = [scene for scene in scripted if not (scene.get("dialogue") or [])]
        narration_lines = [scene for scene in scripted if str(scene.get("narration") or "").strip()]
        narration_hits = sum(
            len(re.findall(r"【\s*(?:旁白|画外音|OS)\s*】", str(scene.get("script") or ""), flags=re.IGNORECASE))
            for scene in scripted
        )
        return {
            "total": len(scenes),
            "scripted": len(scripted),
            "noDialogue": len(no_dialogue),
            "noDialogueRatio": round(len(no_dialogue) / len(scripted), 3) if scripted else 0,
            "narrationHits": narration_hits,
            "narrationLines": len(narration_lines),
        }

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
        client = ArkClient(self.config)
        model = str(settings["video_model"])
        jobs: list[dict[str, Any]] = []
        prep_errors: list[str] = []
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
        """查视频任务进度。

        查询和下载都是网络调用，**必须在锁外跑**：以前整段都在锁里，
        生成过程中每 2 秒一次的轮询会把锁占住，别的操作（改首尾帧、删锁定）
        就得排队等一次轮询——这就是"点一下等 30 秒"的来源。
        """
        with self.lock:
            episode = self._load(episode_id)
            pending = [
                {
                    "id": str(scene.get("id") or ""),
                    "task": str(scene.get("providerTaskId") or ""),
                    "channel": str(scene.get("providerChannel") or "ark"),
                }
                for scene in (episode.get("scenes") or [])
                if scene.get("status") in {"queued", "running"}
            ]
        if not pending:
            with self.lock:
                return self._public(self._load(episode_id))

        settings = self.config.load_settings()
        client = ArkClient(self.config)
        results: list[dict[str, Any]] = []
        for item in pending:
            if not item["task"]:
                results.append(
                    {"id": item["id"], "status": "failed", "error": "任务缺少上游编号"}
                )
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
                results.append(
                    {
                        "id": item["id"],
                        "status": "failed",
                        "providerStatus": "failed",
                        "error": message,
                    }
                )
                continue
            status = _normalize_status(payload)
            record: dict[str, Any] = {
                "id": item["id"],
                "status": status,
                "providerStatus": payload.get("status"),
            }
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
            by_id = {
                str(scene.get("id")): scene for scene in (episode.get("scenes") or [])
            }
            for record in results:
                scene = by_id.get(record["id"])
                if scene is None:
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
        from .seed_audio import SeedAudioClient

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

    def voice_preview_line(self, episode_id: str, line_id: str) -> dict[str, Any]:
        """只合成这一句，用来试听音色；不跑整集，也不改别的句子。"""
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

    # 程序图层：默认摆位（相对画幅，分辨率无关）
    _GRAPHIC_PLACEMENT = {
        "panel": {"x": 0.012, "y": 0.120, "width": 0.62, "mode": "alpha"},
        "notice": {"x": 0.040, "y": 0.150, "width": 0.34, "mode": "wall"},
        "newspaper": {"x": 0.050, "y": 0.100, "width": 0.58, "mode": "alpha"},
    }
    _GRAPHIC_STYLE = {"panel": "cold_hud", "notice": "parchment", "newspaper": "letterpress"}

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
            for index, scene in enumerate(scenes):
                path = media_dir / str(scene["videoFile"])
                if not path.exists():
                    raise ValueError(f"分镜文件缺失：{path.name}")
                # 程序图形层（面板/通告/报纸）：先烘进这一镜，再进总图
                path = self._overlay_graphic(scene, path, media_dir)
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
            sfx_index = -1
            bgm_bed_index = -1
            if sfx_bed_path:
                sfx_index = len(scenes) + (1 if voice_track_path else 0)
                inputs.extend(["-i", str(sfx_bed_path)])
            if bgm_bed_path:
                bgm_bed_index = (sfx_index if sfx_index >= 0 else len(scenes)) + 1
                inputs.extend(["-i", str(bgm_bed_path)])
            music_index = len(scenes) + (1 if voice_track_path else 0) + (1 if sfx_bed_path else 0) + (1 if bgm_bed_path else 0)
            if music_path:
                inputs.extend(["-stream_loop", "-1", "-i", str(music_path)])
            try:
                music_gain = float(episode.get("musicGainDb", -18))
            except (TypeError, ValueError):
                music_gain = -18.0
            music_gain = max(-40.0, min(0.0, music_gain))
            music_ducking = bool(episode.get("musicDucking", True))
            if voice_track_path and sfx_bed_path and bgm_bed_path:
                concat_inputs = "".join(f"[v{index}]" for index in range(len(scenes)))
                filters.append(f"{concat_inputs}concat=n={len(scenes)}:v=1:a=0[outv]")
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
                concat_inputs = "".join(f"[v{index}]" for index in range(len(scenes)))
                filters.append(f"{concat_inputs}concat=n={len(scenes)}:v=1:a=0[outv]")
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
            episode["finalDuration"] = sum(int(scene.get("duration") or 5) for scene in scenes)
            episode["finalHasAudio"] = bool(any_audio or music_path or voice_track_path)
            episode["status"] = "composed"
            self._save(episode)
            return self._public(episode)

    # ------------------------------------------------------------------
    # update / delete
    # ------------------------------------------------------------------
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

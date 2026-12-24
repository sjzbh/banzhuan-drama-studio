"""镜头级参考包（ReferencePack）+ 多候选评审 + 定向重抽。

参考包是「这一镜出图到底绑定了哪些资产版本」的单一事实来源：
identity / outfit / location / prop / style / negative 六个槽位各自记录
资产 ID 与内容摘要，参考图按顺序标注用途；包指纹变化即表示绑定漂移。

它不替代镜头契约：契约管「这一镜怎么拍」，参考包管「画的是谁、哪套
衣服、哪个场景、哪些道具、什么画风、不要出现什么」。出图前把两者一起
注入提示词；出图后用 scoring 复用现有评分，并让 VLM 按契约与参考包做
定向复查；重抽只追加候选与追溯记录，不覆盖人工已经点选的首尾帧。

模块前半部分是纯函数（可离线测试），后半部分 ReferencePackMixin 混入
EpisodeService，沿用「锁内读 → 锁外调模型 → 锁内落盘」的三段式。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any

from . import shot_contract as shot_contract_layer
from . import tone as tone_layer
from .looks import compose_outfit, look_parts, look_text
from .staging import staging_from_scene
from .styles import (
    infer_style_key,
    normalize_style_key,
    resolve_style,
    style_revision,
    style_visual_line,
)
from .utils import now_iso

SCHEMA_VERSION = 1
SLOT_KEYS = ("identity", "outfit", "location", "prop", "style", "negative")
DEFAULT_MAX_IMAGES = 8
DEFAULT_MAX_REROLLS = 2
DEFAULT_BUDGET_YUAN = 0.0
DEFAULT_IMAGE_PRICE = 0.25
_MAX_REF_IMAGES = 4


def _pipeline_live():
    """Late-binding hook so tests patching darkroom.pipeline.* keep working."""
    from . import pipeline as module
    return module


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def _digest(value: Any) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _text(value: Any, limit: int = 400) -> str:
    if isinstance(value, (list, tuple, set)):
        value = "、".join(str(item).strip() for item in value if str(item).strip())
    return str(value or "").strip()[:limit]


def _clean_list(value: Any, limit: int = 8) -> list[str]:
    if isinstance(value, str):
        items = re.split(r"[,，、;；/\n]+", value)
    elif isinstance(value, (list, tuple, set)):
        items = list(value)
    else:
        items = []
    result: list[str] = []
    for item in items:
        text = _text(item, 120)
        if text and text not in result:
            result.append(text)
        if len(result) >= limit:
            break
    return result


def _style_key_of(episode: dict[str, Any]) -> str:
    settings = episode.get("settings") if isinstance(episode.get("settings"), dict) else {}
    context = episode.get("seasonContext") if isinstance(episode.get("seasonContext"), dict) else {}
    stored = settings.get("styleKey") or context.get("styleKey")
    if stored:
        return normalize_style_key(stored)
    return infer_style_key(episode.get("visualStyle") or "")


def _scene_cast_names(scene: dict[str, Any]) -> list[str]:
    """本镜绑定角色名：兼容 scene.characters（新）与 scene.castRefs（旧/黄金集）。"""
    names: list[str] = []
    for name in scene.get("characters") or []:
        text = _text(name, 60)
        if text and text not in names:
            names.append(text)
    for ref in scene.get("castRefs") or []:
        if not isinstance(ref, dict):
            continue
        text = _text(ref.get("name"), 60)
        if text and text not in names:
            names.append(text)
    return names


def _normalize_role(role: Any) -> str:
    return "last" if str(role or "").strip().lower() == "last" else "first"


def _wardrobe_of(source: Any) -> str:
    if not source:
        return ""
    parts = look_parts(source)
    return compose_outfit(
        parts["outfit"],
        parts["outfit_top"],
        parts["outfit_bottom"],
        parts["socks"],
        parts["shoes"],
        parts["accessories"],
    ).strip()


def _is_generic_wardrobe(text: Any) -> bool:
    value = str(text or "").strip()
    return not value or value in {"固定服装", "固定造型"} or value.startswith("固定造型")


def _image_version(library: Any, image_id: str) -> str:
    payload: dict[str, Any] = {"imageId": image_id}
    if library is not None:
        try:
            image = library.get_image(image_id)
        except Exception:  # noqa: BLE001
            image = None
        if image is not None:
            payload["file"] = str(getattr(image, "file", "") or "")
            payload["styleKey"] = str(getattr(image, "style_key", "") or "")
            payload["styleRevision"] = int(getattr(image, "style_revision", 0) or 0)
    return _digest(payload)


# ---------------------------------------------------------------------------
# 槽位构建（纯函数）
# ---------------------------------------------------------------------------
def _identity_slots(
    episode: dict[str, Any],
    scene: dict[str, Any],
    contract: dict[str, Any],
    library: Any,
    warnings: list[dict[str, Any]],
    missing: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    cast_by_name = {
        str(item.get("name")): item
        for item in (episode.get("cast") or [])
        if isinstance(item, dict)
    }
    cast_ref_by_name = {
        str(item.get("name")): item
        for item in (scene.get("castRefs") or [])
        if isinstance(item, dict)
    }
    contract_cast = {
        str(item.get("name")): item
        for item in (contract.get("cast") or [])
        if isinstance(item, dict) and item.get("name")
    }
    entries: list[dict[str, Any]] = []
    for index, name in enumerate(_scene_cast_names(scene), start=1):
        member = cast_by_name.get(name) or {}
        cast_ref = cast_ref_by_name.get(name) or {}
        contract_member = contract_cast.get(name) or {}
        character_id = _text(
            member.get("characterId") or cast_ref.get("characterId"), 80
        )
        character = None
        if character_id and library is not None:
            try:
                character = library.get_character(character_id)
            except Exception:  # noqa: BLE001
                character = None
        look = look_text(character) if character is not None else ""
        if not look:
            look = look_text(member)
        image_ids: list[str] = []

        def add_image(value: Any) -> None:
            text = _text(value, 120)
            if text and text not in image_ids:
                image_ids.append(text)

        add_image(member.get("referenceImageId"))
        for image_id in member.get("referenceImageIds") or []:
            add_image(image_id)
        add_image(cast_ref.get("lookId"))
        look_id = _text(
            cast_ref.get("lookId")
            or contract_member.get("lookId")
            or member.get("lookId")
            or member.get("referenceImageId"),
            120,
        )
        identity_code = ""
        if character is not None:
            try:
                identity_code = str(character.identity_code)
            except Exception:  # noqa: BLE001
                identity_code = ""
        asset_kind = "character" if character is not None else ("cast" if (member or cast_ref) else "scene")
        asset_id = (
            _text(member.get("assetId"), 80)
            or _text(cast_ref.get("assetId"), 80)
            or identity_code
            or f"CAST-{index:04d}"
        )
        style_key = ""
        if character is not None:
            style_key = normalize_style_key(getattr(character, "style_key", "") or "")
        if not style_key:
            style_key = normalize_style_key(member.get("styleKey") or "")
        version_payload = {
            "name": name,
            "asset": asset_kind,
            "assetId": asset_id,
            "characterId": character_id,
            "lookId": look_id,
            "identityCode": identity_code,
            "imageIds": image_ids,
            "look": look,
        }
        entry = {
            "name": name,
            "asset": asset_kind,
            "assetId": asset_id,
            "characterId": character_id,
            "lookId": look_id,
            "identityCode": identity_code,
            "styleKey": style_key,
            "imageIds": image_ids,
            "look": look[:400],
            "version": _digest(version_payload),
        }
        entries.append(entry)
        if not look and not image_ids:
            missing.append(
                {"slot": "identity", "name": name, "message": "缺少外形描述与角色参考图"}
            )
        else:
            if not image_ids:
                warnings.append(
                    {"slot": "identity", "name": name, "message": "缺少角色参考图，仅靠文字锁身份"}
                )
            if not look:
                warnings.append(
                    {"slot": "identity", "name": name, "message": "缺少外形描述，仅靠参考图锁身份"}
                )
    return entries


def _outfit_slots(
    episode: dict[str, Any],
    scene: dict[str, Any],
    contract: dict[str, Any],
    library: Any,
    warnings: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    cast_by_name = {
        str(item.get("name")): item
        for item in (episode.get("cast") or [])
        if isinstance(item, dict)
    }
    cast_ref_by_name = {
        str(item.get("name")): item
        for item in (scene.get("castRefs") or [])
        if isinstance(item, dict)
    }
    contract_cast = {
        str(item.get("name")): item
        for item in (contract.get("cast") or [])
        if isinstance(item, dict) and item.get("name")
    }
    entries: list[dict[str, Any]] = []
    for index, name in enumerate(_scene_cast_names(scene), start=1):
        member = cast_by_name.get(name) or {}
        cast_ref = cast_ref_by_name.get(name) or {}
        contract_member = contract_cast.get(name) or {}
        character_id = _text(
            member.get("characterId") or cast_ref.get("characterId"), 80
        )
        character = None
        if character_id and library is not None:
            try:
                character = library.get_character(character_id)
            except Exception:  # noqa: BLE001
                character = None
        outfit = ""
        source = "missing"
        contract_wardrobe = _text(contract_member.get("wardrobe"), 160)
        if not _is_generic_wardrobe(contract_wardrobe):
            outfit = contract_wardrobe
            source = "contract"
        else:
            outfit = _wardrobe_of(character) if character is not None else ""
            if outfit:
                source = "character"
            else:
                outfit = _wardrobe_of(member)
                if outfit:
                    source = "cast"
                else:
                    outfit = _wardrobe_of(cast_ref)
                    if outfit:
                        source = "castRef"
        look_id = _text(
            contract_member.get("lookId")
            or cast_ref.get("lookId")
            or member.get("lookId")
            or member.get("referenceImageId"),
            120,
        )
        asset_kind = "character" if character_id else ("cast" if (member or cast_ref) else "scene")
        asset_id = (
            _text(member.get("assetId"), 80)
            or _text(cast_ref.get("assetId"), 80)
            or f"CAST-{index:04d}"
        )
        entry = {
            "name": name,
            "asset": asset_kind,
            "assetId": asset_id,
            "characterId": character_id,
            "lookId": look_id,
            "outfit": outfit[:300],
            "source": source,
            "version": _digest(
                {
                    "name": name,
                    "assetId": asset_id,
                    "lookId": look_id,
                    "outfit": outfit,
                    "source": source,
                }
            ),
        }
        entries.append(entry)
        if not outfit:
            warnings.append(
                {"slot": "outfit", "name": name, "message": "缺少服装锁定（人物卡与镜头契约都为空）"}
            )
    return entries


def _find_location_card(
    episode: dict[str, Any],
    scene: dict[str, Any],
    contract: dict[str, Any],
) -> dict[str, Any] | None:
    cards = [item for item in (episode.get("locations") or []) if isinstance(item, dict)]
    asset_refs = scene.get("assetRefs") if isinstance(scene.get("assetRefs"), dict) else {}
    ref_scene = asset_refs.get("scene") if isinstance(asset_refs.get("scene"), dict) else {}
    contract_location = (
        contract.get("location") if isinstance(contract.get("location"), dict) else {}
    )
    candidate_ids = [
        _text(scene.get("sceneAssetId"), 80),
        _text(ref_scene.get("id"), 80),
        _text(contract_location.get("sceneAssetId"), 80),
    ]
    for card in cards:
        card_id = _text(card.get("id"), 80)
        if card_id and card_id in candidate_ids:
            return card
    wanted_name = _text(contract_location.get("name") or ref_scene.get("name"), 80)
    if wanted_name:
        for card in cards:
            if _text(card.get("name"), 80) == wanted_name:
                return card
    setting = str(scene.get("setting") or "")
    best: dict[str, Any] | None = None
    best_len = 0
    for card in cards:
        name = _text(card.get("name"), 80)
        if name and name in setting and len(name) > best_len:
            best = card
            best_len = len(name)
    return best


def _location_slot(
    episode: dict[str, Any],
    scene: dict[str, Any],
    contract: dict[str, Any],
    warnings: list[dict[str, Any]],
    missing: list[dict[str, Any]],
) -> dict[str, Any]:
    card = _find_location_card(episode, scene, contract)
    contract_location = (
        contract.get("location") if isinstance(contract.get("location"), dict) else {}
    )
    setting = _text(scene.get("setting"), 300)
    name = _text(
        (card or {}).get("name")
        or contract_location.get("name")
        or setting,
        80,
    )
    if not card and not name and not setting:
        missing.append({"slot": "location", "name": "", "message": "未找到场景卡或场景描述"})
        return {}
    asset_id = _text((card or {}).get("id") or contract_location.get("sceneAssetId"), 80)
    image_ids = [
        _text(value, 120)
        for value in ((card or {}).get("imageIds") or [])
        if _text(value, 120)
    ]
    image_id = _text((card or {}).get("imageId"), 120)
    if not image_id and image_ids:
        image_id = image_ids[-1]
    blockout_image_id = _text(scene.get("blockoutImageId"), 120)
    anchors = _clean_list(contract_location.get("anchors"), 8)
    if not anchors and isinstance(card, dict):
        anchors = _clean_list(card.get("sceneAnchors") or card.get("anchors"), 8)
    payload = {
        "assetId": asset_id,
        "worldAssetId": _text((card or {}).get("assetId"), 80),
        "name": name,
        "imageId": image_id,
        "blockoutImageId": blockout_image_id,
        "setting": setting,
        "anchors": anchors,
    }
    entry = {
        "asset": "location",
        **payload,
        "version": _digest(payload),
    }
    if not image_id:
        warnings.append(
            {
                "slot": "location",
                "name": name,
                "message": f"场景「{name or '未命名'}」缺少场景卡参考图",
            }
        )
    return entry


def _prop_visual_lock(card: dict[str, Any]) -> str:
    lock = _text(card.get("visualLock"), 300)
    if lock:
        return lock
    bits: list[str] = []
    if card.get("description"):
        bits.append(f"外形：{_text(card.get('description'), 160)}")
    if card.get("material"):
        bits.append(f"材质：{_text(card.get('material'), 80)}")
    if card.get("color"):
        bits.append(f"颜色：{_text(card.get('color'), 80)}")
    return "；".join(bits)


def _prop_slots(
    episode: dict[str, Any],
    scene: dict[str, Any],
    contract: dict[str, Any],
) -> list[dict[str, Any]]:
    cards = {
        _text(item.get("id"), 80): item
        for item in (episode.get("props") or [])
        if isinstance(item, dict) and _text(item.get("id"), 80)
    }
    contract_props = [
        item for item in (contract.get("props") or []) if isinstance(item, dict) and item.get("name")
    ]
    by_name = {_text(item.get("name"), 60): item for item in contract_props}
    entries: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    seen_names: set[str] = set()
    for prop_id in scene.get("propAssetIds") or []:
        card = cards.get(_text(prop_id, 80))
        if not card:
            continue
        name = _text(card.get("name") or prop_id, 60)
        contract_prop = by_name.get(name) or {}
        forbidden = _clean_list(card.get("forbidden"), 6)
        visual_lock = _prop_visual_lock(card)
        payload = {
            "assetId": _text(card.get("id"), 80),
            "worldAssetId": _text(card.get("assetId"), 80),
            "name": name,
            "state": _text(contract_prop.get("state") or card.get("state"), 20),
            "holder": _text(contract_prop.get("holder") or card.get("holder"), 40),
            "visualLock": visual_lock[:300],
            "forbidden": forbidden,
            "source": "card",
        }
        key = payload["assetId"] or name
        if key in seen_keys or name in seen_names:
            continue
        seen_keys.add(key)
        seen_names.add(name)
        entries.append({"asset": "prop", **payload, "version": _digest(payload)})
    for contract_prop in contract_props:
        name = _text(contract_prop.get("name"), 60)
        if not name or name in seen_names:
            continue
        card = next(
            (
                item
                for item in cards.values()
                if _text(item.get("name"), 60) == name
            ),
            None,
        )
        if card is not None:
            # 契约里点名的道具，即使 scene.propAssetIds 漏了也补上卡片血统
            forbidden = _clean_list(card.get("forbidden"), 6)
            visual_lock = _prop_visual_lock(card)
            payload = {
                "assetId": _text(card.get("id"), 80) or f"PROP:{name}",
                "worldAssetId": _text(card.get("assetId"), 80),
                "name": name,
                "state": _text(contract_prop.get("state"), 20),
                "holder": _text(contract_prop.get("holder"), 40),
                "visualLock": visual_lock[:300],
                "forbidden": forbidden,
                "source": "card",
            }
        else:
            payload = {
                "assetId": f"PROP:{name}",
                "worldAssetId": "",
                "name": name,
                "state": _text(contract_prop.get("state"), 20),
                "holder": _text(contract_prop.get("holder"), 40),
                "visualLock": "",
                "forbidden": [],
                "source": "contract",
            }
        key = payload["assetId"]
        if key in seen_keys:
            continue
        seen_keys.add(key)
        seen_names.add(name)
        entries.append({"asset": "prop", **payload, "version": _digest(payload)})
    return entries


def _style_slot(
    episode: dict[str, Any],
    style_key: str,
    style_data: dict[str, Any] | None,
    palette: list[str] | None,
    style_prompt_suffix: str | None,
) -> dict[str, Any]:
    key = normalize_style_key(style_key or _style_key_of(episode))
    preset = resolve_style(key)
    data = dict(style_data or {})
    palette_values = [
        str(value).strip()
        for value in (palette or data.get("palette") or preset.get("palette") or [])
        if str(value).strip()
    ]
    negative_terms = [
        str(value).strip()
        for value in (data.get("negativeTerms") or [])
        if str(value).strip()
    ]
    lut_raw = data.get("lut") if isinstance(data.get("lut"), dict) else {}
    lut = {
        "path": _text(lut_raw.get("path") or data.get("lutPath"), 200),
        "enabled": bool(lut_raw.get("enabled", data.get("lutEnabled", True))),
        "ready": bool(lut_raw.get("ready", data.get("lutReady"))),
    }
    suffix = (
        style_prompt_suffix
        if style_prompt_suffix is not None
        else _text(data.get("promptSuffix"), 300)
    )
    payload = {
        "assetId": key,
        "styleKey": key,
        "label": _text(preset.get("label"), 80),
        "revision": style_revision(key),
        "visualLine": style_visual_line(key)[:400],
        "name": _text(data.get("name"), 80),
        "promptSuffix": _text(suffix, 300),
        "negativeTerms": negative_terms[:12],
        "palette": palette_values[:12],
        "lut": lut,
    }
    return {"asset": "style", **payload, "version": _digest(payload)}


def _negative_slot(
    style_key: str,
    style_data: dict[str, Any] | None,
    taste_bans: str,
    prop_entries: list[dict[str, Any]],
    extra_negative: str,
) -> dict[str, Any]:
    data = dict(style_data or {})
    preset = resolve_style(style_key)
    items: list[dict[str, str]] = []
    seen: set[str] = set()

    def add(source: str, text: Any) -> None:
        value = _text(text, 600).strip("；;。 ")
        if not value or value in seen:
            return
        seen.add(value)
        items.append({"source": source, "text": value})

    add("style", preset.get("negative") or "")
    bible_terms = [
        str(value).strip()
        for value in (data.get("negativeTerms") or [])
        if str(value).strip()
    ]
    if bible_terms:
        add("bible", "；".join(bible_terms))
    add("taste", taste_bans)
    prop_banned: list[str] = []
    for prop in prop_entries:
        forbidden = [str(value).strip() for value in prop.get("forbidden") or [] if str(value).strip()]
        if forbidden:
            prop_banned.append(
                f"{prop.get('name') or '道具'}不要画成：" + "、".join(forbidden[:6])
            )
    if prop_banned:
        add("prop", "；".join(prop_banned))
    add("tone", extra_negative)
    text = "；".join(item["text"] for item in items)
    return {"items": items, "text": text, "digest": _digest(items)}


# ---------------------------------------------------------------------------
# 参考图顺序与标注
# ---------------------------------------------------------------------------
def _previous_scene(episode: dict[str, Any], scene: dict[str, Any]) -> dict[str, Any] | None:
    ordered = sorted(
        [
            item
            for item in (episode.get("scenes") or [])
            if isinstance(item, dict) and not item.get("trashed")
        ],
        key=lambda item: int(item.get("index") or 0),
    )
    position = next(
        (
            index
            for index, item in enumerate(ordered)
            if str(item.get("id") or "") == str(scene.get("id") or "")
        ),
        None,
    )
    if position is None or position <= 0:
        return None
    return ordered[position - 1]


def _derive_ref_ids(
    episode: dict[str, Any],
    scene: dict[str, Any],
    role: str,
    slots: dict[str, Any],
    previous_last_image_id: str = "",
) -> tuple[list[str], str]:
    if role == "last":
        first_id = _text(scene.get("firstFrameImageId"), 120)
        if first_id:
            return [first_id], ""
    cast_by_name = {
        str(item.get("name")): item
        for item in (episode.get("cast") or [])
        if isinstance(item, dict)
    }
    names = _scene_cast_names(scene)
    refs: list[str] = []
    for name in names:
        member = cast_by_name.get(name)
        if not member or not member.get("referenceImageId"):
            continue
        refs.append(_text(member.get("referenceImageId"), 120))
        if len(names) == 1:
            for image_id in member.get("referenceImageIds") or []:
                value = _text(image_id, 120)
                if value and value not in refs:
                    refs.append(value)
    refs = [value for value in refs if value]
    location_image = _text((slots.get("location") or {}).get("imageId"), 120)
    if location_image and location_image not in refs:
        refs = [location_image] + refs
    blockout = _text(scene.get("blockoutImageId"), 120)
    if blockout and blockout not in refs:
        refs.insert(1 if location_image else 0, blockout)
    prev_id = _text(previous_last_image_id, 120)
    if not prev_id:
        previous = _previous_scene(episode, scene)
        prev_id = _text((previous or {}).get("lastFrameImageId"), 120)
    if (
        role == "first"
        and prev_id
        and (previous_last_image_id or str(scene.get("firstFrameSource") or "") == "generated_from_prev")
        and prev_id not in refs
    ):
        refs = refs[: _MAX_REF_IMAGES - 1] + [prev_id]
    return refs[:_MAX_REF_IMAGES], prev_id


def _annotate_refs(
    raw_refs: list[Any] | None,
    *,
    role: str,
    scene: dict[str, Any],
    slots: dict[str, Any],
    previous_last_image_id: str,
    library: Any,
) -> list[dict[str, Any]]:
    ids: list[str] = []
    for item in raw_refs or []:
        value = item.get("imageId") if isinstance(item, dict) else item
        text = _text(value, 120)
        if text and text not in ids:
            ids.append(text)
    ids = ids[:_MAX_REF_IMAGES]
    location = slots.get("location") if isinstance(slots.get("location"), dict) else {}
    location_image = _text(location.get("imageId"), 120)
    blockout = _text(scene.get("blockoutImageId"), 120)
    first_id = _text(scene.get("firstFrameImageId"), 120)
    prev_id = _text(previous_last_image_id, 120)
    identity_owner: dict[str, str] = {}
    for entry in slots.get("identity") or []:
        for image_id in entry.get("imageIds") or []:
            identity_owner.setdefault(str(image_id), str(entry.get("name") or ""))
    result: list[dict[str, Any]] = []
    for index, image_id in enumerate(ids):
        if role == "last" and first_id and image_id == first_id and index == 0:
            kind, slot, label = "anchor", "action", "本镜首帧锚点"
        elif location_image and image_id == location_image:
            kind, slot = "scene", "location"
            label = f"场景卡（{location.get('name') or '场景'}）"
        elif blockout and image_id == blockout:
            kind, slot, label = "blockout", "location", "本镜空间构图白模"
        elif image_id in identity_owner:
            kind, slot = "identity", "identity"
            label = f"{identity_owner.get(image_id) or '角色'}角色参考"
        elif prev_id and image_id == prev_id:
            kind, slot, label = "prev", "action", "上一镜尾帧（连续性）"
        else:
            kind, slot, label = "other", "other", "补充参考图"
        result.append(
            {
                "imageId": image_id,
                "role": kind,
                "slot": slot,
                "label": label,
                "version": _image_version(library, image_id),
            }
        )
    return result


def _lineage_entries(slots: dict[str, Any], refs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for slot_name in ("identity", "outfit"):
        for item in slots.get(slot_name) or []:
            entries.append(
                {
                    "slot": slot_name,
                    "name": item.get("name") or "",
                    "asset": item.get("asset") or "",
                    "assetId": item.get("assetId") or "",
                    "lookId": item.get("lookId") or "",
                    "version": item.get("version") or "",
                }
            )
    location = slots.get("location") or {}
    if location:
        entries.append(
            {
                "slot": "location",
                "name": location.get("name") or "",
                "asset": "location",
                "assetId": location.get("assetId") or "",
                "worldAssetId": location.get("worldAssetId") or "",
                "version": location.get("version") or "",
            }
        )
    for item in slots.get("prop") or []:
        entries.append(
            {
                "slot": "prop",
                "name": item.get("name") or "",
                "asset": "prop",
                "assetId": item.get("assetId") or "",
                "worldAssetId": item.get("worldAssetId") or "",
                "version": item.get("version") or "",
            }
        )
    style = slots.get("style") or {}
    if style:
        entries.append(
            {
                "slot": "style",
                "name": style.get("label") or style.get("styleKey") or "",
                "asset": "style",
                "assetId": style.get("assetId") or "",
                "version": style.get("version") or "",
            }
        )
    negative = slots.get("negative") or {}
    if negative:
        entries.append(
            {
                "slot": "negative",
                "name": "反向约束",
                "asset": "negative",
                "assetId": "",
                "version": negative.get("digest") or "",
            }
        )
    for ref in refs or []:
        entries.append(
            {
                "slot": "ref",
                "name": ref.get("label") or ref.get("role") or "",
                "asset": "image",
                "assetId": ref.get("imageId") or "",
                "refRole": ref.get("role") or "",
                "version": ref.get("version") or "",
            }
        )
    return entries


# ---------------------------------------------------------------------------
# 提示词块 / 评审简报
# ---------------------------------------------------------------------------
def prompt_block(pack: dict[str, Any] | None) -> str:
    """把参考包压成提示词里的一行锁定块；空包或不完整包返回空串。"""
    if not isinstance(pack, dict) or not pack:
        return ""
    slots = pack.get("slots") if isinstance(pack.get("slots"), dict) else {}
    parts: list[str] = []
    identity = [item for item in (slots.get("identity") or []) if isinstance(item, dict)]
    if identity:
        bits: list[str] = []
        for item in identity[:4]:
            name = str(item.get("name") or "")
            refs = [str(value) for value in (item.get("assetId"), item.get("lookId")) if str(value or "").strip()]
            refs = list(dict.fromkeys(refs))
            head = f"{name}（{'/'.join(refs)}）" if refs else name
            look = str(item.get("look") or "").strip()
            bits.append(f"{head} {look[:80]}".strip())
        if bits:
            parts.append("身份：" + "；".join(bits))
    outfit = [item for item in (slots.get("outfit") or []) if isinstance(item, dict)]
    if outfit:
        bits = []
        for item in outfit[:4]:
            text = str(item.get("outfit") or "").strip()
            if text:
                bits.append(f"{item.get('name') or ''}：{text[:80]}")
        if bits:
            parts.append("服装：" + "；".join(bits))
    location = slots.get("location") if isinstance(slots.get("location"), dict) else {}
    if location:
        bits = []
        name = str(location.get("name") or location.get("setting") or "场景")
        asset_id = str(location.get("assetId") or "").strip()
        bits.append(f"{name}（{asset_id}）" if asset_id else name)
        if location.get("imageId"):
            bits.append("已有场景卡参考图")
        anchors = [str(item) for item in (location.get("anchors") or []) if str(item).strip()]
        if anchors:
            bits.append("锚点：" + "、".join(anchors[:6]))
        parts.append("场景：" + "，".join(bits))
    props = [item for item in (slots.get("prop") or []) if isinstance(item, dict)]
    if props:
        bits = []
        for item in props[:4]:
            seg = str(item.get("name") or "")
            state = str(item.get("state") or "").strip()
            if state and state not in {"unknown", "present"}:
                seg += f"[{state}]"
            lock = str(item.get("visualLock") or "").strip()
            if lock:
                seg += f"（{lock[:60]}）"
            bits.append(seg)
        parts.append("道具：" + "；".join(bits))
    style = slots.get("style") if isinstance(slots.get("style"), dict) else {}
    if style:
        label = str(style.get("label") or "").strip()
        key = str(style.get("styleKey") or "").strip()
        revision = style.get("revision")
        head = label or key
        meta = "/".join(
            value
            for value in (key if label and key else "", f"v{revision}" if revision not in (None, "") else "")
            if value
        )
        if meta:
            head = f"{head}（{meta}）" if head else meta
        suffix = str(style.get("promptSuffix") or "").strip()
        if suffix:
            head = f"{head}，{suffix[:80]}"
        palette = [str(item) for item in (style.get("palette") or []) if str(item).strip()]
        if palette:
            head += "；色板：" + "、".join(palette[:6])
        parts.append("画风：" + head)
    negative = str(pack.get("negative") or "").strip()
    if negative:
        parts.append("反向：" + negative[:200])
    refs = [item for item in (pack.get("refs") or []) if isinstance(item, dict)]
    if refs:
        bits = [
            f"第{index + 1}张={item.get('label') or item.get('role') or item.get('imageId')}"
            for index, item in enumerate(refs[:_MAX_REF_IMAGES])
        ]
        parts.append("参考图：" + "；".join(bits))
    if not parts:
        return ""
    pack_id = str(pack.get("id") or "").strip()
    label = f"参考包 {pack_id}" if pack_id else "参考包"
    return f"{label}（只作一致性核对，不替代镜头契约）：" + "；".join(parts) + "。"


def review_brief(pack: dict[str, Any] | None) -> str:
    """给 VLM 复查用的多行参考包摘要（不是出图提示词）。"""
    if not isinstance(pack, dict) or not pack:
        return "（没有参考包）"
    slots = pack.get("slots") if isinstance(pack.get("slots"), dict) else {}
    lines = [
        f"参考包 {pack.get('id') or ''}（指纹 {pack.get('fingerprint') or ''}，"
        f"契约 {pack.get('contractSource') or 'unknown'}）"
    ]
    for item in (slots.get("identity") or [])[:6]:
        if not isinstance(item, dict):
            continue
        images = "、".join(str(value) for value in (item.get("imageIds") or [])[:4]) or "无"
        lines.append(
            f"身份槽位：{item.get('name')}（资产 {item.get('asset')}/{item.get('assetId')}，"
            f"造型 {item.get('lookId') or '-'}，参考图 {images}）：{item.get('look') or '无描述'}"
        )
    for item in (slots.get("outfit") or [])[:6]:
        if not isinstance(item, dict):
            continue
        lines.append(
            f"服装槽位：{item.get('name')}：{item.get('outfit') or '未锁定'}（来源 {item.get('source')}）"
        )
    location = slots.get("location") if isinstance(slots.get("location"), dict) else {}
    if location:
        anchors = "、".join(str(value) for value in (location.get("anchors") or [])[:6]) or "无"
        lines.append(
            f"场景槽位：{location.get('name') or ''}（资产 {location.get('assetId') or '-'}，"
            f"场景图 {location.get('imageId') or '无'}，白模 {location.get('blockoutImageId') or '无'}）；"
            f"描述：{location.get('setting') or '无'}；锚点：{anchors}"
        )
    for item in (slots.get("prop") or [])[:6]:
        if not isinstance(item, dict):
            continue
        forbidden = "、".join(str(value) for value in (item.get("forbidden") or [])[:6])
        lines.append(
            f"道具槽位：{item.get('name')}（资产 {item.get('assetId') or '-'}，状态 {item.get('state') or '-'}，"
            f"持有人说 {item.get('holder') or '-'}，锁 {item.get('visualLock') or '无'}，"
            f"禁止画法 {forbidden or '无'}）"
        )
    style = slots.get("style") if isinstance(slots.get("style"), dict) else {}
    if style:
        lines.append(
            f"画风槽位：{style.get('label') or ''}（{style.get('styleKey')} v{style.get('revision')}，"
            f"色板 {'、'.join(str(x) for x in (style.get('palette') or [])[:6]) or '无'}，"
            f"后缀 {style.get('promptSuffix') or '无'}）"
        )
    negative_items = (slots.get("negative") or {}).get("items") if isinstance(slots.get("negative"), dict) else []
    if negative_items:
        lines.append(
            "反向槽位："
            + "；".join(
                f"[{item.get('source')}] {item.get('text')}"
                for item in negative_items
                if isinstance(item, dict)
            )[:600]
        )
    refs = [item for item in (pack.get("refs") or []) if isinstance(item, dict)]
    if refs:
        lines.append(
            "参考图顺序："
            + "；".join(
                f"第{i + 1}张 {item.get('role')}/{item.get('slot')} {item.get('label')}（{item.get('imageId')}）"
                for i, item in enumerate(refs[:_MAX_REF_IMAGES])
            )
        )
    missing = pack.get("missing") or []
    if missing:
        lines.append(
            "缺失：" + "；".join(str(item.get("message") or item) for item in missing[:8] if isinstance(item, dict))
        )
    warnings = pack.get("warnings") or []
    if warnings:
        lines.append(
            "警告：" + "；".join(str(item.get("message") or item) for item in warnings[:8] if isinstance(item, dict))
        )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 参考包构建 / 对比
# ---------------------------------------------------------------------------
def build_pack(
    episode: dict[str, Any],
    scene: dict[str, Any],
    *,
    role: str = "first",
    contract: dict[str, Any] | None = None,
    library: Any = None,
    style_data: dict[str, Any] | None = None,
    style_key: str = "",
    palette: list[str] | None = None,
    refs: list[Any] | None = None,
    previous_last_image_id: str = "",
    taste_hint: str = "",
    taste_bans: str = "",
    extra_negative: str = "",
    style_prompt_suffix: str | None = None,
    built_at: str = "",
) -> dict[str, Any]:
    """构造镜头级参考包。纯函数：不读网络、不写盘、不依赖服务实例。"""
    episode = episode if isinstance(episode, dict) else {}
    scene = scene if isinstance(scene, dict) else {}
    role = _normalize_role(role)
    contract = contract if isinstance(contract, dict) and contract else shot_contract_layer.contract_of(scene, episode)
    resolved_style_key = normalize_style_key(style_key or _style_key_of(episode))
    warnings: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    identity = _identity_slots(episode, scene, contract, library, warnings, missing)
    outfit = _outfit_slots(episode, scene, contract, library, warnings)
    location = _location_slot(episode, scene, contract, warnings, missing)
    props = _prop_slots(episode, scene, contract)
    style = _style_slot(
        episode, resolved_style_key, style_data, palette, style_prompt_suffix
    )
    negative = _negative_slot(
        resolved_style_key, style_data, taste_bans, props, extra_negative
    )
    slots: dict[str, Any] = {
        "identity": identity,
        "outfit": outfit,
        "location": location,
        "prop": props,
        "style": style,
        "negative": negative,
    }
    if refs is None:
        ref_ids, prev_id = _derive_ref_ids(
            episode, scene, role, slots, previous_last_image_id=previous_last_image_id
        )
    else:
        ref_ids = []
        for item in refs or []:
            value = item.get("imageId") if isinstance(item, dict) else item
            text = _text(value, 120)
            if text and text not in ref_ids:
                ref_ids.append(text)
        ref_ids = ref_ids[:_MAX_REF_IMAGES]
        prev_id = _text(previous_last_image_id, 120)
        if not prev_id:
            previous = _previous_scene(episode, scene)
            prev_id = _text((previous or {}).get("lastFrameImageId"), 120)
    ref_entries = _annotate_refs(
        ref_ids,
        role=role,
        scene=scene,
        slots=slots,
        previous_last_image_id=prev_id,
        library=library,
    )
    fingerprint = _digest(
        {
            "role": role,
            "slots": slots,
            "refs": [
                {"imageId": item.get("imageId"), "role": item.get("role")}
                for item in ref_entries
            ],
        }
    )
    counts = {
        "identity": len(identity),
        "outfit": len(outfit),
        "location": 1 if location else 0,
        "prop": len(props),
        "style": 1 if style else 0,
        "negative": len(negative.get("items") or []),
        "refs": len(ref_entries),
        "missing": len(missing),
        "warnings": len(warnings),
    }
    pack: dict[str, Any] = {
        "schemaVersion": SCHEMA_VERSION,
        "id": "RB-" + fingerprint[:8].upper(),
        "episodeId": str(episode.get("id") or ""),
        "sceneId": str(scene.get("id") or ""),
        "role": role,
        "source": "built",
        "builtAt": built_at or now_iso(),
        "contractSource": str(contract.get("source") or ""),
        "contractFingerprint": _digest(contract),
        "fingerprint": fingerprint,
        "slots": slots,
        "refs": ref_entries,
        "lineage": _lineage_entries(slots, ref_entries),
        "negative": str(negative.get("text") or ""),
        "warnings": warnings,
        "missing": missing,
        "counts": counts,
    }
    pack["prompt"] = prompt_block(pack)
    return pack


def pack_fingerprint(pack: dict[str, Any]) -> str:
    return str((pack or {}).get("fingerprint") or "")


def lineage(pack: dict[str, Any]) -> list[dict[str, Any]]:
    """返回包里所有资产/参考图的版本血统（扁平列表）。"""
    if not isinstance(pack, dict):
        return []
    stored = pack.get("lineage")
    if isinstance(stored, list) and stored:
        return [dict(item) for item in stored if isinstance(item, dict)]
    slots = pack.get("slots") if isinstance(pack.get("slots"), dict) else {}
    refs = [item for item in (pack.get("refs") or []) if isinstance(item, dict)]
    return _lineage_entries(slots, refs)


def _index_slot(value: Any, slot: str) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    items = value if isinstance(value, list) else ([value] if isinstance(value, dict) and value else [])
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        key = str(
            item.get("assetId")
            or item.get("name")
            or item.get("styleKey")
            or item.get("key")
            or index
        )
        result[key] = item
    return result


def diff_packs(
    stored: dict[str, Any] | None,
    fresh: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """比较已存包与新构建包，返回逐槽位/逐资产的漂移清单。"""
    if not isinstance(fresh, dict) or not fresh:
        if isinstance(stored, dict) and stored:
            return [
                {
                    "slot": "pack",
                    "key": "*",
                    "name": "",
                    "change": "removed",
                    "from": str(stored.get("fingerprint") or ""),
                    "to": "",
                }
            ]
        return []
    if not isinstance(stored, dict) or not stored:
        return [
            {
                "slot": "pack",
                "key": fresh.get("id") or "*",
                "name": fresh.get("id") or "",
                "change": "added",
                "from": "",
                "to": str(fresh.get("fingerprint") or ""),
            }
        ]
    if stored.get("fingerprint") and stored.get("fingerprint") == fresh.get("fingerprint"):
        return []
    changes: list[dict[str, Any]] = []
    stored_slots = stored.get("slots") if isinstance(stored.get("slots"), dict) else {}
    fresh_slots = fresh.get("slots") if isinstance(fresh.get("slots"), dict) else {}

    def compare_map(slot: str, old_value: Any, new_value: Any) -> None:
        old_map = _index_slot(old_value, slot)
        new_map = _index_slot(new_value, slot)
        for key in list(old_map) + [item for item in new_map if item not in old_map]:
            old_item = old_map.get(key)
            new_item = new_map.get(key)
            if old_item is None and new_item is not None:
                changes.append(
                    {
                        "slot": slot,
                        "key": key,
                        "name": new_item.get("name") or "",
                        "change": "added",
                        "from": "",
                        "to": str(new_item.get("version") or ""),
                    }
                )
            elif old_item is not None and new_item is None:
                changes.append(
                    {
                        "slot": slot,
                        "key": key,
                        "name": old_item.get("name") or "",
                        "change": "removed",
                        "from": str(old_item.get("version") or ""),
                        "to": "",
                    }
                )
            elif (
                old_item.get("version") != new_item.get("version")
                or old_item != new_item
            ):
                changes.append(
                    {
                        "slot": slot,
                        "key": key,
                        "name": new_item.get("name") or old_item.get("name") or "",
                        "change": "changed",
                        "from": str(old_item.get("version") or ""),
                        "to": str(new_item.get("version") or ""),
                    }
                )

    compare_map("identity", stored_slots.get("identity"), fresh_slots.get("identity"))
    compare_map("outfit", stored_slots.get("outfit"), fresh_slots.get("outfit"))
    compare_map("prop", stored_slots.get("prop"), fresh_slots.get("prop"))
    for slot in ("location", "style"):
        old_item = stored_slots.get(slot) if isinstance(stored_slots.get(slot), dict) else None
        new_item = fresh_slots.get(slot) if isinstance(fresh_slots.get(slot), dict) else None
        if old_item is None and new_item is not None:
            changes.append(
                {
                    "slot": slot,
                    "key": slot,
                    "name": new_item.get("name") or new_item.get("label") or "",
                    "change": "added",
                    "from": "",
                    "to": str(new_item.get("version") or ""),
                }
            )
        elif old_item is not None and new_item is None:
            changes.append(
                {
                    "slot": slot,
                    "key": slot,
                    "name": old_item.get("name") or old_item.get("label") or "",
                    "change": "removed",
                    "from": str(old_item.get("version") or ""),
                    "to": "",
                }
            )
        elif old_item != new_item:
            changes.append(
                {
                    "slot": slot,
                    "key": slot,
                    "name": new_item.get("name") or new_item.get("label") or old_item.get("name") or "",
                    "change": "changed",
                    "from": str(old_item.get("version") or ""),
                    "to": str(new_item.get("version") or ""),
                }
            )
    old_negative = stored_slots.get("negative") if isinstance(stored_slots.get("negative"), dict) else {}
    new_negative = fresh_slots.get("negative") if isinstance(fresh_slots.get("negative"), dict) else {}
    if (old_negative.get("digest") or old_negative.get("text") or "") != (
        new_negative.get("digest") or new_negative.get("text") or ""
    ):
        changes.append(
            {
                "slot": "negative",
                "key": "negative",
                "name": "反向约束",
                "change": "changed" if old_negative else "added",
                "from": str(old_negative.get("digest") or ""),
                "to": str(new_negative.get("digest") or ""),
            }
        )
    old_refs = {
        str(item.get("imageId") or ""): item
        for item in (stored.get("refs") or [])
        if isinstance(item, dict) and item.get("imageId")
    }
    new_refs = {
        str(item.get("imageId") or ""): item
        for item in (fresh.get("refs") or [])
        if isinstance(item, dict) and item.get("imageId")
    }
    for image_id in list(old_refs) + [item for item in new_refs if item not in old_refs]:
        old_ref = old_refs.get(image_id)
        new_ref = new_refs.get(image_id)
        if old_ref is None and new_ref is not None:
            changes.append(
                {
                    "slot": "ref",
                    "key": image_id,
                    "name": new_ref.get("label") or new_ref.get("role") or image_id,
                    "change": "added",
                    "from": "",
                    "to": str(new_ref.get("role") or ""),
                }
            )
        elif old_ref is not None and new_ref is None:
            changes.append(
                {
                    "slot": "ref",
                    "key": image_id,
                    "name": old_ref.get("label") or old_ref.get("role") or image_id,
                    "change": "removed",
                    "from": str(old_ref.get("role") or ""),
                    "to": "",
                }
            )
        elif old_ref.get("role") != new_ref.get("role") or old_ref.get("version") != new_ref.get("version"):
            changes.append(
                {
                    "slot": "ref",
                    "key": image_id,
                    "name": new_ref.get("label") or image_id,
                    "change": "changed",
                    "from": str(old_ref.get("role") or ""),
                    "to": str(new_ref.get("role") or ""),
                }
            )
    if not changes:
        changes.append(
            {
                "slot": "pack",
                "key": "fingerprint",
                "name": "包指纹",
                "change": "changed",
                "from": str(stored.get("fingerprint") or ""),
                "to": str(fresh.get("fingerprint") or ""),
            }
        )
    return changes


# ---------------------------------------------------------------------------
# 预算 / 重抽上限
# ---------------------------------------------------------------------------
def _number(value: Any, default: float, minimum: float = 0.0, maximum: float | None = None) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = default
    if not math.isfinite(number):
        number = default
    number = max(minimum, number)
    if maximum is not None:
        number = min(maximum, number)
    return number


def candidate_usage(
    scene: dict[str, Any],
    unit_price: float = DEFAULT_IMAGE_PRICE,
) -> dict[str, Any]:
    """这一镜已生成的候选图数量、重抽次数与估算花费。

    新流程会把总量写到 ``scene["candidateUsage"]``（候选只保留最近 16 张，
    不能让滚动裁剪切掉预算账）。旧项目没有该字段时按现有候选/选中帧/
    重抽标记推导一份只读账。
    """
    scene = scene if isinstance(scene, dict) else {}
    price = _number(unit_price, DEFAULT_IMAGE_PRICE, 0.0, 10000.0)
    stored = scene.get("candidateUsage")
    if isinstance(stored, dict) and stored:
        images = int(_number(stored.get("images"), 0, 0, 100000))
        rerolls = int(_number(stored.get("rerolls"), 0, 0, 100000))
        cost = round(_number(stored.get("costYuan"), images * price, 0.0, 1e9), 4)
        return {
            "images": images,
            "rerolls": rerolls,
            "costYuan": cost,
            "updated": str(stored.get("updated") or ""),
        }
    image_ids: set[str] = set()
    retry_rounds: set[int] = set()
    reroll_rounds: set[int] = set()
    for key in ("keyframeCandidates", "lastFrameCandidates"):
        for item in scene.get(key) or []:
            if not isinstance(item, dict):
                continue
            image_id = str(item.get("imageId") or "").strip()
            if image_id:
                image_ids.add(image_id)
            for field, bucket in (("retryRound", retry_rounds), ("rerollRound", reroll_rounds)):
                try:
                    value = int(item.get(field) or 0)
                except (TypeError, ValueError):
                    value = 0
                if value > 0:
                    bucket.add(value)
    for key in ("firstFrameImageId", "lastFrameImageId", "keyframeImageId"):
        image_id = str(scene.get(key) or "").strip()
        if image_id:
            image_ids.add(image_id)
    for item in scene.get("keyframes") or []:
        if isinstance(item, dict) and str(item.get("imageId") or "").strip():
            image_ids.add(str(item.get("imageId")).strip())
    retry = scene.get("keyframeRetry")
    if isinstance(retry, dict):
        try:
            value = int(retry.get("round") or 0)
        except (TypeError, ValueError):
            value = 0
        if value > 0:
            retry_rounds.add(value)
    rounds: set[tuple[str, int]] = {("retry", value) for value in retry_rounds}
    rounds.update(("reroll", value) for value in reroll_rounds)
    history = scene.get("rerollHistory")
    if isinstance(history, list):
        for index, item in enumerate(history):
            if isinstance(item, dict):
                try:
                    value = int(item.get("round") or 0)
                except (TypeError, ValueError):
                    value = 0
                rounds.add(("reroll", value if value > 0 else index + 1))
    last_reroll = scene.get("lastReroll")
    if isinstance(last_reroll, dict):
        try:
            value = int(last_reroll.get("round") or 0)
        except (TypeError, ValueError):
            value = 0
        if value > 0:
            rounds.add(("reroll", value))
    images = len(image_ids)
    rerolls = len(rounds)
    return {
        "images": images,
        "rerolls": rerolls,
        "costYuan": round(images * price, 4),
        "updated": "",
    }


def budget_state(
    scene: dict[str, Any],
    *,
    max_images: int = DEFAULT_MAX_IMAGES,
    max_rerolls: int = DEFAULT_MAX_REROLLS,
    limit_yuan: float = DEFAULT_BUDGET_YUAN,
    unit_price: float = DEFAULT_IMAGE_PRICE,
) -> dict[str, Any]:
    """预算余量：图片数、重抽次数、金额上限；0 的语义见字段注释。"""
    try:
        max_images_value = max(0, min(1000, int(max_images)))
    except (TypeError, ValueError):
        max_images_value = DEFAULT_MAX_IMAGES
    try:
        max_rerolls_value = max(0, min(200, int(max_rerolls)))
    except (TypeError, ValueError):
        max_rerolls_value = DEFAULT_MAX_REROLLS
    limit_value = _number(limit_yuan, DEFAULT_BUDGET_YUAN, 0.0, 1e7)
    price = _number(unit_price, DEFAULT_IMAGE_PRICE, 0.0, 1e5)
    usage = candidate_usage(scene, price)
    remaining_images: int | None = None
    if max_images_value > 0:
        remaining_images = max(0, max_images_value - int(usage["images"]))
    # 重抽次数：0 表示关闭重抽（不是无限）。
    remaining_rerolls = max(0, max_rerolls_value - int(usage["rerolls"]))
    remaining_yuan: float | None = None
    allowed_by_money: int | None = None
    if limit_value > 0:
        remaining_yuan = max(0.0, round(limit_value - float(usage["costYuan"]), 4))
        if price > 0:
            allowed_by_money = int(math.floor((remaining_yuan + 1e-9) / price))
    allowed_candidates = [
        value
        for value in (remaining_images, allowed_by_money)
        if value is not None
    ]
    allowed_images: int | None = min(allowed_candidates) if allowed_candidates else None
    can_generate = allowed_images is None or allowed_images > 0
    can_reroll = can_generate and remaining_rerolls > 0
    reasons: list[str] = []
    if remaining_images is not None and remaining_images <= 0:
        reasons.append(f"图片数已达上限（{usage['images']}/{max_images_value} 张）")
    if remaining_yuan is not None and allowed_by_money == 0:
        reasons.append(
            f"金额预算不足（已用 ¥{usage['costYuan']:.2f}/上限 ¥{limit_value:.2f}，剩 ¥{remaining_yuan:.2f}）"
        )
    if remaining_rerolls <= 0:
        reasons.append(
            f"重抽次数已达上限（{usage['rerolls']}/{max_rerolls_value} 次）"
        )
    return {
        "usage": usage,
        "limits": {
            "maxImages": max_images_value,
            "maxRerolls": max_rerolls_value,
            "limitYuan": round(limit_value, 2),
            "unitPrice": round(price, 4),
        },
        "remainingImages": remaining_images,
        "remainingRerolls": remaining_rerolls,
        "remainingYuan": remaining_yuan,
        "allowedImages": allowed_images,
        "canGenerate": can_generate,
        "canReroll": can_reroll,
        "exhaustedReasons": reasons,
    }


def consume_budget(
    scene: dict[str, Any],
    *,
    images: int = 0,
    rerolls: int = 0,
    unit_price: float = DEFAULT_IMAGE_PRICE,
    updated: str = "",
    base: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """把本次出图/重抽计入 scene.candidateUsage；``base`` 用于追加候选前的快照。"""
    price = _number(unit_price, DEFAULT_IMAGE_PRICE, 0.0, 1e5)
    source = base if isinstance(base, dict) else candidate_usage(scene, price)
    try:
        old_images = max(0, int(source.get("images") or 0))
    except (TypeError, ValueError):
        old_images = 0
    try:
        old_rerolls = max(0, int(source.get("rerolls") or 0))
    except (TypeError, ValueError):
        old_rerolls = 0
    old_cost = _number(source.get("costYuan"), old_images * price, 0.0, 1e9)
    added_images = max(0, int(images or 0))
    added_rerolls = max(0, int(rerolls or 0))
    usage = {
        "images": old_images + added_images,
        "rerolls": old_rerolls + added_rerolls,
        "costYuan": round(old_cost + added_images * price, 4),
        "updated": updated or now_iso(),
    }
    scene["candidateUsage"] = usage
    return usage


# ---------------------------------------------------------------------------
# 服务层 mixin
# ---------------------------------------------------------------------------
def _text_list(value: Any, limit: int = 8, length: int = 240) -> list[str]:
    if isinstance(value, str):
        items = [line for line in re.split(r"[\r\n]+", value)]
    elif isinstance(value, (list, tuple, set)):
        items = list(value)
    else:
        items = []
    result: list[str] = []
    for item in items:
        text = _text(item, length)
        if text and text not in result:
            result.append(text)
        if len(result) >= limit:
            break
    return result


def _dedupe(values: list[str], limit: int = 8) -> list[str]:
    result: list[str] = []
    for value in values:
        text = _text(value, 240)
        if text and text not in result:
            result.append(text)
        if len(result) >= limit:
            break
    return result


def _failed_grade(gate_name: str, message: str, expected_size: str = "") -> dict[str, Any]:
    return {
        "grade": "F",
        "composite": 0.0,
        "gates": [
            {
                "name": gate_name,
                "ok": False,
                "value": None,
                "want": expected_size,
                "distance": 9,
                "problems": [message],
            }
        ],
        "failed": [gate_name],
        "wantSize": expected_size,
        "sizeDistance": 9,
        "faceRatio": None,
        "dimensions": {"identity": 0.0, "sizeFit": 0.0, "palette": 0.0},
    }


def _gate_problem(gate: dict[str, Any]) -> str:
    name = str(gate.get("name") or "门槛")
    problems = [str(item).strip() for item in (gate.get("problems") or []) if str(item).strip()]
    if name == "景别":
        want = str(gate.get("want") or "").strip()
        value = str(gate.get("value") or "").strip()
        if want and value and want != value:
            return f"景别不符：要求{want}，画面为{value}"
        if want and not value:
            return f"看不清景别（要求{want}）"
        return "景别不符"
    if name == "身份":
        value = gate.get("value")
        if value is not None:
            return f"身份相似度不足（{round(float(value))}）"
        return "无法识别角色身份"
    if name == "在场":
        return "本镜绑定角色不在画面里"
    if name == "色板":
        value = gate.get("value")
        if value is not None:
            return f"色板不贴合（{round(float(value))}）"
        return "色板不贴合"
    if name == "人数":
        return "画面出现重复角色或陌生人"
    if name == "构图":
        return "构图不符：" + "；".join(problems[:2]) if problems else "构图不符"
    if name == "运动":
        return "；".join(problems[:2]) if problems else "运动不足"
    if name == "图片":
        return problems[0] if problems else "图片文件不存在"
    if name == "评分":
        return problems[0] if problems else "评分不可用"
    return "；".join(problems[:2]) if problems else f"{name}未通过"


def _fallback_corrections(problems: list[str]) -> list[str]:
    corrections: list[str] = []
    text = "；".join(problems)
    if "景别" in text or "构图" in text:
        corrections.append("严格按镜头契约规定的景别、机位与构图重画，不要推近、拉远或重新构图")
    if "身份" in text or "角色" in text or "人数" in text or "陌生人" in text:
        corrections.append("保持参考包身份槽位中每个角色的脸型、发型与体型；每个绑定角色只出现一次，不新增人物")
    if "画面里" in text or "在场" in text:
        corrections.append("本镜绑定角色必须入画，不能只画空场景或空椅子")
    if "色板" in text or "画风" in text:
        corrections.append("按参考包画风槽位、色板与项目风格后缀控制色调和质感")
    if "服装" in text or "outfit" in text.lower():
        corrections.append("服装严格按参考包服装槽位绘制，不换装、不改颜色")
    if "道具" in text:
        corrections.append("道具外形、颜色、材质与持有人说按参考包道具槽位保持一致")
    if "图片" in text or "评分" in text or "缺失" in text:
        corrections.append("使用有效的参考图与已生成候选图重出，确保图片能被正常读取")
    if not corrections:
        corrections.append("按镜头契约与参考包逐项核对后重画，保持人物、服装、场景与画风一致")
    return corrections[:6]


class ReferencePackMixin:
    """参考包读写、候选评审、定向重抽与预算设置（混入 EpisodeService）。"""

    # ── 设置与存储辅助 ────────────────────────────────────────────
    def reference_budget_settings(
        self,
        *,
        max_images: Any = None,
        max_rerolls: Any = None,
        limit_yuan: Any = None,
    ) -> dict[str, Any]:
        settings = self.config.load_settings()
        raw_images = settings.get("reference_max_images", DEFAULT_MAX_IMAGES) if max_images is None else max_images
        raw_rerolls = settings.get("reference_max_rerolls", DEFAULT_MAX_REROLLS) if max_rerolls is None else max_rerolls
        raw_limit = settings.get("reference_budget_yuan", DEFAULT_BUDGET_YUAN) if limit_yuan is None else limit_yuan
        try:
            images = max(0, min(64, int(raw_images)))
        except (TypeError, ValueError):
            images = DEFAULT_MAX_IMAGES
        try:
            rerolls = max(0, min(16, int(raw_rerolls)))
        except (TypeError, ValueError):
            rerolls = DEFAULT_MAX_REROLLS
        limit = _number(raw_limit, DEFAULT_BUDGET_YUAN, 0.0, 1e6)
        try:
            unit_price = float(self.costs.price_for("image"))
        except Exception:  # noqa: BLE001
            unit_price = DEFAULT_IMAGE_PRICE
        if not math.isfinite(unit_price) or unit_price < 0:
            unit_price = DEFAULT_IMAGE_PRICE
        return {
            "max_images": images,
            "max_rerolls": rerolls,
            "limit_yuan": round(limit, 2),
            "unit_price": round(unit_price, 4),
        }

    @staticmethod
    def _budget_kwargs(config: dict[str, Any]) -> dict[str, Any]:
        return {
            "max_images": config.get("max_images", DEFAULT_MAX_IMAGES),
            "max_rerolls": config.get("max_rerolls", DEFAULT_MAX_REROLLS),
            "limit_yuan": config.get("limit_yuan", DEFAULT_BUDGET_YUAN),
            "unit_price": config.get("unit_price", DEFAULT_IMAGE_PRICE),
        }

    @staticmethod
    def _stored_pack(scene: dict[str, Any], role: str = "first") -> dict[str, Any] | None:
        role = _normalize_role(role)
        packs = scene.get("referencePacks") if isinstance(scene.get("referencePacks"), dict) else {}
        candidate = packs.get(role) if isinstance(packs.get(role), dict) else None
        if not candidate:
            legacy = scene.get("referencePack")
            if isinstance(legacy, dict) and legacy:
                if str(legacy.get("role") or "first") == role or role == "first":
                    candidate = legacy
        return dict(candidate) if isinstance(candidate, dict) and candidate else None

    @staticmethod
    def _save_pack_to_scene(
        scene: dict[str, Any], role: str, pack: dict[str, Any], *, at: str = ""
    ) -> None:
        role = _normalize_role(role)
        packs = scene.get("referencePacks") if isinstance(scene.get("referencePacks"), dict) else {}
        packs = dict(packs)
        packs[role] = pack
        scene["referencePacks"] = packs
        if role == "first" or not isinstance(scene.get("referencePack"), dict):
            scene["referencePack"] = pack
        scene["referencePackUpdatedAt"] = at or now_iso()

    @staticmethod
    def _stored_candidate_review(scene: dict[str, Any], role: str = "first") -> dict[str, Any] | None:
        role = _normalize_role(role)
        reviews = scene.get("candidateReviews") if isinstance(scene.get("candidateReviews"), dict) else {}
        review = reviews.get(role) if isinstance(reviews.get(role), dict) else None
        if not review and role == "first" and isinstance(scene.get("candidateReview"), dict):
            review = scene.get("candidateReview")
        return dict(review) if isinstance(review, dict) and review else None

    def _find_scene(self, episode: dict[str, Any], scene_id: str, *, allow_trashed: bool = False) -> dict[str, Any]:
        scene = next(
            (
                item
                for item in (episode.get("scenes") or [])
                if isinstance(item, dict) and str(item.get("id") or "") == str(scene_id)
            ),
            None,
        )
        if not scene:
            raise KeyError("分镜不存在")
        if scene.get("trashed") and not allow_trashed:
            raise ValueError("分镜已移入回收站")
        return scene

    def _build_scene_pack(
        self,
        episode: dict[str, Any],
        scene: dict[str, Any],
        *,
        role: str = "first",
        refs: list[Any] | None = None,
        contract: dict[str, Any] | None = None,
        style_data: dict[str, Any] | None = None,
        palette: list[str] | None = None,
        previous_last_image_id: str = "",
    ) -> dict[str, Any]:
        role = _normalize_role(role)
        self._ensure_asset_ids(episode)
        episode_id = str(episode.get("id") or "")
        style_key = _style_key_of(episode)
        data = dict(style_data) if isinstance(style_data, dict) else self.style_bible.load(episode_id)
        try:
            lut = self.style_bible.lut_path(episode_id)
        except Exception:  # noqa: BLE001
            lut = None
        data["lutReady"] = bool(lut)
        if lut is not None:
            try:
                data["lutPath"] = str(lut.relative_to(self.style_bible.vault))
            except Exception:  # noqa: BLE001
                data["lutPath"] = str(lut)
        palette_values = list(palette or data.get("palette") or resolve_style(style_key).get("palette") or [])
        taste_hint, taste_bans = self._taste_hints(episode)
        tone_data = tone_layer.tone_for_episode(episode)
        tone_negative = tone_layer.negative_for(tone_data, scene) if tone_data else ""
        try:
            suffix = self.style_bible.prompt_suffix(episode_id)
        except Exception:  # noqa: BLE001
            suffix = ""
        contract_data = contract if isinstance(contract, dict) and contract else shot_contract_layer.contract_of(scene, episode)
        return build_pack(
            episode,
            scene,
            role=role,
            contract=contract_data,
            library=self.library,
            style_data=data,
            style_key=style_key,
            palette=palette_values,
            refs=refs,
            previous_last_image_id=previous_last_image_id,
            taste_hint=taste_hint,
            taste_bans=taste_bans,
            extra_negative=tone_negative,
            style_prompt_suffix=suffix,
        )

    # ── 参考包读取/刷新 ──────────────────────────────────────────
    def scene_reference_pack(
        self,
        episode_id: str,
        scene_id: str,
        *,
        role: str = "first",
        refresh: bool = False,
    ) -> dict[str, Any]:
        role = _normalize_role(role)
        with self.lock:
            episode = self._load(episode_id)
            self._ensure_asset_ids(episode)
            scene = self._find_scene(episode, scene_id)
            contract_check = shot_contract_layer.preflight_scene(
                scene, episode, include_staging=False
            )
            contract = contract_check.get("contract") or shot_contract_layer.contract_of(scene, episode)
            fresh = self._build_scene_pack(episode, scene, role=role, contract=contract)
            stored = self._stored_pack(scene, role)
            changes = diff_packs(stored, fresh)
            stale = bool(stored and pack_fingerprint(stored) != pack_fingerprint(fresh))
            if refresh:
                at = now_iso()
                self._save_pack_to_scene(scene, role, fresh, at=at)
                episode["updated"] = at
                self._save(episode)
                stored = fresh
                stored_at = at
                stale = False
                changes = []
            else:
                stored_at = str((stored or {}).get("builtAt") or "")
            budget_cfg = self.reference_budget_settings()
            budget = budget_state(scene, **self._budget_kwargs(budget_cfg))
            review = self._stored_candidate_review(scene, role)
            return {
                "episodeId": episode_id,
                "sceneId": str(scene.get("id") or scene_id),
                "role": role,
                "pack": fresh,
                "stored": stored,
                "storedAt": stored_at,
                "stale": stale,
                "changes": changes,
                "budget": budget,
                "review": review,
                "episode": self._public(episode),
            }

    # ── 角色简报 ─────────────────────────────────────────────────
    def _scene_cast_brief(self, episode: dict[str, Any], scene: dict[str, Any]) -> list[dict[str, str]]:
        cast_by_name = {
            str(item.get("name")): item
            for item in (episode.get("cast") or [])
            if isinstance(item, dict)
        }
        result: list[dict[str, str]] = []
        for name in _scene_cast_names(scene):
            member = cast_by_name.get(name) or {}
            look = ""
            character_id = _text(member.get("characterId"), 80)
            if character_id:
                try:
                    character = self.library.get_character(character_id)
                except Exception:  # noqa: BLE001
                    character = None
                if character is not None:
                    look = look_text(character)
            if not look:
                look = look_text(member)
            result.append({"name": name, "look": look[:160]})
        return result

    def _candidate_image_path(self, image_id: str) -> Path | None:
        image = self.library.get_image(str(image_id or ""))
        if not image or not getattr(image, "file", ""):
            return None
        path = Path(self.config.images_dir) / str(image.file)
        return path if path.exists() else None

    # ── 多候选评审 ───────────────────────────────────────────────
    def review_scene_candidates(
        self,
        episode_id: str,
        scene_id: str,
        *,
        role: str = "first",
        run_vlm: bool = True,
        force: bool = False,
        auditor: Any = None,
        scorer: Any = None,
        max_images: Any = None,
        max_rerolls: Any = None,
        limit_yuan: Any = None,
        save: bool = True,
    ) -> dict[str, Any]:
        """复用 scoring 给候选评分汇总，并可选调用 VLM 按契约+参考包复查。"""
        from . import vision as vision_layer

        role = _normalize_role(role)
        # ── 1. 锁内准备 ──────────────────────────────────────────
        with self.lock:
            episode = self._load(episode_id)
            self._ensure_asset_ids(episode)
            scene = self._find_scene(episode, scene_id)
            contract_check = shot_contract_layer.preflight_scene(
                scene, episode, include_staging=False
            )
            contract = contract_check.get("contract") or shot_contract_layer.contract_of(scene, episode)
            pack = self._build_scene_pack(episode, scene, role=role, contract=contract)
            candidate_key = "lastFrameCandidates" if role == "last" else "keyframeCandidates"
            candidates = [
                dict(item)
                for item in (scene.get(candidate_key) or [])
                if isinstance(item, dict) and str(item.get("imageId") or "").strip()
            ]
            selected_id = str(
                scene.get("lastFrameImageId")
                if role == "last"
                else (scene.get("firstFrameImageId") or scene.get("keyframeImageId") or "")
            )
            cached_visions: dict[str, dict[str, Any]] = {}
            stored_review = self._stored_candidate_review(scene, role)
            if isinstance(stored_review, dict) and stored_review.get("packFingerprint") == pack.get("fingerprint"):
                for row in stored_review.get("candidates") or []:
                    if not isinstance(row, dict):
                        continue
                    image_id = str(row.get("imageId") or "")
                    vision = row.get("vision")
                    if image_id and isinstance(vision, dict):
                        cached_visions[image_id] = vision
            style_key = _style_key_of(episode)
            style_data = self.style_bible.load(episode_id)
            palette = list(style_data.get("palette") or resolve_style(style_key).get("palette") or [])
            names = _scene_cast_names(scene)
            cast_brief = self._scene_cast_brief(episode, scene)
            text = str(scene.get("videoPrompt") or scene.get("prompt") or "")
            staging = staging_from_scene(scene, episode)
            paths = {
                str(item.get("imageId")): self._candidate_image_path(str(item.get("imageId")))
                for item in candidates
            }
            budget_cfg = self.reference_budget_settings(
                max_images=max_images,
                max_rerolls=max_rerolls,
                limit_yuan=limit_yuan,
            )
            budget = budget_state(scene, **self._budget_kwargs(budget_cfg))
            try:
                from .calibration import load_weights

                weights = load_weights(self.config)
            except Exception:  # noqa: BLE001
                weights = {}
            auditor_obj = auditor
            if auditor_obj is not None:
                try:
                    auditor_available = (
                        bool(auditor_obj.available())
                        if hasattr(auditor_obj, "available")
                        else True
                    )
                except Exception:  # noqa: BLE001
                    auditor_available = True
            elif run_vlm:
                try:
                    probe = vision_layer.VisualAuditor(self.config)
                    auditor_available = bool(probe.available())
                    if auditor_available:
                        auditor_obj = probe
                except Exception:  # noqa: BLE001
                    auditor_available = False
            else:
                try:
                    auditor_available = bool(self.config.deepseek_api_key()[0])
                except Exception:  # noqa: BLE001
                    auditor_available = False
            review_episode_snapshot = episode

        # ── 2. 锁外评分 + 视觉复查 ───────────────────────────────
        from .scoring import ShotScorer, grade_shot, requested_shot_size

        expected_size = requested_shot_size(text)
        scorer_obj = scorer
        if scorer_obj is None:
            try:
                scorer_obj = ShotScorer(self.config)
            except Exception:  # noqa: BLE001
                scorer_obj = None
        references: dict[str, Any] = {}
        if scorer_obj is not None and hasattr(scorer_obj, "refresh_index"):
            try:
                scorer_obj.refresh_index()
                if hasattr(scorer_obj, "references_for"):
                    references = scorer_obj.references_for(episode)
            except Exception:  # noqa: BLE001
                references = {}

        rows: list[dict[str, Any]] = []
        for candidate in candidates:
            image_id = str(candidate.get("imageId") or "")
            path = paths.get(image_id)
            material = "missing"
            score_error = ""
            grade_info: dict[str, Any] | None = None
            if path is None:
                grade_info = _failed_grade("图片", "图片文件不存在，无法评分", expected_size)
            elif scorer_obj is None:
                grade_info = _failed_grade("评分", "评分器不可用", expected_size)
                material = "error"
                score_error = "评分器不可用"
            else:
                try:
                    raw = scorer_obj.score_image(
                        image_id,
                        names,
                        references,
                        palette,
                        text,
                        staging=staging,
                    )
                    if isinstance(raw, dict) and isinstance(raw.get("grade"), dict) and raw["grade"].get("grade") is not None:
                        grade_info = dict(raw["grade"])
                        material = "ready"
                    elif isinstance(raw, dict) and raw.get("source") != "none" and any(
                        raw.get(key) is not None
                        for key in ("identity", "shotSize", "presence", "palette")
                    ):
                        grade_info = grade_shot(raw, expected_size)
                        material = "ready"
                    else:
                        grade_info = _failed_grade("评分", "没有可用帧或图片，评分失败", expected_size)
                        material = "error"
                        score_error = "没有可用帧"
                except Exception as exc:  # noqa: BLE001
                    score_error = f"{type(exc).__name__}: {exc}"
                    grade_info = _failed_grade("评分", f"评分不可用：{type(exc).__name__}", expected_size)
                    material = "error"
            grade_info = dict(grade_info or _failed_grade("评分", "评分不可用", expected_size))
            gates = list(grade_info.get("gates") or [])
            failed = list(grade_info.get("failed") or [gate.get("name") for gate in gates if not gate.get("ok")])
            dimensions = grade_info.get("dimensions") if isinstance(grade_info.get("dimensions"), dict) else {
                "identity": 0.0,
                "sizeFit": 0.0,
                "palette": 0.0,
            }
            normalized_grade = {
                "grade": str(grade_info.get("grade") or ""),
                "composite": float(grade_info.get("composite") or 0.0),
                "gates": gates,
                "failed": failed,
                "wantSize": grade_info.get("wantSize") or expected_size,
                "sizeDistance": grade_info.get("sizeDistance", 0),
                "faceRatio": grade_info.get("faceRatio"),
                "dimensions": dimensions,
            }
            rows.append(
                {
                    "imageId": image_id,
                    "grade": normalized_grade,
                    "score": float(candidate.get("score") or 0.0),
                    "scoreNote": str(candidate.get("scoreNote") or ""),
                    "source": str(
                        candidate.get("source")
                        or (
                            "reroll"
                            if candidate.get("rerollRound")
                            else ("auto_retry" if candidate.get("retryRound") else "generate")
                        )
                    ),
                    "rerollRound": int(candidate.get("rerollRound") or 0),
                    "selected": image_id == selected_id,
                    "material": material,
                    "scoreError": score_error,
                    "_path": path,
                    "_candidate": candidate,
                }
            )

        reviewed_at = now_iso()
        for row in rows:
            image_id = row["imageId"]
            cached = cached_visions.get(image_id)
            if not run_vlm:
                if (
                    cached
                    and not force
                    and cached.get("status") in {"ok", "skipped"}
                    and cached.get("packFingerprint") == pack.get("fingerprint")
                ):
                    vision = dict(cached)
                else:
                    vision = {
                        "status": "skipped",
                        "available": bool(auditor_available),
                        "reason": "未启用视觉评审",
                        "verdict": "",
                        "ok": True,
                        "issues": [],
                        "checks": [],
                        "corrections": [],
                        "summary": "",
                        "packFingerprint": pack.get("fingerprint"),
                        "reviewedAt": reviewed_at,
                    }
            elif (
                not force
                and cached
                and cached.get("packFingerprint") == pack.get("fingerprint")
                and cached.get("status") == "ok"
            ):
                vision = dict(cached)
            elif (
                not force
                and cached
                and cached.get("packFingerprint") == pack.get("fingerprint")
                and cached.get("status") == "skipped"
                and not auditor_available
            ):
                vision = dict(cached)
            elif row["_path"] is None:
                vision = {
                    "status": "skipped",
                    "available": bool(auditor_available),
                    "reason": "图片文件不存在",
                    "verdict": "",
                    "ok": True,
                    "issues": [],
                    "checks": [],
                    "corrections": [],
                    "summary": "",
                    "packFingerprint": pack.get("fingerprint"),
                    "reviewedAt": reviewed_at,
                }
            elif auditor_obj is None or not auditor_available:
                vision = {
                    "status": "skipped",
                    "available": False,
                    "reason": "未配置 DeepSeek Key",
                    "verdict": "",
                    "ok": True,
                    "issues": [],
                    "checks": [],
                    "corrections": [],
                    "summary": "",
                    "packFingerprint": pack.get("fingerprint"),
                    "reviewedAt": reviewed_at,
                }
            else:
                try:
                    if not hasattr(auditor_obj, "review_shot"):
                        raise AttributeError("视觉审核器不支持 review_shot")
                    result = auditor_obj.review_shot(
                        row["_path"],
                        contract=contract,
                        reference_pack=pack,
                        cast=cast_brief,
                    )
                    normalized = vision_layer.normalize_shot_review(
                        result if isinstance(result, dict) else {}
                    )
                    raw_text = str(result.get("raw") or "")[:800] if isinstance(result, dict) else ""
                    vision = {
                        "status": "ok",
                        "available": True,
                        "reason": "",
                        **normalized,
                        "raw": raw_text,
                        "packFingerprint": pack.get("fingerprint"),
                        "reviewedAt": reviewed_at,
                    }
                except Exception as exc:  # noqa: BLE001
                    vision = {
                        "status": "error",
                        "available": True,
                        "reason": f"{type(exc).__name__}: {exc}"[:240],
                        "verdict": "",
                        "ok": True,
                        "issues": [],
                        "checks": [],
                        "corrections": [],
                        "summary": "",
                        "packFingerprint": pack.get("fingerprint"),
                        "reviewedAt": reviewed_at,
                    }
            # 保存紧凑版到候选条目；公开行保留完整字段
            row["_vision_for_candidate"] = vision
            row["vision"] = vision
            row_problems: list[str] = []
            for gate in row["grade"]["gates"]:
                if gate.get("ok"):
                    continue
                row_problems.append(_gate_problem(gate))
            if row["scoreError"]:
                row_problems.append(row["scoreError"])
            if vision.get("status") == "ok":
                for issue in vision.get("issues") or []:
                    if isinstance(issue, dict) and issue.get("message"):
                        row_problems.append(str(issue["message"]))
            row_problems = _dedupe(row_problems, limit=12)
            corrections = []
            if vision.get("status") == "ok":
                corrections = [
                    str(item) for item in (vision.get("corrections") or []) if str(item).strip()
                ]
            if not corrections and row_problems:
                corrections = _fallback_corrections(row_problems)
            row["_problems"] = row_problems
            row["_corrections"] = _dedupe(corrections, limit=8)

        from .autopick import rank_candidates

        ranked = rank_candidates(rows, weights) if rows else []
        usable_grades = {"A", "B", "C"}

        def usable(row: dict[str, Any]) -> bool:
            letter = str((row.get("grade") or {}).get("grade") or "")
            if letter not in usable_grades:
                return False
            vision = row.get("vision") or {}
            if vision.get("status") == "ok" and vision.get("verdict") == "fail":
                return False
            return True

        best = next((row for row in ranked if usable(row)), None)
        try:
            from .calibration import adjusted_composite

            def adjusted(row: dict[str, Any]) -> float:
                return round(float(adjusted_composite(row, weights)), 1)
        except Exception:  # noqa: BLE001
            def adjusted(row: dict[str, Any]) -> float:
                return round(float((row.get("grade") or {}).get("composite") or 0.0), 1)

        def public_row(row: dict[str, Any]) -> dict[str, Any]:
            grade = row["grade"]
            return {
                "imageId": row["imageId"],
                "grade": str(grade.get("grade") or ""),
                "composite": float(grade.get("composite") or 0.0),
                "adjustedComposite": adjusted(row),
                "failed": list(grade.get("failed") or []),
                "gates": list(grade.get("gates") or []),
                "dimensions": dict(grade.get("dimensions") or {}),
                "wantSize": str(grade.get("wantSize") or ""),
                "sizeDistance": grade.get("sizeDistance"),
                "material": row["material"],
                "vision": row["vision"],
                "score": row["score"],
                "scoreNote": row["scoreNote"],
                "source": row["source"],
                "rerollRound": row["rerollRound"],
                "selected": bool(row["selected"]),
                "problems": list(row["_problems"]),
                "corrections": list(row["_corrections"]),
                "scoreError": row["scoreError"],
            }

        public_rows = [public_row(row) for row in ranked]
        best_row = public_row(best) if best is not None else None
        grade_counts = {"A": 0, "B": 0, "C": 0, "F": 0, "other": 0}
        for row in rows:
            letter = str((row.get("grade") or {}).get("grade") or "")
            if letter in {"A", "B", "C", "F"}:
                grade_counts[letter] += 1
            else:
                grade_counts["other"] += 1
        vlm_summary = {
            "enabled": bool(run_vlm),
            "available": bool(auditor_available),
            "ran": sum(1 for row in rows if (row.get("vision") or {}).get("status") == "ok"),
            "passed": sum(
                1
                for row in rows
                if (row.get("vision") or {}).get("status") == "ok"
                and (row.get("vision") or {}).get("verdict") == "pass"
            ),
            "warned": sum(
                1
                for row in rows
                if (row.get("vision") or {}).get("status") == "ok"
                and (row.get("vision") or {}).get("verdict") == "warn"
            ),
            "failed": sum(
                1
                for row in rows
                if (row.get("vision") or {}).get("status") == "ok"
                and (row.get("vision") or {}).get("verdict") == "fail"
            ),
            "errors": sum(1 for row in rows if (row.get("vision") or {}).get("status") == "error"),
            "skipped": sum(1 for row in rows if (row.get("vision") or {}).get("status") == "skipped"),
            "reason": ""
            if run_vlm and auditor_available
            else ("未启用视觉评审" if not run_vlm else ("未配置 DeepSeek Key" if not auditor_available else "")),
        }
        all_problems: list[str] = []
        all_corrections: list[str] = []
        if best is not None:
            # 有可用的最佳候选时，摘要只反映它的遗留问题；没有可用候选时才汇总全部候选供重抽参考。
            all_problems.extend(best["_problems"])
            all_corrections.extend(best["_corrections"])
        else:
            for row in ranked:
                all_problems.extend(row["_problems"])
                all_corrections.extend(row["_corrections"])
        all_problems = _dedupe(all_problems, limit=12)
        all_corrections = _dedupe(all_corrections, limit=8)
        has_usable = best is not None
        needs_reroll = not has_usable
        if not rows:
            recommendation = {
                "action": "generate",
                "imageId": "",
                "reasons": ["还没有候选图，先生成候选"],
            }
        elif best is not None:
            best_public = best_row or {}
            reasons: list[str] = []
            if str(best_public.get("grade") or "") != "A":
                reasons.append(f"当前最优等级 {best_public.get('grade') or '?'}，建议人工复核")
            vision = best.get("vision") or {}
            if vision.get("status") == "ok" and vision.get("verdict") == "warn":
                reasons.append("视觉复查有警告，可定向重抽")
            if not reasons:
                reasons.append("综合排序第一")
            recommendation = {
                "action": "use",
                "imageId": best["imageId"],
                "reasons": reasons[:4],
            }
        elif budget.get("canReroll"):
            recommendation = {
                "action": "reroll",
                "imageId": "",
                "reasons": ["没有合格候选，建议按评审问题定向重抽"],
            }
        else:
            recommendation = {
                "action": "manual",
                "imageId": "",
                "reasons": ["没有合格候选，且重抽预算/次数已用尽或已关闭，请人工处理"]
                + list(budget.get("exhaustedReasons") or []),
            }
        review = {
            "schemaVersion": SCHEMA_VERSION,
            "episodeId": episode_id,
            "sceneId": str(scene.get("id") or scene_id),
            "role": role,
            "packId": pack.get("id"),
            "packFingerprint": pack.get("fingerprint"),
            "reviewedAt": reviewed_at,
            "candidates": public_rows,
            "ranked": [row["imageId"] for row in ranked],
            "best": best_row,
            "counts": {
                "total": len(rows),
                **grade_counts,
                "vlm": dict(vlm_summary),
            },
            "vlm": vlm_summary,
            "summary": {
                "hasUsable": has_usable,
                "needsReroll": needs_reroll,
                "bestImageId": best["imageId"] if best is not None else "",
                "problems": all_problems,
                "corrections": all_corrections,
            },
            "recommendation": recommendation,
            "weights": weights,
        }
        candidate_reviews = {
            row["imageId"]: {
                "packFingerprint": pack.get("fingerprint"),
                "reviewedAt": reviewed_at,
                "grade": str((row.get("grade") or {}).get("grade") or ""),
                "composite": float((row.get("grade") or {}).get("composite") or 0.0),
                "adjustedComposite": adjusted(row),
                "failed": list((row.get("grade") or {}).get("failed") or []),
                "gates": list((row.get("grade") or {}).get("gates") or []),
                "dimensions": dict((row.get("grade") or {}).get("dimensions") or {}),
                "material": row["material"],
                "vision": row["_vision_for_candidate"],
                "problems": list(row["_problems"]),
                "corrections": list(row["_corrections"]),
                "score": row["score"],
                "scoreError": row["scoreError"],
            }
            for row in rows
        }

        if not save:
            return {
                "review": review,
                "pack": pack,
                "budget": budget,
                "episode": self._public(review_episode_snapshot),
            }

        # ── 3. 锁内落盘 ──────────────────────────────────────────
        with self.lock:
            episode = self._load(episode_id)
            self._ensure_asset_ids(episode)
            scene = self._find_scene(episode, scene_id)
            self._save_pack_to_scene(scene, role, pack, at=reviewed_at)
            candidate_key = "lastFrameCandidates" if role == "last" else "keyframeCandidates"
            for candidate in scene.get(candidate_key) or []:
                if not isinstance(candidate, dict):
                    continue
                review_data = candidate_reviews.get(str(candidate.get("imageId") or ""))
                if review_data is not None:
                    candidate["review"] = review_data
            reviews = scene.get("candidateReviews") if isinstance(scene.get("candidateReviews"), dict) else {}
            reviews = dict(reviews)
            reviews[role] = review
            scene["candidateReviews"] = reviews
            if role == "first" or not isinstance(scene.get("candidateReview"), dict):
                scene["candidateReview"] = review
            episode["updated"] = now_iso()
            self._save(episode)
            fresh = self._load(episode_id)
            fresh_scene = self._find_scene(fresh, scene_id)
            return {
                "review": review,
                "pack": pack,
                "budget": budget_state(fresh_scene, **self._budget_kwargs(budget_cfg)),
                "episode": self._public(fresh),
            }

    # ── 定向重抽 ─────────────────────────────────────────────────
    def reroll_scene_candidates(
        self,
        episode_id: str,
        scene_id: str,
        *,
        role: str = "first",
        count: int = 2,
        problems: Any = None,
        corrections: Any = None,
        force: bool = False,
        run_vlm: bool = True,
        auditor: Any = None,
        scorer: Any = None,
        max_images: Any = None,
        max_rerolls: Any = None,
        limit_yuan: Any = None,
        model: str = "",
        size: str = "",
    ) -> dict[str, Any]:
        """按评审问题/修正项定向重抽候选；只追加候选与追溯，不改人工已选首尾帧。"""
        role = _normalize_role(role)
        problem_list = _text_list(problems)
        correction_list = _text_list(corrections)
        budget_cfg = self.reference_budget_settings(
            max_images=max_images,
            max_rerolls=max_rerolls,
            limit_yuan=limit_yuan,
        )
        unit_price = float(budget_cfg.get("unit_price", DEFAULT_IMAGE_PRICE))
        review: dict[str, Any] | None = None
        # ── 1. 锁内预检 + 参考包 ─────────────────────────────────
        with self.lock:
            episode = self._load(episode_id)
            self.guard_animatic(episode, action="生成关键帧")
            self._ensure_asset_ids(episode)
            scene = self._find_scene(episode, scene_id)
            contract_check = shot_contract_layer.preflight_scene(
                scene, episode, include_staging=False
            )
            if contract_check["errors"]:
                raise ValueError(
                    shot_contract_layer.blocking_message(contract_check["issues"], "生成关键帧")
                )
            contract = contract_check.get("contract") or shot_contract_layer.contract_of(scene, episode)
            budget = budget_state(scene, **self._budget_kwargs(budget_cfg))
            if not budget["canReroll"]:
                raise ValueError(
                    "不能定向重抽："
                    + "；".join(budget.get("exhaustedReasons") or ["重抽预算已用尽"])
                )
            pack = self._build_scene_pack(episode, scene, role=role, contract=contract)
            needs_review = not problem_list and not correction_list and not force
        # ── 2. 先评审（锁外网络），通过则跳过重抽 ────────────────
        if needs_review:
            review_result = self.review_scene_candidates(
                episode_id,
                scene_id,
                role=role,
                run_vlm=run_vlm,
                force=False,
                auditor=auditor,
                scorer=scorer,
                max_images=max_images,
                max_rerolls=max_rerolls,
                limit_yuan=limit_yuan,
                save=True,
            )
            review = review_result.get("review") or {}
            summary = review.get("summary") or {}
            best = review.get("best") if isinstance(review.get("best"), dict) else None
            best_problems = _text_list(best.get("problems")) if best else []
            best_corrections = _text_list(best.get("corrections")) if best else []
            problems_from_review = best_problems or _text_list(summary.get("problems"))
            corrections_from_review = best_corrections or _text_list(summary.get("corrections"))
            best_clean = bool(
                best
                and str(best.get("grade") or "") == "A"
                and not best_problems
                and not best_corrections
                and not (
                    (best.get("vision") or {}).get("status") == "ok"
                    and (best.get("vision") or {}).get("verdict") in {"warn", "fail"}
                )
            )
            if not force and best_clean:
                review_episode = review_result.get("episode") or {}
                last_reroll = None
                for item in review_episode.get("scenes") or []:
                    if isinstance(item, dict) and str(item.get("id")) == str(scene_id):
                        last_reroll = item.get("lastReroll")
                        break
                return {
                    "ok": True,
                    "generated": 0,
                    "skipped": "review_passed",
                    "role": role,
                    "round": int((review_result.get("budget") or {}).get("usage", {}).get("rerolls") or 0),
                    "candidates": [],
                    "prompt": "",
                    "problems": [],
                    "corrections": [],
                    "pack": pack,
                    "budget": review_result.get("budget") or budget,
                    "review": review,
                    "lastReroll": last_reroll,
                    "episode": review_result.get("episode"),
                }
            problem_list = problem_list or problems_from_review
            correction_list = correction_list or corrections_from_review
        if not problem_list and not correction_list:
            correction_list = [
                "按镜头契约与参考包重画：每个绑定角色只出现一次，服装、场景锚点、道具外形与画风严格一致"
            ]
        problem_list = _dedupe(problem_list, limit=8)
        correction_list = _dedupe(correction_list, limit=8)

        # ── 3. 锁内重查预算、组装提示词 ──────────────────────────
        with self.lock:
            episode = self._load(episode_id)
            self._ensure_asset_ids(episode)
            scene = self._find_scene(episode, scene_id)
            budget = budget_state(scene, **self._budget_kwargs(budget_cfg))
            if not budget["canReroll"]:
                raise ValueError(
                    "不能定向重抽："
                    + "；".join(budget.get("exhaustedReasons") or ["重抽预算已用尽"])
                )
            requested = max(1, min(4, int(count or 2)))
            allowed_images = budget.get("allowedImages")
            if allowed_images is not None:
                if int(allowed_images) <= 0:
                    raise ValueError(
                        "不能定向重抽："
                        + "；".join(budget.get("exhaustedReasons") or ["没有剩余图片预算"])
                    )
                requested = min(requested, int(allowed_images))
            round_index = int((budget.get("usage") or {}).get("rerolls") or 0) + 1
            settings = self.config.load_settings()
            model_value = str(model or settings["image_model"]).strip()
            ratio = str(episode.get("ratio") or "16:9")
            default_size = "1152x2048" if ratio == "9:16" else ("2048x2048" if ratio == "1:1" else "2048x1152")
            size_value = str(size or default_size).strip()
            if not re.match(r"^(?:[1-4]K|\d{3,5}x\d{3,5})$", size_value):
                raise ValueError("图片尺寸格式应为 1K/2K/4K 或 宽x高")
            style_key = _style_key_of(episode)
            refs = [str(item.get("imageId") or "") for item in (pack.get("refs") or []) if isinstance(item, dict)]
            refs = [value for value in refs if value][:4]
            stored_prompt = (
                str(scene.get("lastFramePrompt") or "").strip()
                if role == "last"
                else str(scene.get("keyframePrompt") or "").strip()
            )
            if stored_prompt:
                base_prompt = stored_prompt
                pack_prompt = str(pack.get("prompt") or "").strip()
                if pack_prompt and pack_prompt not in base_prompt:
                    base_prompt = base_prompt.rstrip() + "\n" + pack_prompt
            else:
                scene_ref = any(
                    isinstance(item, dict) and item.get("role") == "scene"
                    for item in (pack.get("refs") or [])
                )
                anchor_note = ""
                prev_note = ""
                if role == "last" and str(scene.get("firstFrameImageId") or "").strip():
                    anchor_note = (
                        "第 1 张是本镜首帧：只改动作进展和道具位置，"
                        "人物、服装、光线方向、背景陈设、机位与景别必须与首帧一致；"
                        "不要重新构图、不要换角度、不要换光、不要换服装。"
                    )
                if role == "first":
                    for index, item in enumerate(pack.get("refs") or []):
                        if isinstance(item, dict) and item.get("role") == "prev":
                            prev_note = (
                                f"第 {index + 1} 张是上一镜尾帧：延续它的构图轴线、人物位置、朝向和光线方向，"
                                "只把动作推进半步；不要重新构图。"
                            )
                            break
                base_prompt = self._keyframe_prompt(
                    episode,
                    scene,
                    refs,
                    scene_ref=scene_ref,
                    role=role,
                    prev_frame_note=prev_note,
                    anchor_note=anchor_note,
                    reference_pack=pack,
                )
            lines = [
                f"定向重抽修正（依据镜头契约与参考包 {pack.get('id') or ''}，上一轮评审问题必须逐条修正）："
            ]
            if problem_list:
                lines.append("问题：" + "；".join(problem_list[:8]))
            if correction_list:
                lines.append("修正：" + "；".join(correction_list[:8]))
            lines.append(
                "保持镜头契约、参考包槽位、参考图顺序与绑定角色数量不变；每个角色只出现一次，"
                "不要新增人物、道具或文字。"
            )
            prompt = base_prompt.rstrip() + "\n" + "\n".join(lines)

        # ── 4. 锁外出图 ──────────────────────────────────────────
        entries: list[dict[str, Any]] = []
        try:
            palette = list(
                self.style_bible.load(episode_id).get("palette")
                or resolve_style(style_key).get("palette")
                or []
            )
        except Exception:  # noqa: BLE001
            palette = []
        for index in range(requested):
            result = _pipeline_live().ImageGenerationService(self.library, self.config).generate(
                prompt=prompt,
                prompt_id=None,
                model=model_value,
                size=size_value,
                watermark=False,
                character_id=None,
                reference_image_ids=refs,
                title_suffix=f"定向重抽·{str(scene.get('title') or '镜头')[:20]}-{index + 1}",
                extra_tags=[
                    "关键帧",
                    "尾帧" if role == "last" else "首帧",
                    "定向重抽",
                    str(episode_id),
                    str(scene_id),
                ],
                style_key=style_key,
            )
            for image in result.get("images") or []:
                image_id = str(image.get("id") or "")
                if not image_id:
                    continue
                image_data = self.library.get_image(image_id)
                path = self.config.images_dir / image_data.file if image_data else None
                score, score_note = (
                    self._keyframe_color_score(path, palette) if path else (0.0, "评分不可用")
                )
                entries.append(
                    {
                        "imageId": image_id,
                        "imageUrl": image.get("imageUrl"),
                        "thumbUrl": image.get("thumbUrl"),
                        "score": score,
                        "scoreNote": score_note,
                        "created": now_iso(),
                        "source": "reroll",
                        "rerollRound": round_index,
                        "packFingerprint": pack.get("fingerprint"),
                        "problems": problem_list[:5],
                        "corrections": correction_list[:5],
                    }
                )

        # ── 5. 锁内落盘 ──────────────────────────────────────────
        with self.lock:
            episode = self._load(episode_id)
            self._ensure_asset_ids(episode)
            scene = self._find_scene(episode, scene_id)
            at = now_iso()
            usage_before = candidate_usage(scene, unit_price)
            generated = len(entries)
            candidate_key = "lastFrameCandidates" if role == "last" else "keyframeCandidates"
            if generated:
                candidates = list(scene.get(candidate_key) or [])
                candidates.extend(entries)
                scene[candidate_key] = candidates[-16:]
                image_ids = [
                    item.get("imageId")
                    for item in scene[candidate_key]
                    if isinstance(item, dict) and item.get("imageId")
                ]
                if role == "last":
                    scene["lastFrameImageIds"] = image_ids
                    scene["lastFramePrompt"] = prompt
                    scene["lastFrameStatus"] = "candidates" if image_ids else "none"
                else:
                    scene["keyframeImageIds"] = image_ids
                    scene["keyframePrompt"] = prompt
                    scene["keyframeStatus"] = "candidates" if image_ids else "none"
                scene["keyframeError"] = ""
            self._save_pack_to_scene(scene, role, pack, at=at)
            consume_budget(
                scene,
                images=generated,
                rerolls=1 if generated else 0,
                unit_price=unit_price,
                updated=at,
                base=usage_before,
            )
            entry = {
                "at": at,
                "role": role,
                "round": round_index,
                "generated": generated,
                "problems": problem_list[:8],
                "corrections": correction_list[:8],
                "packId": pack.get("id"),
                "packFingerprint": pack.get("fingerprint"),
                "candidateIds": [item.get("imageId") for item in entries],
                "model": model_value,
                "size": size_value,
                "budget": budget_state(scene, **self._budget_kwargs(budget_cfg)),
            }
            history = list(scene.get("rerollHistory") or [])
            history.append(entry)
            scene["rerollHistory"] = history[-20:]
            scene["lastReroll"] = entry
            episode["updated"] = at
            self._save(episode)
            if generated:
                self.costs.record(
                    "image",
                    provider="ark",
                    model=model_value,
                    units=generated,
                    episode_id=episode_id,
                    scene_id=scene_id,
                    label="keyframe-reroll",
                )
                try:
                    from .decisions import log_decision

                    log_decision(
                        self.config,
                        {
                            "episode": episode_id,
                            "sceneId": scene_id,
                            "kind": "reference_reroll",
                            "role": role,
                            "round": round_index,
                            "generated": generated,
                            "packId": pack.get("id"),
                            "packFingerprint": pack.get("fingerprint"),
                            "problems": problem_list[:5],
                            "corrections": correction_list[:5],
                        },
                    )
                except Exception:  # noqa: BLE001
                    pass
            fresh = self._load(episode_id)
            fresh_scene = self._find_scene(fresh, scene_id)
            return {
                "ok": bool(generated),
                "generated": generated,
                "skipped": "",
                "role": role,
                "round": round_index,
                "candidates": entries,
                "prompt": prompt,
                "problems": problem_list[:8],
                "corrections": correction_list[:8],
                "pack": pack,
                "budget": budget_state(fresh_scene, **self._budget_kwargs(budget_cfg)),
                "review": review,
                "lastReroll": entry,
                "episode": self._public(fresh),
            }

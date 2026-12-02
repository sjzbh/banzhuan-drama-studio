"""File-backed prompt, image and video library.

The folder layout is intentionally legible:

    vault/
      prompts/0001-some-title.md        ← one human-editable file per prompt
      images/0001-some-title.png
      images/0001-some-title.json       ← searchable sidecar metadata
      thumbs/0001-some-title.jpg
      videos/0001-some-title.mp4
      taxonomy.json                     ← dimensions and values, editable
      .secrets.json                     ← API key only (never served)

Every writer is atomic, and every list is sorted by its numeric sequence.
"""

from __future__ import annotations

import base64
import hashlib
import io
import re
import shutil
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote

from PIL import Image, ImageOps

from .config import Config
from .assets import asset_line, normalize_assets, parse_asset_line
from .looks import compose_look, compose_outfit, look_text, normalize_face_body
from .styles import style_revision, style_words_in
from .utils import (
    atomic_write_json,
    atomic_write_text,
    clip_text,
    ensure_inside,
    now_iso,
    parse_bool,
    read_json,
    safe_slug,
    split_list,
)

PROMPT_SECTIONS = ("提示词", "反向提示词", "备注")
CHARACTER_SECTIONS = ("一句话", "外观特征", "原文描述", "服装配饰", "性格与表演", "背景设定", "备注")
DEFAULT_SOURCE = "手动录入"


def _as_categories(value: Any) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    if not isinstance(value, dict):
        return result
    for dimension, values in value.items():
        key = str(dimension).strip()
        if not key:
            continue
        clean = split_list(values)
        if clean:
            result[key] = clean
    return result


def _make_id(prefix: str, seq: int) -> str:
    return f"{prefix}{int(seq):04d}"


def _extract_sections(text: str) -> tuple[str, dict[str, str], dict[str, str]]:
    """Parse the human-readable prompt file format.

    Returns (title, meta, sections).  Meta keys include ``分类-人群`` style
    entries.  Unknown sections are ignored by the UI but preserved on read.
    """
    title = ""
    meta: dict[str, str] = {}
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for raw_line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw_line.rstrip()
        heading = re.match(r"^##\s+(.+?)\s*$", line)
        if heading:
            current = heading.group(1).strip()
            sections.setdefault(current, [])
            continue
        if current is None:
            title_line = re.match(r"^#\s+(.+?)\s*$", line)
            if title_line and not title:
                title = title_line.group(1).strip()
                continue
            kv = re.match(r"^([^:：]{1,40})[:：]\s*(.*)$", line)
            if kv:
                meta[kv.group(1).strip()] = kv.group(2).strip()
            continue
        sections[current].append(raw_line)
    joined = {key: "\n".join(value).strip() for key, value in sections.items()}
    return title, meta, joined  # type: ignore[return-value]


def serialize_character(character: "Character") -> str:
    lines = [f"# {character.name}", ""]
    lines.append(f"编号: {character.id}")
    lines.append(f"序号: {character.seq:04d}")
    lines.append(f"人群: {', '.join(character.people)}")
    lines.append(f"标签: {', '.join(character.tags)}")
    lines.append(f"参考图: {', '.join(character.image_ids)}")
    lines.append(f"关联提示词: {', '.join(character.prompt_ids)}")
    lines.append(f"收藏: {1 if character.favorite else 0}")
    lines.append(f"风格锁: {character.style_key}")
    if character.project:
        lines.append(f"项目: {character.project}")
    face, body = normalize_face_body(character.face, character.body)
    if face:
        lines.append(f"脸部: {face}")
    if character.hair:
        lines.append(f"头发: {character.hair}")
    if body:
        lines.append(f"身材: {body}")
    if character.outfit_top:
        lines.append(f"上装: {character.outfit_top}")
    if character.outfit_bottom:
        lines.append(f"下装: {character.outfit_bottom}")
    if character.socks:
        lines.append(f"袜子: {character.socks}")
    if character.shoes:
        lines.append(f"鞋子: {character.shoes}")
    if character.accessories:
        lines.append(f"配饰: {character.accessories}")
    if asset_line(character.assets):
        lines.append(f"资产: {asset_line(character.assets)}")
    if character.lora_id:
        lines.append(f"LoRA: {character.lora_id}")
        lines.append(f"LoRA强度: {character.lora_strength:.2f}")
    if character.base_image_id:
        lines.append(f"基础图: {character.base_image_id}")
    lines.append(f"创建: {character.created}")
    lines.append(f"更新: {character.updated}")
    look = compose_look(
        face,
        character.hair,
        body,
        character.outfit,
        character.outfit_top,
        character.outfit_bottom,
        character.socks,
        character.shoes,
        character.accessories,
    )
    source = str(character.appearance or "").strip()
    if look and source == look:
        # Analysis-created cards use the composed look as `appearance`; do not
        # duplicate it in the source section.
        source = ""
    for section in CHARACTER_SECTIONS:
        value = {
            "一句话": character.one_liner,
            "外观特征": look or source,
            "原文描述": source if look else "",
            "服装配饰": compose_outfit(
                character.outfit,
                character.outfit_top,
                character.outfit_bottom,
                character.socks,
                character.shoes,
                character.accessories,
            ),
            "性格与表演": character.personality,
            "背景设定": character.background,
            "备注": character.notes,
        }.get(section, "")
        lines.extend(["", f"## {section}", "", str(value or "").strip(), ""])
    if character.variants:
        lines.extend(["", "## 变体卡", ""])
        for variant in character.variants:
            if not isinstance(variant, dict) or not variant.get("code"):
                continue
            lines.append(
                "|".join(
                    [
                        str(variant.get("code") or ""),
                        str(variant.get("imageId") or ""),
                        str(variant.get("name") or "").replace("|", "/"),
                        str(variant.get("hair") or ""),
                        "+".join(str(item) for item in variant.get("costumes") or []),
                        str(variant.get("created") or ""),
                        str(variant.get("hairText") or "").replace("|", "/"),
                        str(variant.get("sceneKey") or "").replace("|", "/"),
                        str(variant.get("sceneLabel") or "").replace("|", "/"),
                    ]
                )
            )
    return "\n".join(lines).rstrip() + "\n"


def serialize_prompt(prompt: "Prompt") -> str:
    lines = [f"# {prompt.title}", ""]
    lines.append(f"编号: {prompt.id}")
    lines.append(f"序号: {prompt.seq:04d}")
    for dimension, values in prompt.categories.items():
        lines.append(f"分类-{dimension}: {', '.join(values)}")
    lines.append(f"标签: {', '.join(prompt.tags)}")
    lines.append(f"收藏: {1 if prompt.favorite else 0}")
    lines.append(f"来源: {prompt.source or DEFAULT_SOURCE}")
    lines.append(f"图片: {', '.join(prompt.image_ids)}")
    lines.append(f"创建: {prompt.created}")
    lines.append(f"更新: {prompt.updated}")
    lines.extend(["", "## 提示词", "", prompt.prompt.strip(), ""])
    lines.extend(["## 反向提示词", "", prompt.negative.strip(), ""])
    lines.extend(["## 备注", "", prompt.notes.strip(), ""])
    return "\n".join(lines).rstrip() + "\n"


@dataclass
class Prompt:
    id: str
    seq: int
    title: str
    categories: dict[str, list[str]] = field(default_factory=dict)
    tags: list[str] = field(default_factory=list)
    favorite: bool = False
    source: str = DEFAULT_SOURCE
    image_ids: list[str] = field(default_factory=list)
    created: str = ""
    updated: str = ""
    prompt: str = ""
    negative: str = ""
    notes: str = ""
    path: str = ""

    def summary(self, images: dict[str, "ImageAsset"]) -> dict[str, Any]:
        image_items = [images[image_id] for image_id in self.image_ids if image_id in images]
        primary = image_items[0] if image_items else None
        return {
            "id": self.id,
            "seq": self.seq,
            "title": self.title,
            "categories": self.categories,
            "tags": self.tags,
            "favorite": self.favorite,
            "source": self.source,
            "imageCount": len(image_items),
            "imageIds": [item.id for item in image_items],
            "primaryImage": primary.to_summary() if primary else None,
            "excerpt": clip_text(self.prompt, 150),
            "created": self.created,
            "updated": self.updated,
        }

    def detail(self, images: dict[str, "ImageAsset"]) -> dict[str, Any]:
        data = self.summary(images)
        data.update(
            {
                "prompt": self.prompt,
                "negative": self.negative,
                "notes": self.notes,
                "images": [images[image_id].to_summary() for image_id in self.image_ids if image_id in images],
            }
        )
        return data


def _parse_strength(value: Any, default: float = 0.8) -> float:
    """LoRA 强度：0.20–1.50，读不懂就用默认值。"""
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return default
    return round(min(1.5, max(0.2, number)), 2)


def _normalize_variants(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    clean: list[dict[str, Any]] = []
    for item in value[:60]:
        if not isinstance(item, dict):
            continue
        code = str(item.get("code") or "").strip()
        image_id = str(item.get("imageId") or "").strip()
        if not code:
            continue
        costumes = item.get("costumes")
        if isinstance(costumes, str):
            costumes = split_list(costumes)
        clean.append(
            {
                "code": code,
                "imageId": image_id,
                "name": str(item.get("name") or "").strip()[:60],
                "hair": str(item.get("hair") or "").strip()[:40],
                "costumes": [str(entry).strip()[:40] for entry in (costumes or []) if str(entry).strip()][:4],
                "hairText": str(item.get("hairText") or "").strip()[:300],
                "sceneKey": str(item.get("sceneKey") or "").strip()[:40],
                "sceneLabel": str(item.get("sceneLabel") or "").strip()[:40],
                "created": str(item.get("created") or now_iso()),
            }
        )
    return clean


@dataclass
class Character:
    id: str
    seq: int
    name: str
    people: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    image_ids: list[str] = field(default_factory=list)
    prompt_ids: list[str] = field(default_factory=list)
    favorite: bool = False
    one_liner: str = ""
    appearance: str = ""
    face: str = ""
    hair: str = ""
    body: str = ""
    outfit: str = ""
    outfit_top: str = ""
    outfit_bottom: str = ""
    socks: str = ""
    shoes: str = ""
    accessories: str = ""
    personality: str = ""
    background: str = ""
    notes: str = ""
    style_key: str = ""
    project: str = ""
    assets: dict[str, Any] = field(default_factory=dict)
    base_image_id: str = ""
    variants: list[dict[str, Any]] = field(default_factory=list)
    # LoRA 绑定：卡片外观仍然是一张角色图，身份改由权重文件承担。
    lora_id: str = ""
    lora_strength: float = 0.8
    created: str = ""
    updated: str = ""
    path: str = ""

    @property
    def identity_code(self) -> str:
        """Stable code for the person, not the outfit.

        With structured face/body assets the code is built from those (plus
        name and people).  Older cards without assets fall back to appearance,
        which keeps their existing CHR codes stable.
        """
        assets = self.assets or {}
        face_asset = str(assets.get("face") or "").strip()
        body_asset = str(assets.get("body") or "").strip()
        core_parts = [
            (self.name or "").strip().casefold(),
            ",".join(sorted((self.people or []))).casefold(),
        ]
        # New cards: face + body are the identity; hair and outfit are looks,
        # not the person.  Legacy cards keep their old code.
        if self.face or self.body:
            core_parts.extend([self.face.casefold(), self.body.casefold()])
        elif face_asset or body_asset:
            core_parts.extend([face_asset.casefold(), body_asset.casefold()])
        else:
            core_parts.append((self.appearance or "").strip().casefold())
        core = "|".join(core_parts)
        digest = hashlib.sha1(core.encode("utf-8")).hexdigest()[:8].upper()
        return f"CHR-{digest}"

    def variant_code(self, hair: str = "", costumes: list[str] | None = None) -> str:
        """Identity + hair code + costume code(s) = one displayable card."""
        assets = self.assets or {}
        hair_code = str(hair or assets.get("hair") or "H00").strip() or "H00"
        if costumes is None:
            costumes = list(assets.get("costumes") or [])
        costume_code = "+".join(sorted(str(item) for item in costumes if item)) or "C00"
        return f"{self.identity_code}@{hair_code}@{costume_code}"

    @property
    def base_code(self) -> str:
        return f"{self.identity_code}@H00@C00"

    def _links(
        self, images: dict[str, "ImageAsset"], prompts: dict[str, "Prompt"]
    ) -> tuple[list["ImageAsset"], list["Prompt"]]:
        image_items = [images[image_id] for image_id in self.image_ids if image_id in images]
        prompt_items = [prompts[prompt_id] for prompt_id in self.prompt_ids if prompt_id in prompts]
        return image_items, prompt_items

    def _cover(
        self, images: dict[str, "ImageAsset"], prompts: dict[str, "Prompt"]
    ) -> "ImageAsset | None":
        image_items, prompt_items = self._links(images, prompts)
        if self.base_image_id:
            for image in image_items:
                if image.id == self.base_image_id:
                    return image
        if image_items:
            return image_items[0]
        if prompt_items:
            primary = prompt_items[0].summary(images).get("primaryImage")
            if primary:
                return images.get(primary["id"])
        return None

    def summary(self, images: dict[str, "ImageAsset"], prompts: dict[str, "Prompt"]) -> dict[str, Any]:
        image_items, prompt_items = self._links(images, prompts)
        cover = self._cover(images, prompts)
        primary_prompt = prompt_items[0] if prompt_items else None
        # Display/copy the normalized split even for old cards whose face text
        # still contains a body sentence; the stored value is migrated on save.
        face, body = normalize_face_body(self.face, self.body)
        return {
            "id": self.id,
            "seq": self.seq,
            "name": self.name,
            "identityCode": self.identity_code,
            "baseCode": self.base_code,
            "baseImageId": self.base_image_id or (cover.id if cover else None),
            "variantCount": len(self.variants or []),
            "people": self.people,
            "tags": self.tags,
            "favorite": self.favorite,
            "styleKey": self.style_key,
            "projectId": self.project,
            "styleWords": list(
                dict.fromkeys(
                    style_words_in(face)
                    + style_words_in(self.hair)
                    + style_words_in(body)
                    + (
                        style_words_in(self.appearance)
                        if not (face or self.hair or body)
                        else []
                    )
                    + style_words_in(self.outfit)
                    + style_words_in(self.outfit_top)
                    + style_words_in(self.outfit_bottom)
                    + style_words_in(self.socks)
                    + style_words_in(self.shoes)
                    + style_words_in(self.accessories)
                )
            ),
            "face": face,
            "hair": self.hair,
            "body": body,
            "outfitTop": self.outfit_top,
            "outfitBottom": self.outfit_bottom,
            "socks": self.socks,
            "shoes": self.shoes,
            "accessories": self.accessories,
            "assets": self.assets,
            "loraId": self.lora_id,
            "loraStrength": self.lora_strength,
            "oneLiner": self.one_liner,
            "excerpt": clip_text(look_text(self) or self.one_liner or self.background, 150),
            "imageCount": len(image_items),
            "promptCount": len(prompt_items),
            "imageIds": [item.id for item in image_items],
            "promptIds": [item.id for item in prompt_items],
            "coverImage": cover.to_summary() if cover else None,
            "primaryPrompt": (
                {
                    "id": primary_prompt.id,
                    "seq": primary_prompt.seq,
                    "title": primary_prompt.title,
                }
                if primary_prompt
                else None
            ),
            "created": self.created,
            "updated": self.updated,
        }

    def detail(
        self,
        images: dict[str, "ImageAsset"],
        prompts: dict[str, "Prompt"],
        videos: dict[str, "VideoAsset"] | None = None,
    ) -> dict[str, Any]:
        data = self.summary(images, prompts)
        image_items, prompt_items = self._links(images, prompts)
        character_videos = [
            video for video in (videos or {}).values() if video.character_id == self.id
        ]
        data.update(
            {
                "baseImageId": self.base_image_id or (data.get("coverImage") or {}).get("id"),
                "baseImage": data.get("coverImage"),
                "variants": [
                    {
                        **variant,
                        "imageUrl": (
                            f"/media/images/{quote(images[variant['imageId']].file)}"
                            if variant.get("imageId") in images
                            else None
                        ),
                        "thumbUrl": (
                            f"/media/thumbs/{quote(images[variant['imageId']].thumb)}"
                            if variant.get("imageId") in images
                            else None
                        ),
                    }
                    for variant in self.variants or []
                ],
                "appearance": self.appearance,
                "outfit": self.outfit,
                "personality": self.personality,
                "background": self.background,
                "notes": self.notes,
                "styleKey": self.style_key,
                "assets": self.assets,
                "images": [item.to_summary() for item in image_items],
                "prompts": [item.summary(images) for item in prompt_items],
                "videos": [video.to_summary() for video in character_videos],
                "videoCount": len(character_videos),
            }
        )
        return data


@dataclass
class ImageAsset:
    id: str
    seq: int
    file: str
    thumb: str
    title: str
    prompt_id: str | None = None
    categories: dict[str, list[str]] = field(default_factory=dict)
    tags: list[str] = field(default_factory=list)
    source: str = "upload"
    model: str = ""
    width: int = 0
    height: int = 0
    created: str = ""
    updated: str = ""
    favorite: bool = False
    video_ids: list[str] = field(default_factory=list)
    original_name: str = ""
    provider_meta: dict[str, Any] = field(default_factory=dict)
    style_key: str = ""
    style_revision: int = 0

    def to_summary(self, videos: dict[str, "VideoAsset"] | None = None) -> dict[str, Any]:
        video_items = []
        if videos:
            video_items = [videos[video_id] for video_id in self.video_ids if video_id in videos]
        return {
            "id": self.id,
            "seq": self.seq,
            "title": self.title,
            "promptId": self.prompt_id,
            "categories": self.categories,
            "tags": self.tags,
            "source": self.source,
            "model": self.model,
            "width": self.width,
            "height": self.height,
            "created": self.created,
            "updated": self.updated,
            "favorite": self.favorite,
            "imageUrl": f"/media/images/{quote(self.file)}",
            "thumbUrl": f"/media/thumbs/{quote(self.thumb)}",
            "videoCount": len(video_items),
            "videos": [item.to_summary() for item in video_items],
            "styleKey": self.style_key,
            "styleRevision": self.style_revision,
        }


@dataclass
class VideoAsset:
    id: str
    seq: int
    file: str
    title: str
    image_id: str | None = None
    prompt_id: str | None = None
    character_id: str | None = None
    reference_image_ids: list[str] = field(default_factory=list)
    mode: str = "first_frame"
    source: str = "seedance"
    model: str = ""
    created: str = ""
    duration: int = 5
    resolution: str = "720p"
    ratio: str = "adaptive"
    has_audio: bool = False
    task_id: str = ""

    def to_summary(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "seq": self.seq,
            "title": self.title,
            "imageId": self.image_id,
            "promptId": self.prompt_id,
            "characterId": self.character_id,
            "referenceImageIds": self.reference_image_ids,
            "mode": self.mode,
            "source": self.source,
            "model": self.model,
            "created": self.created,
            "duration": self.duration,
            "resolution": self.resolution,
            "ratio": self.ratio,
            "hasAudio": self.has_audio,
            "videoUrl": f"/media/videos/{quote(self.file)}",
        }


class Library:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.lock = threading.RLock()
        self.prompts: dict[str, Prompt] = {}
        self.characters: dict[str, Character] = {}
        self.images: dict[str, ImageAsset] = {}
        self.videos: dict[str, VideoAsset] = {}
        self.taxonomy: dict[str, Any] = {"version": 1, "dimensions": []}
        self.errors: list[dict[str, str]] = []
        self._signature: tuple[Any, ...] | None = None
        self._last_checked = 0.0
        self.reload(force=True)

    # ------------------------------------------------------------------
    # loading and freshness
    # ------------------------------------------------------------------
    def _scan_signature(self) -> tuple[Any, ...]:
        parts: list[Any] = []
        for directory, pattern in (
            (self.config.prompts_dir, "*.md"),
            (self.config.characters_dir, "*.md"),
            (self.config.images_dir, "*.json"),
            (self.config.videos_dir, "*.json"),
        ):
            try:
                entries = sorted(directory.glob(pattern), key=lambda p: p.name)
            except OSError:
                entries = []
            for path in entries:
                try:
                    stat = path.stat()
                    parts.append((str(path), stat.st_mtime_ns, stat.st_size))
                except OSError:
                    pass
        try:
            parts.append(("taxonomy", self.config.taxonomy_file.stat().st_mtime_ns))
        except OSError:
            parts.append(("taxonomy", 0))
        return tuple(parts)

    def ensure_fresh(self, force: bool = False) -> None:
        if force:
            self.reload(force=True)
            return
        now = time.monotonic()
        if now - self._last_checked < 0.75:
            return
        self._last_checked = now
        signature = self._scan_signature()
        if signature != self._signature:
            self.reload(force=True)

    def reload(self, force: bool = False) -> None:
        with self.lock:
            signature = self._scan_signature()
            if not force and signature == self._signature:
                return
            self._signature = signature
            self._last_checked = time.monotonic()
            self.taxonomy = self._load_taxonomy()
            prompts: dict[str, Prompt] = {}
            characters: dict[str, Character] = {}
            images: dict[str, ImageAsset] = {}
            videos: dict[str, VideoAsset] = {}
            errors: list[dict[str, str]] = []

            for path in sorted(self.config.prompts_dir.glob("*.md"), key=lambda p: p.name):
                try:
                    prompt = self._parse_prompt_file(path)
                    if prompt.id in prompts:
                        errors.append({"file": path.name, "error": f"重复编号 {prompt.id}，已保留先读到的文件"})
                        continue
                    prompts[prompt.id] = prompt
                except Exception as exc:  # a broken file must not take down the library
                    errors.append({"file": path.name, "error": str(exc)})

            for path in sorted(self.config.characters_dir.glob("*.md"), key=lambda p: p.name):
                try:
                    character = self._parse_character_file(path)
                    if character.id in characters:
                        errors.append({"file": path.name, "error": f"重复人物卡编号 {character.id}，已跳过"})
                        continue
                    characters[character.id] = character
                except Exception as exc:
                    errors.append({"file": path.name, "error": str(exc)})

            for path in sorted(self.config.images_dir.glob("*.json"), key=lambda p: p.name):
                try:
                    image = self._parse_image_sidecar(path)
                    if image.id in images:
                        continue
                    images[image.id] = image
                except Exception as exc:
                    errors.append({"file": path.name, "error": str(exc)})

            for path in sorted(self.config.videos_dir.glob("*.json"), key=lambda p: p.name):
                try:
                    video = self._parse_video_sidecar(path)
                    if video.id in videos:
                        continue
                    videos[video.id] = video
                except Exception as exc:
                    errors.append({"file": path.name, "error": str(exc)})

            # Repair dangling links in memory only (the source files stay human-owned).
            for image in images.values():
                if image.prompt_id and image.prompt_id not in prompts:
                    image.prompt_id = None
                image.video_ids = [vid for vid in image.video_ids if vid in videos]
            for video in videos.values():
                if video.image_id and video.image_id not in images:
                    video.image_id = None
            for prompt in prompts.values():
                prompt.image_ids = [iid for iid in prompt.image_ids if iid in images]
                for iid in prompt.image_ids:
                    if images[iid].prompt_id is None:
                        images[iid].prompt_id = prompt.id
            for character in characters.values():
                character.image_ids = [iid for iid in character.image_ids if iid in images]
                character.prompt_ids = [pid for pid in character.prompt_ids if pid in prompts]

            self.prompts = dict(sorted(prompts.items(), key=lambda item: item[1].seq))
            self.characters = dict(sorted(characters.items(), key=lambda item: item[1].seq))
            self.images = dict(sorted(images.items(), key=lambda item: item[1].seq))
            self.videos = dict(sorted(videos.items(), key=lambda item: item[1].seq))
            self.errors = errors

    def _load_taxonomy(self) -> dict[str, Any]:
        raw = read_json(self.config.taxonomy_file, None)
        if not isinstance(raw, dict) or not isinstance(raw.get("dimensions"), list):
            return {"version": 1, "dimensions": []}
        dimensions = []
        for index, dimension in enumerate(raw.get("dimensions", [])):
            if not isinstance(dimension, dict):
                continue
            name = str(dimension.get("name") or "").strip()
            if not name:
                continue
            values = []
            for value in dimension.get("values", []):
                if isinstance(value, str):
                    value_name, aliases = value, []
                elif isinstance(value, dict):
                    value_name = str(value.get("name") or "").strip()
                    aliases = split_list(value.get("aliases"))
                else:
                    continue
                if value_name and value_name not in [v["name"] for v in values]:
                    values.append({"name": value_name, "aliases": aliases})
            dimensions.append(
                {
                    "id": str(dimension.get("id") or f"dim{index + 1}"),
                    "name": name,
                    "hint": str(dimension.get("hint") or ""),
                    "values": values,
                }
            )
        return {"version": int(raw.get("version") or 1), "dimensions": dimensions}

    def _parse_prompt_file(self, path: Path) -> Prompt:
        text = path.read_text(encoding="utf-8")
        title, meta, sections = _extract_sections(text)  # type: ignore[misc]
        stem = path.stem
        prefix = re.match(r"^(\d+)", stem)
        try:
            seq = int(meta.get("序号") or (prefix.group(1) if prefix else 0))
        except ValueError:
            seq = 0
        if seq <= 0:
            raise ValueError("缺少有效序号")
        prompt_id = str(meta.get("编号") or _make_id("p", seq)).strip()
        categories: dict[str, list[str]] = {}
        for key, value in meta.items():
            if key.startswith("分类-"):
                dimension = key[3:].strip()
                values = split_list(value)
                if dimension and values:
                    categories[dimension] = values
        created = meta.get("创建") or datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(timespec="seconds")
        updated = meta.get("更新") or created
        return Prompt(
            id=prompt_id,
            seq=seq,
            title=title or stem,
            categories=categories,
            tags=split_list(meta.get("标签")),
            favorite=parse_bool(meta.get("收藏")),
            source=meta.get("来源") or DEFAULT_SOURCE,
            image_ids=split_list(meta.get("图片")),
            created=created,
            updated=updated,
            prompt=str(sections.get("提示词", "")).strip(),  # type: ignore[union-attr]
            negative=str(sections.get("反向提示词", "")).strip(),  # type: ignore[union-attr]
            notes=str(sections.get("备注", "")).strip(),  # type: ignore[union-attr]
            path=path.name,
        )

    def _parse_character_file(self, path: Path) -> Character:
        text = path.read_text(encoding="utf-8")
        title, meta, sections = _extract_sections(text)
        stem = path.stem
        prefix = re.match(r"^(\d+)", stem)
        try:
            seq = int(meta.get("序号") or (prefix.group(1) if prefix else 0))
        except ValueError:
            seq = 0
        if seq <= 0:
            raise ValueError("人物卡缺少有效序号")
        character_id = str(meta.get("编号") or _make_id("c", seq)).strip()
        created = meta.get("创建") or datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(timespec="seconds")
        updated = meta.get("更新") or created
        variants: list[dict[str, Any]] = []
        for raw_line in str(sections.get("变体卡", "")).splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            parts = [part.strip() for part in line.split("|")]
            if len(parts) < 2 or not parts[0].startswith("CHR-"):
                continue
            variants.append(
                {
                    "code": parts[0],
                    "imageId": parts[1],
                    "name": parts[2] if len(parts) > 2 else "",
                    "hair": parts[3] if len(parts) > 3 else "",
                    "costumes": [item for item in (parts[4].split("+") if len(parts) > 4 else []) if item],
                    "hairText": parts[6] if len(parts) > 6 else "",
                    "sceneKey": parts[7] if len(parts) > 7 else "",
                    "sceneLabel": parts[8] if len(parts) > 8 else "",
                    "created": parts[5] if len(parts) > 5 else created,
                }
            )
        return Character(
            id=character_id,
            seq=seq,
            name=title or stem,
            people=split_list(meta.get("人群")),
            tags=split_list(meta.get("标签")),
            image_ids=split_list(meta.get("参考图")),
            prompt_ids=split_list(meta.get("关联提示词")),
            favorite=parse_bool(meta.get("收藏")),
            style_key=str(meta.get("风格锁") or "").strip(),
            project=str(meta.get("项目") or "").strip(),
            assets=normalize_assets(parse_asset_line(meta.get("资产") or "")),
            base_image_id=str(meta.get("基础图") or "").strip(),
            variants=variants,
            lora_id=str(meta.get("LoRA") or "").strip(),
            lora_strength=_parse_strength(meta.get("LoRA强度")),
            one_liner=str(sections.get("一句话", "")).strip(),
            appearance=(
                str(sections.get("原文描述", "")).strip()
                or str(sections.get("外观特征", "")).strip()
            ),
            face=str(meta.get("脸部") or "").strip(),
            hair=str(meta.get("头发") or "").strip(),
            body=str(meta.get("身材") or "").strip(),
            outfit=str(sections.get("服装配饰", "")).strip(),
            outfit_top=str(meta.get("上装") or "").strip(),
            outfit_bottom=str(meta.get("下装") or "").strip(),
            socks=str(meta.get("袜子") or "").strip(),
            shoes=str(meta.get("鞋子") or "").strip(),
            accessories=str(meta.get("配饰") or "").strip(),
            personality=str(sections.get("性格与表演", "")).strip(),
            background=str(sections.get("背景设定", "")).strip(),
            notes=str(sections.get("备注", "")).strip(),
            created=created,
            updated=updated,
            path=path.name,
        )

    def _parse_image_sidecar(self, path: Path) -> ImageAsset:
        raw = read_json(path, None)
        if not isinstance(raw, dict):
            raise ValueError("图片元数据不是有效 JSON")
        file_name = str(raw.get("file") or "").strip()
        if not file_name:
            raise ValueError("缺少图片文件名")
        if not (self.config.images_dir / file_name).exists():
            raise ValueError(f"图片文件不存在: {file_name}")
        try:
            seq = int(raw.get("seq") or re.match(r"^(\d+)", path.stem).group(1))  # type: ignore[union-attr]
        except (ValueError, AttributeError):
            raise ValueError("图片缺少有效序号")
        thumb = str(raw.get("thumb") or f"{path.stem}.jpg").strip()
        return ImageAsset(
            id=str(raw.get("id") or _make_id("i", seq)),
            seq=seq,
            file=file_name,
            thumb=thumb,
            title=str(raw.get("title") or path.stem),
            prompt_id=str(raw["promptId"]).strip() if raw.get("promptId") else None,
            categories=_as_categories(raw.get("categories")),
            tags=split_list(raw.get("tags")),
            source=str(raw.get("source") or "upload"),
            model=str(raw.get("model") or ""),
            width=int(raw.get("width") or 0),
            height=int(raw.get("height") or 0),
            created=str(raw.get("created") or ""),
            updated=str(raw.get("updated") or raw.get("created") or ""),
            favorite=parse_bool(raw.get("favorite")),
            video_ids=split_list(raw.get("videoIds")),
            original_name=str(raw.get("originalName") or ""),
            provider_meta=raw.get("provider") if isinstance(raw.get("provider"), dict) else {},
            style_key=str(raw.get("styleKey") or "").strip(),
            style_revision=int(raw.get("styleRevision") or 0),
        )

    def _parse_video_sidecar(self, path: Path) -> VideoAsset:
        raw = read_json(path, None)
        if not isinstance(raw, dict):
            raise ValueError("视频元数据不是有效 JSON")
        file_name = str(raw.get("file") or "").strip()
        if not file_name:
            raise ValueError("视频缺少文件名")
        if not (self.config.videos_dir / file_name).exists():
            raise ValueError(f"视频文件不存在: {file_name}")
        try:
            seq = int(raw.get("seq") or re.match(r"^(\d+)", path.stem).group(1))  # type: ignore[union-attr]
        except (ValueError, AttributeError):
            raise ValueError("视频缺少有效序号")
        return VideoAsset(
            id=str(raw.get("id") or _make_id("v", seq)),
            seq=seq,
            file=file_name,
            title=str(raw.get("title") or path.stem),
            image_id=str(raw["imageId"]) if raw.get("imageId") else None,
            prompt_id=str(raw["promptId"]) if raw.get("promptId") else None,
            character_id=str(raw["characterId"]) if raw.get("characterId") else None,
            reference_image_ids=split_list(raw.get("referenceImageIds")),
            mode=str(raw.get("mode") or ("character_reference" if raw.get("characterId") else "first_frame")),
            source=str(raw.get("source") or "seedance"),
            model=str(raw.get("model") or ""),
            created=str(raw.get("created") or ""),
            duration=int(raw.get("duration") or 5),
            resolution=str(raw.get("resolution") or "720p"),
            ratio=str(raw.get("ratio") or "adaptive"),
            has_audio=parse_bool(raw.get("hasAudio")),
            task_id=str(raw.get("taskId") or ""),
        )

    # ------------------------------------------------------------------
    # snapshots for search / API
    # ------------------------------------------------------------------
    def prompt_snapshot(self) -> tuple[list[Prompt], dict[str, ImageAsset], dict[str, VideoAsset]]:
        self.ensure_fresh()
        with self.lock:
            return list(self.prompts.values()), dict(self.images), dict(self.videos)

    def image_snapshot(self) -> tuple[list[ImageAsset], dict[str, Prompt], dict[str, VideoAsset]]:
        self.ensure_fresh()
        with self.lock:
            return list(self.images.values()), dict(self.prompts), dict(self.videos)

    def get_prompt(self, prompt_id: str) -> Prompt | None:
        self.ensure_fresh()
        with self.lock:
            return self.prompts.get(prompt_id)

    def get_character(self, character_id: str) -> Character | None:
        self.ensure_fresh()
        with self.lock:
            return self.characters.get(character_id)

    def find_character_by_identity(self, identity_code: str) -> Character | None:
        target = str(identity_code or "").strip().casefold()
        if not target:
            return None
        self.ensure_fresh()
        with self.lock:
            for character in self.characters.values():
                if character.identity_code.casefold() == target:
                    return character
        return None

    def get_image(self, image_id: str) -> ImageAsset | None:
        self.ensure_fresh()
        with self.lock:
            return self.images.get(image_id)

    def get_video(self, video_id: str) -> VideoAsset | None:
        self.ensure_fresh()
        with self.lock:
            return self.videos.get(video_id)

    def prompt_detail(self, prompt: Prompt) -> dict[str, Any]:
        with self.lock:
            data = prompt.detail(self.images)
            data["characters"] = [
                character.summary(self.images, self.prompts)
                for character in self.characters.values()
                if prompt.id in character.prompt_ids
            ]
            return data

    def character_detail(self, character: Character) -> dict[str, Any]:
        with self.lock:
            return character.detail(self.images, self.prompts, self.videos)

    def image_detail(self, image: ImageAsset) -> dict[str, Any]:
        with self.lock:
            data = image.to_summary(self.videos)
            prompt = self.prompts.get(image.prompt_id or "")
            if prompt:
                data["prompt"] = {
                    "id": prompt.id,
                    "seq": prompt.seq,
                    "title": prompt.title,
                    "text": prompt.prompt,
                    "negative": prompt.negative,
                    "notes": prompt.notes,
                    "tags": prompt.tags,
                    "categories": prompt.categories,
                    "favorite": prompt.favorite,
                }
            else:
                data["prompt"] = None
            return data

    # ------------------------------------------------------------------
    # prompt writes
    # ------------------------------------------------------------------
    def _next_prompt_seq(self) -> int:
        return max((prompt.seq for prompt in self.prompts.values()), default=0) + 1

    def create_prompt(self, data: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            self.reload(force=False)
            seq = self._next_prompt_seq()
            prompt_id = _make_id("p", seq)
            now = now_iso()
            title = str(data.get("title") or "未命名提示词").strip() or "未命名提示词"
            prompt = Prompt(
                id=prompt_id,
                seq=seq,
                title=title,
                categories=_as_categories(data.get("categories")),
                tags=split_list(data.get("tags")),
                favorite=parse_bool(data.get("favorite")),
                source=str(data.get("source") or "手动录入"),
                created=now,
                updated=now,
                prompt=str(data.get("prompt") or "").strip(),
                negative=str(data.get("negative") or "").strip(),
                notes=str(data.get("notes") or "").strip(),
            )
            prompt.path = self._prompt_filename(prompt)
            atomic_write_text(self.config.prompts_dir / prompt.path, serialize_prompt(prompt))
            self.reload(force=True)
            return self.prompt_detail(self.prompts[prompt_id])

    def _prompt_filename(self, prompt: Prompt) -> str:
        return f"{prompt.seq:04d}-{safe_slug(prompt.title, 'untitled', 56)}.md"

    def update_prompt(self, prompt_id: str, data: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            self.ensure_fresh()
            existing = self.prompts.get(prompt_id)
            if not existing:
                raise KeyError("提示词不存在")
            title = str(data.get("title", existing.title)).strip() or "未命名提示词"
            categories = _as_categories(data["categories"]) if "categories" in data else dict(existing.categories)
            updated = Prompt(
                id=existing.id,
                seq=existing.seq,
                title=title,
                categories=categories,
                tags=split_list(data.get("tags")) if "tags" in data else list(existing.tags),
                favorite=parse_bool(data["favorite"]) if "favorite" in data else existing.favorite,
                source=str(data.get("source", existing.source) or existing.source),
                image_ids=list(existing.image_ids),
                created=existing.created,
                updated=now_iso(),
                prompt=str(data.get("prompt", existing.prompt)).strip(),
                negative=str(data.get("negative", existing.negative)).strip(),
                notes=str(data.get("notes", existing.notes)).strip(),
                path=existing.path,
            )
            new_name = self._prompt_filename(updated)
            updated.path = new_name
            old_file = self.config.prompts_dir / existing.path
            new_file = self.config.prompts_dir / new_name
            atomic_write_text(new_file, serialize_prompt(updated))
            if old_file != new_file and old_file.exists():
                old_file.unlink()
            self.reload(force=True)
            return self.prompt_detail(self.prompts[prompt_id])

    def set_prompt_favorite(self, prompt_id: str, favorite: bool) -> dict[str, Any]:
        return self.update_prompt(prompt_id, {"favorite": favorite})

    def delete_prompt(self, prompt_id: str) -> None:
        with self.lock:
            self.ensure_fresh()
            prompt = self.prompts.get(prompt_id)
            if not prompt:
                raise KeyError("提示词不存在")
            path = self.config.prompts_dir / prompt.path
            if path.exists():
                path.unlink()
            for image_id in prompt.image_ids:
                image = self.images.get(image_id)
                if not image:
                    continue
                image.prompt_id = None
                self._write_image_sidecar(image)
            self.reload(force=True)

    # ------------------------------------------------------------------
    # character card writes + search
    # ------------------------------------------------------------------
    def _next_character_seq(self) -> int:
        return max((character.seq for character in self.characters.values()), default=0) + 1

    def _character_filename(self, character: Character) -> str:
        return f"{character.seq:04d}-{safe_slug(character.name, 'character', 48)}.md"

    def _clean_character_links(
        self, image_ids: Iterable[str] | None, prompt_ids: Iterable[str] | None
    ) -> tuple[list[str], list[str]]:
        clean_images = []
        for image_id in split_list(image_ids):
            if image_id in self.images and image_id not in clean_images:
                clean_images.append(image_id)
        clean_prompts = []
        for prompt_id in split_list(prompt_ids):
            if prompt_id in self.prompts and prompt_id not in clean_prompts:
                clean_prompts.append(prompt_id)
        return clean_images, clean_prompts

    def create_character(self, data: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            self.reload(force=False)
            seq = self._next_character_seq()
            character_id = _make_id("c", seq)
            now = now_iso()
            name = str(data.get("name") or "未命名人物").strip() or "未命名人物"
            image_ids, prompt_ids = self._clean_character_links(data.get("imageIds"), data.get("promptIds"))
            face = str(data.get("face") or "").strip()
            hair = str(data.get("hair") or "").strip()
            body = str(data.get("body") or "").strip()
            face, body = normalize_face_body(face, body)
            outfit = str(data.get("outfit") or "").strip()
            outfit_top = str(data.get("outfitTop") or "").strip()
            outfit_bottom = str(data.get("outfitBottom") or "").strip()
            socks = str(data.get("socks") or "").strip()
            shoes = str(data.get("shoes") or "").strip()
            accessories = str(data.get("accessories") or "").strip()
            outfit = compose_outfit(
                outfit, outfit_top, outfit_bottom, socks, shoes, accessories
            )
            appearance = str(data.get("appearance") or "").strip()
            if not appearance:
                appearance = compose_look(
                    face, hair, body, outfit, outfit_top, outfit_bottom, socks, shoes, accessories
                )
            character = Character(
                id=character_id,
                seq=seq,
                name=name,
                people=split_list(data.get("people")),
                tags=split_list(data.get("tags")),
                image_ids=image_ids,
                prompt_ids=prompt_ids,
                favorite=parse_bool(data.get("favorite")),
                one_liner=str(data.get("oneLiner") or "").strip(),
                appearance=appearance,
                face=face,
                hair=hair,
                body=body,
                outfit=outfit,
                outfit_top=outfit_top,
                outfit_bottom=outfit_bottom,
                socks=socks,
                shoes=shoes,
                accessories=accessories,
                personality=str(data.get("personality") or "").strip(),
                background=str(data.get("background") or "").strip(),
                notes=str(data.get("notes") or "").strip(),
                style_key=str(data.get("styleKey") or "").strip(),
                project=str(data.get("projectId") or "").strip(),
                assets=normalize_assets(data.get("assets")),
                base_image_id=str(data.get("baseImageId") or "").strip(),
                variants=_normalize_variants(data.get("variants")),
                lora_id=str(data.get("loraId") or "").strip(),
                lora_strength=_parse_strength(data.get("loraStrength")),
                created=now,
                updated=now,
            )
            character.path = self._character_filename(character)
            atomic_write_text(self.config.characters_dir / character.path, serialize_character(character))
            self.reload(force=True)
            return self.character_detail(self.characters[character_id])

    def update_character(self, character_id: str, data: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            self.ensure_fresh()
            existing = self.characters.get(character_id)
            if not existing:
                raise KeyError("人物卡不存在")
            image_ids, prompt_ids = self._clean_character_links(
                data["imageIds"] if "imageIds" in data else existing.image_ids,
                data["promptIds"] if "promptIds" in data else existing.prompt_ids,
            )
            face = str(data.get("face", existing.face)).strip()
            hair = str(data.get("hair", existing.hair)).strip()
            body = str(data.get("body", existing.body)).strip()
            face, body = normalize_face_body(face, body)
            outfit = str(data.get("outfit", existing.outfit)).strip()
            outfit_top = str(data.get("outfitTop", existing.outfit_top)).strip()
            outfit_bottom = str(data.get("outfitBottom", existing.outfit_bottom)).strip()
            socks = str(data.get("socks", existing.socks)).strip()
            shoes = str(data.get("shoes", existing.shoes)).strip()
            accessories = str(data.get("accessories", existing.accessories)).strip()
            wardrobe_keys = (
                "face", "hair", "body", "outfit", "outfitTop", "outfitBottom",
                "socks", "shoes", "accessories",
            )
            if any(key in data for key in wardrobe_keys):
                outfit = compose_outfit(
                    outfit, outfit_top, outfit_bottom, socks, shoes, accessories
                )
                if "appearance" in data:
                    appearance = str(data.get("appearance") or "").strip()
                else:
                    appearance = str(existing.appearance or "").strip() or compose_look(
                        face, hair, body, outfit, outfit_top, outfit_bottom, socks, shoes, accessories
                    )
            else:
                appearance = str(data.get("appearance", existing.appearance)).strip()
            updated = Character(
                id=existing.id,
                seq=existing.seq,
                name=str(data.get("name", existing.name)).strip() or "未命名人物",
                people=split_list(data["people"]) if "people" in data else list(existing.people),
                tags=split_list(data["tags"]) if "tags" in data else list(existing.tags),
                image_ids=image_ids,
                prompt_ids=prompt_ids,
                favorite=parse_bool(data["favorite"]) if "favorite" in data else existing.favorite,
                one_liner=str(data.get("oneLiner", existing.one_liner)).strip(),
                appearance=appearance,
                face=face,
                hair=hair,
                body=body,
                outfit=outfit,
                outfit_top=outfit_top,
                outfit_bottom=outfit_bottom,
                socks=socks,
                shoes=shoes,
                accessories=accessories,
                personality=str(data.get("personality", existing.personality)).strip(),
                background=str(data.get("background", existing.background)).strip(),
                notes=str(data.get("notes", existing.notes)).strip(),
                style_key=str(data.get("styleKey", existing.style_key)).strip(),
                project=str(data.get("projectId", existing.project) or "").strip(),
                assets=normalize_assets(data.get("assets", existing.assets)),
                base_image_id=str(data.get("baseImageId", existing.base_image_id)).strip(),
                variants=_normalize_variants(data.get("variants", existing.variants)),
                lora_id=str(data.get("loraId", existing.lora_id) or "").strip(),
                lora_strength=_parse_strength(
                    data.get("loraStrength", existing.lora_strength), existing.lora_strength
                ),
                created=existing.created,
                updated=now_iso(),
                path=existing.path,
            )
            new_name = self._character_filename(updated)
            updated.path = new_name
            old_file = self.config.characters_dir / existing.path
            new_file = self.config.characters_dir / new_name
            atomic_write_text(new_file, serialize_character(updated))
            if old_file != new_file and old_file.exists():
                old_file.unlink()
            self.reload(force=True)
            return self.character_detail(self.characters[character_id])

    def tag_character_untagged_images(self, character_id: str, style_key: str) -> int:
        """Stamp legacy reference images with the style they were made for.

        Before per-image style tags existed, a card had one lock and its images
        implicitly belonged to that style.  When the card is restyled, tag the
        old images first so they keep showing under the old look instead of
        being mislabelled as the new one.
        """
        style_key = str(style_key or "").strip()
        if not style_key:
            return 0
        with self.lock:
            self.ensure_fresh()
            character = self.characters.get(character_id)
            if not character:
                raise KeyError("人物卡不存在")
            tagged = 0
            for image_id in character.image_ids:
                image = self.images.get(image_id)
                if not image or image.style_key:
                    continue
                image.style_key = style_key
                image.updated = now_iso()
                self._write_image_sidecar(image)
                tagged += 1
            if tagged:
                self.reload(force=True)
            return tagged

    def append_character_images(self, character_id: str, image_ids: Iterable[str]) -> dict[str, Any]:
        """Attach generated images to a character card, preserving the file format."""
        with self.lock:
            self.ensure_fresh()
            character = self.characters.get(character_id)
            if not character:
                raise KeyError("人物卡不存在")
            clean_ids, _ = self._clean_character_links(image_ids, [])
            existing = set(character.image_ids)
            added = [image_id for image_id in clean_ids if image_id not in existing]
            if added:
                character.image_ids = [*character.image_ids, *added]
                character.updated = now_iso()
                atomic_write_text(self.config.characters_dir / character.path, serialize_character(character))
                self.reload(force=True)
            return self.character_detail(self.characters[character_id])

    def delete_character(self, character_id: str) -> None:
        with self.lock:
            self.ensure_fresh()
            character = self.characters.get(character_id)
            if not character:
                raise KeyError("人物卡不存在")
            path = self.config.characters_dir / character.path
            if path.exists():
                path.unlink()
            self.reload(force=True)

    def search_characters(
        self,
        query: str = "",
        people: Iterable[str] = (),
        limit: int = 200,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        self.ensure_fresh()
        with self.lock:
            people_filters = {str(item).strip() for item in people if str(item).strip()}
            terms = [term for term in re.split(r"\s+", str(query or "").strip().casefold()) if term]

            def haystack(character: Character) -> str:
                return "\n".join(
                    [
                        character.name,
                        " ".join(character.people),
                        " ".join(character.tags),
                        character.one_liner,
                        character.face,
                        character.hair,
                        character.body,
                        character.appearance,
                        character.outfit,
                        character.outfit_top,
                        character.outfit_bottom,
                        character.socks,
                        character.shoes,
                        character.accessories,
                        character.personality,
                        character.background,
                        character.notes,
                    ]
                ).casefold()

            def score(character: Character, text: str) -> float:
                if not terms:
                    return 0.0
                value = 0.0
                name = character.name.casefold()
                for term in terms:
                    if term == name:
                        value += 80
                    elif term in name:
                        value += 30
                    value += len(term) * (text.count(term))
                    if term in [item.casefold() for item in character.tags]:
                        value += 12
                    if term in [item.casefold() for item in character.people]:
                        value += 10
                value += len(character.image_ids) * 0.2 + len(character.prompt_ids) * 0.1
                return value

            query_matched: list[tuple[Character, str]] = []
            for character in self.characters.values():
                text = haystack(character)
                if all(term in text for term in terms):
                    query_matched.append((character, text))
            people_counts: dict[str, int] = {}
            taxonomy_people: list[str] = []
            for dimension in self.taxonomy.get("dimensions", []):
                if dimension.get("name") == "人群":
                    taxonomy_people = [value["name"] for value in dimension.get("values", [])]
                    break
            for character, _ in query_matched:
                for value in character.people:
                    people_counts[value] = people_counts.get(value, 0) + 1
            people_values = list(taxonomy_people)
            for value in people_counts:
                if value not in people_values:
                    people_values.append(value)

            filtered = [
                (character, text)
                for character, text in query_matched
                if not people_filters or set(character.people) & people_filters
            ]
            if terms:
                filtered.sort(key=lambda item: (-score(item[0], item[1]), item[0].seq))
            else:
                filtered.sort(key=lambda item: item[0].seq)
            items = [
                character.summary(self.images, self.prompts)
                for character, _ in filtered[: max(1, min(500, int(limit)))]
            ]
            return {
                "items": items,
                "total": len(filtered),
                "query": query,
                "people": [
                    {"value": value, "count": people_counts.get(value, 0)}
                    for value in people_values
                ],
                "selectedPeople": sorted(people_filters),
                "tookMs": round((time.perf_counter() - started) * 1000, 2),
            }

    # ------------------------------------------------------------------
    # image writes
    # ------------------------------------------------------------------
    def _next_image_seq(self) -> int:
        return max((image.seq for image in self.images.values()), default=0) + 1

    def add_image_bytes(
        self,
        data: bytes,
        *,
        title: str,
        prompt_id: str | None = None,
        categories: dict[str, Any] | None = None,
        tags: Iterable[str] | None = None,
        source: str = "upload",
        model: str = "",
        original_name: str = "",
        provider_meta: dict[str, Any] | None = None,
        style_key: str = "",
    ) -> dict[str, Any]:
        if not data:
            raise ValueError("图片内容为空")
        try:
            with Image.open(io.BytesIO(data)) as opened:
                opened.load()
                image = ImageOps.exif_transpose(opened)
                width, height = image.size
                has_alpha = image.mode in {"RGBA", "LA"} or (image.mode == "P" and "transparency" in image.info)
                if width < 8 or height < 8:
                    raise ValueError("图片尺寸过小")
                if max(width, height) > 8192:
                    raise ValueError("图片尺寸超过 8192px")
                # Keep 4K generation output intact; only downscale truly huge imports.
                if max(width, height) > 4096:
                    image = image.copy()
                    image.thumbnail((4096, 4096), Image.Resampling.LANCZOS)
                    width, height = image.size
                with self.lock:
                    self.reload(force=False)
                    seq = self._next_image_seq()
                    asset_id = _make_id("i", seq)
                    title_clean = str(title or original_name or f"影像 {seq:04d}").strip()
                    stem = f"{seq:04d}-{safe_slug(title_clean, 'image', 48)}"
                    extension = "png" if has_alpha else "jpg"
                    file_name = f"{stem}.{extension}"
                    thumb_name = f"{stem}.jpg"
                    full_path = self.config.images_dir / file_name
                    thumb_path = self.config.thumb_dir / thumb_name
                    if has_alpha:
                        image.convert("RGBA").save(full_path, "PNG", optimize=True)
                    else:
                        image.convert("RGB").save(full_path, "JPEG", quality=92, optimize=True, progressive=True)
                    thumb_image = image.copy()
                    thumb_image.thumbnail((560, 560), Image.Resampling.LANCZOS)
                    if thumb_image.mode in {"RGBA", "LA"}:
                        background = Image.new("RGB", thumb_image.size, (24, 22, 19))
                        rgba = thumb_image.convert("RGBA")
                        background.paste(rgba, mask=rgba.getchannel("A"))
                        thumb_image = background
                    else:
                        thumb_image = thumb_image.convert("RGB")
                    thumb_image.save(thumb_path, "JPEG", quality=86, optimize=True)
                    now = now_iso()
                    asset = ImageAsset(
                        id=asset_id,
                        seq=seq,
                        file=file_name,
                        thumb=thumb_name,
                        title=title_clean,
                        prompt_id=prompt_id if prompt_id in self.prompts else None,
                        categories=_as_categories(categories) if categories is not None else {},
                        tags=split_list(tags),
                        source=source,
                        model=model,
                        width=width,
                        height=height,
                        created=now,
                        updated=now,
                        original_name=original_name,
                        provider_meta=provider_meta or {},
                        style_key=str(style_key or "").strip(),
                        style_revision=style_revision(style_key) if str(style_key or "").strip() else 0,
                    )
                    self._write_image_sidecar(asset)
                    if asset.prompt_id:
                        self._append_image_to_prompt(asset.prompt_id, asset.id)
                    self.reload(force=True)
                    return self.images[asset_id].to_summary(self.videos)
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(f"无法读取图片: {exc}") from exc

    def update_image(self, image_id: str, data: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            self.ensure_fresh()
            image = self.images.get(image_id)
            if not image:
                raise KeyError("影像不存在")
            if "title" in data:
                image.title = str(data["title"]).strip() or image.title
            if "promptId" in data:
                new_prompt_id = str(data["promptId"]).strip() if data["promptId"] else None
                if new_prompt_id and new_prompt_id not in self.prompts:
                    raise ValueError("关联的提示词不存在")
                if image.prompt_id != new_prompt_id:
                    if image.prompt_id and image.prompt_id in self.prompts:
                        self._remove_image_from_prompt(image.prompt_id, image.id)
                    image.prompt_id = new_prompt_id
                    if new_prompt_id:
                        self._append_image_to_prompt(new_prompt_id, image.id)
            if "categories" in data:
                image.categories = _as_categories(data["categories"])
            if "tags" in data:
                image.tags = split_list(data["tags"])
            if "favorite" in data:
                image.favorite = parse_bool(data["favorite"])
            if "styleKey" in data:
                image.style_key = str(data["styleKey"] or "").strip()
                image.style_revision = style_revision(image.style_key) if image.style_key else 0
            image.updated = now_iso()
            self._write_image_sidecar(image)
            self.reload(force=True)
            return self.images[image_id].to_summary(self.videos)

    def delete_image(self, image_id: str) -> None:
        with self.lock:
            self.ensure_fresh()
            image = self.images.get(image_id)
            if not image:
                raise KeyError("影像不存在")
            for video_id in list(image.video_ids):
                video = self.videos.get(video_id)
                if video:
                    self._remove_video_files(video)
            if image.prompt_id and image.prompt_id in self.prompts:
                self._remove_image_from_prompt(image.prompt_id, image.id)
            for path in (
                self.config.images_dir / image.file,
                self.config.thumb_dir / image.thumb,
                self.config.images_dir / f"{Path(image.file).stem}.json",
            ):
                try:
                    if path.exists():
                        path.unlink()
                except OSError:
                    pass
            self.reload(force=True)

    def _write_image_sidecar(self, image: ImageAsset) -> None:
        raw = {
            "id": image.id,
            "seq": image.seq,
            "file": image.file,
            "thumb": image.thumb,
            "title": image.title,
            "promptId": image.prompt_id,
            "categories": image.categories,
            "tags": image.tags,
            "source": image.source,
            "model": image.model,
            "width": image.width,
            "height": image.height,
            "created": image.created,
            "updated": image.updated,
            "favorite": image.favorite,
            "videoIds": image.video_ids,
            "originalName": image.original_name,
            "provider": image.provider_meta,
            "styleKey": image.style_key,
            "styleRevision": image.style_revision,
        }
        atomic_write_json(self.config.images_dir / f"{Path(image.file).stem}.json", raw)

    def _append_image_to_prompt(self, prompt_id: str, image_id: str) -> None:
        prompt = self.prompts.get(prompt_id)
        if not prompt or image_id in prompt.image_ids:
            return
        prompt.image_ids.append(image_id)
        prompt.updated = now_iso()
        atomic_write_text(self.config.prompts_dir / prompt.path, serialize_prompt(prompt))

    def _remove_image_from_prompt(self, prompt_id: str, image_id: str) -> None:
        prompt = self.prompts.get(prompt_id)
        if not prompt or image_id not in prompt.image_ids:
            return
        prompt.image_ids = [iid for iid in prompt.image_ids if iid != image_id]
        prompt.updated = now_iso()
        atomic_write_text(self.config.prompts_dir / prompt.path, serialize_prompt(prompt))

    # ------------------------------------------------------------------
    # video writes
    # ------------------------------------------------------------------
    def _next_video_seq(self) -> int:
        return max((video.seq for video in self.videos.values()), default=0) + 1

    def add_video_bytes(
        self,
        data: bytes,
        *,
        title: str,
        image_id: str | None = None,
        prompt_id: str | None = None,
        character_id: str | None = None,
        reference_image_ids: Iterable[str] | None = None,
        mode: str = "first_frame",
        source: str = "seedance",
        model: str = "",
        duration: int = 5,
        resolution: str = "720p",
        ratio: str = "adaptive",
        has_audio: bool = False,
        task_id: str = "",
    ) -> dict[str, Any]:
        if not data:
            raise ValueError("视频内容为空")
        with self.lock:
            self.reload(force=False)
            seq = self._next_video_seq()
            asset_id = _make_id("v", seq)
            title_clean = str(title or f"片段 {seq:04d}").strip()
            stem = f"{seq:04d}-{safe_slug(title_clean, 'clip', 48)}"
            file_name = f"{stem}.mp4"
            file_path = self.config.videos_dir / file_name
            file_path.write_bytes(data)
            now = now_iso()
            video = VideoAsset(
                id=asset_id,
                seq=seq,
                file=file_name,
                title=title_clean,
                image_id=image_id if image_id in self.images else None,
                prompt_id=prompt_id if prompt_id in self.prompts else None,
                character_id=character_id if character_id in self.characters else None,
                reference_image_ids=[iid for iid in split_list(reference_image_ids) if iid in self.images],
                mode=mode,
                source=source,
                model=model,
                created=now,
                duration=duration,
                resolution=resolution,
                ratio=ratio,
                has_audio=has_audio,
                task_id=task_id,
            )
            self._write_video_sidecar(video)
            if video.image_id:
                image = self.images[video.image_id]
                if video.id not in image.video_ids:
                    image.video_ids.append(video.id)
                    self._write_image_sidecar(image)
            self.reload(force=True)
            return self.videos[asset_id].to_summary()

    def _write_video_sidecar(self, video: VideoAsset) -> None:
        raw = {
            "id": video.id,
            "seq": video.seq,
            "file": video.file,
            "title": video.title,
            "imageId": video.image_id,
            "promptId": video.prompt_id,
            "characterId": video.character_id,
            "referenceImageIds": video.reference_image_ids,
            "mode": video.mode,
            "source": video.source,
            "model": video.model,
            "created": video.created,
            "duration": video.duration,
            "resolution": video.resolution,
            "ratio": video.ratio,
            "hasAudio": video.has_audio,
            "taskId": video.task_id,
        }
        atomic_write_json(self.config.videos_dir / f"{Path(video.file).stem}.json", raw)

    def _remove_video_files(self, video: VideoAsset) -> None:
        for path in (
            self.config.videos_dir / video.file,
            self.config.videos_dir / f"{Path(video.file).stem}.json",
        ):
            try:
                if path.exists():
                    path.unlink()
            except OSError:
                pass

    # ------------------------------------------------------------------
    # tasks
    # ------------------------------------------------------------------
    def task_path(self, task_id: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9_-]", "", task_id)[:80]
        if not safe:
            raise ValueError("无效任务编号")
        return self.config.tasks_dir / f"{safe}.json"

    def save_task(self, task: dict[str, Any]) -> dict[str, Any]:
        task["updated"] = now_iso()
        atomic_write_json(self.task_path(str(task["id"])), task)
        return task

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        path = self.task_path(task_id)
        if not path.exists():
            return None
        raw = read_json(path, None)
        return raw if isinstance(raw, dict) else None

    def list_tasks(self, limit: int = 12) -> list[dict[str, Any]]:
        tasks = []
        for path in self.config.tasks_dir.glob("*.json"):
            raw = read_json(path, None)
            if isinstance(raw, dict):
                tasks.append(raw)
        tasks.sort(key=lambda item: str(item.get("updated") or item.get("created") or ""), reverse=True)
        return tasks[:limit]

    def new_task_id(self) -> str:
        return f"vt_{uuid.uuid4().hex[:12]}"

    # ------------------------------------------------------------------
    # taxonomy writes
    # ------------------------------------------------------------------
    def _save_taxonomy(self) -> None:
        atomic_write_json(self.config.taxonomy_file, self.taxonomy)

    def add_dimension(self, name: str, hint: str = "") -> dict[str, Any]:
        name = str(name).strip()
        if not name:
            raise ValueError("分类维度名称不能为空")
        with self.lock:
            self.reload(force=True)
            if any(dimension["name"] == name for dimension in self.taxonomy["dimensions"]):
                raise ValueError("该分类维度已存在")
            existing_ids = {dimension["id"] for dimension in self.taxonomy["dimensions"]}
            number = 1
            while f"dim{number}" in existing_ids:
                number += 1
            self.taxonomy["dimensions"].append(
                {"id": f"dim{number}", "name": name, "hint": str(hint or "").strip(), "values": []}
            )
            self._save_taxonomy()
            self.reload(force=True)
            return self.taxonomy

    def add_taxonomy_value(self, dimension_ref: str, name: str, aliases: Iterable[str] | None = None) -> dict[str, Any]:
        name = str(name).strip()
        if not name:
            raise ValueError("分类值不能为空")
        with self.lock:
            self.reload(force=True)
            dimension = next(
                (
                    dim
                    for dim in self.taxonomy["dimensions"]
                    if dim["id"] == dimension_ref or dim["name"] == dimension_ref
                ),
                None,
            )
            if not dimension:
                raise KeyError("分类维度不存在")
            if any(value["name"] == name for value in dimension["values"]):
                raise ValueError("该分类值已存在")
            dimension["values"].append({"name": name, "aliases": split_list(aliases)})
            self._save_taxonomy()
            self.reload(force=True)
            return self.taxonomy

    def taxonomy_with_usage(self) -> dict[str, Any]:
        self.ensure_fresh()
        with self.lock:
            prompt_usage: dict[str, dict[str, int]] = {}
            image_usage: dict[str, dict[str, int]] = {}
            for prompt in self.prompts.values():
                for dimension, values in prompt.categories.items():
                    bucket = prompt_usage.setdefault(dimension, {})
                    for value in values:
                        bucket[value] = bucket.get(value, 0) + 1
            for image in self.images.values():
                for dimension, values in image.categories.items():
                    bucket = image_usage.setdefault(dimension, {})
                    for value in values:
                        bucket[value] = bucket.get(value, 0) + 1
            dimensions = []
            for dimension in self.taxonomy["dimensions"]:
                values = []
                for value in dimension["values"]:
                    values.append(
                        {
                            "name": value["name"],
                            "aliases": value.get("aliases", []),
                            "promptCount": prompt_usage.get(dimension["name"], {}).get(value["name"], 0),
                            "imageCount": image_usage.get(dimension["name"], {}).get(value["name"], 0),
                        }
                    )
                dimensions.append({**dimension, "values": values})
            return {"version": self.taxonomy.get("version", 1), "dimensions": dimensions}

    # ------------------------------------------------------------------
    # media access
    # ------------------------------------------------------------------
    def media_path(self, kind: str, filename: str) -> Path | None:
        roots = {
            "images": self.config.images_dir,
            "thumbs": self.config.thumb_dir,
            "videos": self.config.videos_dir,
            "episodes": self.config.episodes_dir,
            "poses": self.config.poses_library_dir,
        }
        root = roots.get(kind)
        if not root:
            return None
        candidate = (root / filename).resolve()
        if not ensure_inside(root, candidate) or not candidate.is_file():
            return None
        return candidate

    def image_data_url(self, image_id: str) -> str:
        image = self.get_image(image_id)
        if not image:
            raise KeyError("影像不存在")
        path = self.config.images_dir / image.file
        mime = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        return f"data:{mime};base64,{encoded}"

    def image_bytes(self, image_id: str) -> bytes:
        image = self.get_image(image_id)
        if not image:
            raise KeyError("影像不存在")
        return (self.config.images_dir / image.file).read_bytes()

    def stats(self) -> dict[str, Any]:
        self.ensure_fresh()
        with self.lock:
            pending_tasks = 0
            for task in self.list_tasks(limit=1000):
                if task.get("status") in {"queued", "running", "pending"}:
                    pending_tasks += 1
            return {
                "prompts": len(self.prompts),
                "characters": len(self.characters),
                "images": len(self.images),
                "videos": len(self.videos),
                "dimensions": len(self.taxonomy.get("dimensions", [])),
                "categories": sum(len(dim.get("values", [])) for dim in self.taxonomy.get("dimensions", [])),
                "tasksPending": pending_tasks,
                "errors": self.errors[:8],
                "vaultPath": str(self.config.vault_dir),
            }

    def copy_static_asset(self, name: str) -> Path | None:
        candidate = (self.config.web_root / "assets" / name).resolve()
        if not ensure_inside(self.config.web_root / "assets", candidate) or not candidate.is_file():
            return None
        return candidate

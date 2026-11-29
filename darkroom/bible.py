"""P1 Character Bible: multi-view / expression / outfit reference sets.

The Bible is a small JSON record per character that points at existing image
assets.  It never stores pixels itself; images stay in ``vault/images`` and are
already linked to the character card.  This keeps the old pipeline intact
while giving future shot generation a stable reference group instead of one
face image.
"""

from __future__ import annotations

import json
import re
import shutil
import threading
import zipfile
from pathlib import Path
from typing import Any

from .config import Config
from .looks import look_text
from .store import Character, Library
from .styles import DEFAULT_STYLE_KEY, resolve_style, style_character
from .utils import atomic_write_json, now_iso, read_json, safe_slug

VIEW_SLOTS = [
    {"role": "front", "label": "正面"},
    {"role": "side", "label": "侧面"},
    {"role": "three_quarter", "label": "四分之三"},
    {"role": "back", "label": "背面"},
]

EXPRESSION_SLOTS = [
    {"role": "calm", "label": "平静"},
    {"role": "smile", "label": "微笑"},
    {"role": "angry", "label": "生气"},
    {"role": "sad", "label": "难过"},
    {"role": "surprised", "label": "惊讶"},
]

OUTFIT_SLOTS = [
    {"role": "default", "label": "固定服装"},
    {"role": "alternate", "label": "备用服装"},
]


class CharacterBibleService:
    def __init__(self, config: Config, library: Library) -> None:
        self.config = config
        self.library = library
        self.dir = Path(config.vault_dir) / "bibles"
        self.exports = Path(config.vault_dir) / "exports" / "lora"
        self.lock = threading.RLock()
        self.dir.mkdir(parents=True, exist_ok=True)
        self.exports.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # storage
    # ------------------------------------------------------------------
    def _path(self, character_id: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9_-]", "", character_id)[:60]
        if not safe:
            raise ValueError("无效的人物卡编号")
        return self.dir / f"{safe}.json"

    def _read(self, character_id: str) -> dict[str, Any] | None:
        raw = read_json(self._path(character_id), None)
        return raw if isinstance(raw, dict) else None

    def _write(self, data: dict[str, Any]) -> None:
        data["updated"] = now_iso()
        atomic_write_json(self._path(str(data["characterId"])), data)

    def ensure(self, character: Character) -> dict[str, Any]:
        with self.lock:
            data = self._read(character.id)
            if data:
                data.setdefault("items", [])
                data.setdefault("referenceIds", [])
                data.setdefault("canonicalImageId", character.base_image_id or "")
                return data
            canonical = character.base_image_id or (character.image_ids[0] if character.image_ids else "")
            data = {
                "schemaVersion": 1,
                "characterId": character.id,
                "characterName": character.name,
                "styleKey": character.style_key or "",
                "canonicalImageId": canonical,
                "referenceIds": [canonical] if canonical else [],
                "items": [],
                "created": now_iso(),
                "updated": now_iso(),
            }
            self._write(data)
            return data

    # ------------------------------------------------------------------
    # item lookup
    # ------------------------------------------------------------------
    @staticmethod
    def _latest(data: dict[str, Any], kind: str, role: str) -> dict[str, Any] | None:
        matches = [
            item for item in data.get("items", [])
            if item.get("kind") == kind and item.get("role") == role
        ]
        return matches[-1] if matches else None

    def _reference_ids(self, data: dict[str, Any], character: Character) -> list[str]:
        valid = set(character.image_ids)
        result: list[str] = []
        canonical = str(data.get("canonicalImageId") or "")
        if canonical and canonical in valid:
            result.append(canonical)
        for slot in VIEW_SLOTS:
            item = self._latest(data, "view", slot["role"])
            image_id = str(item.get("imageId") or "") if item else ""
            if image_id and image_id in valid and image_id not in result:
                result.append(image_id)
        for image_id in data.get("referenceIds") or []:
            if image_id in valid and image_id not in result:
                result.append(image_id)
        return result[:4]

    def summary(self, character: Character) -> dict[str, Any]:
        data = self.ensure(character)
        items = []
        for item in data.get("items", []):
            image = self.library.get_image(str(item.get("imageId") or ""))
            if not image:
                continue
            items.append(
                {
                    **item,
                    "imageUrl": f"/media/images/{image.file}",
                    "thumbUrl": f"/media/thumbs/{image.thumb}",
                }
            )
        counts: dict[str, int] = {}
        for item in items:
            counts[item.get("kind", "other")] = counts.get(item.get("kind", "other"), 0) + 1
        canonical = data.get("canonicalImageId") or ""
        canonical_image = self.library.get_image(canonical) if canonical else None
        return {
            "characterId": character.id,
            "characterName": character.name,
            "styleKey": data.get("styleKey") or character.style_key or "",
            "canonicalImageId": canonical,
            "canonicalImageUrl": f"/media/images/{canonical_image.file}" if canonical_image else None,
            "canonicalThumbUrl": f"/media/thumbs/{canonical_image.thumb}" if canonical_image else None,
            "counts": counts,
            "items": items,
            "referenceIds": self._reference_ids(data, character),
            "referenceCount": len(self._reference_ids(data, character)),
            "ready": bool(canonical) and counts.get("view", 0) >= 3,
            "viewSlots": VIEW_SLOTS,
            "expressionSlots": EXPRESSION_SLOTS,
            "outfitSlots": OUTFIT_SLOTS,
            "created": data.get("created"),
            "updated": data.get("updated"),
        }

    # ------------------------------------------------------------------
    # writes
    # ------------------------------------------------------------------
    def add_item(
        self,
        character: Character,
        *,
        kind: str,
        label: str,
        role: str,
        image_id: str,
        prompt: str = "",
        license: str = "own",
    ) -> dict[str, Any]:
        image = self.library.get_image(image_id)
        if not image:
            raise KeyError("生成图不存在")
        with self.lock:
            data = self.ensure(character)
            item = {
                "id": f"{kind}-{role}-{now_iso()}",
                "kind": kind,
                "label": label,
                "role": role,
                "imageId": image_id,
                "prompt": prompt[:4000],
                "license": license,
                "status": "approved",
                "created": now_iso(),
            }
            data.setdefault("items", []).append(item)
            if image_id not in character.image_ids:
                # Normally ImageGenerationService already linked it; this is a
                # defensive fallback for manually imported images.
                self.library.update_character(character.id, {"imageIds": [*character.image_ids, image_id]})
            if kind == "view" and role == "front" and not data.get("canonicalImageId"):
                data["canonicalImageId"] = image_id
                self.library.update_character(character.id, {"baseImageId": image_id})
            character = self.library.get_character(character.id) or character
            data["referenceIds"] = self._reference_ids(data, character)
            self._write(data)
            return data

    def set_canonical(self, character: Character, image_id: str) -> dict[str, Any]:
        image = self.library.get_image(image_id)
        if not image or image_id not in character.image_ids:
            raise ValueError("这张图不属于该人物卡")
        with self.lock:
            data = self.ensure(character)
            data["canonicalImageId"] = image_id
            self.library.update_character(
                character.id,
                {"baseImageId": image_id, "styleKey": image.style_key or character.style_key},
            )
            character = self.library.get_character(character.id) or character
            data["referenceIds"] = self._reference_ids(data, character)
            self._write(data)
            return data

    def reference_ids(self, character: Character) -> list[str]:
        return self.summary(character).get("referenceIds", [])

    # ------------------------------------------------------------------
    # export
    # ------------------------------------------------------------------
    def export_lora(self, character: Character) -> dict[str, Any]:
        data = self.ensure(character)
        items = []
        seen: set[str] = set()
        for item in data.get("items", []):
            image_id = str(item.get("imageId") or "")
            if not image_id or image_id in seen:
                continue
            image = self.library.get_image(image_id)
            if not image:
                continue
            seen.add(image_id)
            items.append((item, image))
        if not items:
            canonical = str(data.get("canonicalImageId") or "")
            image = self.library.get_image(canonical) if canonical else None
            if image:
                items.append(({"kind": "view", "label": "主参考", "role": "front"}, image))
        canonical_id = str(data.get("canonicalImageId") or "")
        if canonical_id and canonical_id not in seen:
            canonical_image = self.library.get_image(canonical_id)
            if canonical_image:
                items.insert(0, ({"kind": "canonical", "label": "主参考", "role": "front"}, canonical_image))
        if not items:
            raise ValueError("Bible 里还没有可导出的图片")

        target = self.exports / character.id
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        target.mkdir(parents=True, exist_ok=True)
        trigger = f"{safe_slug(character.id, 'char', 24)}_char"
        trigger = re.sub(r"[^A-Za-z0-9_]+", "_", trigger).strip("_") or "char"
        records = []
        look = look_text(character)
        style = resolve_style(character.style_key or DEFAULT_STYLE_KEY)["label"]
        for index, (item, image) in enumerate(items, start=1):
            suffix = image.file[image.file.rfind("."):] if "." in image.file else ".jpg"
            file_name = f"{index:04d}-{item.get('kind', 'image')}-{item.get('role', 'main')}{suffix}"
            source = self.config.images_dir / image.file
            if not source.exists():
                continue
            shutil.copy2(source, target / file_name)
            caption = "，".join(
                part for part in (
                    trigger,
                    character.name,
                    "、".join(character.people or []),
                    look,
                    f"{item.get('kind')}：{item.get('label')}",
                    f"风格：{style}",
                ) if part
            )
            records.append(
                {
                    "file_name": file_name,
                    "text": caption,
                    "trigger": trigger,
                    "characterId": character.id,
                    "kind": item.get("kind"),
                    "label": item.get("label"),
                    "license": item.get("license") or "own",
                }
            )
        if not records:
            raise ValueError("Bible 图片文件不存在")
        with (target / "metadata.jsonl").open("w", encoding="utf-8", newline="\n") as handle:
            for record in records:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        atomic_write_json(
            target / "manifest.json",
            {
                "schemaVersion": 1,
                "characterId": character.id,
                "characterName": character.name,
                "trigger": trigger,
                "styleKey": character.style_key,
                "count": len(records),
                "created": now_iso(),
                "items": records,
            },
        )
        (target / "README.md").write_text(
            "# LoRA 数据集\n\n"
            f"- 角色：{character.name}（{character.id}）\n"
            f"- 触发词：`{trigger}`\n"
            f"- 画风：{style}\n"
            f"- 图片：{len(records)} 张\n\n"
            "## 文件\n\n"
            "- `metadata.jsonl`：每行一张图，含触发词、角色描述、视图/表情标签。\n"
            "- `manifest.json`：机器可读清单。\n\n"
            "## 许可\n\n"
            "导出者必须确认这些图片的版权与授权。只导出自有、已授权或明确允许训练的数据；"
            "不要把他人作品或未获授权的剧照用于训练/发布。\n",
            encoding="utf-8",
        )
        (target / "LICENSE.txt").write_text(
            "训练数据许可由导出者负责确认。\n"
            "仅允许自有、已授权或明确允许训练/发布的图片。\n",
            encoding="utf-8",
        )
        zip_path = self.exports / f"{character.id}-lora.zip"
        if zip_path.exists():
            zip_path.unlink()
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(target.rglob("*")):
                if path.is_file():
                    archive.write(path, path.relative_to(target))
        return {
            "characterId": character.id,
            "characterName": character.name,
            "trigger": trigger,
            "count": len(records),
            "folder": str(target),
            "zip": str(zip_path),
            "metadata": str(target / "metadata.jsonl"),
        }

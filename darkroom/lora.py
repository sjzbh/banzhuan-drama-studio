"""LoRA 登记、数据集与训练编排。

设计取向（和 docs/P1_BIBLE.md 的老说法相反）：
- **不再只导出、不训练**。工作台负责把一个人物卡做成可直接开训的数据集，
  写 kohya 能吃的 train.toml / train.cmd，并在装了训练器时一键起任务。
- **训练器是可插拔的外部命令**，不在这里硬编码训练循环。本机没装就明确
  告诉用户「先去备数据集」，而不是假装能训。
- **人物卡是主界面**：绑定 LoRA 只改卡片的身份来源，卡面仍然是一张角色图。

安全边界：只读写 vault 里的东西；导入文件时校验扩展名并复制，不移动原件。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import struct
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from .config import Config
from .store import Character, Library
from .utils import (
    atomic_write_json,
    atomic_write_text,
    clip_text,
    ensure_inside,
    human_size,
    now_iso,
    read_json,
    safe_slug,
)

# ----------------------------------------------------------------------
# 常量
# ----------------------------------------------------------------------

SCHEMA_VERSION = 1
MAX_HEADER_BYTES = 32 * 1024 * 1024

# safetensors 里 ss_base_model_version 的取值 → 人话
BASE_MODEL_LABELS = {
    "sdxl_base_v1-0": "SDXL",
    "sdxl_base_v0-9": "SDXL",
    "sdxl_refiner": "SDXL",
    "sd_v1": "SD 1.5",
    "sd_v2": "SD 2.x",
    "sd3": "SD 3",
    "flux1": "Flux.1",
    "flux2": "Flux.2",
    "lumina": "Lumina",
    "hunyuan": "混元",
    "qwen_image": "Qwen-Image",
    "wan": "Wan",
}

# 训练视图词：只写「这一张跟别的不一样」的地方。
ROLE_WORDS = {
    "front": "front view",
    "back": "back view",
    "left": "left profile",
    "right": "right profile",
    "side": "side view",
    "three_quarter": "three-quarter view",
    "threequarter": "three-quarter view",
    "3q": "three-quarter view",
    "closeup": "close-up portrait",
    "full": "full body",
}

KIND_WORDS = {
    "canonical": "character reference",
    "reference": "reference photo",
    "view": "turnaround view",
    "expression": "expression study",
    "outfit": "costume look",
    "prop": "prop study",
}

# 本机上可能存在的 kohya / sd-scripts 安装位置
TRAINER_CANDIDATES = [
    Path(r"G:\kohya_ss"),
    Path(r"D:\kohya_ss"),
    Path(r"G:\sd-scripts"),
    Path(r"D:\sd-scripts"),
    Path.home() / "kohya_ss",
    Path.home() / "sd-scripts",
    Path(r"G:\harness\sd-scripts"),
]

TRAIN_SCRIPT_NAMES = ("sdxl_train_network.py", "train_network.py", "sd3_train_network.py")

# 本机 ComfyUI 的 loras 目录（拷进去才能在 ComfyUI 里选到）
COMFY_LORA_CANDIDATES = [
    Path(r"G:\ComfyUI\ComfyUI\models\loras"),
    Path(r"G:\comfyui\ComfyUI\models\loras"),
]


def _fwd(path: Path | str) -> str:
    """TOML / 命令行里用的路径，统一正斜杠，省得反斜杠转义。"""
    return str(path).replace("\\", "/")


def _read_safetensors_meta(path: Path) -> dict[str, Any]:
    """只读 safetensors 头，不加载权重。

    格式：[8 字节 little-endian 头长度][头 JSON][张量数据]。头里如果有
    ``__metadata__``，训练器会把基底模型、触发词、网络维度都写在那儿。
    """
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            head = handle.read(8)
            if len(head) < 8:
                return {}
            (length,) = struct.unpack("<Q", head)
            if length <= 0 or length > MAX_HEADER_BYTES or length > size:
                return {}
            raw = handle.read(length)
    except OSError:
        return {}
    try:
        header = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return {}
    if not isinstance(header, dict):
        return {}
    meta = header.get("__metadata__")
    if not isinstance(meta, dict):
        return {}
    return {
        str(key): value
        for key, value in meta.items()
        if isinstance(value, (str, int, float))
    }


def _base_label(raw: str) -> str:
    value = str(raw or "").strip().lower()
    if not value:
        return ""
    if value in BASE_MODEL_LABELS:
        return BASE_MODEL_LABELS[value]
    for key, label in BASE_MODEL_LABELS.items():
        if value.startswith(key):
            return label
    return str(raw).strip()[:40]


def _trigger_from_meta(meta: dict[str, Any], fallback: str) -> str:
    """从 ss_tag_frequency 里挑最高频的标签当触发词。"""
    raw = meta.get("ss_tag_frequency")
    if isinstance(raw, str) and raw.strip():
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        if isinstance(data, dict):
            counts: dict[str, int] = {}
            for bucket in data.values():
                if not isinstance(bucket, dict):
                    continue
                for tag, count in bucket.items():
                    try:
                        counts[str(tag).strip()] = counts.get(str(tag).strip(), 0) + int(count)
                    except (TypeError, ValueError):
                        continue
            if counts:
                # kohya 会把触发词和常见描述词一起记；取最高频且短的那个。
                ranked = sorted(counts.items(), key=lambda item: (-item[1], len(item[0])))
                for tag, _count in ranked[:8]:
                    if tag and len(tag) <= 40 and not tag.isdigit():
                        return tag
    name = str(meta.get("ss_output_name") or "").strip()
    return safe_slug(name or fallback, "lora", 32)


def _clean_trigger(value: str) -> str:
    text = str(value or "").strip()
    text = re.sub(r"[\s,，、;；]+", "_", text)
    text = re.sub(r"[^0-9A-Za-z_\-\u4e00-\u9fff]+", "", text)
    return text[:48].strip("_-") or ""


class LoraService:
    def __init__(self, config: Config, library: Library, bibles: Any = None) -> None:
        self.config = config
        self.library = library
        self.bibles = bibles
        self._lock = threading.RLock()
        self._procs: dict[str, subprocess.Popen] = {}
        self.loras_dir = config.loras_dir
        self.datasets_dir = config.lora_datasets_dir
        self.index_file = self.loras_dir / "loras.json"
        self.jobs_file = self.loras_dir / "jobs.json"
        self.logs_dir = self.loras_dir / "logs"
        for path in (self.loras_dir, self.datasets_dir, self.logs_dir):
            path.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # 索引
    # ------------------------------------------------------------------
    def _load(self) -> dict[str, Any]:
        raw = read_json(self.index_file, None)
        if not isinstance(raw, dict):
            raw = {}
        items = raw.get("items")
        if not isinstance(items, list):
            items = []
        clean = []
        for item in items:
            if isinstance(item, dict) and str(item.get("id") or "").strip():
                clean.append(item)
        return {"schemaVersion": SCHEMA_VERSION, "items": clean, "updated": raw.get("updated") or ""}

    def _save(self, data: dict[str, Any]) -> None:
        data["schemaVersion"] = SCHEMA_VERSION
        data["updated"] = now_iso()
        atomic_write_json(self.index_file, data)

    def _next_seq(self, items: list[dict[str, Any]]) -> int:
        return max((int(item.get("seq") or 0) for item in items), default=0) + 1

    # ------------------------------------------------------------------
    # 登记
    # ------------------------------------------------------------------
    def _record_for(self, path: Path, seq: int, *, character_id: str = "", name: str = "") -> dict[str, Any]:
        meta = _read_safetensors_meta(path)
        rel = path.relative_to(self.loras_dir).as_posix()
        base_raw = str(meta.get("ss_base_model_version") or "").strip()
        trigger = _trigger_from_meta(meta, Path(path).stem)
        size = path.stat().st_size if path.exists() else 0
        label = (name or str(meta.get("ss_output_name") or "")).strip() or Path(path).stem
        weight = ""
        for key in ("ss_network_dim", "ss_network_dimension", "network_dim"):
            value = str(meta.get(key) or "").strip()
            if value:
                weight = value
                break
        return {
            "id": f"lora-{seq:04d}",
            "seq": seq,
            "name": clip_text(label, 60) or f"LoRA {seq:04d}",
            "file": rel,
            "trigger": _clean_trigger(trigger) or f"char{seq:04d}",
            "baseModel": _base_label(base_raw),
            "baseRaw": base_raw,
            "networkDim": weight,
            "sizeBytes": size,
            "sizeLabel": human_size(size),
            "strength": 0.8,
            "characterId": character_id,
            "tags": [],
            "note": "",
            "source": "scan",
            "created": now_iso(),
            "updated": now_iso(),
        }

    def scan(self) -> dict[str, Any]:
        """目录里出现新的 .safetensors 就登记；找不到文件的记录标成 missing。"""
        with self._lock:
            data = self._load()
            items = data["items"]
            known = {str(item.get("file") or "") for item in items}
            added: list[dict[str, Any]] = []
            for path in sorted(self.loras_dir.rglob("*.safetensors")):
                if not path.is_file():
                    continue
                rel = path.relative_to(self.loras_dir).as_posix()
                if rel in known:
                    continue
                seq = self._next_seq(items + added)
                record = self._record_for(path, seq)
                added.append(record)
                known.add(rel)
            if added:
                items.extend(added)
                self._save(data)
            return {"added": len(added), "items": self._public_list(items)}

    def _public_list(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for item in items:
            record = dict(item)
            path = self.loras_dir / str(item.get("file") or "")
            record["exists"] = bool(item.get("file")) and path.exists()
            record["path"] = str(path)
            out.append(record)
        return sorted(out, key=lambda entry: int(entry.get("seq") or 0))

    def list(self) -> dict[str, Any]:
        with self._lock:
            data = self._load()
            items = self._public_list(data["items"])
        stats = {
            "total": len(items),
            "bound": sum(
                1
                for character in getattr(self.library, "characters", {}).values()
                if getattr(character, "lora_id", "")
            ),
            "missing": sum(1 for item in items if not item["exists"]),
            "sizeBytes": sum(int(item.get("sizeBytes") or 0) for item in items),
        }
        return {
            "items": items,
            "stats": stats,
            "dir": str(self.loras_dir),
            "comfyDir": self.comfy_dir(),
        }

    def get(self, lora_id: str) -> dict[str, Any] | None:
        if not lora_id:
            return None
        with self._lock:
            data = self._load()
            for item in data["items"]:
                if str(item.get("id")) == str(lora_id):
                    enriched = dict(item)
                    path = self.loras_dir / str(item.get("file") or "")
                    enriched["exists"] = path.exists()
                    enriched["path"] = str(path)
                    return enriched
        return None

    def import_file(
        self,
        source: str | Path,
        *,
        name: str = "",
        character_id: str = "",
        trigger: str = "",
    ) -> dict[str, Any]:
        src = Path(source).expanduser()
        if not src.is_file():
            raise ValueError("找不到这个文件")
        if src.suffix.lower() != ".safetensors":
            raise ValueError("只收 .safetensors 格式的 LoRA")
        with self._lock:
            data = self._load()
            items = data["items"]
            seq = self._next_seq(items)
            file_name = f"{seq:04d}-{safe_slug(name or src.stem, 'lora', 40)}.safetensors"
            target = self.loras_dir / file_name
            try:
                shutil.copy2(src, target)
            except OSError as exc:
                raise ValueError(f"复制失败：{exc}") from exc
            record = self._record_for(target, seq, character_id=character_id, name=name)
            record["source"] = "import"
            if trigger:
                record["trigger"] = _clean_trigger(trigger) or record["trigger"]
            items.append(record)
            self._save(data)
            return dict(record)

    def update(self, lora_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            data = self._load()
            for index, item in enumerate(data["items"]):
                if str(item.get("id")) != str(lora_id):
                    continue
                updated = dict(item)
                for key, value in patch.items():
                    if key in {"id", "seq", "file", "created", "sizeBytes"}:
                        continue
                    if key == "strength":
                        try:
                            updated["strength"] = round(min(1.5, max(0.2, float(value))), 2)
                        except (TypeError, ValueError):
                            continue
                    elif key == "trigger":
                        cleaned = _clean_trigger(str(value))
                        if cleaned:
                            updated["trigger"] = cleaned
                    elif key == "tags":
                        if isinstance(value, list):
                            updated["tags"] = [str(entry).strip()[:24] for entry in value if str(entry).strip()][:12]
                    elif key in {"name", "note", "characterId", "baseModel"}:
                        updated[key] = clip_text(str(value or ""), 200).strip()
                updated["updated"] = now_iso()
                data["items"][index] = updated
                self._save(data)
                return updated
        raise KeyError("LoRA 不存在")

    def delete(self, lora_id: str, *, remove_file: bool = False) -> None:
        with self._lock:
            data = self._load()
            keep = []
            removed: dict[str, Any] | None = None
            for item in data["items"]:
                if str(item.get("id")) == str(lora_id):
                    removed = item
                else:
                    keep.append(item)
            if not removed:
                raise KeyError("LoRA 不存在")
            data["items"] = keep
            self._save(data)
        if remove_file:
            path = self.loras_dir / str(removed.get("file") or "")
            if ensure_inside(self.loras_dir, path) and path.exists():
                try:
                    path.unlink()
                except OSError:
                    pass

    # ------------------------------------------------------------------
    # 绑定
    # ------------------------------------------------------------------
    def public_record(self, lora_id: str, strength: float = 0.8) -> dict[str, Any] | None:
        lora_id = str(lora_id or "").strip()
        if not lora_id:
            return None
        record = self.get(lora_id)
        if not record:
            return {
                "id": lora_id,
                "missing": True,
                "name": "找不到这个 LoRA",
                "trigger": "",
                "strength": strength,
            }
        record = dict(record)
        record["missing"] = False
        record["strength"] = strength
        return record

    def resolve(self, character: Character) -> dict[str, Any] | None:
        return self.public_record(
            str(getattr(character, "lora_id", "") or ""),
            float(getattr(character, "lora_strength", 0.8) or 0.8),
        )

    def bind(self, character_id: str, lora_id: str, strength: float | None = None) -> dict[str, Any]:
        character = self.library.get_character(character_id)
        if not character:
            raise KeyError("人物卡不存在")
        record = self.get(lora_id)
        if not record:
            raise ValueError("LoRA 不存在，先导入或扫描")
        if not record.get("exists"):
            raise ValueError("LoRA 文件不在数据目录里")
        value = record.get("strength", 0.8) if strength is None else strength
        try:
            number = round(min(1.5, max(0.2, float(value))), 2)
        except (TypeError, ValueError):
            number = 0.8
        self.library.update_character(character_id, {"loraId": lora_id, "loraStrength": number})
        self.update(lora_id, {"characterId": character_id})
        return {"characterId": character_id, "lora": self.resolve(self.library.get_character(character_id))}

    def unbind(self, character_id: str) -> dict[str, Any]:
        character = self.library.get_character(character_id)
        if not character:
            raise KeyError("人物卡不存在")
        self.library.update_character(character_id, {"loraId": "", "loraStrength": 0.8})
        return {"characterId": character_id, "lora": None}

    # ------------------------------------------------------------------
    # 数据集
    # ------------------------------------------------------------------
    def _collect_images(
        self, character: Character, only: list[str] | None = None
    ) -> list[tuple[dict[str, Any], Any]]:
        """人物卡参考图 + Bible 条目，去重后按优先级排序。

        ``only`` 给了就只留这些 imageId——LoRA 数据集不该无条件收下卡片上
        所有图，几十张候选里挑出来的那十几张才是训练集。
        """
        rows: list[tuple[dict[str, Any], Any]] = []
        seen: set[str] = set()
        if self.bibles is not None:
            try:
                data = self.bibles.ensure(character)
                items = data.get("items") or []
            except Exception:
                items = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                image_id = str(item.get("imageId") or "").strip()
                if not image_id or image_id in seen:
                    continue
                image = self.library.get_image(image_id)
                if not image:
                    continue
                seen.add(image_id)
                rows.append((dict(item), image))
        for image_id in character.image_ids:
            if image_id in seen:
                continue
            image = self.library.get_image(image_id)
            if not image:
                continue
            seen.add(image_id)
            rows.append(({"kind": "reference", "label": "参考图", "role": ""}, image))
        if only:
            allowed = {str(item) for item in only if str(item).strip()}
            rows = [row for row in rows if row[1].id in allowed]
        return rows

    def _caption(self, trigger: str, row: dict[str, Any], character: Character, with_style: bool) -> str:
        """只写「会变化」的部分。

        名字、脸、身材、发型——这些正是要固化进权重的东西，写进打标会让模型
        以为它们是被文字喊出来的，换个描述就崩。
        """
        parts = [trigger]
        kind = str(row.get("kind") or "").strip()
        word = KIND_WORDS.get(kind)
        if word:
            parts.append(word)
        role = str(row.get("role") or "").strip().lower()
        role_word = ROLE_WORDS.get(role)
        if role_word:
            parts.append(role_word)
        label = str(row.get("label") or "").strip()
        if label and label not in {"主参考", "参考图"} and label not in parts:
            parts.append(label)
        if with_style:
            from .styles import resolve_style, DEFAULT_STYLE_KEY

            label_style = resolve_style(character.style_key or DEFAULT_STYLE_KEY)["label"]
            if label_style:
                parts.append(f"style: {label_style}")
        return "，".join(dict.fromkeys(part for part in parts if part))

    def dataset(self, character_id: str, options: dict[str, Any] | None = None) -> dict[str, Any]:
        character = self.library.get_character(character_id)
        if not character:
            raise KeyError("人物卡不存在")
        options = options or {}
        with_style = bool(options.get("withStyle"))
        chosen = [str(item).strip() for item in (options.get("imageIds") or []) if str(item).strip()]
        rows = self._collect_images(character, only=chosen or None)
        if not rows:
            raise ValueError(
                "没有选中的图。先给这张人物卡生成或上传参考图，再在挑图里勾几张。"
                if chosen
                else "这张人物卡还没有参考图，先给它出几张定妆图"
            )

        trigger = _clean_trigger(str(options.get("trigger") or "")) or f"char{character.seq:04d}"
        target = self.datasets_dir / character.id
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        images_dir = target / "images"
        images_dir.mkdir(parents=True, exist_ok=True)

        records: list[dict[str, Any]] = []
        used: set[str] = set()
        for index, (row, image) in enumerate(rows, start=1):
            source = self.config.images_dir / image.file
            if not source.exists():
                continue
            suffix = source.suffix.lower() if source.suffix else ".png"
            file_name = f"{index:03d}{suffix}"
            try:
                shutil.copy2(source, images_dir / file_name)
            except OSError:
                continue
            caption = self._caption(trigger, row, character, with_style)
            atomic_write_text(images_dir / f"{index:03d}.txt", caption)
            records.append(
                {
                    "file_name": f"images/{file_name}",
                    "text": caption,
                    "imageId": image.id,
                    "kind": row.get("kind") or "",
                    "role": row.get("role") or "",
                    "label": row.get("label") or "",
                }
            )
            used.add(image.id)
        if not records:
            raise ValueError("参考图文件都不在数据目录里，没法生成数据集")

        with (target / "metadata.jsonl").open("w", encoding="utf-8", newline="\n") as handle:
            for record in records:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")

        settings = self.config.load_settings()
        base_model = str(settings.get("lora_base_model") or "").strip()
        repeats = max(1, min(20, round(600 / max(1, len(records)))))
        out_name = f"{character.id}-{safe_slug(character.name, 'char', 20)}"

        manifest = {
            "schemaVersion": SCHEMA_VERSION,
            "characterId": character.id,
            "characterName": character.name,
            "trigger": trigger,
            "styleKey": character.style_key,
            "withStyle": with_style,
            "count": len(records),
            "repeats": repeats,
            "created": now_iso(),
            "images": records,
        }
        atomic_write_json(target / "manifest.json", manifest)

        toml = self._train_toml(
            character=character,
            dataset_dir=images_dir,
            output_dir=target / "out",
            output_name=out_name,
            repeats=repeats,
            base_model=base_model,
        )
        atomic_write_text(target / "train.toml", toml)
        atomic_write_text(target / "train.cmd", self._train_cmd(target, out_name))
        atomic_write_text(target / "train.sh", self._train_sh(target, out_name))
        atomic_write_text(target / "README.md", self._dataset_readme(character, trigger, len(records)))

        return {
            "characterId": character.id,
            "trigger": trigger,
            "count": len(records),
            "repeats": repeats,
            "folder": str(target),
            "files": ["metadata.jsonl", "manifest.json", "train.toml", "train.cmd", "README.md"],
            "warnings": self._dataset_warnings(records),
        }

    def _dataset_warnings(self, records: list[dict[str, Any]]) -> list[str]:
        """数据集够不够训，直说。比事后调试训练曲线便宜。"""
        warnings: list[str] = []
        count = len(records)
        if count < 6:
            warnings.append(
                f"只有 {count} 张图，LoRA 几乎一定会过拟合。先用「角色 Bible」补三视图和表情，凑到 15 张以上。"
            )
        elif count < 15:
            warnings.append(f"{count} 张能试，但最好补到 15 张以上：角度和表情越散，身份越稳。")
        texts = [str(record.get("text") or "") for record in records]
        if len(set(texts)) == 1 and count > 1:
            warnings.append(
                "所有图的打标完全一样，模型分不出角度差异。补几张侧脸、四分之三侧身、不同表情。"
            )
        kinds = {str(record.get("kind") or "") for record in records}
        if kinds <= {"reference", ""}:
            warnings.append("全是普通参考图，没有三视图/表情。可以训，但泛化会差一些。")
        return warnings

    def _train_toml(
        self,
        *,
        character: Character,
        dataset_dir: Path,
        output_dir: Path,
        output_name: str,
        repeats: int,
        base_model: str,
    ) -> str:
        model = base_model or _fwd(Path(r"G:\ComfyUI\ComfyUI\models\checkpoints\sd_xl_base_1.0.safetensors"))
        return "\n".join(
            [
                "# kohya_ss / sd-scripts 训练配置（SDXL LoRA）",
                "# 由板砖漫剧工坊生成。改完直接用 sd-scripts 跑：",
                "#   accelerate launch --num_cpu_threads_per_process 8 sdxl_train_network.py --config_file train.toml",
                "",
                "[general]",
                f'pretrained_model_name_or_path = "{model}"',
                f'output_dir = "{_fwd(output_dir)}"',
                f'output_name = "{output_name}"',
                "save_model_as = \"safetensors\"",
                "logging_dir = \"logs\"",
                "seed = 42",
                "",
                "[dataset]",
                f'resolution = "1024,1024"',
                "batch_size = 1",
                "enable_bucket = true",
                "min_bucket_reso = 768",
                "max_bucket_reso = 1280",
                "bucket_no_upscale = false",
                "caption_extension = \".txt\"",
                "",
                "[[datasets]]",
                "",
                "[[datasets.subsets]]",
                f'image_dir = "{_fwd(dataset_dir)}"',
                f"num_repeats = {repeats}",
                "",
                "[network]",
                'type = "lora"',
                "network_dim = 32",
                "network_alpha = 16",
                "",
                "[optimizer]",
                'optimizer_type = "AdamW8bit"',
                "learning_rate = 1e-4",
                "text_encoder_lr = 5e-5",
                "unet_lr = 1e-4",
                "lr_scheduler = \"cosine\"",
                "",
                "[saving]",
                "save_every_n_epochs = 2",
                "max_train_epochs = 12",
                "",
                "[output]",
                "",
            ]
        ) + "\n"

    def _train_cmd(self, target: Path, output_name: str) -> str:
        trainer = str(self.config.load_settings().get("lora_trainer") or "").strip()
        if trainer:
            command = (
                trainer.replace("{dataset}", _fwd(target / "images"))
                .replace("{output}", _fwd(target / "out"))
                .replace("{config}", _fwd(target / "train.toml"))
                .replace("{name}", output_name)
            )
            return "\n".join(["@echo off", "chcp 65001 >nul", f"cd /d \"{_fwd(target)}\"", command, "pause", ""])
        return "\n".join(
            [
                "@echo off",
                "chcp 65001 >nul",
                "rem 本机还没配置训练器。装好 kohya_ss / sd-scripts 后，",
                "rem 在「工作台 → LoRA 设置」里填一行命令，这里就会自动带上。",
                "",
                "cd /d \"%~dp0\"",
                "accelerate launch --num_cpu_threads_per_process 8 sdxl_train_network.py --config_file train.toml",
                "pause",
                "",
            ]
        )

    def _train_sh(self, target: Path, output_name: str) -> str:
        return "\n".join(
            [
                "#!/usr/bin/env bash",
                "set -euo pipefail",
                f'cd "{_fwd(target)}"',
                "",
                "# 需要先装 sd-scripts 与 accelerate",
                "accelerate launch --num_cpu_threads_per_process 8 sdxl_train_network.py \\",
                "  --config_file train.toml",
                "",
            ]
        )

    def _dataset_readme(self, character: Character, trigger: str, count: int) -> str:
        return "\n".join(
            [
                f"# {character.name} · LoRA 数据集",
                "",
                f"- 人物卡：`{character.id}`",
                f"- 触发词：`{trigger}`",
                f"- 图片：{count} 张（`images/`）",
                "- 打标：每张图旁的 `.txt`，与 `metadata.jsonl` 一致",
                "",
                "## 打标规则",
                "",
                "只写**这张图和别的图不一样的地方**（角度、表情、服装）。"
                "名字、脸型、身材这些正在被固化的信息**故意不写**——"
                "写进去，模型会以为它们是靠文字喊出来的，一换描述就崩。",
                "",
                "## 怎么用",
                "",
                "1. 装好 kohya_ss / sd-scripts",
                "2. 改 `train.toml` 里的底模路径（默认指向本机 ComfyUI 的 SDXL）",
                "3. 双击 `train.cmd`，或在 sd-scripts 目录里 `accelerate launch ... --config_file train.toml`",
                "4. 训完把 `.safetensors` 拖回工作台登记，再挂到人物卡上",
                "",
                "## 许可",
                "",
                "只导出自有、已授权或明确允许训练的图片。",
                "",
            ]
        )

    # ------------------------------------------------------------------
    # 训练器
    # ------------------------------------------------------------------
    def comfy_dir(self) -> str:
        settings = self.config.load_settings()
        configured = str(settings.get("lora_comfy_dir") or "").strip()
        if configured:
            return configured
        for candidate in COMFY_LORA_CANDIDATES:
            if candidate.is_dir():
                return str(candidate)
        return ""

    def _detect_trainer(self) -> dict[str, Any]:
        settings = self.config.load_settings()
        configured = str(settings.get("lora_trainer") or "").strip()
        if configured:
            return {"id": "custom", "label": "已配置的训练器", "command": configured, "available": True, "path": ""}
        for base in TRAINER_CANDIDATES:
            if not base.is_dir():
                continue
            for name in TRAIN_SCRIPT_NAMES:
                for script in base.rglob(name):
                    return {
                        "id": "kohya",
                        "label": "kohya / sd-scripts",
                        "command": f'accelerate launch "{_fwd(script)}" --config_file {{config}}',
                        "available": True,
                        "path": str(script.parent),
                    }
        return {
            "id": "none",
            "label": "没装训练器",
            "command": "",
            "available": False,
            "path": "",
            "hint": "工作台可以先把数据集和训练包备好；装好 kohya_ss / sd-scripts 后填一行命令即可开训。",
        }

    def trainers(self) -> dict[str, Any]:
        trainer = self._detect_trainer()
        return {
            "trainer": trainer,
            "comfyDir": self.comfy_dir(),
            "settings": {
                key: str(self.config.load_settings().get(key) or "")
                for key in ("lora_trainer", "lora_base_model", "lora_comfy_dir")
            },
        }

    def save_trainer_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        allowed = {}
        for key in ("lora_trainer", "lora_base_model", "lora_comfy_dir"):
            if key in patch:
                allowed[key] = str(patch.get(key) or "").strip()
        if allowed:
            self.config.save_settings(allowed)
        return self.trainers()

    def train(self, character_id: str, options: dict[str, Any] | None = None) -> dict[str, Any]:
        character = self.library.get_character(character_id)
        if not character:
            raise KeyError("人物卡不存在")
        options = options or {}
        trainer = self._detect_trainer()
        if not trainer["available"]:
            raise ValueError(trainer.get("hint") or "本机还没配置训练器")
        bundle = self.dataset(character_id, options)
        target = Path(bundle["folder"])
        command = str(trainer["command"] or "")
        command = (
            command.replace("{dataset}", _fwd(target / "images"))
            .replace("{output}", _fwd(target / "out"))
            .replace("{config}", _fwd(target / "train.toml"))
            .replace("{name}", f"{character.id}-{safe_slug(character.name, 'char', 20)}")
        )
        job_id = f"job-{int(time.time())}-{len(self._procs)}"
        log_path = self.logs_dir / f"{job_id}.log"
        try:
            log_handle = log_path.open("w", encoding="utf-8", errors="replace")
            flags = 0
            if os.name == "nt":
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            process = subprocess.Popen(  # noqa: S603 - 用户显式配置的本机命令
                command,
                cwd=str(target),
                shell=True,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                creationflags=flags,
            )
        except OSError as exc:
            raise ValueError(f"训练器启动失败：{exc}") from exc
        self._procs[job_id] = process
        job = {
            "id": job_id,
            "characterId": character.id,
            "characterName": character.name,
            "command": command,
            "status": "running",
            "pid": process.pid,
            "started": now_iso(),
            "finished": "",
            "log": str(log_path),
            "dataset": bundle["folder"],
            "output": str(target / "out"),
        }
        self._save_job(job)
        return job

    def _jobs_data(self) -> dict[str, Any]:
        raw = read_json(self.jobs_file, None)
        if not isinstance(raw, dict):
            raw = {}
        items = raw.get("items")
        if not isinstance(items, list):
            items = []
        return {"items": [item for item in items if isinstance(item, dict)]}

    def _save_job(self, job: dict[str, Any]) -> None:
        with self._lock:
            data = self._jobs_data()
            items = [item for item in data["items"] if str(item.get("id")) != str(job["id"])]
            items.insert(0, job)
            data["items"] = items[:40]
            atomic_write_json(self.jobs_file, data)

    def jobs(self) -> list[dict[str, Any]]:
        data = self._jobs_data()
        result = []
        for job in data["items"]:
            job = dict(job)
            process = self._procs.get(str(job.get("id")))
            if process is not None and job.get("status") == "running":
                code = process.poll()
                if code is not None:
                    job["status"] = "done" if code == 0 else "failed"
                    job["code"] = code
                    job["finished"] = now_iso()
                    self._save_job(job)
            log_path = Path(str(job.get("log") or ""))
            if log_path.is_file():
                try:
                    job["tail"] = log_path.read_text(encoding="utf-8", errors="replace")[-1200:]
                except OSError:
                    job["tail"] = ""
            result.append(job)
        return result

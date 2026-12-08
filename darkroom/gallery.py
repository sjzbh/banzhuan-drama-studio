"""人物素材库：把成批的三视图/立绘识图入库，按外形特征检索给流水线调用。

为什么不是「每张图再建一堆子记录」：
属性本身很短（发型一句话、脸型一句话），拆成独立记录只会让「一张图到底长什么样」
散落在十几个文件里。这里一张图一条记录、属性写在记录里面；「属性 → 图」的倒排查询
在内存里现算（2 万条量级够用），少一份数据就少一处不一致。

检索用中文 bigram + IDF 的字段打分，不引 embedding 依赖：
- 结构化过滤（人群/年龄带/性别）先砍掉不可能命中的；
- 剩下的按 hair/face/body 高权重、服饰/配饰低权重排序；
- dHash 近重复用来去重和找「同款不同角度」。

存储：vault/gallery/records.jsonl（一行一图，追加写入，天然可断点续跑）。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import zipfile
import os
import threading
import time
from pathlib import Path
from typing import Any, Iterable

from .people import AGE_BAND_LABELS, age_band_of, gender_of
from .utils import atomic_write_json, now_iso, read_json

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
LOOK_KEYS = ("face", "hair", "body", "outfitTop", "outfitBottom", "socks", "shoes", "accessories")
FIELD_WEIGHTS = {
    "hair": 1.5,
    "face": 1.5,
    "body": 1.2,
    "outfitTop": 0.9,
    "outfitBottom": 0.9,
    "shoes": 0.6,
    "accessories": 0.6,
    "socks": 0.4,
    "people": 1.0,
    "note": 0.5,
}
NEAR_DUP_DISTANCE = 4
VISION_MAX_SIDE = 640  # 素材库识图只要认出外形，缩到 640 省 token 也快


def _file_sha1(path: Path, chunk: int = 1 << 20) -> str:
    digest = hashlib.sha1()
    with path.open("rb") as handle:
        while True:
            block = handle.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def _dhash(path: Path, size: int = 8) -> str:
    """64bit 差值哈希：只用 PIL，够做近重复判定。"""
    try:
        from PIL import Image
    except Exception:  # pragma: no cover - Pillow 是硬依赖，这里只做兜底
        return ""
    try:
        with Image.open(path) as image:
            image = image.convert("L").resize((size + 1, size))
            pixels = list(image.getdata())
    except Exception:
        return ""
    bits = 0
    for row in range(size):
        for col in range(size):
            left = pixels[row * (size + 1) + col]
            right = pixels[row * (size + 1) + col + 1]
            bits = (bits << 1) | (1 if left > right else 0)
    return "%016x" % bits


def _hamming(a: str, b: str) -> int:
    try:
        return bin(int(a, 16) ^ int(b, 16)).count("1")
    except (TypeError, ValueError):
        return 99


def _tokens(text: Any) -> list[str]:
    """中文 bigram + 英文/数字词。不引分词器，检索够用且稳定。"""
    value = str(text or "").lower()
    if not value:
        return []
    out: list[str] = []
    buffer: list[str] = []

    def flush() -> None:
        if len(buffer) > 1:
            out.extend("".join(buffer[index:index + 2]) for index in range(len(buffer) - 1))
        if buffer:
            out.append("".join(buffer))
        buffer.clear()

    for char in value:
        if "\u4e00" <= char <= "\u9fff":
            buffer.append(char)
            continue
        flush()
        if char.isalnum():
            out.append(char)
    flush()
    return out


class Gallery:
    """vault/gallery/records.jsonl 的读写 + 检索。"""

    def __init__(self, config: Any) -> None:
        self.config = config
        self.dir = Path(config.vault_dir) / "gallery"
        self.path = self.dir / "records.jsonl"
        self.lock = threading.RLock()
        self._records: list[dict[str, Any]] | None = None
        self._sha1: set[str] = set()
        self._token_cache: dict[str, set[str]] = {}
        self._stamp: tuple[int, int] | None = None

    def _file_stamp(self) -> tuple[int, int] | None:
        try:
            stat = self.path.stat()
        except OSError:
            return None
        return (stat.st_mtime_ns, stat.st_size)

    # ------------------------------------------------------------------
    # storage
    # ------------------------------------------------------------------
    def _ensure_dir(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)

    def records(self) -> list[dict[str, Any]]:
        with self.lock:
            stamp = self._file_stamp()
            if self._records is not None and stamp == self._stamp:
                return self._records
            items: list[dict[str, Any]] = []
            if self.path.exists():
                with self.path.open("r", encoding="utf-8") as handle:
                    for line in handle:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            record = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(record, dict) and record.get("id"):
                            items.append(record)
            self._records = items
            self._sha1 = {str(item.get("sha1") or "") for item in items if item.get("sha1")}
            self._token_cache = {}
            self._stamp = stamp
            return items

    def reload(self) -> None:
        with self.lock:
            self._records = None
            self._token_cache = {}
            self._stamp = None
        self.records()

    def _append(self, record: dict[str, Any]) -> None:
        self._ensure_dir()
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _next_id(self) -> str:
        return "GAL-%06d" % (len(self.records()) + 1)

    def stats(self) -> dict[str, Any]:
        items = self.records()
        bands: dict[str, int] = {}
        genders: dict[str, int] = {}
        for item in items:
            band = str(item.get("band") or "")
            gender = str(item.get("gender") or "")
            if band:
                bands[band] = bands.get(band, 0) + 1
            if gender:
                genders[gender] = genders.get(gender, 0) + 1
        return {
            "count": len(items),
            "bands": bands,
            "genders": genders,
            "path": str(self.path),
            "hasIndex": self.path.exists(),
        }

    # ------------------------------------------------------------------
    # ingest
    # ------------------------------------------------------------------
    def _iter_images(self, src: Path) -> Iterable[Path]:
        for root, _dirs, files in os.walk(src):
            for name in sorted(files):
                path = Path(root) / name
                if path.suffix.lower() in IMAGE_SUFFIXES:
                    yield path

    def _is_duplicate(self, sha1: str, dhash: str) -> str:
        """返回重复类型：sha1 / near / ""。"""
        if sha1 and sha1 in self._sha1:
            return "sha1"
        if dhash:
            for item in self.records():
                other = str(item.get("dhash") or "")
                if other and _hamming(dhash, other) <= NEAR_DUP_DISTANCE:
                    return "near"
        return ""

    def ingest(
        self,
        src: str | Path,
        *,
        vision: Any = None,
        limit: int = 0,
        dry_run: bool = False,
        on_progress: Any = None,
        stop_after_seconds: float = 0,
    ) -> dict[str, Any]:
        """扫一个目录，识图入库。

        - 完全重复（sha1）和近重复（dHash）直接跳过，只计数；
        - ``dry_run`` 只做扫描/去重，不调用视觉模型；
        - 每张图一条 JSONL，中途停下再跑会接着入（按 sha1 跳过）。
        """
        src = Path(src)
        if not src.exists():
            raise FileNotFoundError(str(src))
        stats = {
            "scanned": 0,
            "added": 0,
            "duplicates": 0,
            "errors": 0,
            "skipped": 0,
            "dryRun": bool(dry_run),
            "ids": [],
        }
        seen_sha1: set[str] = set()
        started = time.time()
        for path in self._iter_images(src):
            if limit and stats["scanned"] >= limit:
                break
            if stop_after_seconds and time.time() - started >= stop_after_seconds:
                break
            stats["scanned"] += 1
            try:
                sha1 = _file_sha1(path)
            except OSError:
                stats["errors"] += 1
                continue
            if sha1 in self._sha1 or sha1 in seen_sha1:
                stats["duplicates"] += 1
                continue
            seen_sha1.add(sha1)
            dhash = _dhash(path)
            duplicate = self._is_duplicate("", dhash)
            if duplicate:
                stats["duplicates"] += 1
                continue
            if dry_run:
                stats["skipped"] += 1
                if on_progress:
                    on_progress(stats, path)
                continue
            try:
                raw_look = vision.describe_look(path) if vision is not None else {}
            except Exception:  # noqa: BLE001 - 单张失败不中断整批
                stats["errors"] += 1
                continue
            raw_people = str(raw_look.get("people") or "").strip()
            look = {key: str(raw_look.get(key) or "").strip() for key in LOOK_KEYS}
            text = " ".join(value for value in look.values() if value)
            title = path.stem
            band = age_band_of(raw_people) or age_band_of(text) or age_band_of(title)
            gender = gender_of(raw_people) or gender_of(text) or gender_of(title)
            record = {
                "id": self._next_id(),
                "path": str(path),
                "file": path.name,
                "source": path.parent.name,
                "sha1": sha1,
                "dhash": dhash,
                "band": band,
                "gender": gender,
                "people": raw_people or (AGE_BAND_LABELS.get(band, "") if band else ""),
                "look": look,
                "note": "",
                "created": now_iso(),
                "visionModel": getattr(vision, "model", "") if vision is not None else "",
            }
            self._append(record)
            self._records = None  # 下次访问重新加载（简单可靠）
            self._sha1.add(sha1)
            stats["added"] += 1
            stats["ids"].append(record["id"])
            if on_progress:
                on_progress(stats, path)
        return stats

    def add_generated(
        self,
        *,
        path: str | Path,
        look: dict[str, Any],
        character_id: str = "",
        character_name: str = "",
        style_key: str = "",
    ) -> dict[str, Any]:
        """把流水线新生成的人物卡按同一套结构入库，方便以后复用。"""
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(str(path))
        sha1 = _file_sha1(path)
        if sha1 in self._sha1:
            return {}
        dhash = _dhash(path)
        if self._is_duplicate("", dhash):
            return {}
        norm = {key: str(look.get(key) or "").strip() for key in LOOK_KEYS}
        text = " ".join(value for value in norm.values() if value)
        band = age_band_of(text)
        gender = gender_of(text)
        record = {
            "id": self._next_id(),
            "path": str(path),
            "file": path.name,
            "source": "pipeline",
            "sha1": sha1,
            "dhash": dhash,
            "band": band,
            "gender": gender,
            "people": AGE_BAND_LABELS.get(band, "") if band else "",
            "look": norm,
            "note": character_name,
            "characterId": character_id,
            "styleKey": style_key,
            "created": now_iso(),
        }
        self._append(record)
        self._records = None
        self._sha1.add(sha1)
        return record

    # ------------------------------------------------------------------
    # search
    # ------------------------------------------------------------------
    def _record_tokens(self, record: dict[str, Any]) -> set[str]:
        record_id = str(record.get("id") or "")
        cached = self._token_cache.get(record_id)
        if cached is not None:
            return cached
        tokens: set[str] = set()
        look = record.get("look") if isinstance(record.get("look"), dict) else {}
        for key in LOOK_KEYS:
            tokens.update(_tokens(look.get(key)))
        tokens.update(_tokens(record.get("people")))
        tokens.update(_tokens(record.get("note")))
        self._token_cache[record_id] = tokens
        return tokens

    def search(
        self,
        query: str = "",
        *,
        look: dict[str, Any] | None = None,
        band: str = "",
        gender: str = "",
        people: str = "",
        limit: int = 12,
        exclude_ids: Iterable[str] = (),
    ) -> list[dict[str, Any]]:
        """按外形描述检索；结构化条件（band/gender/people）先硬过滤。"""
        items = self.records()
        if not items:
            return []
        banned = {str(item) for item in exclude_ids if str(item)}
        fields = {key: str((look or {}).get(key) or "").strip() for key in LOOK_KEYS}
        query_text = " ".join([query] + [value for value in fields.values() if value])
        terms = _tokens(query_text)
        if band or gender or people:
            def keep(record: dict[str, Any]) -> bool:
                if band and str(record.get("band") or "") != band:
                    return False
                if gender and str(record.get("gender") or "") != gender:
                    return False
                if people and people not in str(record.get("people") or ""):
                    return False
                return True
            items = [item for item in items if keep(item)]
        if not terms:
            # 没有文字条件时按入库顺序返回，保证「随便挑一张」也能用
            return [item for item in items if str(item.get("id")) not in banned][:limit]
        term_set = set(terms)
        total = len(items) or 1
        # 文档频率：只统计候选集，够用且不必维护全局索引
        df: dict[str, int] = {term: 0 for term in term_set}
        for record in items:
            tokens = self._record_tokens(record)
            for term in term_set:
                if term in tokens:
                    df[term] += 1
        scored: list[tuple[float, dict[str, Any]]] = []
        for record in items:
            if str(record.get("id")) in banned:
                continue
            look_data = record.get("look") if isinstance(record.get("look"), dict) else {}
            score = 0.0
            for field_name, weight in FIELD_WEIGHTS.items():
                text = str(look_data.get(field_name) or record.get(field_name) or "")
                if not text:
                    continue
                tokens = _tokens(text)
                if not tokens:
                    continue
                token_set = set(tokens)
                for term in term_set:
                    if term in token_set:
                        idf = math.log((total + 1) / (df.get(term, 0) + 1)) + 1.0
                        score += weight * idf
            if score <= 0:
                continue
            if band and record.get("band") == band:
                score += 1.0
            if gender and record.get("gender") == gender:
                score += 1.0
            scored.append((score, record))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [record for _score, record in scored[:limit]]

    def pick_reference(
        self,
        look: dict[str, Any] | None = None,
        *,
        band: str = "",
        gender: str = "",
        exclude_ids: Iterable[str] = (),
    ) -> dict[str, Any] | None:
        hits = self.search("", look=look, band=band, gender=gender, exclude_ids=exclude_ids, limit=1)
        return hits[0] if hits else None

    # ------------------------------------------------------------------
    # packs: 每个角色自带 pos/neg 提示词的素材包（zip）
    # ------------------------------------------------------------------
    def ingest_pack(
        self,
        zip_path: str | Path,
        *,
        limit: int = 0,
        vision: Any = None,
        on_progress: Any = None,
        workers: int = 1,
    ) -> dict[str, Any]:
        """读 vault/packs/*.zip。

        自带 ``prompt/*.json`` 的条目离线解析（0 次 API）；
        没有提示词的图才回落到识图，``workers>1`` 时并发识图（读图仍在主线程，zipfile 不是线程安全的）。
        """
        zip_path = Path(zip_path)
        if not zip_path.exists():
            raise FileNotFoundError(str(zip_path))
        stats = {"pack": zip_path.name, "scanned": 0, "added": 0, "duplicates": 0,
                 "errors": 0, "skipped": 0, "vision": 0}
        records = self.records()
        seen = set(self._sha1)

        def commit(kind: str, entry: str, item: dict[str, Any], prompt_entry: str,
                   digest: str, parsed: dict[str, Any], look_override: dict[str, Any] | None = None) -> None:
            record = {
                "id": "GAL-%06d" % (len(records) + 1),
                "kind": kind,
                "pack": zip_path.name,
                "zip": str(zip_path),
                "entry": entry,
                "promptEntry": prompt_entry,
                "path": "%s!%s" % (zip_path, entry),
                "title": str(item.get("title") or ""),
                "group": str(item.get("cat") or item.get("g") or ""),
                "sha1": digest,
                "dhash": "",
                "band": parsed.get("band") or "",
                "gender": parsed.get("gender") or "",
                "people": parsed.get("people") or "",
                "look": look_override if look_override is not None else parsed.get("look") or {},
                "note": parsed.get("note") or str(item.get("cat") or "")[:80],
                "created": now_iso(),
            }
            self._append(record)
            records.append(record)
            self._sha1.add(digest)
            stats["added"] += 1
            if on_progress:
                on_progress(stats, record)

        def parsed_from_look(look: dict[str, Any]) -> dict[str, Any]:
            people = str(look.get("people") or "").strip()
            text = " ".join(str(look.get(key) or "") for key in LOOK_KEYS)
            return {
                "band": age_band_of(people) or age_band_of(text),
                "gender": gender_of(people) or gender_of(text),
                "people": people,
                "look": {key: str(look.get(key) or "") for key in LOOK_KEYS},
                "note": "",
            }

        chunk: list[tuple[str, str, dict[str, Any], bytes]] = []

        def flush() -> None:
            if not chunk:
                return
            if vision is None:
                chunk.clear()
                return
            if workers > 1:
                from concurrent.futures import ThreadPoolExecutor

                with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
                    futures = [
                        pool.submit(vision.describe_look_bytes, item[3], max_side=VISION_MAX_SIDE)
                        for item in chunk
                    ]
                    for (digest, entry, item, _data), future in zip(list(chunk), futures):
                        try:
                            parsed = parsed_from_look(future.result())
                        except Exception:  # noqa: BLE001
                            stats["errors"] += 1
                            continue
                        stats["vision"] += 1
                        commit("pack-image", entry, item, "", digest, parsed)
            else:
                for digest, entry, item, data in chunk:
                    try:
                        parsed = parsed_from_look(vision.describe_look_bytes(data, max_side=VISION_MAX_SIDE))
                    except Exception:  # noqa: BLE001
                        stats["errors"] += 1
                        continue
                    stats["vision"] += 1
                    commit("pack-image", entry, item, "", digest, parsed)
            chunk.clear()

        with zipfile.ZipFile(zip_path) as archive:
            try:
                manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
            except Exception:
                manifest = {}
            items = manifest.get("items") if isinstance(manifest.get("items"), list) else []
            if not items:
                items = [
                    {"f": name, "id": Path(name).stem}
                    for name in archive.namelist()
                    if name.startswith("full/")
                ]
            for item in items:
                if limit and stats["scanned"] >= limit:
                    break
                stats["scanned"] += 1
                prompt_entry = str(item.get("p") or "")
                image_entry = str(item.get("f") or "")
                pos = ""
                if prompt_entry:
                    try:
                        pos, _neg = _parse_prompt_json(
                            archive.read(prompt_entry).decode("utf-8", "replace")
                        )
                    except KeyError:
                        pos = ""
                if pos:
                    digest = hashlib.sha1(pos.encode("utf-8")).hexdigest()
                    if digest in seen:
                        stats["duplicates"] += 1
                        continue
                    seen.add(digest)
                    commit("pack", image_entry, item, prompt_entry, digest, parse_look(pos))
                    continue
                if vision is None or not image_entry:
                    stats["skipped"] += 1
                    continue
                try:
                    data = archive.read(image_entry)
                except KeyError:
                    stats["errors"] += 1
                    continue
                digest = hashlib.sha1(data).hexdigest()
                if digest in seen:
                    stats["duplicates"] += 1
                    continue
                seen.add(digest)
                chunk.append((digest, image_entry, item, data))
                if len(chunk) >= 24:
                    flush()
        flush()
        return stats

    def read_prompt(self, record: dict[str, Any]) -> tuple[str, str]:
        """取回这条记录对应的 (正向, 负向) 提示词。"""
        entry = str(record.get("promptEntry") or "")
        zip_path = str(record.get("zip") or "")
        if entry and zip_path:
            try:
                with zipfile.ZipFile(zip_path) as archive:
                    return _parse_prompt_json(archive.read(entry).decode("utf-8", "replace"))
            except Exception:
                return "", ""
        if str(record.get("kind") or "") == "prompt":
            path = Path(str(record.get("path") or ""))
            block = int(record.get("block") or 0)
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                return "", ""
            for index, pair in enumerate(_iter_prompt_blocks(text)):
                if index == block:
                    return pair
        return "", ""

    def ingest_prompts(self, src: str | Path, *, limit: int = 0) -> dict[str, Any]:
        """读 txt 提示词合集（「正向提示词：」一档一个角色），离线入库。"""
        src = Path(src)
        if not src.exists():
            raise FileNotFoundError(str(src))
        stats = {"scanned": 0, "added": 0, "duplicates": 0, "errors": 0, "files": 0}
        records = self.records()
        seen = set(self._sha1)
        for path in sorted(src.rglob("*.txt")):
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                stats["errors"] += 1
                continue
            stats["files"] += 1
            pack = path.parent.parent.name if path.parent.name == "提示词" else path.parent.name
            for block, (pos, _neg) in enumerate(_iter_prompt_blocks(text)):
                if limit and stats["scanned"] >= limit:
                    return stats
                stats["scanned"] += 1
                if len(pos) < 40:
                    continue
                digest = hashlib.sha1(pos.encode("utf-8")).hexdigest()
                if digest in seen:
                    stats["duplicates"] += 1
                    continue
                seen.add(digest)
                parsed = parse_look(pos)
                record = {
                    "id": "GAL-%06d" % (len(records) + 1),
                    "kind": "prompt",
                    "path": str(path),
                    "block": block,
                    "pack": pack,
                    "title": path.stem,
                    "sha1": digest,
                    "dhash": "",
                    "band": parsed["band"],
                    "gender": parsed["gender"],
                    "people": parsed["people"],
                    "look": parsed["look"],
                    "note": parsed["note"],
                    "created": now_iso(),
                }
                self._append(record)
                records.append(record)
                self._sha1.add(digest)
                stats["added"] += 1
        return stats

    def materialize(self, record: dict[str, Any]) -> Path | None:
        """把素材包里的图按需解出来，给图生图当参考图用。"""
        raw = str(record.get("path") or "")
        if "!" not in raw:
            target = Path(raw)
            if target.suffix.lower() in IMAGE_SUFFIXES and target.exists():
                return target
            return None
        zip_path, entry = raw.split("!", 1)
        suffix = Path(entry).suffix or ".webp"
        out = self.dir / "files" / ("%s%s" % (record.get("id"), suffix))
        if out.exists():
            return out
        self._ensure_dir()
        out.parent.mkdir(parents=True, exist_ok=True)
        try:
            with zipfile.ZipFile(zip_path) as archive:
                out.write_bytes(archive.read(entry))
        except Exception:
            return None
        return out


# ----------------------------------------------------------------------
# CLI: python -m darkroom.gallery ingest --src "D:\角色三视图" [--limit 50] [--dry-run]
#      python -m darkroom.gallery ingest-pack --zip "vault\packs\xxx.zip"
#      python -m darkroom.gallery search "圆脸 短发 瘦高" [--band teen] [--gender male]
#      python -m darkroom.gallery stats
# ----------------------------------------------------------------------
def _cli() -> int:
    import argparse

    from .config import Config
    from .vision import VisualAuditor

    parser = argparse.ArgumentParser(description="人物素材库：识图入库 / 检索")
    sub = parser.add_subparsers(dest="command", required=True)

    ingest = sub.add_parser("ingest", help="扫描目录，逐张识图入库（可断点续跑）")
    ingest.add_argument("--src", required=True, help="三视图/立绘所在目录")
    ingest.add_argument("--limit", type=int, default=0, help="最多处理多少张（0=全部）")
    ingest.add_argument("--dry-run", action="store_true", help="只扫描去重，不调视觉模型")
    ingest.add_argument("--vault", default="")

    pack = sub.add_parser("ingest-pack", help="读素材包 zip（自带角色提示词，不花 API）")
    pack.add_argument("--zip", required=True)
    pack.add_argument("--limit", type=int, default=0)
    pack.add_argument("--vision", action="store_true", help="没有提示词的图回落到识图")
    pack.add_argument("--workers", type=int, default=3, help="识图并发数（默认 3）")
    pack.add_argument("--vault", default="")

    prompts = sub.add_parser("ingest-prompts", help="读 txt 提示词合集（每个「正向提示词」一个角色）")
    prompts.add_argument("--src", required=True)
    prompts.add_argument("--limit", type=int, default=0)
    prompts.add_argument("--vault", default="")

    search = sub.add_parser("search", help="按外形描述检索")
    search.add_argument("q")
    search.add_argument("--band", default="", choices=["", "child", "teen", "adult", "middle", "elder"])
    search.add_argument("--gender", default="", choices=["", "male", "female"])
    search.add_argument("--limit", type=int, default=10)
    search.add_argument("--vault", default="")

    stats = sub.add_parser("stats", help="看库里有多少张")
    stats.add_argument("--vault", default="")

    args = parser.parse_args()
    config = Config(args.vault or None)
    gallery = Gallery(config)

    if args.command == "stats":
        print(json.dumps(gallery.stats(), ensure_ascii=False, indent=2))
        return 0

    if args.command == "search":
        hits = gallery.search(args.q, band=args.band, gender=args.gender, limit=args.limit)
        for hit in hits:
            print("%s | %-6s | %-6s | %s" % (hit.get("id"), hit.get("band") or "-", hit.get("gender") or "-", hit.get("path")))
        return 0

    if args.command in {"ingest", "ingest-prompts", "ingest-pack"}:
        _lock = config.vault_dir / "gallery" / ".ingest.lock"
        if _lock.exists():
            print("已有入库任务在跑（删掉 %s 可强制解锁）" % _lock)
            return 3
        _lock.parent.mkdir(parents=True, exist_ok=True)
        _lock.write_text(str(os.getpid()), encoding="utf-8")
        try:
            return _run_ingest(args, config, gallery)
        finally:
            try: _lock.unlink()
            except OSError: pass

    return 0


def _run_ingest(args, config, gallery) -> int:
    from .vision import VisualAuditor

    if args.command == "ingest-pack":
        pack_vision = None
        if args.vision:
            pack_vision = VisualAuditor(config)
            if not pack_vision.available():
                print("没有可用的 DeepSeek Key，无法识图；去掉 --vision 只解析包内提示词。")
                return 2

        def pack_progress(state: dict[str, Any], record: dict[str, Any]) -> None:
            if state["scanned"] % 20 == 0:
                print(
                    "已扫 %d | 入库 %d | 识图 %d | 重复 %d | 失败 %d | %s"
                    % (
                        state["scanned"],
                        state["added"],
                        state["vision"],
                        state["duplicates"],
                        state["errors"],
                        str(record.get("title") or ""),
                    ),
                    flush=True,
                )

        result = gallery.ingest_pack(
            args.zip,
            limit=args.limit,
            vision=pack_vision,
            on_progress=pack_progress,
            workers=max(1, int(args.workers or 1)),
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    if args.command == "ingest-prompts":
        result = gallery.ingest_prompts(args.src, limit=args.limit)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    def progress(state: dict[str, Any], path: Path) -> None:
        if state["scanned"] % 20 == 0:
            print(
                "已扫 %d 张 | 入库 %d | 重复 %d | 失败 %d | %s"
                % (state["scanned"], state["added"], state["duplicates"], state["errors"], path.name),
                flush=True,
            )

    vision = None
    if not args.dry_run:
        vision = VisualAuditor(config)
        if not vision.available():
            print("没有可用的 DeepSeek Key，无法识图；先用 --dry-run 验证目录，或去设置里配 Key。")
            return 2
    result = gallery.ingest(
        args.src,
        vision=vision,
        limit=args.limit,
        dry_run=args.dry_run,
        on_progress=progress,
    )
    print(json.dumps({key: value for key, value in result.items() if key != "ids"}, ensure_ascii=False, indent=2))
    return 0



# ----------------------------------------------------------------------
# 提示词包解析：素材包里每个角色自带一段 pos/neg 提示词，
# 直接抽字段比调视觉模型便宜得多（3600 张 ≈ 0 次调用）。
# ----------------------------------------------------------------------
SECTION_RE = re.compile(r"【([^】]{1,16})】")


def _split_sections(text: str) -> dict[str, str]:
    marks = list(SECTION_RE.finditer(text))
    if not marks:
        return {}
    out: dict[str, str] = {}
    for index, mark in enumerate(marks):
        end = marks[index + 1].start() if index + 1 < len(marks) else len(text)
        out[mark.group(1)] = text[mark.end():end].strip()
    return out


def _pick(text: str, words: tuple[str, ...], limit: int = 160) -> str:
    """在分句里找包含关键词的这一段，只取关键词附近的一小截。"""
    for chunk in re.split(r"[。；;\n]", text):
        chunk = chunk.strip()
        if not chunk:
            continue
        for word in words:
            pos = chunk.find(word)
            if pos >= 0:
                start = max(0, pos - 20)
                return chunk[start:start + limit].strip()
    return ""


def parse_look(text: str) -> dict[str, Any]:
    """从一段角色提示词里抽出可供检索/生成的外形字段。

    这类提示词尾巴上有一大段「排版规范 / 分区说明」，必须先把人物描述截出来，
    否则「皮肤纹理」「鞋子细节特写」这种排版词会被误当成角色特征。
    """
    text = str(text or "")
    sections = _split_sections(text)
    if sections:
        subject = sections.get("画面主体") or ""
        head = subject or text
        face_text = sections.get("面部与仪态") or sections.get("面部") or head
        body_text = sections.get("体态") or sections.get("身材") or head
        outfit_text = sections.get("服装姿态") or sections.get("服装") or head
    else:
        head = re.split(r"画面严格按指定分区|1[.．]\s*画面左侧区域|将这个人物作为主体", text)[0]
        face_text = body_text = outfit_text = head
        subject = head
    face = ""
    match = re.search(r"(五官[^。]{0,120}。)", face_text)
    if match:
        face = match.group(1).strip()
    if not face:
        face = _pick(face_text, ("脸型", "鹅蛋脸", "面容", "五官"), 120)
    hair = _pick(face_text, ("发型", "头发", "短发", "长发", "马尾", "盘发", "披肩", "卷发"), 100)
    body = _pick(body_text, ("身材", "体型", "身形", "身高", "体态"), 100)
    match = re.search(r"(身着[^。]{0,160})", outfit_text)
    outfit = match.group(1).strip() if match else _pick(outfit_text, ("穿着", "外套", "衬衫", "裙", "袍"), 140)
    shoes = _pick(outfit_text, ("鞋", "靴"), 80)
    accessories = _pick(outfit_text, ("配饰", "饰品", "腕表", "眼镜", "墨镜", "戒指", "项链"), 80)
    people = ""
    for word in ("男童", "女童", "少女", "少年", "女性青年", "男性青年", "女性中年",
                 "男性中年", "女性老人", "男性老人", "中年", "老人", "青年"):
        if word in subject:
            people = word
            break
    if not people:
        if "女主" in subject or "千金" in subject or "小姐" in subject:
            people = "女性青年"
        elif "男主" in subject or "少年" in subject or "总裁" in subject:
            people = "男性青年"
    band = age_band_of(subject) or age_band_of(people)
    gender = gender_of(subject) or gender_of(people)
    note = ""
    match = re.search(r"([^。]{0,40}\d{1,3}\s*岁[^。]{0,40})", head)
    if match:
        note = match.group(1).strip()
    if not note:
        note = head.split("。")[0][:80]
    return {
        "look": {
            "face": face,
            "hair": hair,
            "body": body,
            "outfitTop": outfit,
            "outfitBottom": "",
            "socks": "",
            "shoes": shoes,
            "accessories": accessories,
        },
        "people": people,
        "band": band,
        "gender": gender,
        "note": note,
    }


def _iter_prompt_blocks(text: str):
    """把「正向提示词 / 负面提示词」式合集切成一个个角色。"""
    parts = re.split(r"正向提示词\s*[：:]", text)
    for chunk in parts[1:]:
        forward, _, negative = chunk.partition("负面提示词")
        pos = forward.strip()
        if not pos:
            continue
        neg = re.sub(r"^[（(]?必须添加[）)]?\s*[：:]\s*", "", negative.strip()).strip()
        yield pos, neg


def _parse_prompt_json(raw: str) -> tuple[str, str]:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return "", ""
    if not isinstance(data, dict):
        return "", ""
    pos = str(data.get("pos") or data.get("positive") or data.get("prompt") or "")
    neg = str(data.get("neg") or data.get("negative") or "")
    return pos.strip(), neg.strip()


if __name__ == "__main__":
    raise SystemExit(_cli())

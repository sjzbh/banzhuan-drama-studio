"""Merge one or more darkroom vaults into a single target library.

Why this exists
---------------
The studio keeps its library in ``vault/``: markdown cards for characters and
prompts, numbered image/video sidecars, ``episodes/epNNNN.json`` plans and the
``assets/assets.json`` card file.  Every entity id is derived from a per-kind
sequence (``c0007`` / ``i0211`` / ``ep0003`` ...), so two libraries cannot be
copied over each other: the same numbers point at different things.

This tool merges them safely:

* identical media (sha256) is skipped, not duplicated;
* same-title characters / prompts / episodes keep the target copy;
* everything new gets the next free number;
* references (``参考图: i0025``, episode casts, sidecar ``imageId`` ...) are
  rewritten through per-source maps, including the identity entries for
  entities that already existed;
* ``assets/assets.json`` cards and ``taxonomy.json`` values are merged additively.

Run it with ``--apply`` to write, without it for a plan-only dry run.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

TZ = timezone(timedelta(hours=8))

KIND_PREFIX = {
    "character": "c",
    "prompt": "p",
    "image": "i",
    "video": "v",
    "episode": "ep",
    "chapter": "ep",
    "season": "se",
}

PLURAL = {kind: kind + "s" for kind in KIND_PREFIX}

TOKEN_RES = {
    "character": re.compile(r"\bc\d{4}\b"),
    "prompt": re.compile(r"\bp\d{4}\b"),
    "image": re.compile(r"\bi\d{4}\b"),
    "video": re.compile(r"\bv\d{4}\b"),
    "episode": re.compile(r"\bep\d{4}\b"),
    "season": re.compile(r"\bse\d{4}\b"),
}
ASSET_TOKEN_RE = re.compile(r"\b(SCENE|PROP|FACE|HAIR|LOOK|EXPR|POSE|STYLE|LUT|CARD)-(\d{4})\b")

MEDIA_EXT = {".jpg", ".jpeg", ".png", ".webp", ".mp4", ".mov", ".webm"}


# ----------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------
def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def now_iso() -> str:
    return datetime.now(TZ).replace(microsecond=0).isoformat()


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(read_text(path))
    except (OSError, ValueError):
        return default


def dump_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_lf(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def write_text_lf(path: Path, text: str) -> None:
    """Write UTF-8 with LF endings — every vault file uses LF."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def split_stem(name: str) -> tuple[str, str, str]:
    """``0021-标题.jpg`` -> (``0021``, ``标题``, ``.jpg``)."""
    stem = Path(name).stem
    suffix = "".join(Path(name).suffixes) if Path(name).suffixes else ""
    if "-" in stem:
        head, rest = stem.split("-", 1)
        if head.isdigit():
            return head, rest, suffix
    return "", stem, suffix


def title_of_markdown(text: str, fallback: str) -> str:
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    for line in text.splitlines():
        stripped = line.strip()
        if stripped:
            return stripped.lstrip("#").strip()
    return fallback


def apply_maps(text: str, maps: dict[str, dict[str, str]]) -> str:
    """Rewrite every known id token in *text* through *maps*.

    ``chapter`` ids share the episode namespace, so that map is folded into
    ``episode``; ``asset`` cards use ``SCENE-0001`` style codes.
    """
    for kind, mapping in maps.items():
        if not mapping or kind == "asset":
            continue
        pattern = TOKEN_RES["episode"] if kind == "chapter" else TOKEN_RES.get(kind)
        if pattern is None:
            continue

        def repl(match: re.Match[str], mapping=mapping) -> str:
            token = match.group(0)
            return mapping.get(token, token)

        text = pattern.sub(repl, text)
    asset_map = maps.get("asset") or {}
    if asset_map:
        text = ASSET_TOKEN_RE.sub(lambda m: asset_map.get(m.group(0), m.group(0)), text)
    return text


# ----------------------------------------------------------------------
# scanning
# ----------------------------------------------------------------------
def scan_vault(root: Path) -> dict[str, Any]:
    characters: dict[str, dict[str, Any]] = {}
    prompts: dict[str, dict[str, Any]] = {}
    images: dict[str, dict[str, Any]] = {}
    videos: dict[str, dict[str, Any]] = {}
    episodes: dict[str, dict[str, Any]] = {}
    chapters: dict[str, dict[str, Any]] = {}
    seasons: dict[str, dict[str, Any]] = {}
    assets: dict[str, Any] = {"items": {}, "seq": {}}

    char_dir = root / "characters"
    if char_dir.is_dir():
        for path in sorted(char_dir.glob("*.md")):
            text = read_text(path)
            head = text.split("\n## ", 1)[0]
            found = re.search(r"^编号:\s*(\S+)", head, re.M)
            seq_match = re.search(r"^序号:\s*(\d+)", head, re.M)
            if not found:
                continue
            cid = found.group(1)
            refs_line = re.search(r"^参考图:\s*(.*)$", head, re.M)
            base_line = re.search(r"^基础图:\s*(\S*)", head, re.M)
            refs = TOKEN_RES["image"].findall(refs_line.group(1)) if refs_line else []
            if base_line and base_line.group(1):
                refs.append(base_line.group(1))
            characters[cid] = {
                "id": cid,
                "seq": int(seq_match.group(1)) if seq_match else 0,
                "title": title_of_markdown(text, path.stem),
                "path": path.name,
                "text": text,
                "refs": refs,
            }

    prompt_dir = root / "prompts"
    if prompt_dir.is_dir():
        for path in sorted(prompt_dir.glob("*.md")):
            text = read_text(path)
            head = text.split("\n## ", 1)[0]
            found = re.search(r"^编号:\s*(\S+)", head, re.M)
            seq_match = re.search(r"^序号:\s*(\d+)", head, re.M)
            if not found:
                continue
            pid = found.group(1)
            image_line = re.search(r"^图片:\s*(.*)$", head, re.M)
            prompts[pid] = {
                "id": pid,
                "seq": int(seq_match.group(1)) if seq_match else 0,
                "title": title_of_markdown(text, path.stem),
                "path": path.name,
                "text": text,
                "images": TOKEN_RES["image"].findall(image_line.group(1)) if image_line else [],
            }

    image_dir = root / "images"
    if image_dir.is_dir():
        for sidecar in sorted(image_dir.glob("*.json")):
            meta = read_json(sidecar, {})
            if not isinstance(meta, dict):
                continue
            iid = str(meta.get("id") or "")
            file_name = str(meta.get("file") or "")
            media = image_dir / file_name
            if not iid or not media.is_file():
                continue
            meta["_path"] = sidecar.name
            meta["_media"] = file_name
            meta["_sha"] = sha256(media)
            meta["_stem"] = Path(file_name).stem
            meta["_mtime"] = media.stat().st_mtime
            meta["seq"] = int(meta.get("seq") or split_stem(file_name)[0] or 0)
            images[iid] = meta

    video_dir = root / "videos"
    if video_dir.is_dir():
        for sidecar in sorted(video_dir.glob("*.json")):
            meta = read_json(sidecar, {})
            if not isinstance(meta, dict):
                continue
            vid = str(meta.get("id") or "")
            file_name = str(meta.get("file") or "")
            media = video_dir / file_name
            if not vid or not media.is_file():
                continue
            meta["_path"] = sidecar.name
            meta["_media"] = file_name
            meta["_sha"] = sha256(media)
            meta["_stem"] = Path(file_name).stem
            meta["seq"] = int(meta.get("seq") or split_stem(file_name)[0] or 0)
            videos[vid] = meta

    episode_dir = root / "episodes"
    if episode_dir.is_dir():
        for path in sorted(episode_dir.glob("ep*.json")):
            if ".bak" in path.name:
                continue
            meta = read_json(path, {})
            if not isinstance(meta, dict):
                continue
            eid = str(meta.get("id") or path.stem)
            episodes[eid] = {
                "id": eid,
                "title": str(meta.get("title") or path.stem),
                "path": path.name,
                "dir": (episode_dir / eid) if (episode_dir / eid).is_dir() else None,
                "chapter_file": str(meta.get("chapterFile") or ""),
            }

    chapter_dir = root / "chapters"
    if chapter_dir.is_dir():
        for path in sorted(chapter_dir.glob("ep*.md")):
            text = read_text(path)
            chapters[path.stem] = {
                "id": path.stem,
                "title": title_of_markdown(text, path.stem),
                "path": path.name,
                "sha": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            }

    season_dir = root / "seasons"
    if season_dir.is_dir():
        for path in sorted(season_dir.glob("se*.json")):
            meta = read_json(path, {})
            if not isinstance(meta, dict):
                continue
            sid = str(meta.get("id") or path.stem)
            seasons[sid] = {"id": sid, "title": str(meta.get("title") or sid), "path": path.name}

    assets_file = root / "assets" / "assets.json"
    assets_raw = read_json(assets_file, {})
    if isinstance(assets_raw, dict):
        assets = {
            "items": dict(assets_raw.get("items") or {}),
            "seq": {str(k): int(v) for k, v in (assets_raw.get("seq") or {}).items()},
            "version": int(assets_raw.get("version") or 1),
        }

    return {
        "root": root,
        "characters": characters,
        "prompts": prompts,
        "images": images,
        "videos": videos,
        "episodes": episodes,
        "chapters": chapters,
        "seasons": seasons,
        "assets": assets,
    }


# ----------------------------------------------------------------------
# planning
# ----------------------------------------------------------------------
class MergePlan:
    def __init__(self, target: dict[str, Any], source: dict[str, Any], label: str) -> None:
        self.target = target
        self.source = source
        self.label = label
        self.maps: dict[str, dict[str, str]] = {kind: {} for kind in KIND_PREFIX}
        self.new: dict[str, list[dict[str, Any]]] = {kind: [] for kind in KIND_PREFIX}
        self.present: dict[str, list[str]] = {kind: [] for kind in KIND_PREFIX}
        self.cards_to_extend: list[tuple[str, list[str]]] = []
        self.asset_items: dict[str, dict[str, Any]] = {}
        self.superseded: list[str] = []
        self.warnings: list[str] = []


def _seq_of(item: dict[str, Any], kind: str) -> int:
    raw = item.get("seq")
    if raw:
        try:
            return int(raw)
        except (TypeError, ValueError):
            pass
    digits = re.sub(r"\D", "", str(item.get("id") or ""))
    return int(digits) if digits else 0


def next_seq(target: dict[str, Any], kind: str) -> int:
    return max((_seq_of(item, kind) for item in target[PLURAL[kind]].values()), default=0) + 1


def build_plan(target: dict[str, Any], source: dict[str, Any], label: str) -> MergePlan:
    plan = MergePlan(target, source, label)

    # ---- characters -------------------------------------------------
    target_titles = {item["title"]: cid for cid, item in target["characters"].items()}
    seq = next_seq(target, "character")
    for cid, item in source["characters"].items():
        existing = target_titles.get(item["title"])
        if existing:
            plan.maps["character"][cid] = existing
            plan.present["character"].append(f"{cid} {item['title']} -> {existing}（同名，保留目标版）")
            continue
        new_id = f"c{seq:04d}"
        seq += 1
        plan.maps["character"][cid] = new_id
        plan.new["character"].append({**item, "new_id": new_id})

    # ---- prompts ----------------------------------------------------
    prompt_titles = {item["title"]: pid for pid, item in target["prompts"].items()}
    seq = next_seq(target, "prompt")
    for pid, item in source["prompts"].items():
        existing = prompt_titles.get(item["title"])
        if existing:
            plan.maps["prompt"][pid] = existing
            plan.present["prompt"].append(f"{pid} {item['title']} -> {existing}（同名，保留目标版）")
            continue
        new_id = f"p{seq:04d}"
        seq += 1
        plan.maps["prompt"][pid] = new_id
        plan.new["prompt"].append({**item, "new_id": new_id})

    # ---- images -----------------------------------------------------
    image_hashes = {meta["_sha"]: iid for iid, meta in target["images"].items()}
    image_titles: dict[str, list[str]] = {}
    for iid, meta in target["images"].items():
        title = str(meta.get("title") or "")
        if title:
            image_titles.setdefault(title, []).append(iid)
    seq = next_seq(target, "image")
    for iid, meta in source["images"].items():
        existing = image_hashes.get(meta["_sha"])
        if existing:
            plan.maps["image"][iid] = existing
            plan.present["image"].append(f"{iid} {meta['_media']} -> {existing}（同图）")
            continue
        title = str(meta.get("title") or "")
        same_title = image_titles.get(title)
        if same_title:
            latest = max(target["images"][x].get("_mtime") or 0 for x in same_title)
            if (meta.get("_mtime") or 0) < latest:
                plan.maps["image"][iid] = same_title[0]
                plan.superseded.append(
                    f"{iid} {meta['_media']} -> 跳过（同名旧图，目标已有更新版本 {same_title[0]}）")
                continue
        new_id = f"i{seq:04d}"
        seq += 1
        plan.maps["image"][iid] = new_id
        image_hashes[meta["_sha"]] = new_id
        if same_title:
            image_titles.setdefault(title, []).append(new_id)
            plan.warnings.append(f"{iid} {meta['_media']} 与目标同名但内容不同，按新图导入 {new_id}")
        plan.new["image"].append({**meta, "new_id": new_id})

    # ---- videos -----------------------------------------------------
    video_hashes = {meta["_sha"]: vid for vid, meta in target["videos"].items()}
    seq = next_seq(target, "video")
    for vid, meta in source["videos"].items():
        existing = video_hashes.get(meta["_sha"])
        if existing:
            plan.maps["video"][vid] = existing
            plan.present["video"].append(f"{vid} {meta['_media']} -> {existing}（同片）")
            continue
        new_id = f"v{seq:04d}"
        seq += 1
        plan.maps["video"][vid] = new_id
        video_hashes[meta["_sha"]] = new_id
        plan.new["video"].append({**meta, "new_id": new_id})

    # ---- episodes ---------------------------------------------------
    episode_titles = {item["title"]: eid for eid, item in target["episodes"].items()}
    seq = max(next_seq(target, "episode"), next_seq(target, "chapter"))
    for eid, item in source["episodes"].items():
        existing = episode_titles.get(item["title"])
        if existing:
            plan.maps["episode"][eid] = existing
            plan.present["episode"].append(f"{eid} {item['title']} -> {existing}（同名，保留目标版）")
            continue
        new_id = f"ep{seq:04d}"
        seq += 1
        plan.maps["episode"][eid] = new_id
        plan.new["episode"].append({**item, "new_id": new_id})
        # pair the chapter with its episode number
        chapter_id = Path(item["chapter_file"]).stem if item["chapter_file"] else ""
        if chapter_id and chapter_id in source["chapters"] and chapter_id not in plan.maps["chapter"]:
            plan.maps["chapter"][chapter_id] = new_id

    # ---- chapters ---------------------------------------------------
    chapter_titles = {item["title"]: cid for cid, item in target["chapters"].items()}
    chapter_shas = {item["sha"]: cid for cid, item in target["chapters"].items() if item.get("sha")}
    for cid, item in source["chapters"].items():
        if cid in plan.maps["chapter"]:
            new_id = plan.maps["chapter"][cid]
            if new_id in target["chapters"]:
                clash = target["chapters"][new_id]["title"]
                plan.warnings.append(f"{cid} 章节与目标 {new_id}（{clash[:20]}）撞号，跳过")
                plan.maps["chapter"].pop(cid, None)
                continue
            plan.new["chapter"].append({**item, "new_id": new_id})
            continue
        existing = chapter_shas.get(item.get("sha") or "") or chapter_titles.get(item["title"])
        if existing:
            plan.maps["chapter"][cid] = existing
            plan.present["chapter"].append(f"{cid} -> {existing}（同文，保留目标版）")
            continue
        new_id = f"ep{seq:04d}"
        seq += 1
        plan.maps["chapter"][cid] = new_id
        plan.new["chapter"].append({**item, "new_id": new_id})

    # ---- seasons ----------------------------------------------------
    seq = next_seq(target, "season")
    for sid, item in source["seasons"].items():
        if sid in target["seasons"]:
            new_id = f"se{seq:04d}"
            seq += 1
            plan.warnings.append(f"{sid} 与目标同名，复制为 {new_id}")
        else:
            new_id = sid
        plan.maps["season"][sid] = new_id
        plan.new["season"].append({**item, "new_id": new_id})

    # ---- asset cards ------------------------------------------------
    target_assets = target["assets"]["items"]
    by_name = {
        (str(item.get("category") or ""), str(item.get("name") or "")): code
        for code, item in target_assets.items()
    }
    seqs = dict(target["assets"].get("seq") or {})
    for code, item in source["assets"]["items"].items():
        key = (str(item.get("category") or ""), str(item.get("name") or ""))
        if key in by_name:
            plan.maps.setdefault("asset", {})[code] = by_name[key]
            continue
        category = str(item.get("category") or "").upper() or "ASSET"
        current = seqs.get(category, 0)
        new_code = f"{category}-{current + 1:04d}"
        seqs[category] = current + 1
        plan.maps.setdefault("asset", {})[code] = new_code
        plan.asset_items[new_code] = {**item, "id": new_code, "code": new_code}

    # ---- leftover image links into existing cards -------------------
    # e.g. repo's 林见夏 card points at freshly imported character art.
    new_image_ids = {item["new_id"] for item in plan.new["image"]}
    for cid, item in source["characters"].items():
        mapped = plan.maps["character"].get(cid)
        if not mapped or mapped not in target["characters"]:
            continue
        target_card = target["characters"][mapped]
        have = set(target_card.get("refs") or [])
        extra: list[str] = []
        for ref in item.get("refs") or []:
            new_ref = plan.maps["image"].get(ref, ref)
            if new_ref in new_image_ids and new_ref not in have and new_ref not in extra:
                extra.append(new_ref)
        if extra:
            plan.cards_to_extend.append((mapped, extra))

    # ---- fold chapter ids into the episode namespace -----------------
    # chapters are named after their episode (ep0003.md <-> ep0003.json), so a
    # single episode map covers both when rewriting text.
    chapter_map = plan.maps.pop("chapter", {})
    merged_episodes = dict(chapter_map)
    merged_episodes.update(plan.maps.get("episode") or {})
    plan.maps["episode"] = merged_episodes

    # ---- asset code map for asset-card tokens -----------------------
    plan.maps["asset"] = plan.maps.get("asset", {})
    return plan


# ----------------------------------------------------------------------
# writing
# ----------------------------------------------------------------------
def write_plan(plan: MergePlan, *, apply: bool) -> dict[str, Any]:
    source: dict[str, Any] = plan.source
    root: Path = source["root"]
    target: dict[str, Any] = plan.target
    troot: Path = target["root"]
    maps = plan.maps
    stamp = now_iso()
    written: list[str] = []

    def rewrite(text: str) -> str:
        return apply_maps(text, maps)

    if apply:
        (troot / "characters").mkdir(parents=True, exist_ok=True)
        (troot / "prompts").mkdir(parents=True, exist_ok=True)
        (troot / "images").mkdir(parents=True, exist_ok=True)
        (troot / "thumbs").mkdir(parents=True, exist_ok=True)
        (troot / "videos").mkdir(parents=True, exist_ok=True)
        (troot / "episodes").mkdir(parents=True, exist_ok=True)
        (troot / "chapters").mkdir(parents=True, exist_ok=True)
        (troot / "seasons").mkdir(parents=True, exist_ok=True)

    # characters
    for item in plan.new["character"]:
        new_id = item["new_id"]
        seq = int(new_id[1:])
        _, rest, _suffix = split_stem(item["path"])
        name = f"{seq:04d}-{rest}.md"
        text = rewrite(item["text"])
        text = re.sub(r"^编号:.*$", f"编号: {new_id}", text, count=1, flags=re.M)
        text = re.sub(r"^序号:.*$", f"序号: {seq:04d}", text, count=1, flags=re.M)
        if apply:
            write_text_lf(troot / "characters" / name, text)
            written.append(f"characters/{name}")
        item["file"] = name

    # prompts
    for item in plan.new["prompt"]:
        new_id = item["new_id"]
        seq = int(new_id[1:])
        _, rest, _suffix = split_stem(item["path"])
        name = f"{seq:04d}-{rest}.md"
        text = rewrite(item["text"])
        text = re.sub(r"^编号:.*$", f"编号: {new_id}", text, count=1, flags=re.M)
        text = re.sub(r"^序号:.*$", f"序号: {seq:04d}", text, count=1, flags=re.M)
        if apply:
            write_text_lf(troot / "prompts" / name, text)
            written.append(f"prompts/{name}")
        item["file"] = name

    # images
    for item in plan.new["image"]:
        new_id = item["new_id"]
        seq = int(new_id[1:])
        old_media = root / "images" / item["_media"]
        _, rest, suffix = split_stem(item["_media"])
        new_media = f"{seq:04d}-{rest}{suffix}"
        new_thumb = f"{seq:04d}-{rest}.jpg"
        old_thumb = root / "thumbs" / f"{item['_stem']}.jpg"
        if apply:
            shutil.copy2(old_media, troot / "images" / new_media)
            if old_thumb.is_file():
                shutil.copy2(old_thumb, troot / "thumbs" / new_thumb)
            written.append(f"images/{new_media}")
        meta = {k: v for k, v in item.items()
                if not k.startswith("_") and k not in {"new_id"}}
        meta["id"] = new_id
        meta["seq"] = seq
        meta["file"] = new_media
        meta["thumb"] = new_thumb
        meta = json.loads(rewrite(json.dumps(meta, ensure_ascii=False)))
        if apply:
            dump_json(troot / "images" / f"{Path(new_media).stem}.json", meta)
        item["file"] = new_media

    # videos
    for item in plan.new["video"]:
        new_id = item["new_id"]
        seq = int(new_id[1:])
        old_media = root / "videos" / item["_media"]
        _, rest, suffix = split_stem(item["_media"])
        new_media = f"{seq:04d}-{rest}{suffix}"
        if apply:
            shutil.copy2(old_media, troot / "videos" / new_media)
            written.append(f"videos/{new_media}")
        meta = {k: v for k, v in item.items()
                if not k.startswith("_") and k not in {"new_id"}}
        meta["id"] = new_id
        meta["seq"] = seq
        meta["file"] = new_media
        meta = json.loads(rewrite(json.dumps(meta, ensure_ascii=False)))
        if apply:
            dump_json(troot / "videos" / f"{Path(new_media).stem}.json", meta)
        # frame stills are named after the source image id -> handled globally below
        item["file"] = new_media

    # frame stills (videos/frames/i0021-frame.png) follow the image map
    frame_dir = root / "videos" / "frames"
    if frame_dir.is_dir():
        for frame in sorted(frame_dir.glob("*-frame.png")):
            token = frame.name.split("-frame", 1)[0]
            mapped = maps["image"].get(token)
            if not mapped:
                continue
            if apply:
                (troot / "videos" / "frames").mkdir(parents=True, exist_ok=True)
                shutil.copy2(frame, troot / "videos" / "frames" / f"{mapped}-frame.png")
            written.append(f"videos/frames/{mapped}-frame.png")

    # episodes
    for item in plan.new["episode"]:
        new_id = item["new_id"]
        text = rewrite(read_text(root / "episodes" / item["path"]))
        text = re.sub(
            r'"id"\s*:\s*"([^"]*)"',
            lambda m: f'"id": "{new_id}"' if m.group(1) == item["id"] else m.group(0),
            text,
        )
        if apply:
            dump_name = f"{new_id}.json"
            write_text_lf(troot / "episodes" / dump_name, text)
            written.append(f"episodes/{dump_name}")
            if item.get("dir"):
                shutil.copytree(item["dir"], troot / "episodes" / new_id, dirs_exist_ok=True)
                written.append(f"episodes/{new_id}/")
        item["file"] = f"{new_id}.json"

    # chapters
    for item in plan.new["chapter"]:
        new_id = item["new_id"]
        text = rewrite(read_text(root / "chapters" / item["path"]))
        if apply:
            write_text_lf(troot / "chapters" / f"{new_id}.md", text)
            written.append(f"chapters/{new_id}.md")
        item["file"] = f"{new_id}.md"

    # seasons
    for item in plan.new["season"]:
        new_id = item["new_id"]
        text = rewrite(read_text(root / "seasons" / item["path"]))
        text = text.replace(f'"id": "{item["id"]}"', f'"id": "{new_id}"')
        if apply:
            write_text_lf(troot / "seasons" / f"{new_id}.json", text)
            old_dir = root / "seasons" / item["id"]
            if old_dir.is_dir():
                shutil.copytree(old_dir, troot / "seasons" / new_id, dirs_exist_ok=True)
            written.append(f"seasons/{new_id}.json")
        item["file"] = f"{new_id}.json"

    # extra image links into cards that already existed
    for cid, extra in plan.cards_to_extend:
        if not apply:
            written.append(f"characters/{cid} += {', '.join(extra)}")
            continue
        card = target["characters"][cid]
        path = troot / "characters" / card["path"]
        text = read_text(path)
        match = re.search(r"^参考图:\s*(.*)$", text, re.M)
        if match:
            have = [x for x in TOKEN_RES["image"].findall(match.group(1))]
            merged = have + [x for x in extra if x not in have]
            text = re.sub(r"^参考图:.*$", "参考图: " + ", ".join(merged), text, count=1, flags=re.M)
        else:
            text = text.replace(
                "\n## ", "\n参考图: " + ", ".join(extra) + "\n\n## ", 1)
        text = re.sub(r"^更新:.*$", f"更新: {stamp}", text, count=1, flags=re.M)
        write_text_lf(path, text)
        written.append(f"characters/{card['path']} += {', '.join(extra)}")

    # asset cards
    if plan.asset_items:
        merged = dict(target["assets"]["items"])
        merged.update(plan.asset_items)
        merged = json.loads(rewrite(json.dumps(merged, ensure_ascii=False)))
        seqs = dict(target["assets"].get("seq") or {})
        for code in plan.asset_items:
            category = code.rsplit("-", 1)[0]
            seqs[category] = max(seqs.get(category, 0), int(code.rsplit("-", 1)[1]))
        if apply:
            dump_json(troot / "assets" / "assets.json",
                      {"version": target["assets"].get("version", 1),
                       "seq": seqs, "items": merged})
            written.append("assets/assets.json")

    # taxonomy (additive)
    tax_source = read_json(root / "taxonomy.json", None)
    tax_target = read_json(troot / "taxonomy.json", None)
    added_values = 0
    if isinstance(tax_source, dict) and isinstance(tax_target, dict):
        src_dims = {str(d.get("id")): d for d in tax_source.get("dimensions") or [] if isinstance(d, dict)}
        tgt_dims = {str(d.get("id")): d for d in tax_target.get("dimensions") or [] if isinstance(d, dict)}
        for dim_id, dim in src_dims.items():
            if dim_id not in tgt_dims:
                continue
            have = {str(v.get("name")) for v in tgt_dims[dim_id].get("values") or [] if isinstance(v, dict)}
            for value in dim.get("values") or []:
                if isinstance(value, dict) and str(value.get("name")) not in have:
                    tgt_dims[dim_id].setdefault("values", []).append(value)
                    added_values += 1
        if added_values and apply:
            dump_json(troot / "taxonomy.json", tax_target)
            written.append("taxonomy.json")

    return {"written": written, "taxonomy_values_added": added_values}


# ----------------------------------------------------------------------
# bookkeeping
# ----------------------------------------------------------------------
def absorb(target: dict[str, Any], plan: MergePlan) -> None:
    """Fold a finished plan into the in-memory target so numbering continues.

    Without this a dry run would restart every source at the same next number,
    and the printed plan would not match what ``--apply`` actually wrote.
    """
    for item in plan.new["character"]:
        target["characters"][item["new_id"]] = {
            "id": item["new_id"], "seq": int(item["new_id"][1:]),
            "title": item["title"], "path": item.get("file", ""),
            "refs": item.get("refs") or [],
        }
    for item in plan.new["prompt"]:
        target["prompts"][item["new_id"]] = {
            "id": item["new_id"], "seq": int(item["new_id"][1:]),
            "title": item["title"], "path": item.get("file", ""),
        }
    for item in plan.new["image"]:
        target["images"][item["new_id"]] = {
            **item, "id": item["new_id"], "seq": int(item["new_id"][1:]),
        }
    for item in plan.new["video"]:
        target["videos"][item["new_id"]] = {
            **item, "id": item["new_id"], "seq": int(item["new_id"][1:]),
        }
    for item in plan.new["episode"]:
        target["episodes"][item["new_id"]] = {
            "id": item["new_id"], "title": item["title"], "path": item.get("file", ""),
            "dir": None, "chapter_file": "",
        }
    for item in plan.new["chapter"]:
        target["chapters"][item["new_id"]] = {
            "id": item["new_id"], "title": item["title"], "path": item.get("file", ""),
        }
    for item in plan.new["season"]:
        target["seasons"][item["new_id"]] = {
            "id": item["new_id"], "title": item["title"], "path": item.get("file", ""),
        }
    if plan.asset_items:
        target["assets"]["items"].update(plan.asset_items)


# ----------------------------------------------------------------------
# validation
# ----------------------------------------------------------------------
def validate(root: Path) -> dict[str, Any]:
    vault = scan_vault(root)
    known = {
        "character": set(vault["characters"]),
        "prompt": set(vault["prompts"]),
        "image": set(vault["images"]),
        "video": set(vault["videos"]),
        "episode": set(vault["episodes"]) | set(vault["chapters"]),
        "season": set(vault["seasons"]),
    }
    dangling: list[str] = []
    files = (
        sorted((root / "characters").glob("*.md"))
        + sorted((root / "prompts").glob("*.md"))
        + sorted((root / "episodes").glob("ep*.json"))
        + sorted((root / "chapters").glob("ep*.md"))
    )
    for path in files:
        if ".bak" in path.name:
            continue
        text = read_text(path)
        for kind, pattern in TOKEN_RES.items():
            for token in set(pattern.findall(text)):
                if token not in known[kind]:
                    dangling.append(f"{path.name}: {token}")
    return {
        "counts": {kind: len(items) for kind, items in known.items()},
        "dangling": dangling,
        "media": {
            "images": len(vault["images"]),
            "videos": len(vault["videos"]),
        },
    }


# ----------------------------------------------------------------------
# cli
# ----------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="合并多个暗房 vault（默认只出计划）")
    parser.add_argument("--target", required=True, help="目标库（最新版本）")
    parser.add_argument("--source", action="append", default=[], help="待并入的库，可重复")
    parser.add_argument("--apply", action="store_true", help="真正写入")
    parser.add_argument("--report", default="", help="把计划/结果写成 JSON")
    args = parser.parse_args(argv)

    target_root = Path(args.target).expanduser().resolve()
    if not target_root.is_dir():
        print(f"目标库不存在：{target_root}", file=sys.stderr)
        return 2

    target = scan_vault(target_root)
    report: dict[str, Any] = {"target": str(target_root), "apply": bool(args.apply), "sources": []}

    for raw in args.source:
        src_root = Path(raw).expanduser().resolve()
        if not src_root.is_dir():
            print(f"跳过不存在的库：{src_root}", file=sys.stderr)
            continue
        source = scan_vault(src_root)
        plan = build_plan(target, source, src_root.name)
        result = write_plan(plan, apply=args.apply)
        absorb(target, plan)

        entry = {
            "source": str(src_root),
            "new": {
                kind: [{"id": item["new_id"], "title": item.get("title") or item.get("_media") or item.get("file")}
                       for item in items]
                for kind, items in plan.new.items() if items
            },
            "present": {kind: items for kind, items in plan.present.items() if items},
            "asset_cards": plan.asset_items,
            "cards_extended": [{"card": cid, "images": extra} for cid, extra in plan.cards_to_extend],
            "superseded": plan.superseded,
            "warnings": plan.warnings,
            "result": result,
        }
        report.setdefault("sources", []).append(entry)

        print(f"\n=== 源：{src_root}")
        for kind, items in plan.new.items():
            if items:
                names = ", ".join(f"{i['new_id']} {i.get('title') or i.get('_media') or i.get('file') or ''}".strip()
                                  for i in items)
                print(f"  新增 {kind}：{names}")
        for kind, items in plan.present.items():
            if items:
                print(f"  已存在 {kind}：{len(items)} 项（跳过）")
        if plan.cards_to_extend:
            for cid, extra in plan.cards_to_extend:
                print(f"  补图到卡片 {cid}：{', '.join(extra)}")
        if plan.superseded:
            print(f"  同名旧图（跳过，目标已有更新版本）：{len(plan.superseded)} 张")
            for row in plan.superseded:
                print(f"    - {row}")
        if plan.asset_items:
            print(f"  新增资产卡：{', '.join(plan.asset_items)}")
        for warning in plan.warnings:
            print(f"  ! {warning}")
        if args.apply:
            print(f"  已写入 {len(result['written'])} 个文件")

        if args.apply:
            # keep the in-memory target in sync so the next source sees the merge
            target = scan_vault(target_root)

        if args.apply:
            # keep the in-memory target in sync so the next source sees the merge
            target = scan_vault(target_root)

    report["validation"] = validate(target_root)
    if not args.apply:
        report["validation"]["counts"] = {
            "character": len(target["characters"]),
            "prompt": len(target["prompts"]),
            "image": len(target["images"]),
            "video": len(target["videos"]),
            "episode": len(target["episodes"]),
            "season": len(target["seasons"]),
            "chapter": len(target["chapters"]),
            "asset_card": len(target["assets"]["items"]),
        }
        report["validation"]["note"] = "dry-run：计数为计划合并后"
    if args.report:
        Path(args.report).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n=== 合并后清点" + ("（计划）" if not args.apply else ""))
    print(json.dumps(report["validation"]["counts"], ensure_ascii=False, indent=2))
    if report["validation"]["dangling"]:
        print("!! 悬空引用：")
        for row in report["validation"]["dangling"][:40]:
            print("   ", row)
    else:
        print("悬空引用：无")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

# -*- coding: utf-8 -*-
"""Pack a folder of character sheets into one compressed, random-access archive.

Why not just zip the PNGs: PNG is already deflated, so a zip saves ~2%.
The saving comes from re-encoding to WebP (q90 keeps ~90% of the bytes away
with no visible difference at viewing size).  The archive is a *plain* zip
with ZIP_STORED entries so the server can seek straight to one image and hand
the bytes to the browser — no extraction step at runtime.

    python tools/pack_tool.py plan   --src "<人物包目录>"
    python tools/pack_tool.py build  --src "<人物包目录>" --out vault\\packs [--workers 6]
    python tools/pack_tool.py verify --pack vault\\packs\\xxx.zip [--src "<人物包目录>"]
    python tools/pack_tool.py prune  --pack vault\\packs\\xxx.zip --src "<人物包目录>" --yes
    python tools/pack_tool.py list   --out vault\\packs

Entry layout inside the zip::

    manifest.json          index for the UI (groups + items, no prompt bodies)
    full/<key>.webp        q90, original pixel size
    thumb/<key>.webp       <= 720px wide, q80
    prompt/<key>.json      {"pos": "...", "neg": "..."} when a prompt was found
"""

from __future__ import annotations

import argparse
import io
import json
import math
import os
import re
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

GENERIC_PARTS = {"三视图", "人物资料卡", "提示词", "图片", "图", "资料卡", "人物资料"}
POS_RE = re.compile(r"正向提示词[^\n]{0,12}[:：]?")
NEG_RE = re.compile(r"负面?提示词[^\n]{0,12}[:：]?")
RANGE_RE = re.compile(r"(\d{1,4})\s*[-~－—–]\s*(\d{1,4})")
LEAD_NUM_RE = re.compile(r"^(\d{1,4})")
BATCH_NOISE = ("这是", "正向提示词和负向提示词", "给我生成", "根据我给出")


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def natkey(name: str):
    return [int(part) if part.isdigit() else part.casefold() for part in re.split(r"(\d+)", name)]


def read_text(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def slugify(text: str, limit: int = 60) -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fa5\-]+", "-", str(text)).strip("-_")
    return cleaned[:limit] or "pack"


def clean_label(rel_parts: list[str], fallback: str = "") -> str:
    kept = [part for part in rel_parts if part not in GENERIC_PARTS]
    if kept:
        return " / ".join(kept)
    return fallback or " / ".join(rel_parts)


# ---------------------------------------------------------------------------
# prompt parsing
# ---------------------------------------------------------------------------
def parse_prompt_blocks(text: str) -> list[dict]:
    """Split one .txt into per-character {pos, neg} blocks.

    Two layouts exist in the pack: labelled (正向提示词：/负面提示词：) and plain
    paragraphs separated by blank lines (7套国漫 3D sets).
    """
    blocks: list[dict] = []
    marks = list(POS_RE.finditer(text))
    if marks:
        for index, match in enumerate(marks):
            start = match.end()
            stop = marks[index + 1].start() if index + 1 < len(marks) else len(text)
            chunk = text[start:stop]
            neg = NEG_RE.search(chunk)
            positive = (chunk[: neg.start()] if neg else chunk).strip()
            negative = (chunk[neg.end():] if neg else "").strip()
            if len(positive) < 40:
                continue
            blocks.append({"pos": positive, "neg": negative})
        return blocks

    for chunk in re.split(r"\n\s*\n", text):
        chunk = chunk.strip()
        if len(chunk) < 120 or chunk.startswith(BATCH_NOISE):
            continue
        blocks.append({"pos": chunk, "neg": ""})
    return blocks


ROLE_RE = re.compile(r"[^，、。；\n]{2,10}(?:男主|女主|配角|反派|主角|角色)")
STYLE_HINTS = ("短剧", "8K", "摄影", "海报", "风男主", "风女主", "CG", "建模", "超高清", "人像")


def summarize_prompt(text: str) -> tuple[str, str]:
    """Pull a short human label and one-line excerpt out of a prompt body."""
    sentences = [part.strip() for part in re.split(r"[。\n]", str(text or "")) if part.strip()]
    excerpt = ""
    for sentence in sentences[:6]:
        if ROLE_RE.search(sentence):
            excerpt = sentence[:90]
            break
    if not excerpt:
        excerpt = (sentences[0] if sentences else "")[:90]
    for segment in (part.strip() for part in re.split(r"[，,]", excerpt)):
        if not 2 <= len(segment) <= 8:
            continue
        if "岁" in segment or "左右" in segment:
            continue
        if any(hint in segment for hint in STYLE_HINTS):
            continue
        start = excerpt.find(segment)
        trimmed = excerpt[start:] if start > 0 else excerpt
        return segment, trimmed[:90]
    return "", excerpt


def collect_prompts(leaf: Path, pack_root: Path) -> list[tuple[int | None, list[dict]]]:
    """Return [(start_index|None, blocks)] for every .txt that belongs to a leaf."""
    candidates: list[Path] = []
    for where in (leaf, leaf / "提示词", leaf.parent / "提示词", leaf.parent):
        if not where.is_dir():
            continue
        for path in sorted(where.glob("*.txt")):
            if path not in candidates:
                candidates.append(path)
    out: list[tuple[int | None, list[dict]]] = []
    for path in sorted(candidates, key=lambda p: natkey(p.name)):
        blocks = parse_prompt_blocks(read_text(path))
        if not blocks:
            continue
        start = None
        match = RANGE_RE.search(path.stem)
        if match:
            low, high = int(match.group(1)), int(match.group(2))
            if high >= low and high - low + 1 == len(blocks):
                start = low
        out.append((start, blocks))
    return out


def assign_prompts(entries: list[tuple[int | None, list[dict]]], count: int) -> dict[int, dict]:
    """Map 1-based character index -> prompt block."""
    mapping: dict[int, dict] = {}
    cursor = 1
    for start, blocks in entries:
        base = start if start is not None else cursor
        for offset, block in enumerate(blocks):
            index = base + offset
            if 1 <= index <= count and index not in mapping:
                mapping[index] = block
        cursor = base + len(blocks)
    return mapping


# ---------------------------------------------------------------------------
# discovery
# ---------------------------------------------------------------------------
def find_leaves(root: Path) -> list[Path]:
    leaves = []
    for current, _dirs, files in os.walk(root):
        if any(name.lower().endswith(".png") for name in files):
            leaves.append(Path(current))
    return sorted(leaves, key=lambda p: natkey(str(p.relative_to(root))))


def scan(src: Path) -> list[dict]:
    """Build the in-memory plan for a pack source folder."""
    groups: list[dict] = []
    items: list[dict] = []
    for leaf in find_leaves(src):
        pngs = sorted((p for p in leaf.glob("*.png")), key=lambda p: natkey(p.name))
        if not pngs:
            continue
        rel_parts = list(leaf.relative_to(src).parts)
        label = clean_label(rel_parts, src.name)
        gid = f"g{len(groups) + 1:02d}"
        prompts = assign_prompts(collect_prompts(leaf, src), len(pngs))
        group = {"key": gid, "label": label, "path": "/".join(rel_parts), "count": len(pngs)}
        groups.append(group)
        for seq, png in enumerate(pngs, start=1):
            key = f"{gid}-{seq:04d}"
            block = prompts.get(seq) or {}
            items.append(
                {
                    "id": key,
                    "group": gid,
                    "index": seq,
                    "cat": rel_parts[0] if len(rel_parts) > 1 else label,
                    "title": f"{seq:03d}",
                    "src": str(png.relative_to(src)).replace("\\", "/"),
                    "prompt": block or None,
                }
            )
    return {"groups": groups, "items": items}


# ---------------------------------------------------------------------------
# encoding (runs in worker processes)
# ---------------------------------------------------------------------------
def encode_one(job: tuple[str, int, int]) -> dict:
    """PNG -> (full webp bytes, thumb webp bytes, w, h, crc-ish size)."""
    from PIL import Image

    path, quality, thumb_width = job
    raw = Path(path).read_bytes()
    with Image.open(io.BytesIO(raw)) as opened:
        image = opened.convert("RGB")
        width, height = image.size
        full = io.BytesIO()
        image.save(full, "WEBP", quality=quality, method=6)
        thumb_src = image
        if width > thumb_width:
            ratio = thumb_width / float(width)
            thumbsize = (thumb_width, max(1, int(round(height * ratio))))
            thumb_src = image.resize(thumbsize, Image.Resampling.LANCZOS)
        thumb = io.BytesIO()
        thumb_src.save(thumb, "WEBP", quality=80, method=4)
        return {
            "src": path,
            "ok": True,
            "w": width,
            "h": height,
            "full": full.getvalue(),
            "thumb": thumb.getvalue(),
        }


def encode_one_safe(job):
    try:
        return encode_one(job)
    except Exception as exc:  # noqa: BLE001
        return {"src": job[0], "ok": False, "error": repr(exc)}


# ---------------------------------------------------------------------------
# build
# ---------------------------------------------------------------------------
def build(src: Path, out_dir: Path, quality: int = 90, thumb_width: int = 720, workers: int = 0) -> Path:
    from PIL import Image  # noqa: F401  (fail fast if Pillow is missing)

    plan = scan(src)
    if not plan["items"]:
        raise SystemExit(f"没有找到 PNG：{src}")
    out_dir.mkdir(parents=True, exist_ok=True)
    pack_id = slugify(src.name, 48)
    target = out_dir / f"{pack_id}.zip"
    tmp = target.with_suffix(".zip.part")
    workers = workers or max(1, min(8, (os.cpu_count() or 4) - 1))

    total = len(plan["items"])
    print(f"源目录  {src}")
    print(f"输出    {target}")
    print(f"分组    {len(plan['groups'])} 组 / {total} 张  质量 q{quality}  缩略宽 {thumb_width}  {workers} 进程")
    started = time.time()
    manifest_items: list[dict] = []
    failed: list[str] = []
    done = 0
    bytes_in = bytes_out = 0

    by_src = {str((src / item["src"]).resolve()): item for item in plan["items"]}
    jobs = [(path, quality, thumb_width) for path in by_src]
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED, allowZip64=True) as archive:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            pending = {}
            job_iter = iter(jobs)
            for _ in range(min(workers * 2, total)):
                job = next(job_iter, None)
                if job is None:
                    break
                pending[pool.submit(encode_one_safe, job)] = job
            while pending:
                for future in as_completed(list(pending)):
                    pending.pop(future, None)
                    result = future.result()
                    nxt = next(job_iter, None)
                    if nxt is not None:
                        pending[pool.submit(encode_one_safe, nxt)] = nxt
                    done += 1
                    if not result.get("ok"):
                        failed.append(result.get("src") or "?")
                        print(f"  [{done}/{total}] 失败 {result.get('error')}")
                        continue
                    item = by_src.get(result["src"])
                    if item is None:
                        failed.append(result.get("src") or "?")
                        continue
                    key = item["id"]
                    full_name = f"full/{key}.webp"
                    thumb_name = f"thumb/{key}.webp"
                    archive.writestr(full_name, result["full"])
                    archive.writestr(thumb_name, result["thumb"])
                    bytes_in += Path(result["src"]).stat().st_size
                    bytes_out += len(result["full"]) + len(result["thumb"])
                    record = {
                        "id": key,
                        "g": item["group"],
                        "cat": item["cat"],
                        "idx": item["index"],
                        "title": item["title"],
                        "w": result["w"],
                        "h": result["h"],
                        "f": full_name,
                        "fs": len(result["full"]),
                        "th": thumb_name,
                        "ts": len(result["thumb"]),
                        "src": item["src"],
                    }
                    if item.get("prompt"):
                        prompt_name = f"prompt/{key}.json"
                        body = json.dumps(item["prompt"], ensure_ascii=False).encode("utf-8")
                        archive.writestr(prompt_name, body)
                        record["p"] = prompt_name
                        record["plen"] = len(item["prompt"].get("pos") or "")
                        name, excerpt = summarize_prompt(item["prompt"].get("pos") or "")
                        if name:
                            record["tn"] = name
                        if excerpt:
                            record["ex"] = excerpt
                    manifest_items.append(record)
                    if done % 20 == 0 or done == total:
                        rate = done / max(0.001, time.time() - started)
                        eta = (total - done) / max(0.001, rate)
                        print(f"  [{done}/{total}] {rate:4.1f} 张/秒  预计剩余 {eta:3.0f}s", flush=True)

        manifest = {
            "id": pack_id,
            "title": src.name,
            "version": 1,
            "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "source": str(src),
            "quality": quality,
            "groups": plan["groups"],
            "items": sorted(manifest_items, key=lambda r: r["id"]),
        }
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

    os.replace(tmp, target)
    elapsed = time.time() - started
    size = target.stat().st_size
    print("")
    print(f"完成  {size / 1e9:.2f} GB  ({bytes_in / 1e9:.2f} GB 源 → {size / bytes_in * 100 if bytes_in else 0:.1f}%)")
    print(f"耗时  {elapsed / 60:.1f} 分钟   失败 {len(failed)}")
    print(f"manifest 条目 {len(manifest_items)} / 计划 {total}")
    if failed:
        print("失败清单（先不删原图）：")
        for path in failed[:20]:
            print("  ", path)
    return target


# ---------------------------------------------------------------------------
# verify / prune
# ---------------------------------------------------------------------------
def _psnr(a, b) -> float:
    import numpy as np

    x = np.asarray(a, dtype=np.float32)
    y = np.asarray(b, dtype=np.float32)
    mse = float(np.mean((x - y) ** 2))
    return 99.0 if mse <= 0 else 10.0 * math.log10(255.0 * 255.0 / mse)


def verify(pack: Path, src: Path | None = None, sample: int = 0) -> dict:
    """Check every entry's CRC/length, then decode a sample and compare with the source.

    ``sample=0`` decodes everything (slow but exhaustive); any other number decodes
    roughly that many evenly spaced images for the PSNR check.
    """
    from PIL import Image

    report = {"pack": str(pack), "items": 0, "missing_entry": [], "size_mismatch": [],
              "decode_fail": [], "psnr": [], "source_missing": []}
    with zipfile.ZipFile(pack) as archive:
        names = set(archive.namelist())
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        items = manifest["items"]
        report["items"] = len(items)
        # 1) every entry: present, readable (zipfile validates CRC), expected byte length
        for item in items:
            for key, size_key in (("f", "fs"), ("th", "ts")):
                name = item.get(key)
                if not name or name not in names:
                    report["missing_entry"].append(f"{item['id']}:{key}")
                    continue
                try:
                    data = archive.read(name)
                except Exception as exc:  # noqa: BLE001
                    report["decode_fail"].append(f"{item['id']}:{key} {exc!r}")
                    continue
                if size_key in item and len(data) != item[size_key]:
                    report["size_mismatch"].append(f"{item['id']}:{key}")
        # 2) sampled decode + PSNR against the original PNG
        step = max(1, len(items) // sample) if sample else 1
        targets = items[::step]
        for item in targets:
            if item["f"] not in names:
                continue
            try:
                with Image.open(io.BytesIO(archive.read(item["f"]))) as image:
                    if image.size != (item["w"], item["h"]):
                        report["size_mismatch"].append(item["id"])
                    if src:
                        source = src / item["src"]
                        if not source.is_file():
                            report["source_missing"].append(item["src"])
                        else:
                            with Image.open(source) as original:
                                report["psnr"].append(_psnr(image.convert("RGB"), original.convert("RGB")))
            except Exception as exc:  # noqa: BLE001
                report["decode_fail"].append(f"{item['id']}: {exc!r}")
    values = report["psnr"]
    if values:
        values.sort()
        report["psnr_min"] = round(values[0], 2)
        report["psnr_mean"] = round(sum(values) / len(values), 2)
        report["psnr_p05"] = round(values[max(0, int(len(values) * 0.05) - 1)], 2)
    return report


def prune(pack: Path, src: Path, assume_yes: bool = False) -> None:
    with zipfile.ZipFile(pack) as archive:
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
    paths = [(src / item["src"]) for item in manifest["items"]]
    existing = [p for p in paths if p.is_file()]
    total = sum(p.stat().st_size for p in existing)
    print(f"将删除 {len(existing)} 个原图 / {total / 1e9:.2f} GB")
    if not assume_yes:
        answer = input("确认删除？输入 yes 继续：").strip().lower()
        if answer != "yes":
            print("已取消。")
            return
    removed = 0
    for path in existing:
        try:
            path.unlink()
            removed += 1
        except OSError as exc:
            print("  跳过", path.name, exc)
    # drop empty leaf folders, keep the top folder (may hold other content)
    for folder in sorted({p.parent for p in existing}, key=lambda p: -len(str(p))):
        try:
            if folder != src and folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()
        except OSError:
            pass
    print(f"已删除 {removed} 个原图，释放约 {total / 1e9:.2f} GB")


# ---------------------------------------------------------------------------
# cli
# ---------------------------------------------------------------------------
def cmd_plan(args) -> None:
    src = Path(args.src)
    plan = scan(src)
    files = [src / item["src"] for item in plan["items"]]
    total = sum(p.stat().st_size for p in files if p.is_file())
    paired = sum(1 for item in plan["items"] if item.get("prompt"))
    print(f"源目录 {src}")
    print(f"分组 {len(plan['groups'])} 个 / 角色 {len(plan['items'])} 张 / 原图 {total / 1e9:.2f} GB")
    print(f"提示词配对 {paired} / {len(plan['items'])}")
    for group in plan["groups"]:
        members = [i for i in plan["items"] if i["group"] == group["key"]]
        hit = sum(1 for i in members if i.get("prompt"))
        avg = sum((src / i["src"]).stat().st_size for i in members) / max(1, len(members))
        print(f"  {group['key']} {group['label'][:44]:<46} {len(members):4d} 张  提示词 {hit:4d}  均 {avg / 1e6:.2f} MB")
    if plan["items"]:
        sample_item = plan["items"][0]
        if sample_item.get("prompt"):
            print("\n提示词样例 #1:")
            print("  正向:", (sample_item["prompt"]["pos"] or "")[:120], "…")
            print("  负面:", (sample_item["prompt"]["neg"] or "")[:80] or "（无）")


def cmd_list(args) -> None:
    out = Path(args.out)
    if not out.is_dir():
        print("目录不存在：", out)
        return
    for path in sorted(out.glob("*.zip")):
        try:
            with zipfile.ZipFile(path) as archive:
                manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
            print(f"{path.name:<40} {path.stat().st_size / 1e9:6.2f} GB  {len(manifest['items']):5d} 张  {manifest['title']}")
        except Exception as exc:  # noqa: BLE001
            print(f"{path.name:<40} 读取失败 {exc!r}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="人物三视图资源包工具")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_plan = sub.add_parser("plan", help="只扫描并报告，不写盘")
    p_plan.add_argument("--src", required=True)
    p_plan.set_defaults(func=cmd_plan)

    p_build = sub.add_parser("build", help="转码并打包")
    p_build.add_argument("--src", required=True)
    p_build.add_argument("--out", required=True)
    p_build.add_argument("--quality", type=int, default=90)
    p_build.add_argument("--thumb", type=int, default=720)
    p_build.add_argument("--workers", type=int, default=0)
    p_build.set_defaults(func=lambda a: build(Path(a.src), Path(a.out), a.quality, a.thumb, a.workers))

    p_verify = sub.add_parser("verify", help="回读校验（解码 + PSNR）")
    p_verify.add_argument("--pack", required=True)
    p_verify.add_argument("--src")
    p_verify.add_argument("--sample", type=int, default=0)
    p_verify.set_defaults(
        func=lambda a: print(json.dumps(verify(Path(a.pack), Path(a.src) if a.src else None, a.sample),
                                       ensure_ascii=False, indent=2))
    )

    p_prune = sub.add_parser("prune", help="删除已入包的原图")
    p_prune.add_argument("--pack", required=True)
    p_prune.add_argument("--src", required=True)
    p_prune.add_argument("--yes", action="store_true")
    p_prune.set_defaults(func=lambda a: prune(Path(a.pack), Path(a.src), a.yes))

    p_list = sub.add_parser("list", help="列出已有包")
    p_list.add_argument("--out", required=True)
    p_list.set_defaults(func=cmd_list)

    args = parser.parse_args(argv)
    args.func(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

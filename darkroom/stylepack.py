"""把「电影风格 / 导演调色」PDF 转成可选的画风预设。

素材里每套风格都是同一套结构（摄影机 / 胶片 / 滤镜 / 焦距 / 光圈 / 提示词后缀），
导演档多几段中文说明。解析成 styles.py 认的预设后，前端画风下拉里就能直接选，
不用手工抄提示词。

用法：
    python -m darkroom.stylepack import --pdf "15 位电影导演调色风格 AI 提示词模板.pdf" --pack 导演调色
    python -m darkroom.stylepack list
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

BLOCK_RE = re.compile(r"(?m)^\s*(\d{1,2})[.．、]\s*(.+?)\s*$")
SUFFIX_RE = re.compile(r"提\s*示\s*词\s*后\s*缀\s*(?:Prompt\s*Suffix)?\s*[：:]\s*(.+)", re.S)
FIELD_RE = {
    "camera": re.compile(r"摄\s*影\s*机\s*(?:Camera)?\s*[：:]\s*(.+)"),
    "stock": re.compile(r"胶\s*片\s*制\s*式\s*(?:Film\s*Stock)?\s*[：:]\s*(.+)"),
    "filter": re.compile(r"滤\s*镜\s*(?:Filter)?\s*[：:]\s*(.+)"),
    "focal": re.compile(r"焦\s*距\s*(?:Focal\s*Length)?\s*[：:]\s*(.+)"),
    "aperture": re.compile(r"光\s*圈\s*(?:Aperture)?\s*[：:]\s*(.+)"),
    "core": re.compile(r"核\s*心\s*风\s*格\s*[：:]\s*(.+)"),
    "look": re.compile(r"视\s*觉\s*特\s*征\s*[：:]\s*(.+)"),
    "grade": re.compile(r"调\s*色\s*启\s*示\s*[：:]\s*(.+)"),
    "works": re.compile(r"代\s*表\s*作\s*[：:]\s*(.+)"),
}

ANIME_WORDS = ("anime", "cel shading", "hand-drawn", "ghibli", "manga", "2d")
PHOTO_NEGATIVE = "卡通，插画，动漫，3D 渲染，塑料感，建模感，磨皮过度"
ANIME_NEGATIVE = "实拍，真实皮肤纹理，照片，3D 渲染，塑料感"


def _clean(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip(" ：:。\n\t")


def _slug(text: str, index: int) -> str:
    ascii_part = re.sub(r"[^A-Za-z0-9]+", "-", text or "").strip("-").lower()
    if not ascii_part:
        ascii_part = "style"
    return f"pack-{index:02d}-{ascii_part[:40]}"


def _split_blocks(text: str) -> list[tuple[str, str]]:
    """按「1. 名字（English）」切块，返回 (标题, 正文)。"""
    matches = list(BLOCK_RE.finditer(text))
    blocks: list[tuple[str, str]] = []
    for position, match in enumerate(matches):
        end = matches[position + 1].start() if position + 1 < len(matches) else len(text)
        blocks.append((match.group(2).strip(), text[match.end():end]))
    return blocks


def _name_parts(title: str) -> tuple[str, str]:
    match = re.match(r"(.+?)[（(](.+?)[）)]\s*$", title)
    if match:
        return _clean(match.group(1)), _clean(match.group(2))
    return _clean(title), ""


def parse_style_text(text: str, *, pack: str = "AIGC 风格包") -> list[dict[str, Any]]:
    """把一份风格 PDF 的文本解析成预设列表。"""
    presets: list[dict[str, Any]] = []
    for index, (title, body) in enumerate(_split_blocks(text), start=1):
        cn_name, en_name = _name_parts(title)
        if not cn_name:
            continue
        fields: dict[str, str] = {}
        suffix_match = SUFFIX_RE.search(body)
        suffix = _clean(suffix_match.group(1)) if suffix_match else ""
        head = body[: suffix_match.start()] if suffix_match else body
        for key, pattern in FIELD_RE.items():
            match = pattern.search(head)
            if match:
                fields[key] = _clean(match.group(1))
        if not suffix and not fields.get("core"):
            continue
        is_anime = any(word in suffix.lower() for word in ANIME_WORDS)
        core = fields.get("core", "")
        look = fields.get("look", "")
        grade = fields.get("grade", "")
        visual_bits = [f"{pack}·{cn_name}" if pack else cn_name]
        if core:
            visual_bits.append(core)
        if look:
            visual_bits.append(look)
        visual = "；".join(bit for bit in visual_bits if bit)[:260]
        character = "；".join(
            bit
            for bit in (
                f"媒材：{'赛璐璐/手绘动画' if is_anime else '电影摄影实拍'}",
                f"质感：{'干净色块与勾线' if is_anime else '胶片颗粒与真实皮肤纹理'}",
                f"光：{grade or '按风格锚定的光影与色调'}",
            )
            if bit
        )
        scene = "；".join(
            bit
            for bit in (
                f"摄影机 {fields.get('camera', '')}" if fields.get("camera") else "",
                f"胶片 {fields.get('stock', '')}" if fields.get("stock") else "",
                f"滤镜 {fields.get('filter', '')}" if fields.get("filter") else "",
                f"{fields.get('focal', '')} {fields.get('aperture', '')}".strip(),
                f"提示词后缀 {suffix}" if suffix else "",
            )
            if bit
        )[:600]
        presets.append(
            {
                "key": _slug(en_name or cn_name, index),
                "label": cn_name,
                "english": en_name,
                "pack": pack,
                "visual": visual,
                "character": character,
                "scene": scene,
                "anchor": "" if not is_anime else "这是手绘动画的一帧，不是实拍影像。",
                "negative": ANIME_NEGATIVE if is_anime else PHOTO_NEGATIVE,
                "note": "；".join(bit for bit in (fields.get("works", ""), en_name, pack) if bit)[:200],
                "palette": [],
                "suffix": suffix,
                "revision": 1,
            }
        )
    return presets


def load_pdf(path: str | Path, *, pack: str = "AIGC 风格包") -> list[dict[str, Any]]:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    text = "\n".join((page.extract_text() or "") for page in reader.pages)
    return parse_style_text(text, pack=pack)


def save_presets(config: Any, presets: list[dict[str, Any]], *, pack: str) -> Path:
    target = Path(config.vault_dir) / "styles" / "extra_styles.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    existing: list[dict[str, Any]] = []
    if target.exists():
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
            existing = data.get("presets") if isinstance(data.get("presets"), list) else []
        except (OSError, json.JSONDecodeError):
            existing = []
    kept = [item for item in existing if str(item.get("pack") or "") != pack]
    merged = kept + presets
    target.write_text(
        json.dumps({"version": 1, "pack": pack, "presets": merged}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return target


def _cli() -> int:
    import argparse

    from .config import Config

    parser = argparse.ArgumentParser(description="电影/导演风格 PDF → 画风预设")
    sub = parser.add_subparsers(dest="command", required=True)

    imp = sub.add_parser("import", help="解析 PDF 并写入 vault/styles/extra_styles.json")
    imp.add_argument("--pdf", required=True)
    imp.add_argument("--pack", default="AIGC 风格包")
    imp.add_argument("--dry-run", action="store_true")
    imp.add_argument("--vault", default="")

    lst = sub.add_parser("list", help="列出已导入的预设")
    lst.add_argument("--vault", default="")

    args = parser.parse_args()
    config = Config(args.vault or None)

    if args.command == "list":
        path = Path(config.vault_dir) / "styles" / "extra_styles.json"
        if not path.exists():
            print("还没有导入任何风格预设")
            return 0
        data = json.loads(path.read_text(encoding="utf-8"))
        for item in data.get("presets") or []:
            print("%-34s | %-10s | %s" % (item.get("key"), item.get("pack"), item.get("label")))
        print("total:", len(data.get("presets") or []))
        return 0

    presets = load_pdf(args.pdf, pack=args.pack)
    print("parsed:", len(presets))
    for item in presets:
        print("  %-34s %s" % (item["key"], item["label"]))
    if args.dry_run:
        return 0
    target = save_presets(config, presets, pack=args.pack)
    print("written:", target)
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())

"""把「导演调色风格」PDF 拆成一导一 MD，供 `darkroom/director_styles.py` 读取。

设计目标（和 app 的两道工序对齐）：

- 每个导演只保留一份可读、可改的 MD，字段之间不重复、不互相打架；
- 导演计划（文本模型）只读「核心风格」，不把机型/胶片/调色塞给 LLM；
- 关键帧/视频（图像模型）才读技术字段；
- 调色阶段只读「调色启示」。

用法：
    python tools/build_director_styles.py \
        --pdf "…/15 位电影导演调色风格 AI 提示词模板.pdf" \
        --out "提示词包/导演风格库"

    # 先看一眼解析结果，不写盘
    python tools/build_director_styles.py --pdf ... --dry-run
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, asdict
from pathlib import Path

CJK = "\u4e00-\u9fff"
# 导演风格库只负责「气质 / 光影 / 调色」；媒材的反向词归画风预设。
# 所以这里不塞「卡通、动漫、3D」之类的负向——那会和 2.5D 漫剧画风打架。

# PDF 里的标签可能被排成「提 示 词 后 缀」这种字间距，统一用 \s* 容错。
LABELS: list[tuple[str, str]] = [
    ("works", r"代\s*表\s*作"),
    ("core", r"核\s*心\s*风\s*格"),
    ("visual", r"视\s*觉\s*特\s*征"),
    ("grade", r"调\s*色\s*启\s*示"),
    ("camera", r"摄\s*影\s*机\s*(?:Camera)?"),
    ("stock", r"胶\s*片\s*制\s*式\s*(?:Film\s*Stock)?"),
    ("filter", r"滤\s*镜\s*(?:Filter)?"),
    ("focal", r"焦\s*距\s*(?:Focal\s*Length)?"),
    ("aperture", r"光\s*圈\s*(?:Aperture)?"),
    ("suffix", r"提\s*示\s*词\s*后\s*缀\s*(?:Prompt\s*Suffix)?"),
]

BLOCK_RE = re.compile(r"(?m)^\s*(\d{1,2})[.．、]\s*(.+?)\s*$")

SECTION_TITLES = {
    "core": "核心风格",
    "visual": "视觉特征",
    "grade": "调色启示",
    "camera": "摄影机",
    "stock": "胶片制式",
    "filter": "滤镜",
    "focal": "焦距",
    "aperture": "光圈",
    "suffix": "提示词后缀",
}

REQUIRED = ("core", "visual", "grade", "camera", "stock", "filter", "focal", "aperture", "suffix")


@dataclass
class DirectorStyle:
    key: str
    label: str
    english: str = ""
    works: str = ""
    core: str = ""
    visual: str = ""
    grade: str = ""
    camera: str = ""
    stock: str = ""
    filter: str = ""
    focal: str = ""
    aperture: str = ""
    suffix: str = ""
    negative: str = ""
    pack: str = "导演调色"
    source: str = ""

    def missing(self) -> list[str]:
        return [field for field in REQUIRED if not str(getattr(self, field) or "").strip()]


def _join_wrapped(value: str) -> str:
    """PDF 会在句子中间硬换行：中文直接接上，英文用空格接。"""
    lines = [line.strip() for line in str(value or "").splitlines() if line.strip()]
    if not lines:
        return ""
    out = lines[0]
    for line in lines[1:]:
        if re.match(r"^[，。；：、）》”』]", line):
            out += line
        elif re.search(rf"[{CJK}，。；：、）》”』]$", out) and re.match(rf"^[{CJK}（《“『]", line):
            out += line
        else:
            out += " " + line
    out = re.sub(r"[ \t]+", " ", out)
    out = re.sub(rf"(?<=[{CJK}]) (?=[{CJK}])", "", out)
    return out.strip(" ：:。\n\t")


def _field_spans(block: str) -> list[tuple[str, int, int]]:
    """返回 (字段名, 起始, 结束)；结束位置是下一个标签的开头。"""
    hits: list[tuple[int, str, int]] = []
    for name, pattern in LABELS:
        for match in re.finditer(rf"(?m)^\s*{pattern}\s*[：:]", block):
            hits.append((match.start(), name, match.end()))
    hits.sort()
    spans: list[tuple[str, int, int]] = []
    for index, (_, name, start) in enumerate(hits):
        end = hits[index + 1][0] if index + 1 < len(hits) else len(block)
        spans.append((name, start, end))
    return spans


def parse_style_text(text: str, *, source: str = "") -> list[DirectorStyle]:
    blocks: list[tuple[str, str]] = []
    matches = list(BLOCK_RE.finditer(text))
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        blocks.append((match.group(2).strip(), text[match.end():end]))

    styles: list[DirectorStyle] = []
    for title, body in blocks:
        name_match = re.match(r"(.+?)[（(](.+?)[）)]\s*$", title)
        if name_match:
            label, english = name_match.group(1).strip(), name_match.group(2).strip()
        else:
            label, english = title.strip(), ""

        values: dict[str, str] = {}
        for name, start, end in _field_spans(body):
            # 值从标签冒号之后开始：取冒号位置
            chunk = body[start:end]
            colon = re.search(r"[：:]", chunk)
            value = chunk[colon.end():] if colon else chunk
            if value.strip():
                values[name] = _join_wrapped(value)

        if not values.get("core") and not values.get("suffix"):
            continue

        slug_source = english.lower().replace("&", " and ")
        slug = re.sub(r"[^a-z0-9]+", "-", slug_source).strip("-") or f"director-{len(styles) + 1:02d}"

        styles.append(
            DirectorStyle(
                key=slug,
                label=label,
                english=english,
                works=values.get("works", ""),
                core=values.get("core", ""),
                visual=values.get("visual", ""),
                grade=values.get("grade", ""),
                camera=values.get("camera", ""),
                stock=values.get("stock", ""),
                filter=values.get("filter", ""),
                focal=values.get("focal", ""),
                aperture=values.get("aperture", ""),
                suffix=values.get("suffix", ""),
                negative="",
                source=source,
            )
        )
    return styles


def load_pdf(path: str | Path) -> list[DirectorStyle]:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    text = "\n".join((page.extract_text() or "") for page in reader.pages)
    return parse_style_text(text, source=Path(path).name)


def _yaml_scalar(value: str) -> str:
    value = str(value or "").strip()
    if not value:
        return '""'
    if re.search(r"[:#\"'\n]", value) or value.lower() in {"true", "false", "null"}:
        return json.dumps(value, ensure_ascii=False)
    return value


def render_markdown(style: DirectorStyle) -> str:
    lines = [
        "---",
        f"key: {style.key}",
        f"label: {_yaml_scalar(style.label)}",
        f"english: {_yaml_scalar(style.english)}",
        f"pack: {_yaml_scalar(style.pack)}",
        f"works: {_yaml_scalar(style.works)}",
        *([f"negative: {_yaml_scalar(style.negative)}"] if style.negative else []),
        f"source: {_yaml_scalar(style.source)}",
        "---",
        "",
        f"# {style.label}" + (f" · {style.english}" if style.english else ""),
        "",
        "<!--",
        "阶段用法（程序按阶段读取，不要整段喂给模型）：",
        "  导演计划 / 拆镜头（只调文本模型）→「核心风格」一段，别的都不进。",
        "  关键帧 / 视频（图像模型）→ 视觉特征 + 调色启示 + 摄影机/胶片/滤镜/焦段/光圈 + 提示词后缀。",
        "  调色 → 调色启示。",
        "-->",
        "",
    ]
    for field in ("core", "visual", "grade", "camera", "stock", "filter", "focal", "aperture", "suffix"):
        value = str(getattr(style, field) or "").strip()
        if not value:
            continue
        lines.extend([f"## {SECTION_TITLES[field]}", value, ""])
    return "\n".join(lines).rstrip() + "\n"


def filename_for(index: int, style: DirectorStyle) -> str:
    label = re.sub(r'[\\/:*?"<>|]', "-", style.label).strip() or style.key
    return f"{index:02d}-{label}.md"


def build_index(styles: list[DirectorStyle]) -> str:
    rows = [
        "# 导演风格库",
        "",
        "一导一 MD。应用只按阶段取字段：",
        "",
        "- **导演计划 / 拆镜头**：只取「核心风格」，不把摄影机、胶片、调色塞给语言模型；",
        "- **关键帧 / 视频**：取视觉特征 + 调色启示 + 技术参数 + 提示词后缀；",
        "- **调色**：只取调色启示。",
        "",
        "新增一位导演 = 复制任意 MD，改 front matter 的 `key/label` 和九个小节；不需要改代码。",
        "字段缺失时程序跳过该字段，不会把空行或 `None` 拼进提示词。",
        "",
        "> 2.5D / 国漫项目如果被「摄影机 / 胶片制式」拉向实拍，删掉该 MD 的这两节即可；",
        "> 程序会自动跳过空字段，保留视觉、调色、滤镜、焦段、光圈与后缀。",
        "",
        "| # | 导演 | 核心风格 |",
        "|---|---|---|",
    ]
    for index, style in enumerate(styles, start=1):
        rows.append(
            f"| {index:02d} | {style.label}（{style.english}） | {style.core} |"
        )
    return "\n".join(rows) + "\n"


def write_library(styles: list[DirectorStyle], out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for index, style in enumerate(styles, start=1):
        path = out_dir / filename_for(index, style)
        path.write_text(render_markdown(style), encoding="utf-8")
        written.append(path)
    (out_dir / "README.md").write_text(build_index(styles), encoding="utf-8")
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="导演调色 PDF → 一导一 MD")
    parser.add_argument("--pdf", required=True, help="PDF 路径")
    parser.add_argument("--out", default="提示词包/导演风格库", help="输出目录")
    parser.add_argument("--dry-run", action="store_true", help="只打印解析结果，不写盘")
    args = parser.parse_args(argv)

    styles = load_pdf(args.pdf)
    print(f"parsed: {len(styles)}", file=sys.stderr)
    for style in styles:
        print(f"  {style.key:32} {style.label:16} missing={style.missing()}", file=sys.stderr)

    if args.dry_run:
        for style in styles:
            print(json.dumps(asdict(style), ensure_ascii=False, indent=2))
        return 0

    out_dir = Path(args.out)
    if not out_dir.is_absolute():
        out_dir = Path(__file__).resolve().parent.parent / out_dir
    written = write_library(styles, out_dir)
    print(f"written: {len(written)} files -> {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

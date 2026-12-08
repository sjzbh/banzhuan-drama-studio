"""导演风格库：一导一 MD，按「工序」切片拼提示词。

为什么不是把整份风格丢给模型：

- 导演计划（文本模型）只需要「这一部戏的气质」——一句话足够。把摄影机、
  胶片、滤镜、调色一并塞进去，模型会把它们当成画面内容写进 coverage，
  也会和画风预设（2.5D / 国漫 / 水墨）互相打架。
- 关键帧 / 视频（图像模型）才需要技术字段：机型、胶片、滤镜、焦段、光圈
  和英文后缀，用来锁光影、色彩与景深。
- 调色只读「调色启示」，不重复视觉特征。

所以一份 MD 拆成九个字段，`compose(style, stage)` 只返回该工序需要的那几段，
空字段自动跳过，不产生 `None` 或空行。

MD 约定见 `提示词包/导演风格库/README.md`；应用启动后也可以直接读
``vault/director_styles/*.md``（同名覆盖内置库），方便改词不改代码。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

CJK = "\u4e00-\u9fff"

STAGE_DIRECTOR = "director"  # 导演计划 / 拆镜头：只给文本模型
STAGE_IMAGE = "image"        # 关键帧：视觉 + 调色 + 镜头参考 + 英文后缀
STAGE_VIDEO = "video"        # 视频：视觉 + 调色（不重复机型与后缀）
STAGE_GRADE = "grade"        # 调色：只给调色启示
STAGE_FULL = "full"          # 展示/导出：全部字段

STAGES = (STAGE_DIRECTOR, STAGE_IMAGE, STAGE_VIDEO, STAGE_GRADE, STAGE_FULL)

FIELD_TITLES: dict[str, str] = {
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

SECTION_ALIASES: dict[str, str] = {
    **{title: key for key, title in FIELD_TITLES.items()},
    **{key: key for key in FIELD_TITLES},
    "核心": "core",
    "风格": "core",
    "视觉": "visual",
    "调色": "grade",
    "prompt suffix": "suffix",
    "后缀": "suffix",
}

FRONT_KEYS = ("key", "label", "english", "pack", "works", "negative", "source", "tags")

# 导演风格库不塞媒材负向词：那些归画风预设。这里只保留作者明确写的
# look 负向（例如“不要高饱和糖果色”），没有就留空。
DEFAULT_NEGATIVE = ""


def _clean_scalar(raw: str) -> str:
    value = str(raw or "").strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        if value[0] == '"':
            try:
                return str(json.loads(value))
            except (ValueError, TypeError):
                return value[1:-1]
        return value[1:-1].replace("''", "'")
    return value


def _join_wrapped(value: str) -> str:
    """PDF / 手写 MD 都会在句中换行：中文接上，英文用空格接。"""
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


@dataclass
class DirectorStyle:
    key: str
    label: str
    english: str = ""
    pack: str = "导演风格"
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
    negative: str = DEFAULT_NEGATIVE
    source: str = ""
    path: str = ""
    extra: dict[str, str] = field(default_factory=dict)

    @property
    def label_full(self) -> str:
        return f"{self.label}（{self.english}）" if self.english else self.label

    def missing(self) -> list[str]:
        """导演计划至少要有 core；图像阶段至少要有 suffix 或技术字段。"""
        missing = []
        if not self.core:
            missing.append("core")
        if not (self.suffix or self.visual or self.camera):
            missing.append("image")
        return missing

    def as_option(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "english": self.english,
            "works": self.works,
            "core": self.core,
            "missing": self.missing(),
            "stages": {
                "director": compose(self, STAGE_DIRECTOR),
                "image": compose(self, STAGE_IMAGE),
                "video": compose(self, STAGE_VIDEO),
                "grade": compose(self, STAGE_GRADE),
            },
        }


def _camera_clause(style: DirectorStyle) -> str:
    lens = " ".join(part for part in (style.focal, style.aperture) if part.strip())
    parts = []
    if style.camera:
        parts.append(f"摄影机 {style.camera}")
    if style.stock:
        parts.append(f"胶片 {style.stock}")
    if style.filter:
        parts.append(f"滤镜 {style.filter}")
    if lens:
        parts.append(lens)
    return "；".join(parts)


def compose(style: DirectorStyle | None, stage: str) -> str:
    """按工序返回提示词切片；只含该工序需要的字段。"""
    if not style:
        return ""
    stage = str(stage or "").strip().lower()
    if stage in {"plan", "director", "directing", "storyboard"}:
        return style.core.strip()

    if stage in {"grade", "grading", "color", "colour"}:
        return style.grade.strip()

    if stage in {"video", "seedance"}:
        parts = [f"视觉：{style.visual.strip()}" if style.visual else ""]
        if style.grade:
            parts.append(f"调色：{style.grade.strip()}")
        return "；".join(part for part in parts if part)

    if stage in {"image", "keyframe", "frame"}:
        lines: list[str] = []
        if style.visual:
            lines.append(f"视觉：{style.visual.strip()}")
        if style.grade:
            lines.append(f"调色：{style.grade.strip()}")
        technical = _camera_clause(style)
        if technical:
            lines.append(
                f"镜头参考（只影响光影、色彩与景深，不改变画风媒材）：{technical}"
            )
        if style.suffix:
            lines.append(style.suffix.strip())
        return "\n".join(lines)

    # full：给人看 / 导出，不直接喂模型
    lines = []
    for key in ("core", "visual", "grade", "camera", "stock", "filter", "focal", "aperture", "suffix"):
        value = str(getattr(style, key) or "").strip()
        if value:
            lines.append(f"{FIELD_TITLES[key]}：{value}")
    return "\n".join(lines)


def parse_markdown(text: str, *, path: str = "", fallback_key: str = "") -> DirectorStyle:
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    # 去掉注释，注释里可能也有「## 核心风格」这类字样。
    raw = re.sub(r"<!--.*?-->", "", raw, flags=re.S)

    front: dict[str, str] = {}
    body = raw
    if raw.startswith("---"):
        end = raw.find("\n---", 3)
        if end != -1:
            front_text = raw[3:end]
            body = raw[end + 4:]
            for line in front_text.splitlines():
                if ":" not in line:
                    continue
                name, value = line.split(":", 1)
                name = name.strip().lower()
                if name in FRONT_KEYS:
                    front[name] = _clean_scalar(value)

    sections: dict[str, str] = {}
    current: str | None = None
    buffer: list[str] = []
    for line in body.splitlines():
        match = re.match(r"^\s{0,3}#{1,3}\s+(.+?)\s*$", line)
        if match:
            if current:
                sections[current] = _join_wrapped("\n".join(buffer))
            title = match.group(1).strip().strip("：:")
            current = SECTION_ALIASES.get(title.lower()) or SECTION_ALIASES.get(title)
            buffer = []
            continue
        if current:
            buffer.append(line)
    if current:
        sections[current] = _join_wrapped("\n".join(buffer))

    key = front.get("key") or fallback_key or Path(path).stem
    key = re.sub(r"^\d+[-_ ]*", "", key).strip()
    label = front.get("label") or key
    style = DirectorStyle(
        key=key or "director",
        label=label,
        english=front.get("english", ""),
        pack=front.get("pack", "导演风格"),
        works=front.get("works", ""),
        negative=front.get("negative", DEFAULT_NEGATIVE),
        source=front.get("source", ""),
        path=path,
    )
    for field_name in ("core", "visual", "grade", "camera", "stock", "filter", "focal", "aperture", "suffix"):
        setattr(style, field_name, sections.get(field_name, ""))
    return style


def _bundled_dirs(config: Any) -> list[Path]:
    roots = []
    for attr in ("project_root", "web_root"):
        root = getattr(config, attr, None)
        if root:
            roots.append(Path(root))
    roots.append(Path(__file__).resolve().parent.parent)
    dirs = []
    for root in roots:
        candidate = root / "提示词包" / "导演风格库"
        if candidate.is_dir() and candidate not in dirs:
            dirs.append(candidate)
    return dirs


def _vault_dir(config: Any) -> Path | None:
    vault = getattr(config, "vault_dir", None)
    return Path(vault) / "director_styles" if vault else None


def _signature(dirs: Iterable[Path]) -> tuple:
    signature = []
    for directory in dirs:
        try:
            files = sorted(directory.glob("*.md"))
        except OSError:
            continue
        for path in files:
            try:
                signature.append((str(path), path.stat().st_mtime_ns, path.stat().st_size))
            except OSError:
                continue
    return tuple(signature)


class DirectorStyleLibrary:
    """磁盘上的 MD 库；按 mtime 缓存，改词后下一次调用自动生效。"""

    def __init__(self, config: Any) -> None:
        self.config = config
        self._dirs: list[Path] = []
        self._signature: tuple = ()
        self._styles: dict[str, DirectorStyle] = {}
        self._aliases: dict[str, str] = {}
        self._errors: list[str] = []
        self.reload()

    def reload(self) -> None:
        dirs = []
        vault = _vault_dir(self.config)
        if vault:
            dirs.append(vault)
        dirs.extend(_bundled_dirs(self.config))
        signature = _signature(dirs)
        if signature == self._signature and self._styles:
            return
        self._dirs = dirs
        self._signature = signature
        styles: dict[str, DirectorStyle] = {}
        aliases: dict[str, str] = {}
        errors: list[str] = []
        # 先内置、后 vault：vault 同名覆盖，方便本地改词。
        for directory in reversed(dirs):
            for path in sorted(directory.glob("*.md")):
                if path.name.lower() == "readme.md":
                    continue
                try:
                    text = path.read_text(encoding="utf-8")
                except OSError as exc:
                    errors.append(f"{path.name}: 读取失败 {exc}")
                    continue
                try:
                    style = parse_markdown(text, path=str(path), fallback_key=path.stem)
                except Exception as exc:  # noqa: BLE001 - 单个坏文件不拖垮整库
                    errors.append(f"{path.name}: 解析失败 {exc}")
                    continue
                if not style.core and not style.suffix:
                    errors.append(f"{path.name}: 缺「核心风格」与「提示词后缀」，已跳过")
                    continue
                styles[style.key] = style
                for alias in (style.key, style.label, style.english, style.label_full):
                    if alias:
                        aliases[str(alias).strip().lower()] = style.key
        self._styles = styles
        self._aliases = aliases
        self._errors = errors

    @property
    def errors(self) -> list[str]:
        self.reload()
        return list(self._errors)

    def get(self, value: Any) -> DirectorStyle | None:
        self.reload()
        text = str(value or "").strip()
        if not text:
            return None
        if text in self._styles:
            return self._styles[text]
        key = self._aliases.get(text.lower())
        return self._styles.get(key) if key else None

    def options(self) -> list[dict[str, Any]]:
        self.reload()
        return [style.as_option() for style in self._styles.values()]

    def all(self) -> list[DirectorStyle]:
        self.reload()
        return list(self._styles.values())


_LIBRARIES: dict[str, DirectorStyleLibrary] = {}


def library_for(config: Any) -> DirectorStyleLibrary:
    key = str(getattr(config, "vault_dir", "")) + "|" + str(getattr(config, "project_root", ""))
    library = _LIBRARIES.get(key)
    if library is None:
        library = DirectorStyleLibrary(config)
        _LIBRARIES[key] = library
    return library


def style_for(config: Any, value: Any) -> DirectorStyle | None:
    return library_for(config).get(value)


def short_core(style: DirectorStyle | None, limit: int = 60) -> str:
    if not style:
        return ""
    text = style.core.strip()
    return f"{text[:limit]}…" if len(text) > limit else text


def _cli() -> int:
    parser = argparse.ArgumentParser(description="导演风格库：列出、预览、拼接")
    parser.add_argument("--vault", default="", help="数据目录（含 director_styles/）")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("list", help="列出库里的导演")
    show = sub.add_parser("show", help="看一位导演的完整字段")
    show.add_argument("key")
    build = sub.add_parser("compose", help="按工序输出提示词")
    build.add_argument("key")
    build.add_argument("--stage", default=STAGE_DIRECTOR, choices=STAGES)
    args = parser.parse_args()

    from .config import Config

    config = Config(args.vault or None)
    library = library_for(config)
    if getattr(args, "command", None) == "show":
        style = library.get(args.key)
        if not style:
            print(f"没有这位导演：{args.key}", file=sys.stderr)
            return 1
        print(compose(style, STAGE_FULL))
        return 0
    if getattr(args, "command", None) == "compose":
        style = library.get(args.key)
        if not style:
            print(f"没有这位导演：{args.key}", file=sys.stderr)
            return 1
        print(compose(style, args.stage))
        return 0
    styles = library.all()
    print(f"导演风格 {len(styles)} 位：")
    for style in styles:
        print(f"  {style.key:34} {style.label:14} {style.core}")
    if library.errors:
        print("\n跳过：", file=sys.stderr)
        for error in library.errors:
            print(f"  - {error}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())

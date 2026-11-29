"""Extract plain text from common manuscript files.

Only the text is returned; uploads are parsed in memory and never written to
the vault.  DOCX/ODT are read with the standard library, PDF uses pypdf when
available.  Legacy binary .doc is intentionally rejected with a save-as hint.
"""

from __future__ import annotations

import io
import re
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_TEXT_CHARS = 400_000
TEXT_EXTENSIONS = {".txt", ".text", ".md", ".markdown", ".log"}
DOCX_EXTENSIONS = {".docx", ".docm"}
ODT_EXTENSIONS = {".odt"}
PDF_EXTENSIONS = {".pdf"}
HTML_EXTENSIONS = {".html", ".htm"}
RTF_EXTENSIONS = {".rtf"}
LEGACY_DOC_EXTENSIONS = {".doc"}
SUPPORTED_EXTENSIONS = (
    TEXT_EXTENSIONS | DOCX_EXTENSIONS | ODT_EXTENSIONS | PDF_EXTENSIONS | HTML_EXTENSIONS | RTF_EXTENSIONS | LEGACY_DOC_EXTENSIONS
)


class DocumentError(ValueError):
    """A friendly extraction error shown to the local user."""


def extract_document(filename: str, data: bytes) -> dict[str, Any]:
    name = Path(str(filename or "未命名")).name
    suffix = Path(name).suffix.lower()
    if not data:
        raise DocumentError("文件是空的")
    if len(data) > MAX_FILE_BYTES:
        raise DocumentError(f"文件超过 {MAX_FILE_BYTES // 1024 // 1024} MB")
    if not suffix:
        raise DocumentError("文件没有扩展名，无法判断格式")
    if suffix not in SUPPORTED_EXTENSIONS:
        raise DocumentError(f"暂不支持 {suffix}；支持 TXT / MD / DOCX / ODT / RTF / HTML / PDF")
    warnings: list[str] = []
    if suffix in LEGACY_DOC_EXTENSIONS:
        raise DocumentError("旧版 .doc 是二进制格式，暂不能安全解析；请用 Word 另存为 .docx 或 .txt 后拖入。")
    if suffix in TEXT_EXTENSIONS:
        text = _decode_text(data, warnings)
        fmt = "text"
    elif suffix in DOCX_EXTENSIONS:
        text = _extract_docx(data, warnings)
        fmt = "docx"
    elif suffix in ODT_EXTENSIONS:
        text = _extract_odt(data, warnings)
        fmt = "odt"
    elif suffix in RTF_EXTENSIONS:
        text = _extract_rtf(data, warnings)
        fmt = "rtf"
    elif suffix in HTML_EXTENSIONS:
        text = _extract_html(data, warnings)
        fmt = "html"
    elif suffix in PDF_EXTENSIONS:
        text = _extract_pdf(data, warnings)
        fmt = "pdf"
    else:  # pragma: no cover - guarded by the extension check
        raise DocumentError("无法识别的文档格式")
    text = _normalize_text(text)
    if not text.strip():
        raise DocumentError("没有从文件中提取到文字；如果是扫描图片或纯截图文档，需要先 OCR。")
    if len(text) > MAX_TEXT_CHARS:
        text = text[:MAX_TEXT_CHARS]
        warnings.append(f"正文超过 {MAX_TEXT_CHARS:,} 字符，已截断；建议先拆成单章。")
    return {
        "filename": name,
        "title": Path(name).stem[:80] or "未命名章节",
        "format": fmt,
        "text": text,
        "charCount": len(text),
        "warnings": warnings,
    }


def _normalize_text(text: str) -> str:
    text = str(text or "").replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{4,}", "\n\n\n", text)
    return text.strip()


def _decode_text(data: bytes, warnings: list[str]) -> str:
    if data.startswith(b"\xef\xbb\xbf"):
        try:
            return data.decode("utf-8-sig")
        except UnicodeDecodeError:
            pass
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            pass
    for encoding in ("utf-8", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    warnings.append("无法确定文本编码，已用代替字符解码；建议另存为 UTF-8。")
    return data.decode("gb18030", errors="replace")


def _extract_docx(data: bytes, warnings: list[str]) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            info = archive.getinfo("word/document.xml")
            if info.file_size > 40 * 1024 * 1024:
                raise DocumentError("DOCX 正文 XML 过大")
            xml = archive.read(info)
    except KeyError as exc:
        raise DocumentError("这不是有效的 DOCX（缺少 word/document.xml）") from exc
    except zipfile.BadZipFile as exc:
        raise DocumentError("DOCX 压缩包损坏或不是 Word 文档") from exc
    if b"<!doctype" in xml[:4096].lower() or b"<!entity" in xml.lower():
        raise DocumentError("DOCX 正文包含不安全的 XML 实体声明，已拒绝解析")
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise DocumentError("DOCX 正文 XML 解析失败") from exc
    w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    paragraphs: list[str] = []
    for paragraph in root.iter(w + "p"):
        chunks: list[str] = []
        for node in paragraph.iter():
            if node.tag == w + "t":
                chunks.append(node.text or "")
            elif node.tag == w + "tab":
                chunks.append("\t")
            elif node.tag in {w + "br", w + "cr"}:
                chunks.append("\n")
        line = "".join(chunks).strip("\n")
        if line.strip():
            paragraphs.append(line)
    if not paragraphs:
        warnings.append("DOCX 中没有可提取的段落文字。")
    return "\n\n".join(paragraphs)


def _extract_odt(data: bytes, warnings: list[str]) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            info = archive.getinfo("content.xml")
            if info.file_size > 40 * 1024 * 1024:
                raise DocumentError("ODT 正文 XML 过大")
            xml = archive.read(info)
    except KeyError as exc:
        raise DocumentError("这不是有效的 ODT（缺少 content.xml）") from exc
    except zipfile.BadZipFile as exc:
        raise DocumentError("ODT 压缩包损坏或不是 OpenDocument 文档") from exc
    if b"<!doctype" in xml[:4096].lower() or b"<!entity" in xml.lower():
        raise DocumentError("ODT 正文包含不安全的 XML 实体声明，已拒绝解析")
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise DocumentError("ODT 正文 XML 解析失败") from exc
    text_ns = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
    paragraphs: list[str] = []
    for paragraph in root.iter():
        if paragraph.tag not in {text_ns + "p", text_ns + "h"}:
            continue
        line = "".join(paragraph.itertext()).strip()
        if line:
            paragraphs.append(line)
    if not paragraphs:
        warnings.append("ODT 中没有可提取的段落文字。")
    return "\n\n".join(paragraphs)


def _extract_html(data: bytes, warnings: list[str]) -> str:
    raw = _decode_text(data, warnings)
    parser = _VisibleHTML()
    try:
        parser.feed(raw)
        text = parser.output()
    except Exception as exc:  # HTMLParser is forgiving; this is only a final guard.
        raise DocumentError(f"HTML 解析失败：{exc}") from exc
    return text


class _VisibleHTML(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag: str, attrs):
        if tag in {"script", "style", "noscript", "svg"}:
            self.skip += 1
        elif tag in {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article"}:
            self.parts.append("\n")
        elif tag in {"td", "th"}:
            self.parts.append("\t")

    def handle_endtag(self, tag: str):
        if tag in {"script", "style", "noscript", "svg"} and self.skip:
            self.skip -= 1
        elif tag in {"p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article"}:
            self.parts.append("\n")

    def handle_data(self, data: str):
        if not self.skip and data:
            self.parts.append(data)

    def output(self) -> str:
        return "".join(self.parts)


def _extract_rtf(data: bytes, warnings: list[str]) -> str:
    warnings.append("RTF 仅抽取基础文本；表格、图片和复杂排版可能丢失。")
    raw = data.decode("latin-1", errors="replace")
    skipped_destinations = {
        "fonttbl", "colortbl", "stylesheet", "info", "pict", "object", "header", "footer",
        "footnote", "annotation", "field", "fldinst", "listtable", "listoverridetable", "generator",
    }
    out: list[str] = []
    depth = 0
    skip_depth = 0
    i = 0
    length = len(raw)
    while i < length:
        char = raw[i]
        if char == "{":
            depth += 1
            # Skip a destination group, including its nested content.
            dest = re.match(r"\{\\\\?\*?\\?([A-Za-z]+)", raw[i : i + 80])
            if dest and dest.group(1).lower() in skipped_destinations:
                skip_depth = depth
            i += 1
            continue
        if char == "}":
            if skip_depth and depth == skip_depth:
                skip_depth = 0
            depth = max(0, depth - 1)
            i += 1
            continue
        if skip_depth:
            i += 1
            continue
        if char == "\\":
            # Escaped braces / backslash.
            if i + 1 < length and raw[i + 1] in "\\{}":
                out.append(raw[i + 1])
                i += 2
                continue
            match = re.match(r"\\([a-zA-Z]+)(-?\d+)? ?", raw[i:])
            if match:
                word, param = match.group(1), match.group(2)
                if word in {"par", "line", "sect", "page"}:
                    out.append("\n")
                elif word in {"tab", "cell"}:
                    out.append("\t")
                elif word in {"emdash", "endash"}:
                    out.append("—" if word == "emdash" else "–")
                elif word in {"lquote", "rquote"}:
                    out.append("‘" if word == "lquote" else "’")
                elif word in {"ldblquote", "rdblquote"}:
                    out.append("“" if word == "ldblquote" else "”")
                elif word == "u" and param is not None:
                    codepoint = int(param)
                    if codepoint < 0:
                        codepoint += 65536
                    out.append(chr(codepoint))
                    # RTF writes a fallback character after \uN; consume it.
                    following = i + match.end()
                    if following < length and raw[following] not in "\\{}":
                        i = following + 1
                        continue
                i += match.end()
                continue
            hex_match = re.match(r"\\'([0-9a-fA-F]{2})", raw[i:])
            if hex_match:
                out.append(bytes([int(hex_match.group(1), 16)]).decode("cp1252", errors="replace"))
                i += hex_match.end()
                continue
            i += 1
            continue
        out.append(char)
        i += 1
    return "".join(out)


def _extract_pdf(data: bytes, warnings: list[str]) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise DocumentError("解析 PDF 需要安装 pypdf：python -m pip install pypdf") from exc
    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as exc:
        raise DocumentError(f"PDF 解析失败：{exc}") from exc
    if reader.is_encrypted:
        raise DocumentError("PDF 已加密，无法读取正文")
    pages = []
    for page in reader.pages:
        try:
            pages.append(page.extract_text() or "")
        except Exception:
            pages.append("")
    warnings.append("PDF 只抽取文字层；版面、图片和扫描页不会被 OCR。")
    return "\n\n".join(page.strip() for page in pages if page.strip())

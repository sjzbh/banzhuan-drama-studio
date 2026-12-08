# -*- coding: utf-8 -*-
"""程序制图层（graphic）：凡是"由符号构成、形制固定、要逐字准确"的内容，
优先用代码画，而不是交给生图模型。

为什么：生图模型画中文字必错（数字、条款、字段尤其），每改一次数值就要重生成
一张图，跨镜头版式还不稳定。代码画则是一次写好、数据驱动、改字零成本、
跨镜头永远一致。

本模块三件事：
  1. detect()  从句子序列里判出"这段该走程序图"，并给出类型与置信度。
  2. parse_*() 把原文段落解析成结构化 spec（字段、标题、条款）。
  3. render()  按 spec + style 出图（RGBA，可直接叠到画面上）。

判据只看**文本形态**，不看题材词，所以换任何小说都成立：
  A 字段化   连续 ≥2 行 `X：Y`（中英文冒号）
  B 清单化   顿号/分号并列 ≥3 项，或同构短句连续 ≥3 行
  C 文书语体 请/注/凡/兹/特此/通告/守则/条例/落款/编号
  D 符号语汇 面板/界面/状态/等级/进度（弱信号，只加分）
  E 数值规则 LV12 / +5 / 3/3 / % / 2银狮7铜鹿

类型：panel（面板） / notice（告示通告） / newspaper（报纸头版）
"""
from __future__ import annotations

import argparse
import json
import math
import os
import pathlib
import re
import sys
from typing import Any

try:  # 允许在没有 Pillow 的环境里 import 本模块做纯判定
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
except Exception:  # pragma: no cover
    Image = None  # type: ignore

FONT_CN = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_MONO = r"C:\Windows\Fonts\consolab.ttf"

# ── 判定 ────────────────────────────────────────────────────────────

FIELD_LINE = re.compile(r"^\s*[\u4e00-\u9fa5A-Za-z＃#]{2,10}\s*[：:]\s*\S")
KV_PAIR = re.compile(r"([\u4e00-\u9fa5A-Za-z]{2,6})\s*[：:]\s*([^\s：:]+)")
NUMERIC = re.compile(r"(LV\s*\d+|境界\s*[:：]?[\u4e00-\u9fa5]{2,6}|[+\-]\s*\d+|/3\)|%|D-|E级|\d+\s*[银铜金])")
# 通告/公告：允许开头带引号，且前缀很短（"魔女协会通告：……"）
NOTICE_RE = re.compile(r"^[\s“”「」『』\"']{0,2}[\u4e00-\u9fa5]{0,12}?(通告|公告|告示|启事|须知|守则)[：:]")
UI_WORDS = ("面板", "界面", "状态栏", "进度", "等级", "属性", "装备", "背包", "系统提示", "弹窗", "任务")
DOC_WORDS = ("请", "注：", "凡", "兹", "特此", "告示", "公告", "守则", "条例", "条款", "落款", "编号", "通告", "说明", "须知")
QUOTE_OPEN = ("“", "「", "『", '"')
SPEECH_VERBS = ("说", "问", "道", "喊", "答", "嚷", "嘟囔", "嘀咕", "骂", "笑道", "叹")


def _text_of(item: Any) -> str:
    return item if isinstance(item, str) else str((item or {}).get("text") or "")


def score_sentence(text: str) -> tuple[int, list[str]]:
    """单句打分。A/E 是强信号，B/C/D 是弱信号。"""
    score = 0
    hits: list[str] = []
    if FIELD_LINE.match(text):
        score += 2
        hits.append("A字段化")
    if text.count("、") + text.count("；") >= 2:
        score += 1
        hits.append("B清单")
    if any(word in text for word in DOC_WORDS):
        score += 1
        hits.append("C文书")
    if any(word in text for word in UI_WORDS):
        score += 1
        hits.append("D符号")
    if NUMERIC.search(text):
        score += 1
        hits.append("E数值")
    return score, hits


def _is_field(text: str) -> bool:
    return bool(FIELD_LINE.match(_strip_leading(text)))


def _strip_leading(text: str) -> str:
    """去掉开头的引号/括号，否则「“魔女协会通告：…”」这种会被当成非字段句。"""
    return re.sub(r"^[\s“”「」『』\"'【（(]+", "", str(text or ""))


def _is_quoted(text: str) -> bool:
    """只认引号开头；方括号/书名号不算引语（那是字段行里的标记）。"""
    return str(text or "").lstrip()[:1] in QUOTE_OPEN


def find_field_blocks(sentences: list[str], *, max_gap: int = 2) -> list[dict[str, Any]]:
    """连续字段块：允许中间夹 ≤max_gap 句非字段（如"【套装效果…】""角色属性："）。"""
    blocks: list[dict[str, Any]] = []
    start = None
    gap = 0
    fields = 0
    for index, text in enumerate(sentences):
        if _is_field(text):
            if start is None:
                start = index
                fields = 0
            gap = 0
            fields += 1
        elif start is not None:
            gap += 1
            if gap > max_gap:
                end = index - gap
                if fields >= 2:
                    blocks.append({"start": start, "end": end, "count": fields})
                start, gap, fields = None, 0, 0
    if start is not None and fields >= 2:
        blocks.append({"start": start, "end": len(sentences) - 1, "count": fields})
    return blocks


def find_headline_groups(sentences: list[str]) -> list[dict[str, Any]]:
    """引号头条组：连续引号句，且不含"说/问/道"这类说话动词（否则是对话）。"""
    groups: list[dict[str, Any]] = []
    current: list[int] = []
    buf: list[str] = []
    for index, text in enumerate(sentences):
        closed = bool(re.search(r"[”」』\"]\s*$", text)) or text.strip() in {"”", "」", "』"}
        if _is_quoted(text) or (current and current[-1] == index - 1):
            if _is_quoted(text):
                if current:
                    groups.append({"start": current[0], "end": current[-1], "text": "".join(buf)})
                current, buf = [index], [text.strip().lstrip("“「『\"")]
            else:
                if current:
                    current.append(index)
                    buf.append(text.strip())
            if closed and current:
                groups.append({"start": current[0], "end": current[-1], "text": "".join(buf)})
                current, buf = [], []
            continue
        if current:
            groups.append({"start": current[0], "end": current[-1], "text": "".join(buf)})
            current, buf = [], []
    if current:
        groups.append({"start": current[0], "end": current[-1], "text": "".join(buf)})

    cleaned: list[dict[str, Any]] = []
    for group in groups:
        body = group["text"].strip().strip("“”「」『』\"")
        if len(body) < 6 or any(verb in body for verb in SPEECH_VERBS):
            continue
        # 疑问句结尾的多半是喊话/对白（"要一份最新的报纸吗？"），不是标题
        if re.search(r"[？?]\s*$", body):
            continue
        cleaned.append({**group, "text": body})
    return cleaned


def detect(sentences: list[Any], *, max_gap: int = 2, headline_gap: int = 6) -> list[dict[str, Any]]:
    """返回候选块：[{type, start, end, sentences:[i...], confidence, signals}]（0 基）. """
    texts = [_text_of(item) for item in sentences]
    out: list[dict[str, Any]] = []

    def covered(index: int) -> bool:
        return any(b["start"] <= index <= b["end"] for b in out)

    # 0. 通告/告示：整句带引号的公文，不进字段块也认得出来
    for index, text in enumerate(texts):
        if covered(index):
            continue
        if not NOTICE_RE.match(text):
            continue
        end = index
        for nxt in range(index, min(len(texts), index + 4)):
            end = nxt
            if re.search(r"[”」』\"]\s*$", texts[nxt].strip()):
                break
        out.append({
            "type": "notice",
            "start": index,
            "end": end,
            "sentences": list(range(index, end + 1)),
            "confidence": 0.9,
            "signals": ["C文书", "公文句"],
            "score": 3,
        })

    # 1. 字段块 → panel / notice
    for block in find_field_blocks(texts, max_gap=max_gap):
        if covered(block["start"]):
            continue
        # 字段块允许跨过 ≤2 句杂句，但不能把整条公文吞进去
        for notice in [item for item in out if item["type"] == "notice"]:
            if notice["start"] <= block["end"] and notice["end"] >= block["start"]:
                block["end"] = max(block["start"], notice["start"] - 1)
        spans = list(range(block["start"], block["end"] + 1))
        joined = " ".join(texts[i] for i in spans)
        score = sum(score_sentence(texts[i])[0] for i in spans)
        signals = sorted({hit for i in spans for hit in score_sentence(texts[i])[1]})
        doc = any(word in joined for word in DOC_WORDS)
        kind = "notice" if doc and "E数值" not in signals else "panel"
        conf = min(0.99, 0.55 + 0.08 * block["count"] + (0.1 if "E数值" in signals else 0))
        out.append({
            "type": kind,
            "start": block["start"],
            "end": block["end"],
            "sentences": spans,
            "confidence": round(conf, 2),
            "signals": signals,
            "score": score,
        })

    # 2. 头条组聚成报纸版面：相邻组间隔 ≤ headline_gap 句就归同一版
    groups = [
        g for g in find_headline_groups(texts)
        if not NOTICE_RE.match(texts[g["start"]]) and not covered(g["start"])
    ]
    clusters: list[list[dict[str, Any]]] = []
    for group in groups:
        if clusters and group["start"] - clusters[-1][-1]["end"] <= headline_gap:
            clusters[-1].append(group)
        else:
            clusters.append([group])
    for cluster in clusters:
        if len(cluster) < 2:
            continue
        out.append({
            "type": "newspaper",
            "start": cluster[0]["start"],
            "end": cluster[-1]["end"],
            "sentences": [i for g in cluster for i in range(g["start"], g["end"] + 1)],
            "confidence": round(min(0.95, 0.5 + 0.12 * len(cluster)), 2),
            "signals": ["B引号清单", f"{len(cluster)}条头条"],
            "score": len(cluster) * 2,
        })

    out.sort(key=lambda item: item["start"])
    return out


# ── 解析 ────────────────────────────────────────────────────────────

def _clean(value: str) -> str:
    return str(value or "").strip().strip("；;，,")


def parse_panel(sentences: list[str]) -> dict[str, Any]:
    """把字段块解析成面板 spec。未知字段落 generic，不会丢。"""
    title = ("", "")
    identity: list[tuple[str, str]] = []
    money: tuple[str, str] | None = None
    equip: dict[str, Any] = {"防具": [], "套装": "", "饰品": "", "武器": "", "武器数值": ""}
    magic: list[str] = []
    stats: list[tuple[str, str]] = []
    rank: tuple[str, str, str] = ("", "", "")
    generic: list[tuple[str, str]] = []

    expect_stats = False
    for raw in sentences:
        line = _clean(raw)
        if not line:
            continue
        if line.startswith("【"):
            equip["套装"] = line
            continue
        m = FIELD_LINE.match(line)
        if not m and line.endswith(("：", ":")):
            key = line.rstrip("：: ")
            if key in {"角色属性", "属性", "数值"}:
                expect_stats = True
            continue
        pairs = KV_PAIR.findall(line)
        if expect_stats and len(pairs) >= 2:
            stats = [(k, _clean(v)) for k, v in pairs]
            expect_stats = False
            continue
        if not pairs:
            continue
        key, value = pairs[0]
        value = _clean(value)
        rest = line.split("：", 1)[-1].split(":", 1)[-1] if ("：" in line or ":" in line) else value
        rest = _clean(rest)

        if key in {"用户名", "名字", "姓名", "名号", "道号"}:
            title = (key, rest)
        elif key in {"职业", "身份", "等级", "魔法等级", "境界", "修为", "属性", "魔法属性", "阵营"}:
            identity.append((key, rest))
        elif key in {"金钱", "资金", "余额", "灵石", "身家"}:
            money = (key, rest)
        elif key in {"防具", "护甲", "装备"}:
            equip["防具"] = [x for x in re.split(r"[\s、]+", rest) if x]
        elif key == "饰品":
            equip["饰品"] = rest
        elif key == "武器":
            weapon_name = rest
            weapon_stat = ""
            found = re.search(r"【(.+?)】", rest)
            if found:
                weapon_stat = found.group(1).strip()
                weapon_name = rest[: found.start()].strip()
            equip["武器"] = weapon_name
            equip["武器数值"] = weapon_stat
        elif key in {"魔法", "技能", "法术", "功法"}:
            magic = [x for x in re.split(r"[\s、]+", rest) if x]
        elif key in {"综合战斗力评价", "评价", "评级", "综合实力"}:
            num = re.search(r"(\d+)", rest)
            grade = re.search(r"([A-Sa-s][+\-]?)[）)]", rest) or re.search(r"（([^）]+)[）)]?", rest)
            rank = (key, num.group(1) if num else rest, grade.group(1) if grade else "")
        else:
            generic.append((key, rest))

    if not title[0] and generic:
        title = generic.pop(0)
    return {
        "kind": "panel",
        "title": title,
        "identity": identity,
        "money": money,
        "equip": equip,
        "magic": magic,
        "stats": stats,
        "rank": rank,
        "extra": generic,
    }


def parse_notice(sentences: list[str]) -> dict[str, Any]:
    """把通告类字段块解析成告示 spec。"""
    body: list[str] = []
    headline = ""
    footer = ""
    for raw in sentences:
        line = _clean(raw).strip("“”「」\"")
        if not line:
            continue
        if line.startswith(("注：", "（注", "注:")):
            footer = line
            continue
        m = re.match(r"^([\u4e00-\u9fa5]{2,10})[：:]\s*(.+)$", line)
        if m and m.group(1) in {"通告", "公告", "告示", "启事", "须知", "守则"}:
            headline = m.group(1)
            body.append(_clean(m.group(2)))
            continue
        if m and not body:
            headline = m.group(1)
            body.append(_clean(m.group(2)))
            continue
        if len(line) > 4:
            body.append(line)
    return {
        "kind": "notice",
        "headline": headline or "通 告",
        "body": " ".join(body).strip(),
        "footer": footer,
    }


def parse_newspaper(headlines: list[str]) -> dict[str, Any]:
    cleaned = [h.strip().strip("“”「」\"") for h in headlines if len(h.strip()) > 4]
    return {
        "kind": "newspaper",
        "masthead": "科 贝 伦 日 报",
        "edition": "新历 1876 · 头版",
        "headlines": cleaned[:5],
    }


# ── 渲染 ────────────────────────────────────────────────────────────

STYLES: dict[str, dict[str, Any]] = {
    "cold_hud": {
        "ink": (240, 251, 255), "dim": (182, 218, 236), "accent": (126, 228, 255),
        "plate_top": (22, 56, 74), "plate_bottom": (8, 26, 38), "plate_alpha": 214,
        "glow": (110, 210, 250),
    },
    "parchment": {
        "ink": (58, 44, 30), "dim": (110, 92, 70), "accent": (150, 92, 40),
        "plate_top": (238, 226, 200), "plate_bottom": (222, 206, 176), "plate_alpha": 236,
        "glow": (120, 96, 60),
    },
    "brass": {
        "ink": (46, 38, 24), "dim": (96, 80, 52), "accent": (176, 130, 52),
        "plate_top": (206, 186, 142), "plate_bottom": (176, 150, 104), "plate_alpha": 238,
        "glow": (140, 110, 60),
    },
    "letterpress": {
        "ink": (38, 34, 30), "dim": (92, 84, 74), "accent": (120, 40, 30),
        "plate_top": (244, 236, 220), "plate_bottom": (232, 222, 202), "plate_alpha": 244,
        "glow": (100, 90, 76),
    },
}


def _font(size: int, *, mono: bool = False):
    fallback = FONT_MONO if mono else FONT_CN
    for path in (fallback, FONT_CN):
        try:
            return ImageFont.truetype(path, max(8, int(size)))
        except Exception:
            continue
    return ImageFont.load_default()


def _cut_rect(box, cut: int):
    l, t, r, b = box
    return [(l + cut, t), (r - cut, t), (r, t + cut), (r, b - cut),
            (r - cut, b), (l + cut, b), (l, b - cut), (l, t + cut)]


def _glow(canvas, box, color, *, width=5, blur=20, cut=18):
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(layer).polygon(_cut_rect(box, cut), outline=color + (255,), width=width)
    return Image.alpha_composite(canvas, layer.filter(ImageFilter.GaussianBlur(blur)))


def _plate(canvas, box, style: dict[str, Any], *, cut: int = 18) -> "Image.Image":
    """渐变底板 + 切角 + 外发光。"""
    l, t, r, b = box
    w, h = r - l + 1, b - t + 1
    grad = Image.new("RGBA", (w, h))
    gd = ImageDraw.Draw(grad)
    top, bottom, alpha = style["plate_top"], style["plate_bottom"], style["plate_alpha"]
    for y in range(h):
        k = y / max(1, h - 1)
        color = tuple(int(top[i] + (bottom[i] - top[i]) * k) for i in range(3))
        gd.line([(0, y), (w, y)], fill=color + (alpha,))
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).polygon(_cut_rect((0, 0, w - 1, h - 1), cut), fill=255)
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    layer.paste(grad, (l, t), mask)
    canvas = _glow(canvas, box, style["glow"], cut=cut)
    return Image.alpha_composite(canvas, layer)


def _text(d, xy, s, font, fill, anchor="lm", stroke=3, stroke_fill=(4, 14, 22)):
    d.text(xy, s, font=font, fill=fill, anchor=anchor,
           stroke_width=stroke, stroke_fill=stroke_fill)


def _fit_font(d, text: str, max_w: float, size: int, *, min_size: int = 14):
    """把字号压到能放进 max_w，避免"字比框宽"。"""
    size = int(size)
    font = _font(size)
    while size > min_size and d.textlength(text, font=font) > max_w:
        size -= 1
        font = _font(size)
    return font, size


def _chips(d, x0: float, x1: float, y: float, items: list[str], style, *, size: int = 30):
    """一排标签；放不下就整体降字号，不做截断。"""
    if not items:
        return 0
    ink, accent = style["ink"], style["accent"]
    while size > 16:
        font = _font(size)
        widths = [d.textlength(item, font=font) + 26 for item in items]
        if sum(widths) + 42 * (len(items) - 1) <= (x1 - x0 - 80):
            break
        size -= 1
    font = _font(size)
    tx = x0 + 80
    for item, width in zip(items, [w + 26 for w in widths]):
        d.rounded_rectangle([tx, y - 20, tx + width, y + 20], radius=8,
                            outline=accent + (170,), width=1, fill=accent + (26,))
        _text(d, (tx + 13, y), item, font, ink)
        tx += width + 40
    return size


def _panel_body(d, spec, x0: float, x1: float, y: float, style) -> float:
    """画面板主体，返回结束 y。同一套代码跑两遍：先量高，再画。"""
    ink, dim, accent = style["ink"], style["dim"], style["accent"]

    if spec["title"][0]:
        _text(d, (x0, y + 8), spec["title"][0], _font(24), dim)
        font_name = _fit_font(d, spec["title"][1], x1 - x0, 46)[0]
        _text(d, (x0, y + 56), spec["title"][1], font_name, ink)
        y += 116
    d.line([(x0, y), (x1, y)], fill=style["glow"] + (110,), width=2)
    y += 36

    if spec["identity"]:
        col = (x1 - x0) / max(1, len(spec["identity"]))
        for i, (k, v) in enumerate(spec["identity"]):
            cx = x0 + i * col
            _text(d, (cx, y), k, _font(22), dim)
            vfont = _fit_font(d, v, col - 24, 34)[0]
            _text(d, (cx, y + 40), v, vfont, ink)
        y += 100

    if spec["money"]:
        _text(d, (x0, y), spec["money"][0], _font(22), dim)
        _text(d, (x0 + 88, y), spec["money"][1], _font(31), ink)
        y += 52

    if spec["equip"]["防具"]:
        d.line([(x0, y), (x1, y)], fill=style["glow"] + (80,), width=1)
        y += 32
        _text(d, (x0, y), "防具", _font(22), dim)
        _chips(d, x0, x1, y, spec["equip"]["防具"], style)
        y += 58

    if spec["equip"]["套装"]:
        d.rounded_rectangle([x0 - 8, y - 24, x1 + 8, y + 24], radius=6,
                            fill=accent + (44,), outline=accent + (190,), width=1)
        font_seal = _fit_font(d, spec["equip"]["套装"], x1 - x0 - 24, 24)[0]
        _text(d, (x0 + 10, y), spec["equip"]["套装"], font_seal, ink)
        y += 64

    if spec["equip"]["饰品"] or spec["equip"]["武器"]:
        _text(d, (x0, y), "饰品", _font(22), dim)
        _text(d, (x0 + 74, y), spec["equip"]["饰品"], _font(28), dim)
        _text(d, (x0 + 250, y), "武器", _font(22), dim)
        _text(d, (x0 + 326, y), spec["equip"]["武器"], _font(28), ink)
        if spec["equip"]["武器数值"]:
            w = d.textlength(spec["equip"]["武器"], font=_font(28))
            num = spec["equip"]["武器数值"]
            nw = d.textlength(num, font=_font(20))
            cx = x0 + 326 + w + 24
            d.rounded_rectangle([cx, y - 16, cx + nw + 28, y + 16], radius=7,
                                fill=accent + (60,), outline=accent + (210,), width=1)
            _text(d, (cx + 14, y), num, _font(20), accent)
        y += 56

    if spec["magic"]:
        d.line([(x0, y), (x1, y)], fill=style["glow"] + (80,), width=1)
        y += 32
        _text(d, (x0, y), "魔法", _font(22), accent)
        _chips(d, x0, x1, y, spec["magic"], style)
        y += 56

    if spec["stats"]:
        d.line([(x0, y), (x1, y)], fill=style["glow"] + (80,), width=1)
        y += 30
        _text(d, (x0, y), "角色属性", _font(22), accent)
        y += 34
        cells = spec["stats"]
        gapx = 12
        cell_w = (x1 - x0 - gapx * (len(cells) - 1)) / max(1, len(cells))
        for i, (k, v) in enumerate(cells):
            cx = x0 + i * (cell_w + gapx)
            d.rounded_rectangle([cx, y, cx + cell_w, y + 92], radius=8,
                                fill=accent + (30,), outline=accent + (150,), width=1)
            _text(d, (cx + cell_w / 2, y + 28), k, _font(21), dim, anchor="mm")
            _text(d, (cx + cell_w / 2, y + 64), v, _font(36), ink, anchor="mm")
        y += 116

    if spec["rank"][0]:
        k, num, grade = spec["rank"]
        d.line([(x0, y), (x1, y)], fill=style["glow"] + (80,), width=1)
        y += 34
        _text(d, (x0, y), k, _font(26), dim)
        lw = d.textlength(k, font=_font(26))
        _text(d, (x0 + lw + 18, y), num, _font(32), ink)
        if grade:
            nw = d.textlength(num, font=_font(32))
            bx = x0 + lw + 22 + nw + 20
            d.rounded_rectangle([bx, y - 24, bx + 76, y + 24], radius=10,
                                fill=accent + (90,), outline=accent + (235,), width=2)
            _text(d, (bx + 38, y), grade, _font(26), accent, anchor="mm")
        y += 46

    return y + 34


def render_panel(spec: dict[str, Any], *, size=(2048, 1152), style_key="cold_hud") -> "Image.Image":
    """面板：先量内容高度，再造底板，所以行数变了不会溢出。"""
    style = STYLES[style_key]
    W, H = size
    pad_x = 48
    width = min(W - 2 * 60, 1240)

    # 第一遍：在临时画布上量高度
    probe = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    pd = ImageDraw.Draw(probe)
    end_y = _panel_body(pd, spec, pad_x, pad_x + width - 2 * pad_x, 0, style)
    height = int(min(end_y, H - 40))

    top = max(20, (H - height) // 2)
    box = (60, top, 60 + width, top + height)

    canvas = _plate(Image.new("RGBA", (W, H), (0, 0, 0, 0)), box, style)
    d = ImageDraw.Draw(canvas)
    d.polygon(_cut_rect(box, 18), outline=style["accent"] + (215,), width=3)
    _panel_body(d, spec, box[0] + pad_x, box[2] - pad_x, box[1] + 44, style)
    return canvas


def _wrap(d, text: str, font, max_w: float) -> list[str]:
    lines, buf = [], ""
    for char in text:
        if d.textlength(buf + char, font=font) > max_w and buf:
            lines.append(buf)
            buf = char
        else:
            buf += char
    if buf:
        lines.append(buf)
    return lines


def _notice_body(d, spec, x0: float, x1: float, y: float, style, body_lines: list[str], f_body) -> float:
    ink, dim, accent = style["ink"], style["dim"], style["accent"]
    _text(d, (x0, y), spec["headline"], _font(42), ink, stroke=0)
    hw = d.textlength(spec["headline"], font=_font(42))
    d.line([(x0, y + 36), (x0 + max(hw, 60), y + 36)], fill=accent + (220,), width=4)
    y += 86
    d.line([(x0, y), (x1, y)], fill=accent + (130,), width=2)
    y += 34
    for line in body_lines:
        _text(d, (x0, y), line, f_body, ink, stroke=0)
        y += 46
    if spec["footer"]:
        y += 8
        _text(d, (x0, y), spec["footer"], _font(22), dim, stroke=0)
        y += 30
    return y


def render_notice(spec: dict[str, Any], *, size=(2048, 1152), style_key="parchment") -> "Image.Image":
    style = STYLES[style_key]
    W, H = size
    ink, dim, accent = style["ink"], style["dim"], style["accent"]

    f_body = _font(27)
    pad = 52
    width = min(W - 2 * pad - 80, 980)
    probe = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    body_lines = _wrap(probe, spec["body"], f_body, width - 80)

    # 量高：正文结束 + 落款印章的位置
    end_y = _notice_body(probe, spec, 0, width - 80, 0, style, body_lines, f_body)
    height = int(end_y + 128)

    box = (80, (H - height) // 2, 80 + width, (H - height) // 2 + height)
    canvas = _plate(Image.new("RGBA", (W, H), (0, 0, 0, 0)), box, style, cut=10)
    d = ImageDraw.Draw(canvas)
    d.polygon(_cut_rect(box, 10), outline=accent + (200,), width=3)

    l, t, r, b = box
    x0, x1 = l + 40, r - 40
    y_end = _notice_body(d, spec, x0, x1, t + 46, style, body_lines, f_body)

    # 落款印章：放在正文右下方，不压字
    seal_x = x1 - 96
    seal_y = min(y_end + 16, b - 104)
    d.ellipse([seal_x, seal_y, seal_x + 84, seal_y + 84], outline=accent + (200,), width=3)
    _text(d, (seal_x + 42, seal_y + 42), "协会", _font(22), accent, anchor="mm", stroke=0)
    return canvas


def render_newspaper(spec: dict[str, Any], *, size=(2048, 1152), style_key="letterpress") -> "Image.Image":
    style = STYLES[style_key]
    W, H = size
    ink, dim, accent = style["ink"], style["dim"], style["accent"]

    pad = 40
    width = min(W - 2 * pad, 1360)
    headlines = spec["headlines"] or ["（今日无头条）"]

    probe = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    plan: list[tuple[str, list[str], bool]] = []
    total = 0
    for index, head in enumerate(headlines):
        big = index == 0
        font = _font(40 if big else 28)
        lines = _wrap(probe, head, font, width - 88)[:2]
        plan.append((head, lines, big))
        total += (52 if big else 38) * len(lines) + (18 if big else 14)
        if index < len(headlines) - 1:
            total += 27

    height = 40 + 56 + 8 + 34 + total + 44
    height = min(height, H - 2 * pad)
    box = (pad, (H - height) // 2, pad + width, (H - height) // 2 + height)
    canvas = _plate(Image.new("RGBA", (W, H), (0, 0, 0, 0)), box, style, cut=4)
    d = ImageDraw.Draw(canvas)

    l, t, r, b = box
    x0, x1 = l + 44, r - 44
    y = t + 40

    # 报头
    _text(d, (x0, y), spec["masthead"], _font(56), ink, stroke=0)
    _text(d, (x1, y), spec["edition"], _font(22), dim, anchor="rm", stroke=0)
    y += 56
    d.line([(x0, y), (x1, y)], fill=ink + (230,), width=4)
    y += 8
    d.line([(x0, y), (x1, y)], fill=ink + (160,), width=1)
    y += 34

    for index, (_head, lines, big) in enumerate(plan):
        font = _font(40 if big else 28)
        for line in lines:
            _text(d, (x0, y), line, font, ink, stroke=0)
            y += 52 if big else 38
        y += 18 if big else 14
        if index < len(plan) - 1:
            d.line([(x0, y), (x1, y)], fill=ink + (70,), width=1)
            y += 27

    # 油印质感：细微噪点
    noise = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    nd = ImageDraw.Draw(noise)
    for i in range(0, W * H // 220):
        px, py = l + (i * 7919) % max(1, r - l), t + (i * 104729) % max(1, b - t)
        nd.point((px, py), fill=(70, 60, 46, 26))
    return Image.alpha_composite(canvas, noise)


RENDERERS = {
    "panel": render_panel,
    "notice": render_notice,
    "newspaper": render_newspaper,
}


# ── 工具 & CLI ──────────────────────────────────────────────────────

def build_graphic(block: dict[str, Any], texts: list[str]) -> dict[str, Any]:
    """把 detect 的块变成可渲染的 spec。"""
    spans = [texts[i] for i in block["sentences"]]
    if block["type"] == "panel":
        return parse_panel(spans)
    if block["type"] == "notice":
        return parse_notice(spans)
    groups = find_headline_groups(texts)
    heads = [g["text"] for g in groups if block["start"] <= g["start"] <= block["end"]]
    return parse_newspaper(heads)


def _load_episode(episode_id: str, vault: pathlib.Path) -> dict[str, Any]:
    path = vault / "episodes" / f"{episode_id}.json"
    if not path.exists():
        raise SystemExit(f"找不到 {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="程序制图：判定 + 渲染")
    parser.add_argument("--episode", help="剧集 id，例如 ep0008")
    parser.add_argument("--vault", default=os.environ.get("BANZHUAN_VAULT") or
                        str(pathlib.Path(os.environ.get("LOCALAPPDATA", "")) / "BanzhuanStudio" / "vault"))
    parser.add_argument("--out", default="", help="输出目录")
    parser.add_argument("--list", action="store_true", help="只打印候选，不出图")
    parser.add_argument("--range", default="", help="手工指定句子范围，如 82-94")
    parser.add_argument("--type", default="", choices=["", "panel", "notice", "newspaper"])
    parser.add_argument("--style", default="", help="样式：cold_hud / parchment / brass / letterpress")
    parser.add_argument("--sentence", default="", help="直接传一段原文做判定（不读库）")
    args = parser.parse_args(argv)

    if args.sentence:
        scores = [score_sentence(s) for s in re.split(r"(?<=[。！？；])", args.sentence) if s.strip()]
        print(json.dumps({"scores": scores}, ensure_ascii=False, indent=2))
        return 0

    if not args.episode:
        parser.print_help()
        return 2

    vault = pathlib.Path(args.vault)
    episode = _load_episode(args.episode, vault)
    sentences = [(_text_of(item)) for item in episode.get("sentences") or []]
    if not sentences:
        sentences = [s for s in re.split(r"(?<=[。！？；])", str(episode.get("chapter") or "")) if s.strip()]

    blocks = detect(sentences)
    if args.type:
        blocks = [b for b in blocks if b["type"] == args.type]
    if args.range:
        a, _, bnd = args.range.partition("-")
        lo, hi = int(a) - 1, int(bnd or a) - 1
        blocks = [dict(b, start=lo, end=hi, sentences=list(range(lo, hi + 1))) for b in blocks[:1]]

    report = []
    out_dir = pathlib.Path(args.out) if args.out else None
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)

    for index, block in enumerate(blocks, start=1):
        spec = build_graphic(block, sentences)
        item = {
            "type": block["type"],
            "range": f"S{block['start'] + 1}–S{block['end'] + 1}",
            "confidence": block["confidence"],
            "signals": block["signals"],
            "spec": spec,
        }
        if out_dir and Image is not None:
            style_key = args.style or ("cold_hud" if spec["kind"] == "panel"
                                       else "letterpress" if spec["kind"] == "newspaper" else "parchment")
            image = RENDERERS[spec["kind"]](spec, style_key=style_key)
            path = out_dir / f"{index:02d}_{spec['kind']}_{block['start'] + 1}{block['end'] + 1}.png"
            image.save(path)
            item["image"] = str(path)
        report.append(item)

    print(json.dumps({"episode": args.episode, "candidates": len(report), "items": report},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Narrative scan: chapter cards -> arc cards -> season bible.

This is the planning pass for a serialized novel.  It does NOT produce
storyboards; it reads chapters in small batches, extracts what a season
showrunner needs (cast, props, reveals, hooks, natural cut points) and folds
the result into a season bible that the darkroom pipeline can consume later.

Design rules:
- One chapter is small (2–4k chars); never ask a model to hold a whole volume.
- Chapter cards are deliberately lossy: they are for planning, not for prose.
- The scan never guesses later plot.  If the text has not revealed a look or
  an item shape yet, the card says so ("原文未描写"); that is the signal to
  create a placeholder card instead of inventing a face.
- Resume-friendly: every card is cached on disk and keyed by a source hash.

Usage:
  python tools/narrative_scan.py --src "C:\\path\\to\\novel" --dry-run
  python tools/narrative_scan.py --src "C:\\path\\to\\novel" --out G:\\harness\\narrative-scan
  python tools/narrative_scan.py --src ... --only season --force
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import requests

# --------------------------------------------------------------------------
# defaults
# --------------------------------------------------------------------------

DEFAULT_VAULT = Path(__file__).resolve().parent.parent / "vault"
DEFAULT_MODEL = "deepseek-flash"
DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_BATCH = 1          # chapters per map call; 2–3 is faster but loses detail
DEFAULT_ARC_SIZE = 8       # chapters per arc card when a volume is too long
DOC_SUFFIXES = {".txt", ".md", ".markdown", ".docx"}
EXCLUDE_WORDS = ("大纲", "设定", "档案", "定调", "规范", "人物", "简介", "摘要", "细纲", "笔记", "设定集")
TEXT_HEADING = re.compile(
    r"^\s*(第\s*[0-9零〇一二三四五六七八九十百千两]+\s*[章回节][^\n]{0,40})\s*$"
)
CHAPTER_IN_NAME = re.compile(r"第\s*([0-9零〇一二三四五六七八九十百千两]+)\s*[章回节]")
VOLUME_IN_NAME = re.compile(r"第\s*([0-9零〇一二三四五六七八九十百千两]+)\s*卷")

CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
             "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
CN_UNITS = {"十": 10, "百": 100, "千": 1000}


def cn_number(value: str) -> int:
    """Parse '一百二十三' / '12' / '十二' into an int (best effort)."""
    value = str(value or "").strip()
    if not value:
        return 0
    if value.isdigit():
        return int(value)
    total = 0
    current = 0
    for char in value:
        if char in CN_DIGITS:
            current = CN_DIGITS[char]
        elif char in CN_UNITS:
            total += (current or 1) * CN_UNITS[char]
            current = 0
        else:
            return 0
    return total + current


def file_hash(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]


def clip(text: str, limit: int) -> str:
    text = str(text or "")
    return text if len(text) <= limit else text[: limit - 1] + "…"


# --------------------------------------------------------------------------
# discovery
# --------------------------------------------------------------------------

@dataclass
class Chapter:
    id: str
    volume: str
    volume_no: int
    chapter_no: int
    title: str
    text: str
    source: Path
    warnings: list[str] = field(default_factory=list)

    @property
    def chars(self) -> int:
        return len(self.text)

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "volume": self.volume,
            "volumeNo": self.volume_no,
            "chapterNo": self.chapter_no,
            "title": self.title,
            "chars": self.chars,
            "source": str(self.source),
        }


def docx_text(path: Path) -> str:
    with zipfile.ZipFile(path) as archive:
        xml = archive.read("word/document.xml").decode("utf-8", "ignore")
    xml = xml.replace("</w:p>", "\n")
    text = re.sub(r"<[^>]+>", "", xml)
    for entity, char in (("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"),
                         ("&quot;", '"'), ("&apos;", "'")):
        text = text.replace(entity, char)
    return "\n".join(line.strip() for line in text.splitlines() if line.strip())


def plain_text(path: Path) -> str:
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "ignore")


def read_document(path: Path) -> str:
    return docx_text(path) if path.suffix.lower() == ".docx" else plain_text(path)


def is_chapter_file(path: Path) -> bool:
    """Keep novel chapters, drop outlines/setting docs sitting next to them."""
    name = path.stem
    if any(word in name for word in EXCLUDE_WORDS):
        return False
    if CHAPTER_IN_NAME.search(name):
        return True
    if VOLUME_IN_NAME.search(path.parent.name):
        return True
    return bool(re.match(r"^\d{1,4}([_\-\s.．]|$)", name))


def discover(src: Path) -> list[Chapter]:
    """Collect chapters in reading order, with volume + chapter numbers."""
    files = [
        path for path in sorted(src.rglob("*"))
        if path.is_file()
        and path.suffix.lower() in DOC_SUFFIXES
        and not path.name.startswith("~$")
        and is_chapter_file(path)
    ]
    chapters: list[Chapter] = []
    fallback_chapter = 0
    for path in files:
        text = read_document(path).strip()
        if not text:
            continue
        vol_match = VOLUME_IN_NAME.search(path.parent.name) or VOLUME_IN_NAME.search(path.name)
        volume_no = cn_number(vol_match.group(1)) if vol_match else 0
        volume = path.parent.name if path.parent != src else ""
        if vol_match and (not volume or volume == src.name):
            volume = f"第{vol_match.group(1)}卷"
        chapter_match = CHAPTER_IN_NAME.search(path.stem)
        chapter_no = cn_number(chapter_match.group(1)) if chapter_match else 0
        heading = ""
        for line in text.splitlines()[:6]:
            found = TEXT_HEADING.match(line)
            if found:
                heading = found.group(1).strip()
                break
        if not chapter_no and heading:
            found = CHAPTER_IN_NAME.search(heading)
            chapter_no = cn_number(found.group(1)) if found else 0
        if not chapter_no:
            fallback_chapter += 1
            chapter_no = fallback_chapter
        title = heading or path.stem
        chapters.append(
            Chapter(
                id="",
                volume=volume,
                volume_no=volume_no,
                chapter_no=chapter_no,
                title=title,
                text=text,
                source=path,
            )
        )
    # Duplicate stems (第一章.docx + 第一章.txt): keep the longer text.
    deduped: dict[tuple[int, int], Chapter] = {}
    for chapter in chapters:
        key = (chapter.volume_no, chapter.chapter_no)
        kept = deduped.get(key)
        if kept is None or chapter.chars > kept.chars:
            deduped[key] = chapter
    ordered = sorted(
        deduped.values(),
        key=lambda item: (item.volume_no, item.chapter_no, item.source.name),
    )
    counters: dict[int, int] = {}
    for chapter in ordered:
        counters[chapter.volume_no] = counters.get(chapter.volume_no, 0) + 1
        chapter.id = f"v{chapter.volume_no or 1}c{counters[chapter.volume_no]:02d}"
    return ordered


# --------------------------------------------------------------------------
# API
# --------------------------------------------------------------------------

class Scanner:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.out = Path(args.out)
        self.base_url = str(args.base_url).rstrip("/")
        self.key = self._api_key()
        self.model = args.model
        self.calls: list[dict[str, Any]] = []
        self.tokens_in = 0
        self.tokens_out = 0

    def _api_key(self) -> str:
        if self.args.api_key:
            return self.args.api_key.strip()
        env = (os.environ.get("DEEPSEEK_API_KEY") or "").strip()
        if env:
            return env
        secrets_file = Path(self.args.vault) / ".secrets.json"
        try:
            secrets = json.loads(secrets_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            secrets = {}
        key = secrets.get("deepseekApiKey") or secrets.get("deepseek_api_key") or ""
        if not key:
            raise SystemExit(
                f"没有 DeepSeek API Key：设置环境变量 DEEPSEEK_API_KEY，或在 {secrets_file} 里配置。"
            )
        return str(key).strip()

    def ask(self, label: str, system: str, user: str, *, max_tokens: int) -> dict[str, Any]:
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0.2,
            "max_tokens": int(max_tokens),
            "stream": False,
        }
        last_error = ""
        for attempt in range(3):
            started = time.time()
            try:
                response = requests.post(
                    f"{self.base_url}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {self.key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                    timeout=self.args.timeout,
                )
            except requests.RequestException as exc:
                last_error = str(exc)
                time.sleep(2 + attempt * 3)
                continue
            elapsed = time.time() - started
            if response.status_code in {429, 500, 502, 503, 504}:
                last_error = f"HTTP {response.status_code}: {response.text[:200]}"
                time.sleep(2 + attempt * 3)
                continue
            if not response.ok:
                raise SystemExit(
                    f"[{label}] DeepSeek 请求失败 HTTP {response.status_code}: {response.text[:300]}"
                )
            data = response.json()
            usage = data.get("usage") or {}
            self.tokens_in += int(usage.get("prompt_tokens") or 0)
            self.tokens_out += int(usage.get("completion_tokens") or 0)
            self.calls.append(
                {
                    "label": label,
                    "seconds": round(elapsed, 1),
                    "prompt": int(usage.get("prompt_tokens") or 0),
                    "completion": int(usage.get("completion_tokens") or 0),
                }
            )
            choice = (data.get("choices") or [{}])[0]
            if choice.get("finish_reason") == "length":
                raise SystemExit(
                    f"[{label}] 输出被 max_tokens（{max_tokens}）截断，请调低 --batch 或调高 max_tokens。"
                )
            content = (choice.get("message") or {}).get("content") or ""
            if not content.strip():
                last_error = "空内容"
                time.sleep(2)
                continue
            parsed = parse_json_object(content)
            if parsed is None:
                (self.out / "raw").mkdir(parents=True, exist_ok=True)
                (self.out / "raw" / f"{label}-bad.json.txt").write_text(content, encoding="utf-8")
                last_error = "返回的不是 JSON"
                continue
            print(
                f"  · {label}: {elapsed:.1f}s, in {usage.get('prompt_tokens')} / out {usage.get('completion_tokens')}"
            )
            return parsed
        raise SystemExit(f"[{label}] 连续失败：{last_error}")

    def run(self, chapters: list[Chapter]) -> dict[str, Any]:
        self.out.mkdir(parents=True, exist_ok=True)
        (self.out / "chapters").mkdir(exist_ok=True)
        (self.out / "arcs").mkdir(exist_ok=True)
        cards = self.map_chapters(chapters)
        arcs = self.build_arcs(chapters, cards)
        bible = self.build_season(chapters, cards, arcs)
        self.write_report(chapters, cards, arcs, bible)
        return {"chapters": cards, "arcs": arcs, "season": bible}

    # ---------------------------------------------------------------- map
    def map_chapters(self, chapters: list[Chapter]) -> list[dict[str, Any]]:
        cards: dict[str, dict[str, Any]] = {}
        pending: list[Chapter] = []
        for chapter in chapters:
            path = self.out / "chapters" / f"{chapter.id}.json"
            if path.exists() and not self.args.force:
                cached = json.loads(path.read_text(encoding="utf-8"))
                if cached.get("sourceHash") == file_hash(chapter.text):
                    cards[chapter.id] = cached
                    print(f"  = {chapter.id} 已缓存")
                    continue
            pending.append(chapter)
        batch_size = max(1, self.args.batch)
        for start in range(0, len(pending), batch_size):
            batch = pending[start:start + batch_size]
            print(f"章卡批次 {start // batch_size + 1}: {', '.join(c.id for c in batch)}")
            payload = {"chapters": [
                {
                    "id": chapter.id,
                    "volume": chapter.volume or "正文",
                    "title": chapter.title,
                    "text": chapter.text,
                }
                for chapter in batch
            ]}
            parsed = self.ask(
                f"map-{batch[0].id}",
                MAP_SYSTEM,
                json.dumps(payload, ensure_ascii=False),
                max_tokens=self.args.map_max_tokens,
            )
            by_id = {}
            for item in parsed.get("chapters") or []:
                if isinstance(item, dict) and item.get("id"):
                    by_id[str(item["id"])] = item
            for chapter in batch:
                card = by_id.get(chapter.id)
                if card is None:
                    card = self.scan_one(chapter)
                card.setdefault("id", chapter.id)
                card["volume"] = chapter.volume or card.get("volume") or "正文"
                card["chapterNo"] = chapter.chapter_no
                card["chars"] = chapter.chars
                card["sourceHash"] = file_hash(chapter.text)
                card["source"] = str(chapter.source)
                cards[chapter.id] = card
                (self.out / "chapters" / f"{chapter.id}.json").write_text(
                    json.dumps(card, ensure_ascii=False, indent=2), encoding="utf-8"
                )
        return [cards[chapter.id] for chapter in chapters if chapter.id in cards]

    def scan_one(self, chapter: Chapter) -> dict[str, Any]:
        print(f"  ! {chapter.id} 批量结果缺章，单独重扫")
        payload = {"chapters": [
            {"id": chapter.id, "volume": chapter.volume or "正文", "title": chapter.title, "text": chapter.text}
        ]}
        parsed = self.ask(
            f"map1-{chapter.id}",
            MAP_SYSTEM,
            json.dumps(payload, ensure_ascii=False),
            max_tokens=self.args.map_max_tokens,
        )
        items = parsed.get("chapters") or []
        return items[0] if items and isinstance(items[0], dict) else {}

    # --------------------------------------------------------------- arcs
    def build_arcs(self, chapters: list[Chapter], cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
        by_id = {card["id"]: card for card in cards}
        groups = group_for_arcs(chapters, max(2, self.args.arc_size))
        arcs: list[dict[str, Any]] = []
        for index, group in enumerate(groups, start=1):
            arc_id = f"arc-{index:02d}"
            path = self.out / "arcs" / f"{arc_id}.json"
            first, last = group[0], group[-1]
            span = f"{first.id}–{last.id}"
            fingerprint = file_hash("".join(c.text for c in group))
            if path.exists() and not self.args.force:
                cached = json.loads(path.read_text(encoding="utf-8"))
                if cached.get("sourceHash") == fingerprint:
                    arcs.append(cached)
                    print(f"  = {arc_id} 已缓存")
                    continue
            print(f"弧卡 {arc_id}: {span}（{len(group)} 章）")
            payload = {
                "volumes": sorted({c.volume for c in group if c.volume}),
                "chapterRange": span,
                "chapterCards": [by_id[c.id] for c in group if c.id in by_id],
            }
            parsed = self.ask(
                f"arc-{arc_id}",
                ARC_SYSTEM,
                json.dumps(payload, ensure_ascii=False),
                max_tokens=self.args.arc_max_tokens,
            )
            parsed["id"] = arc_id
            parsed["chapterRange"] = span
            parsed["chapterIds"] = [c.id for c in group]
            parsed["sourceHash"] = fingerprint
            (self.out / "arcs" / f"{arc_id}.json").write_text(
                json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            arcs.append(parsed)
        return arcs

    # ------------------------------------------------------------- season
    def build_season(
        self,
        chapters: list[Chapter],
        cards: list[dict[str, Any]],
        arcs: list[dict[str, Any]],
    ) -> dict[str, Any]:
        path = self.out / "season-bible.json"
        fingerprint = file_hash(json.dumps([a.get("sourceHash") for a in arcs], ensure_ascii=False))
        if path.exists() and not self.args.force:
            cached = json.loads(path.read_text(encoding="utf-8"))
            if cached.get("sourceHash") == fingerprint:
                print("  = season-bible 已缓存")
                return cached
        print("季书：汇总弧卡")
        payload = {
            "inventory": [c.public() for c in chapters],
            "arcs": arcs,
            "chapterCards": cards,
        }
        parsed = self.ask(
            "season",
            SEASON_SYSTEM,
            json.dumps(payload, ensure_ascii=False),
            max_tokens=self.args.season_max_tokens,
        )
        parsed["sourceHash"] = fingerprint
        parsed["generated"] = time.strftime("%Y-%m-%d %H:%M:%S")
        parsed["model"] = self.model
        (self.out / "season-bible.json").write_text(
            json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (self.out / "season-bible.md").write_text(render_bible(parsed), encoding="utf-8")
        return parsed

    # ------------------------------------------------------------- report
    def write_report(
        self,
        chapters: list[Chapter],
        cards: list[dict[str, Any]],
        arcs: list[dict[str, Any]],
        bible: dict[str, Any],
    ) -> None:
        run = {
            "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
            "model": self.model,
            "chapters": len(chapters),
            "chars": sum(c.chars for c in chapters),
            "chapterCards": len(cards),
            "arcs": len(arcs),
            "calls": self.calls,
            "tokens": {"prompt": self.tokens_in, "completion": self.tokens_out},
        }
        (self.out / "run.json").write_text(
            json.dumps(run, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(
            f"\n完成：{run['chapters']} 章 / {run['chars']} 字 / "
            f"{len(self.calls)} 次调用 / 输入 {self.tokens_in} tokens，输出 {self.tokens_out} tokens"
        )
        print(f"输出目录：{self.out}")


def group_for_arcs(chapters: list[Chapter], arc_size: int) -> list[list[Chapter]]:
    """Prefer volume boundaries; split long volumes into arc_size chunks."""
    by_volume: dict[tuple[int, str], list[Chapter]] = {}
    for chapter in chapters:
        by_volume.setdefault((chapter.volume_no, chapter.volume), []).append(chapter)
    groups: list[list[Chapter]] = []
    for key in sorted(by_volume):
        group = by_volume[key]
        if len(group) <= max(arc_size, 2):
            groups.append(group)
            continue
        for start in range(0, len(group), arc_size):
            groups.append(group[start:start + arc_size])
    return groups


# --------------------------------------------------------------------------
# prompts
# --------------------------------------------------------------------------

MAP_SYSTEM = """NARRATIVE_SCAN_V1
你是长篇小说的结构编辑与场记。输入是若干章的原文（每章带 id、卷、标题）。为每一章输出一张“章卡”，只输出 JSON，不要 Markdown。

铁律：
1. 只写本章已经写出来的东西。不要用后才知道的信息补全；不要推测下一章。
2. 原文没有描写的长相、服装、物品形状，一律写“原文未描写”，绝不编造。这是后面建占位卡的依据。
3. summary 120–180 字：客观白描，写谁想要什么、发生了什么、关系/信息怎么变。不抒情、不评价、不写“气氛紧张”这类空话。
4. characters 只列本章有名字或有画面作用的角色；state 写本章状态或关系变化。
5. newCharacters 是本章第一次出现的人物：appearance 只写原文给出的外形，没有就写“原文未描写”；note 写身份/作用。
6. items 是本章出现或被提到的物品：state 只能是“出现/被提及/形状未写/形状已写”之一，description 只写原文依据。
7. hooks 是章末悬念；setups 是本章埋下、预期后文回收的伏笔；payoffs 是本章回收的前文伏笔（没有就空数组）。
8. reveals 是本章向读者或角色揭示的信息。
9. cutPoints 是适合切集的位置（放在事件结束之后），reason 写为什么适合切在这里。
10. 不引用真实影视、演员、品牌或可识别 IP。

JSON schema：
{
  "chapters": [
    {
      "id": "v1c01",
      "volume": "第一卷",
      "title": "第一章：……",
      "summary": "120–180字",
      "timePlace": "时间·地点·天气",
      "pov": "视角人物",
      "characters": [{"name": "陈凡", "role": "主角", "state": "本章状态/关系变化"}],
      "newCharacters": [{"name": "阿吉", "appearance": "原文未描写", "note": "四师弟"}],
      "items": [{"name": "本命真气", "state": "出现", "description": "原文写到的形态/作用"}],
      "locations": ["逍遥宗山门"],
      "events": ["事件1", "事件2"],
      "hooks": ["章末悬念"],
      "setups": ["本章埋下的伏笔"],
      "payoffs": [],
      "reveals": ["本章揭示的信息"],
      "cutPoints": [{"after": "哪个事件之后", "reason": "为什么适合切集"}],
      "tone": "本章冷暖/节奏",
      "adaptationRisks": ["改编时容易踩的点（没有就空）"]
    }
  ]
}"""

ARC_SYSTEM = """NARRATIVE_ARC_V1
你是长篇小说的分卷/分弧编辑。输入是同一段剧情的章卡（8–12 张），输出一张“弧卡”，只输出 JSON。

要求：
1. 只基于章卡，不要补后文；不确定就留空。
2. logline 用一句话说清这段剧情的核心矛盾。
3. cast 写主要人物在这段弧里的变化，不是人物简介。
4. cutSuggestion 给这段弧最适合的收束位置与理由；episodeBudget 给出这段剧情合理的集数与每集时长依据（按 90–180 秒/集、2–3 章/集估算）。
5. 指出这段弧里“埋了但没回收”的伏笔（openSetups）。

JSON schema：
{
  "id": "arc-01",
  "title": "弧标题",
  "volumes": ["第一卷"],
  "chapterRange": "v1c01–v1c06",
  "logline": "一句话核心矛盾",
  "conflict": "冲突如何升级",
  "cast": [{"name": "陈凡", "arc": "这段里的变化"}],
  "items": [{"name": "本命真气", "thread": "在这段里的作用"}],
  "tone": "这段的基调与节奏",
  "climax": "这段的高点",
  "cliffhanger": "这段结束时的钩子",
  "openSetups": ["埋了未回收的伏笔"],
  "cutSuggestion": {"at": "v1c06", "reason": "为什么切在这里"},
  "episodeBudget": {"episodes": 3, "secondsPerEpisode": 120, "basis": "估算依据"}
}"""

SEASON_SYSTEM = """NARRATIVE_SEASON_V1
你是漫剧的季策划。输入是一季（或当前已完成部分）的章卡与弧卡，输出一份“季书”，只输出 JSON。

要求：
1. 只基于输入材料；材料不够的字段留空数组或空字符串，不要编造后文。
2. castRoster 只列第一季真正有画面作用的人物（8–12 人为上限）。tier 用 lead/support/background；
   designStatus 用 confirmed（原文已写清外形）/ provisional（有暂定方案）/ placeholder（原文未描写）。
   appearance 只写原文给出的特征；revealAt 写外形/身份第一次被揭示的位置（章或集），没有就写“未知”。
3. props 列贯穿性道具（同一件东西反复出现），firstSeen / revealAt 写章号；形状没有描写的标 placeholder。
4. revealSchedule 按顺序列出“在第 X 章揭示什么”，用来安排分镜什么时候藏、什么时候露。
5. episodePlan 把全部章节分到每一集：2–3 章/集，90–180 秒/集；一章内容特别多的可以拆成两集（chapterRange 写同一章）。
   每集写 coreEvent / hook / cast / setups / payoffs / targetSeconds。
6. seasonCut 给本季收束点：切在哪一章之后、为什么、下一季开头要接什么。
7. risks 写改编风险（人物未定形、道具形状未写、伏笔跨度太长等）。

JSON schema：
{
  "title": "季名",
  "logline": "一句话",
  "tone": {"keywords": ["细腻", "烟火气"], "visual": "视觉基调", "pace": "节奏"},
  "themes": ["守护", "传承"],
  "castRoster": [{"name": "陈凡", "tier": "lead", "designStatus": "confirmed", "appearance": "原文给出的特征", "revealAt": "第1章", "notes": ""}],
  "props": [{"name": "本命真气", "firstSeen": "第1章", "revealAt": "未知", "description": "原文依据", "designStatus": "placeholder"}],
  "locations": [{"name": "逍遥宗", "note": "视觉锚点"}],
  "revealSchedule": [{"at": "第1章", "subject": "本命真气", "what": "揭示什么"}],
  "episodePlan": [{"no": 1, "chapterRange": "v1c01–v1c02", "coreEvent": "", "hook": "", "cast": [], "setups": [], "payoffs": [], "targetSeconds": 120}],
  "seasonCut": {"at": "v1c06", "reason": "", "nextSeasonSetup": ""},
  "risks": ["……"]
}"""


# --------------------------------------------------------------------------
# parsing / rendering
# --------------------------------------------------------------------------

def parse_json_object(content: str) -> dict[str, Any] | None:
    text = str(content or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        try:
            data = json.loads(text[start:end + 1])
            return data if isinstance(data, dict) else None
        except json.JSONDecodeError:
            return None
    return None


def render_bible(bible: dict[str, Any]) -> str:
    lines = [f"# {bible.get('title') or '季书'}", ""]
    if bible.get("logline"):
        lines += [f"> {bible['logline']}", ""]
    tone = bible.get("tone") or {}
    if tone:
        lines += ["## 基调", ""]
        lines += [f"- 关键词：{'、'.join(tone.get('keywords') or [])}"]
        lines += [f"- 视觉：{tone.get('visual') or ''}"]
        lines += [f"- 节奏：{tone.get('pace') or ''}", ""]
    if bible.get("themes"):
        lines += [f"- 主题：{'、'.join(bible['themes'])}", ""]
    roster = bible.get("castRoster") or []
    if roster:
        lines += ["## 人物表", "", "| 人物 | 层级 | 造型状态 | 外形依据 | 揭示位置 | 备注 |",
                  "| --- | --- | --- | --- | --- | --- |"]
        for item in roster:
            lines.append(
                f"| {item.get('name','')} | {item.get('tier','')} | {item.get('designStatus','')} | "
                f"{clip(item.get('appearance',''), 40)} | {item.get('revealAt','')} | {clip(item.get('notes',''), 40)} |"
            )
        lines.append("")
    props = bible.get("props") or []
    if props:
        lines += ["## 道具", "", "| 道具 | 首次出现 | 揭示 | 状态 | 说明 |", "| --- | --- | --- | --- | --- |"]
        for item in props:
            lines.append(
                f"| {item.get('name','')} | {item.get('firstSeen','')} | {item.get('revealAt','')} | "
                f"{item.get('designStatus','')} | {clip(item.get('description',''), 50)} |"
            )
        lines.append("")
    reveals = bible.get("revealSchedule") or []
    if reveals:
        lines += ["## 揭示时间表", ""]
        for item in reveals:
            lines.append(f"- {item.get('at','')} · {item.get('subject','')}：{item.get('what','')}")
        lines.append("")
    plan = bible.get("episodePlan") or []
    if plan:
        lines += ["## 分集表", "", "| 集 | 章范围 | 核心事件 | 钩子 | 目标秒数 |", "| --- | --- | --- | --- | --- |"]
        for item in plan:
            lines.append(
                f"| {item.get('no','')} | {item.get('chapterRange','')} | {clip(item.get('coreEvent',''), 36)} | "
                f"{clip(item.get('hook',''), 30)} | {item.get('targetSeconds','')} |"
            )
        lines.append("")
    cut = bible.get("seasonCut") or {}
    if cut:
        lines += ["## 季末切点", "", f"- 切在：{cut.get('at','')}", f"- 理由：{cut.get('reason','')}",
                  f"- 下一季接：{cut.get('nextSeasonSetup','')}", ""]
    if bible.get("risks"):
        lines += ["## 改编风险", ""] + [f"- {item}" for item in bible["risks"]] + [""]
    return "\n".join(lines)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="小说叙事扫描：章卡 → 弧卡 → 季书")
    parser.add_argument("--src", required=True, help="小说文件夹（可含卷子目录）")
    parser.add_argument("--out", default="narrative-scan", help="输出目录")
    parser.add_argument("--vault", default=str(DEFAULT_VAULT), help="从哪个 vault 读 .secrets.json")
    parser.add_argument("--api-key", default="", help="DeepSeek API Key（默认读环境变量或 vault）")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument(
        "--batch", type=int, default=DEFAULT_BATCH,
        help="每次调用读几章。默认 1（细节最全）；2–3 更快，但会丢场景锚点与切点",
    )
    parser.add_argument("--arc-size", type=int, default=DEFAULT_ARC_SIZE)
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--map-max-tokens", type=int, default=24000)
    parser.add_argument("--arc-max-tokens", type=int, default=12000)
    parser.add_argument("--season-max-tokens", type=int, default=20000)
    parser.add_argument("--limit", type=int, default=0, help="只扫前 N 章（试跑）")
    parser.add_argument("--force", action="store_true", help="忽略缓存重扫")
    parser.add_argument("--dry-run", action="store_true", help="只列章节与调用预算，不调模型")
    parser.add_argument("--only", choices=["chapters", "arcs", "season"], default="", help="只跑某一层")
    return parser


def main() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    args = build_parser().parse_args()
    src = Path(args.src).expanduser().resolve()
    if not src.exists():
        raise SystemExit(f"找不到目录：{src}")
    chapters = discover(src)
    if args.limit:
        chapters = chapters[: args.limit]
    if not chapters:
        raise SystemExit("没有找到可读章节（.txt/.md/.docx）。")
    total_chars = sum(c.chars for c in chapters)
    batches = (len(chapters) + max(1, args.batch) - 1) // max(1, args.batch)
    groups = group_for_arcs(chapters, max(2, args.arc_size))
    print(f"发现 {len(chapters)} 章，共 {total_chars} 字")
    for chapter in chapters:
        print(f"  {chapter.id:<8} {chapter.volume or '正文':<6} {chapter.title[:26]:<28} {chapter.chars} 字")
    print(
        f"预计调用：章卡 {batches} 次 + 弧卡 {len(groups)} 次 + 季书 1 次 = {batches + len(groups) + 1} 次"
    )
    print(f"预估输入 tokens：约 {int(total_chars / 1.5):,}（章卡）+ {int(total_chars / 4):,}（弧卡/季书汇总）")
    if args.dry_run:
        print("dry-run：未调用模型。")
        return
    scanner = Scanner(args)
    if args.only == "chapters":
        scanner.out.mkdir(parents=True, exist_ok=True)
        scanner.map_chapters(chapters)
    elif args.only == "arcs":
        cards = load_cards(scanner.out, chapters)
        scanner.build_arcs(chapters, cards)
    elif args.only == "season":
        cards = load_cards(scanner.out, chapters)
        arcs = load_arcs(scanner.out)
        scanner.build_season(chapters, cards, arcs)
    else:
        # Fail early on a bad key before spending a long scan.
        scanner.ask(
            "ping",
            "只回复 {}",
            "ping",
            max_tokens=200,
        )
        scanner.run(chapters)


def load_cards(out: Path, chapters: list[Chapter]) -> list[dict[str, Any]]:
    cards = []
    for chapter in chapters:
        path = out / "chapters" / f"{chapter.id}.json"
        if path.exists():
            cards.append(json.loads(path.read_text(encoding="utf-8")))
    return cards


def load_arcs(out: Path) -> list[dict[str, Any]]:
    return [
        json.loads(path.read_text(encoding="utf-8"))
        for path in sorted((out / "arcs").glob("arc-*.json"))
    ]


if __name__ == "__main__":
    main()

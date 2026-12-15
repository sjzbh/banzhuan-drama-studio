"""Season scan inside the darkroom: chapters -> cards -> arcs -> season bible.

The pipeline produces one episode from one chapter (or a few merged chapters).
A serialized novel needs one more layer above that: read a batch of chapters,
lock the cast/props/reveal plan, then allocate episodes.  This service owns that
layer and hands finished episode plans to EpisodeService.

Design mirrors tools/narrative_scan.py: one chapter per call, cards are lossy
planning artifacts, and anything the text has not revealed is marked as a
placeholder instead of being invented.
"""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from typing import Any

from .config import Config
from . import tone as tone_layer
from .looks import compose_look
from .pipeline import EpisodeService
from .providers import DeepSeekClient, ProviderError, build_text_provider
from .store import Library
from .styles import normalize_style_key, resolve_style, style_visual
from .utils import atomic_write_json, atomic_write_text, clip_text, now_iso, read_json

ARC_SIZE = 8
CHAPTER_RE = re.compile(r"v(\d+)c(\d+)")
RANGE_RE = re.compile(r"v\d+c\d+\s*[–—\-~至]\s*v\d+c\d+")

MAP_SYSTEM = """NARRATIVE_SCAN_V1
你是长篇小说的结构编辑与场记。输入是若干章的原文（每章带 id、卷、标题）。为每一章输出一张“章卡”，只输出 JSON，不要 Markdown。

铁律：
1. 只写本章已经写出来的东西，不要用后才知道的信息补全，不要推测下一章。
2. 原文没有描写的长相、服装、物品形状，一律写“原文未描写”，绝不编造——这是后面建占位卡的依据。
3. summary 120–180 字：客观白描，写谁想要什么、发生了什么、关系/信息怎么变。不抒情、不评价。
4. characters 只列本章有名字或有画面作用的角色；state 写本章状态或关系变化。
5. newCharacters 是本章第一次出现的人物：face / hair / body / outfit 只写原文给出的可见特征，没有就写“原文未描写”；不要写动作、处境、关系、情绪、评价或画风词。
6. items 是本章出现或被提到的物品：state 只能是“出现/被提及/形状未写/形状已写”之一。
7. hooks 章末悬念；setups 本章埋下的伏笔；payoffs 本章回收的前文伏笔（没有就空数组）。
8. reveals 本章向读者或角色揭示的信息。
9. cutPoints 适合切集的位置（事件结束之后），reason 写原因。
10. 不引用真实影视、演员、品牌或可识别 IP。

JSON schema：
{"chapters":[{"id":"v1c01","volume":"第一卷","title":"第一章：……","summary":"120–180字","timePlace":"时间·地点·天气","pov":"视角人物","characters":[{"name":"","role":"","state":""}],"newCharacters":[{"name":"","face":"原文未描写","hair":"","body":"","outfit":"","note":""}],"items":[{"name":"","state":"出现","description":""}],"locations":[],"events":[],"hooks":[],"setups":[],"payoffs":[],"reveals":[],"cutPoints":[{"after":"","reason":""}],"tone":"","adaptationRisks":[]}]}"""

ARC_SYSTEM = """NARRATIVE_ARC_V1
你是长篇小说的分弧编辑。输入是同一段剧情的章卡（最多 8 张），输出一张“弧卡”，只输出 JSON。
只基于章卡，不补后文；不确定就留空。cast 写人物在这段弧里的变化，不是人物简介。openSetups 写埋了未回收的伏笔。
cutSuggestion 给最适合的收束位置与理由；episodeBudget 按 90–180 秒/集、2–3 章/集估算。

JSON schema：
{"id":"arc-01","title":"","volumes":[],"chapterRange":"","logline":"","conflict":"","cast":[{"name":"","arc":""}],"items":[{"name":"","thread":""}],"tone":"","climax":"","cliffhanger":"","openSetups":[],"cutSuggestion":{"at":"","reason":""},"episodeBudget":{"episodes":0,"secondsPerEpisode":120,"basis":""}}"""

SEASON_SYSTEM = """NARRATIVE_SEASON_V1
你是漫剧的季策划。输入是一季（或当前已完成部分）的章卡与弧卡，输出一份“季书”，只输出 JSON。

要求：
1. 只基于输入材料；材料不够的字段留空数组或空字符串，不编造后文。
2. castRoster 只列第一季真正有画面作用的人物（上限 12）。tier=lead/support/background；
   designStatus=confirmed（原文写清外形）/provisional（有暂定方案）/placeholder（原文未描写）。
   face / hair / body / outfit 只写原文给出的稳定可见特征；不要写动作、处境、关系、情绪、评价或画风词。revealAt 写外形/身份第一次揭示的位置。
3. props 列贯穿性道具，firstSeen / revealAt 写章号；形状未写的标 placeholder。
4. revealSchedule 按顺序列“在第 X 章揭示什么”，用于安排分镜的藏与露。
5. episodePlan 把全部章节分到每一集：2–3 章/集，90–180 秒/集；一章内容特别多的可以拆两集。
   每集必须有 chapterRange（用 vXcYY 格式），写 coreEvent / hook / cast / setups / payoffs / targetSeconds。
6. seasonCut 给本季收束点：切在哪一章之后、为什么、下一季开头接什么。
7. tone 是整季的基调：key 从 sweet / gag / shonen / intrigue / tragic / suspense / healing / flirt / cold / dark_comedy / carnival / epic（或对应中文名）里选一个；home 用六轴 0–1：bright 明暗、energy 能量、control 控制、warmth 温度、weight 重量、stylization 表演幅度。never 写这部戏绝对不允许的味道，anchors 写 2–4 个「这就是这部戏」的参考画面/句子。不确定的字段留空，不要编。
8. risks 写改编风险（人物未定形、道具形状未写、伏笔跨度过长等）。

JSON schema：
{"title":"","logline":"","tone":{"key":"","home":{"bright":0.5,"energy":0.5,"control":0.5,"warmth":0.5,"weight":0.5,"stylization":0.5},"never":[],"anchors":[],"visual":"","pace":""},"themes":[],"castRoster":[{"name":"","tier":"lead","designStatus":"confirmed","face":"","hair":"","body":"","outfit":"","revealAt":"","notes":""}],"props":[{"name":"","firstSeen":"","revealAt":"","description":"","designStatus":"placeholder"}],"locations":[{"name":"","note":""}],"revealSchedule":[{"at":"","subject":"","what":""}],"episodePlan":[{"no":1,"chapterRange":"v1c01–v1c02","coreEvent":"","hook":"","cast":[],"setups":[],"payoffs":[],"targetSeconds":120}],"seasonCut":{"at":"","reason":"","nextSeasonSetup":""},"risks":[]}"""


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
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        try:
            data = json.loads(text[start:end + 1])
            return data if isinstance(data, dict) else None
        except json.JSONDecodeError:
            return None
    return None


class SeasonService:
    def __init__(self, config: Config, library: Library, episodes: EpisodeService) -> None:
        self.config = config
        self.library = library
        self.episodes = episodes
        self.dir = config.vault_dir / "seasons"
        self.lock = threading.RLock()
        self._cancel: dict[str, bool] = {}

    # ------------------------------------------------------------------
    # storage
    # ------------------------------------------------------------------
    def _path(self, season_id: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9_-]", "", season_id)[:60]
        return self.dir / f"{safe}.json"

    def _next_id(self) -> str:
        numbers = []
        for path in self.dir.glob("se*.json"):
            match = re.match(r"^se(\d+)", path.stem)
            if match:
                numbers.append(int(match.group(1)))
        return f"se{max(numbers, default=0) + 1:04d}"

    def _load(self, season_id: str) -> dict[str, Any]:
        data = read_json(self._path(season_id), None)
        if not isinstance(data, dict):
            raise KeyError("季项目不存在")
        return data

    def _save(self, season: dict[str, Any]) -> None:
        season["updated"] = now_iso()
        self.dir.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self._path(str(season["id"])), season)

    def _chapter_path(self, season_id: str, chapter_id: str) -> Path:
        folder = self.dir / season_id / "chapters"
        folder.mkdir(parents=True, exist_ok=True)
        return folder / f"{chapter_id}.txt"

    def chapter_text(self, season: dict[str, Any], chapter_id: str) -> str:
        path = self._chapter_path(str(season["id"]), chapter_id)
        if path.exists():
            return path.read_text(encoding="utf-8")
        return ""

    # ------------------------------------------------------------------
    # public view
    # ------------------------------------------------------------------
    @staticmethod
    def _public(season: dict[str, Any]) -> dict[str, Any]:
        data = json.loads(json.dumps(season, ensure_ascii=False))
        return data

    def list(self) -> list[dict[str, Any]]:
        items = []
        for path in sorted(self.dir.glob("se*.json"), key=lambda p: p.name, reverse=True):
            raw = read_json(path, None)
            if not isinstance(raw, dict):
                continue
            progress = raw.get("progress") or {}
            items.append(
                {
                    "id": raw.get("id"),
                    "title": raw.get("title"),
                    "status": raw.get("status", "queued"),
                    "chapterCount": len(raw.get("chapters") or []),
                    "chars": sum(int(item.get("chars") or 0) for item in raw.get("chapters") or []),
                    "progress": progress,
                    "created": raw.get("created"),
                    "updated": raw.get("updated"),
                    "error": raw.get("error") or "",
                }
            )
        return items

    def get(
        self,
        season_id: str,
        *,
        include_texts: bool = False,
        include_cards: bool = True,
    ) -> dict[str, Any]:
        with self.lock:
            season = self._load(season_id)
            if include_texts:
                season["chapterTexts"] = {
                    item["id"]: self.chapter_text(season, item["id"])
                    for item in season.get("chapters") or []
                }
            if not include_cards:
                season = dict(season)
                season.pop("cards", None)
            return self._public(season)

    # ------------------------------------------------------------------
    # create / scan
    # ------------------------------------------------------------------
    def create(
        self,
        *,
        title: str,
        chapters: list[dict[str, Any]],
        model: str = "",
        arc_size: int = ARC_SIZE,
        style_key: str = "",
        gag_enabled: bool = False,
        tone_key: str = "",
        tone: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        cleaned = [
            {"title": str(item.get("title") or f"第{i + 1}章").strip()[:80],
             "text": str(item.get("text") or "").strip()}
            for i, item in enumerate(chapters)
            if isinstance(item, dict) and str(item.get("text") or "").strip()
        ]
        if not cleaned:
            raise ValueError("没有可扫描的章节正文")
        total = sum(len(item["text"]) for item in cleaned)
        if total < 80:
            raise ValueError("正文太短，至少需要 80 个字符")
        if total > 1_500_000:
            raise ValueError("一次扫描的正文超过 150 万字符，请分季扫描")
        with self.lock:
            season_id = self._next_id()
            tone_data = tone_layer.coerce_tone(tone, tone_key) if (tone or tone_key) else None
            metas = []
            for index, item in enumerate(cleaned, start=1):
                chapter_id = f"v1c{index:02d}"
                atomic_write_text(self._chapter_path(season_id, chapter_id), item["text"])
                metas.append(
                    {
                        "id": chapter_id,
                        "index": index,
                        "title": item["title"],
                        "chars": len(item["text"]),
                    }
                )
            season = {
                "id": season_id,
                "title": str(title or "未命名季").strip()[:80],
                "status": "queued",
                "model": model or str(self.config.load_settings().get("scan_model") or "deepseek-chat"),
                "styleKey": normalize_style_key(style_key),
                "style": style_visual(style_key),
                "gagEnabled": bool(gag_enabled),
                "toneKey": (tone_data or {}).get("key") or "",
                "tone": tone_data or {},
                "arcSize": max(2, min(12, int(arc_size or ARC_SIZE))),
                "chapters": metas,
                "cards": [],
                "arcs": [],
                "bible": None,
                "progress": {"phase": "queued", "done": 0, "total": len(metas), "message": "排队中"},
                "build": {"status": "idle", "done": 0, "total": 0, "episodes": [], "error": ""},
                "error": "",
                "created": now_iso(),
                "updated": now_iso(),
            }
            self._save(season)
        self._cancel[season_id] = False
        threading.Thread(target=self._run, args=(season_id,), daemon=True).start()
        return self.get(season_id, include_texts=False)

    def update(
        self,
        season_id: str,
        *,
        gag_enabled: bool | None = None,
        tone_key: str | None = None,
        tone: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """改季级默认（喜剧开关 / 基调）；之后拆出的分集自动继承。"""
        with self.lock:
            season = self._load(season_id)
            if gag_enabled is not None:
                season["gagEnabled"] = bool(gag_enabled)
            if tone_key is not None or tone is not None:
                normalized = tone_layer.coerce_tone(
                    tone if tone is not None else tone_key,
                    str(tone_key or ""),
                )
                if normalized:
                    season["toneKey"] = normalized["key"]
                    season["tone"] = normalized
                else:
                    season["toneKey"] = ""
                    season["tone"] = {}
            self._save(season)
            return self.get(season_id, include_texts=False)

    def cancel(self, season_id: str) -> dict[str, Any]:
        self._cancel[season_id] = True
        with self.lock:
            season = self._load(season_id)
            if season.get("status") in {"queued", "running"}:
                season["status"] = "cancelled"
                season["progress"] = {**season.get("progress", {}), "phase": "cancelled", "message": "已取消"}
                self._save(season)
            return self._public(season)

    def _run(self, season_id: str) -> None:
        try:
            with self.lock:
                season = self._load(season_id)
                season["status"] = "running"
                season["progress"] = {"phase": "chapters", "done": 0, "total": len(season["chapters"]), "message": "读取章节"}
                self._save(season)
            cards: list[dict[str, Any]] = []
            for index, meta in enumerate(season["chapters"], start=1):
                if self._cancel.get(season_id):
                    raise RuntimeError("已取消")
                text = self.chapter_text(season, meta["id"])
                card = self._scan_chapter(season, meta, text)
                card["id"] = meta["id"]
                card["title"] = card.get("title") or meta["title"]
                card["chars"] = meta["chars"]
                cards.append(card)
                with self.lock:
                    season = self._load(season_id)
                    season["cards"] = cards
                    season["progress"] = {
                        "phase": "chapters",
                        "done": index,
                        "total": len(season["chapters"]),
                        "message": f"章卡 {index}/{len(season['chapters'])}",
                    }
                    self._save(season)
            arcs = self._build_arcs(season, cards)
            with self.lock:
                season = self._load(season_id)
                season["arcs"] = arcs
                season["progress"] = {"phase": "season", "done": 0, "total": 1, "message": "汇总季书"}
                self._save(season)
            bible = self._build_season(season, cards, arcs)
            bible["chapterIds"] = [item["id"] for item in season["chapters"]]
            bible = self._attach_plan_chapters(bible, season["chapters"])
            with self.lock:
                season = self._load(season_id)
                season["bible"] = bible
                if not isinstance(season.get("tone"), dict) or not season.get("tone"):
                    inferred = tone_layer.coerce_tone(bible.get("tone"))
                    if inferred:
                        season["tone"] = inferred
                        season["toneKey"] = inferred["key"]
                season["status"] = "done"
                season["progress"] = {"phase": "done", "done": 1, "total": 1, "message": "季书完成"}
                self._save(season)
        except Exception as exc:  # noqa: BLE001 - surfaced to the UI
            with self.lock:
                try:
                    season = self._load(season_id)
                except KeyError:
                    return
                season["status"] = "failed"
                season["error"] = str(exc)[:800]
                season["progress"] = {
                    **season.get("progress", {}),
                    "phase": "failed",
                    "message": str(exc)[:200],
                }
                self._save(season)

    def _client(self, season: dict[str, Any]) -> tuple[DeepSeekClient, str]:
        settings = self.config.load_settings()
        client, default_model, _provider = build_text_provider(self.config, settings)
        model = str(season.get("model") or settings.get("scan_model") or default_model)
        return client, model

    def _scan_chapter(self, season: dict[str, Any], meta: dict[str, Any], text: str) -> dict[str, Any]:
        client, model = self._client(season)
        payload = {
            "chapters": [
                {"id": meta["id"], "volume": "正文", "title": meta["title"], "text": text}
            ]
        }
        raw = client.chat_json(
            [
                {"role": "system", "content": MAP_SYSTEM},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
            model=model,
            temperature=0.2,
            max_tokens=24000,
        )
        items = raw.get("chapters") if isinstance(raw.get("chapters"), list) else []
        if not items or not isinstance(items[0], dict):
            raise ValueError(f"第 {meta['index']} 章没有返回章卡")
        card = items[0]
        card.setdefault("summary", "")
        card.setdefault("characters", [])
        card.setdefault("newCharacters", [])
        card.setdefault("items", [])
        return card

    def _build_arcs(self, season: dict[str, Any], cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
        client, model = self._client(season)
        size = int(season.get("arcSize") or ARC_SIZE)
        arcs = []
        for start in range(0, len(cards), size):
            group = cards[start:start + size]
            if not group:
                continue
            arc_no = len(arcs) + 1
            payload = {
                "volumes": [],
                "chapterRange": f"{group[0]['id']}–{group[-1]['id']}",
                "chapterCards": group,
            }
            raw = client.chat_json(
                [
                    {"role": "system", "content": ARC_SYSTEM},
                    {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
                ],
                model=model,
                temperature=0.2,
                max_tokens=12000,
            )
            raw["id"] = f"arc-{arc_no:02d}"
            raw["chapterIds"] = [item["id"] for item in group]
            raw["chapterRange"] = payload["chapterRange"]
            arcs.append(raw)
            with self.lock:
                current = self._load(str(season["id"]))
                current["arcs"] = list(arcs)
                current["progress"] = {
                    "phase": "arcs",
                    "done": arc_no,
                    "total": max(1, (len(cards) + size - 1) // size),
                    "message": f"弧卡 {arc_no}",
                }
                self._save(current)
        return arcs

    def _build_season(
        self,
        season: dict[str, Any],
        cards: list[dict[str, Any]],
        arcs: list[dict[str, Any]],
    ) -> dict[str, Any]:
        client, model = self._client(season)
        payload = {"inventory": season["chapters"], "arcs": arcs, "chapterCards": cards}
        raw = client.chat_json(
            [
                {"role": "system", "content": SEASON_SYSTEM},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
            model=model,
            temperature=0.2,
            max_tokens=24000,
        )
        raw.setdefault("title", f"{season['title']}·第一季")
        raw.setdefault("episodePlan", [])
        return raw

    @staticmethod
    def _attach_plan_chapters(bible: dict[str, Any], chapters: list[dict[str, Any]]) -> dict[str, Any]:
        ids = [item["id"] for item in chapters]
        position = {chapter_id: index for index, chapter_id in enumerate(ids)}

        def resolve(item: dict[str, Any]) -> list[str]:
            explicit = item.get("chapterIds")
            if isinstance(explicit, list) and explicit:
                picked = [str(value) for value in explicit if str(value) in position]
                if picked:
                    return picked
            text = str(item.get("chapterRange") or "")
            found = CHAPTER_RE.findall(text)
            tokens = [f"v{vol}c{num}" for vol, num in found]
            tokens = [token for token in tokens if token in position]
            if not tokens:
                return []
            if len(tokens) >= 2:
                first, last = position[tokens[0]], position[tokens[-1]]
                if first > last:
                    first, last = last, first
                return ids[first:last + 1]
            return tokens

        for item in bible.get("episodePlan") or []:
            if not isinstance(item, dict):
                continue
            item["chapterIds"] = resolve(item)
            try:
                item["targetSeconds"] = max(30, min(300, int(item.get("targetSeconds") or 120)))
            except (TypeError, ValueError):
                item["targetSeconds"] = 120
        return bible

    def chapter(self, season_id: str, chapter_id: str) -> dict[str, Any]:
        """Return one preserved chapter text from a season."""
        with self.lock:
            season = self._load(season_id)
            meta = next(
                (
                    item for item in season.get("chapters") or []
                    if str(item.get("id")) == str(chapter_id)
                ),
                None,
            )
            if not meta:
                raise KeyError("章节不存在")
            return {
                **meta,
                "seasonId": season.get("id"),
                "seasonTitle": season.get("title"),
                "text": self.chapter_text(season, str(chapter_id)),
            }

    # ------------------------------------------------------------------
    # build episodes
    # ------------------------------------------------------------------
    def build(self, season_id: str, numbers: list[int] | None = None) -> dict[str, Any]:
        with self.lock:
            season = self._load(season_id)
            if season.get("status") != "done" or not season.get("bible"):
                raise ValueError("季书还没完成，不能建剧集")
            if (season.get("build") or {}).get("status") == "running":
                raise ValueError("正在建剧集，先等它跑完")
            plan = [
                item for item in (season["bible"].get("episodePlan") or [])
                if isinstance(item, dict) and item.get("chapterIds")
            ]
            if numbers:
                wanted = {int(value) for value in numbers}
                plan = [item for item in plan if int(item.get("no") or 0) in wanted]
            built = {
                int(item.get("episodeNo") or 0)
                for item in (season.get("build") or {}).get("episodes") or []
            }
            plan = [item for item in plan if int(item.get("no") or 0) not in built]
            if not plan:
                raise ValueError("这些集已经建过了，或分集表里没有可用的集")
            season["build"] = {
                "status": "running",
                "done": 0,
                "total": len(plan),
                "episodes": [],
                "error": "",
                "current": 0,
            }
            self._save(season)
        threading.Thread(target=self._build_worker, args=(season_id, plan), daemon=True).start()
        return self._public(season)

    def _build_worker(self, season_id: str, plan: list[dict[str, Any]]) -> None:
        for item in plan:
            with self.lock:
                season = self._load(season_id)
                season["build"]["current"] = int(item.get("no") or 0)
                self._save(season)
            try:
                episode = self._build_one(season, item)
                with self.lock:
                    season = self._load(season_id)
                    season["build"]["done"] += 1
                    season["build"]["episodes"].append(
                        {"id": episode.get("id"), "episodeNo": item.get("no"), "title": episode.get("title")}
                    )
                    self._save(season)
            except Exception as exc:  # noqa: BLE001
                with self.lock:
                    season = self._load(season_id)
                    season["build"]["status"] = "failed"
                    season["build"]["error"] = f"第 {item.get('no')} 集：{exc}"[:500]
                    self._save(season)
                return
        with self.lock:
            season = self._load(season_id)
            season["build"]["status"] = "done"
            self._save(season)

    def _build_one(self, season: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
        ids = [str(value) for value in item.get("chapterIds") or []]
        chunks = []
        for chapter_id in ids:
            text = self.chapter_text(season, chapter_id)
            if text.strip():
                chunks.append({"title": self._chapter_title(season, chapter_id), "text": text})
        if not chunks:
            raise ValueError("这一集没有找到章节正文")
        context = self._season_context(season)
        episode_number = int(item.get("no") or 0)
        result = self.episodes.analyze(
            title=f"{season['title']} · 第 {episode_number} 集",
            chapter="\n\n".join(chunk["text"] for chunk in chunks),
            chapters=chunks,
            target_seconds=int(item.get("targetSeconds") or 120),
            duration=5,
            ratio="16:9",
            style=str(style_visual(season.get("styleKey"))),
            style_key=str(normalize_style_key(season.get("styleKey"))),
            generate_audio=False,
            gag_enabled=bool(season.get("gagEnabled")),
            tone_key=str(season.get("toneKey") or ""),
            tone=season.get("tone") if isinstance(season.get("tone"), dict) else None,
            notes=str(item.get("coreEvent") or "")[:600],
            season_context=context,
        )
        episode_id = str(result.get("id"))
        with self.episodes.lock:
            episode = self.episodes._load(episode_id)
            episode["seasonId"] = season["id"]
            episode["seasonTitle"] = season["title"]
            episode["seasonEpisodeNo"] = episode_number
            episode["seasonContext"] = context
            self._apply_cast_design(episode, context)
            self.episodes._save(episode)
            return self.episodes._public(episode)

    @staticmethod
    def _chapter_title(season: dict[str, Any], chapter_id: str) -> str:
        for item in season.get("chapters") or []:
            if item.get("id") == chapter_id:
                return str(item.get("title") or chapter_id)
        return chapter_id

    @staticmethod
    def _season_context(season: dict[str, Any]) -> dict[str, Any]:
        bible = season.get("bible") or {}
        return {
            "seasonId": season.get("id"),
            "title": season.get("title"),
            "styleKey": normalize_style_key(season.get("styleKey")),
            "style": style_visual(season.get("styleKey")),
            "gagEnabled": bool(season.get("gagEnabled")),
            "tone": season.get("tone") or bible.get("tone") or {},
            "themes": bible.get("themes") or [],
            "cast": bible.get("castRoster") or [],
            "props": bible.get("props") or [],
            "locations": bible.get("locations") or [],
            "revealSchedule": bible.get("revealSchedule") or [],
            "seasonCut": bible.get("seasonCut") or {},
            "risks": bible.get("risks") or [],
        }

    @staticmethod
    def _apply_cast_design(episode: dict[str, Any], context: dict[str, Any]) -> None:
        design = {str(item.get("name")): item for item in context.get("cast") or []}
        by_base: dict[str, dict[str, Any]] = {}
        for name, item in design.items():
            by_base.setdefault(name.split("·")[0], item)
        for member in episode.get("cast") or []:
            name = str(member.get("name") or "")
            item = design.get(name)
            exact = item is not None
            if item is None:
                item = by_base.get(name.split("·")[0])
            if item is None:
                face = str(member.get("face") or "")
                appearance = str(member.get("appearance") or "")
                if "原文未描写" in face or "待补" in face or "原文未描写" in appearance or "待补" in appearance:
                    member["designStatus"] = member.get("designStatus") or "placeholder"
                continue
            status = str(item.get("designStatus") or "")
            member["designStatus"] = status
            member["seasonRevealAt"] = item.get("revealAt") or ""
            member["seasonNotes"] = item.get("notes") or ""
            # Form variants (冷于冰·婴孩/少年) must keep their own look;
            # only the exact roster entry may override it.
            if exact and status == "confirmed" and (item.get("face") or item.get("hair") or item.get("body") or item.get("outfit")):
                member["face"] = str(item.get("face") or "")[:300]
                member["hair"] = str(item.get("hair") or "")[:300]
                member["body"] = str(item.get("body") or "")[:300]
                member["outfit"] = str(item.get("outfit") or "")[:600]
                member["appearance"] = str(member.get("appearance") or "").strip() or compose_look(
                    member["face"], member["hair"], member["body"], member["outfit"]
                )
            elif status == "placeholder" and not str(member.get("face") or member.get("appearance") or "").strip():
                member["face"] = "原文未描写，待补："
                member["appearance"] = "原文未描写，待补："

    # ------------------------------------------------------------------
    # delete
    # ------------------------------------------------------------------
    def delete(self, season_id: str) -> None:
        with self.lock:
            path = self._path(season_id)
            if not path.exists():
                raise KeyError("季项目不存在")
            path.unlink()
            folder = self.dir / re.sub(r"[^A-Za-z0-9_-]", "", season_id)
            if folder.exists():
                import shutil

                shutil.rmtree(folder, ignore_errors=True)


"""Tests for the in-app season scan (chapters -> cards -> arcs -> episodes)."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path

from darkroom.config import Config
from darkroom.pipeline import EpisodeService, _season_prompt_block
from darkroom.season import SeasonService
from darkroom.store import Library

CHAPTERS = [
    {"title": "第一章 山门", "text": "陈凡在山门前练剑。" * 30},
    {"title": "第二章 市井", "text": "陈凡下山卖米，碰见王掌柜。" * 30},
    {"title": "第三章 夜雨", "text": "夜里下起雨，阿吉喊他吃饭。" * 30},
]

BIBLE = {
    "title": "测试季",
    "logline": "一个穷宗门的日常。",
    "tone": {"keywords": ["烟火气"], "visual": "暖色实景", "pace": "前缓后紧"},
    "themes": ["守护"],
    "castRoster": [
        {
            "name": "陈凡",
            "tier": "lead",
            "designStatus": "placeholder",
            "appearance": "原文未描写",
            "revealAt": "第1章",
            "notes": "主角，外形待定",
        },
        {
            "name": "林清玄",
            "tier": "support",
            "designStatus": "confirmed",
            "appearance": "青衫，身姿挺拔，面容俊美",
            "revealAt": "第1章",
            "notes": "",
        },
    ],
    "props": [
        {"name": "本命真气", "firstSeen": "第1章", "revealAt": "第1章", "description": "金色气息", "designStatus": "confirmed"}
    ],
    "revealSchedule": [
        {"at": "第1章", "subject": "本命真气", "what": "沉睡在气海，不提升修为"}
    ],
    "episodePlan": [
        {
            "no": 1,
            "chapterRange": "v1c01–v1c03",
            "coreEvent": "卖米与夜雨",
            "hook": "北边阴霾",
            "cast": ["陈凡"],
            "setups": ["本命真气"],
            "payoffs": [],
            "targetSeconds": 120,
        }
    ],
    "seasonCut": {"at": "v1c03", "reason": "日常告一段落", "nextSeasonSetup": "危机逼近"},
    "risks": ["陈凡外形未定"],
}


class FakeChat:
    def chat_json(self, messages, **kwargs):
        system = str(messages[0].get("content") or "") if messages else ""
        if "NARRATIVE_SCAN_V1" in system:
            payload = json.loads(messages[1]["content"])
            chapter = payload["chapters"][0]
            return {
                "chapters": [
                    {
                        "id": chapter["id"],
                        "title": chapter["title"],
                        "summary": f"{chapter['title']}的摘要",
                        "characters": [{"name": "陈凡", "role": "主角", "state": "在场"}],
                        "newCharacters": [
                            {"name": "陈凡", "appearance": "原文未描写", "note": "主角"}
                        ],
                        "items": [{"name": "铁剑", "state": "出现", "description": "原文未描写"}],
                        "hooks": ["章末钩子"],
                        "setups": [],
                        "payoffs": [],
                        "reveals": [],
                        "cutPoints": [{"after": "事件", "reason": "适合切集"}],
                    }
                ]
            }
        if "NARRATIVE_ARC_V1" in system:
            return {
                "title": "第一弧",
                "logline": "日常",
                "conflict": "清贫",
                "cast": [{"name": "陈凡", "arc": "从拘谨到放松"}],
                "items": [],
                "tone": "暖",
                "climax": "夜雨",
                "cliffhanger": "阴霾",
                "openSetups": [],
                "cutSuggestion": {"at": "v1c03", "reason": "日常收束"},
                "episodeBudget": {"episodes": 1, "secondsPerEpisode": 120, "basis": "3章"},
            }
        return json.loads(json.dumps(BIBLE, ensure_ascii=False))


def make_episode(episode_id: str = "ep0001", cast: list[dict] | None = None) -> dict:
    now = "2026-01-01T00:00:00+08:00"
    return {
        "id": episode_id,
        "title": "测试集",
        "chapter": "第一章正文。",
        "chapters": [],
        "summary": "",
        "visualStyle": "",
        "ratio": "16:9",
        "targetSeconds": 120,
        "cast": cast or [],
        "beats": [],
        "scenes": [],
        "takes": [],
        "sentences": [],
        "warnings": [],
        "adaptationNotes": "",
        "status": "plan",
        "audio": False,
        "settings": {},
        "chapterFile": f"chapters/{episode_id}.md",
        "finalVideoFile": None,
        "finalDuration": 0,
        "created": now,
        "updated": now,
    }


def wait_for(predicate, timeout: float = 5.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


class SeasonScanTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-season-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.library = Library(self.config)
        self.episodes = EpisodeService(self.config, self.library)
        self.seasons = SeasonService(self.config, self.library, self.episodes)
        self.fake = FakeChat()
        self.seasons._client = lambda season: (self.fake, "test-chat")

    def tearDown(self):
        self.tmp.cleanup()

    def scan(self) -> dict:
        season = self.seasons.create(title="测试季", chapters=CHAPTERS, model="test-chat")
        ok = wait_for(lambda: self.seasons.get(season["id"])["status"] in {"done", "failed"})
        self.assertTrue(ok, "扫描超时")
        return self.seasons.get(season["id"], include_texts=True)

    def test_scan_produces_cards_arcs_and_bible(self):
        season = self.scan()
        self.assertEqual(season["status"], "done", season.get("error"))
        self.assertEqual(len(season["cards"]), 3)
        self.assertEqual(len(season["arcs"]), 1)
        bible = season["bible"]
        self.assertEqual(bible["title"], "测试季")
        self.assertEqual(len(bible["episodePlan"]), 1)
        plan = bible["episodePlan"][0]
        self.assertEqual(plan["chapterIds"], ["v1c01", "v1c02", "v1c03"])
        self.assertEqual(plan["targetSeconds"], 120)
        # Chapter text is stored on disk and readable through the service.
        self.assertIn("陈凡", season["chapterTexts"]["v1c01"])

    def test_chapter_reader_returns_preserved_text(self):
        season = self.scan()
        chapter = self.seasons.chapter(season["id"], "v1c01")
        self.assertEqual(chapter["id"], "v1c01")
        self.assertIn("陈凡", chapter["text"])
        self.assertEqual(chapter["chars"], len(chapter["text"]))
        with self.assertRaises(KeyError):
            self.seasons.chapter(season["id"], "v9c99")

    def test_build_creates_episode_with_season_context(self):
        season = self.scan()
        context_injected = {}

        def fake_analyze(**kwargs):
            context_injected.update(kwargs)
            cast = [
                {"index": 0, "name": "陈凡", "appearance": "", "people": [], "status": "draft"}
            ]
            episode = make_episode("ep0001", cast)
            self.episodes._save(episode)
            return self.episodes._public(episode)

        self.episodes.analyze = fake_analyze  # type: ignore[assignment]
        self.seasons.build(season["id"])
        ok = wait_for(lambda: self.seasons.get(season["id"])["build"]["status"] == "done")
        self.assertTrue(ok, "建集超时")
        built = self.seasons.get(season["id"])["build"]
        self.assertEqual(built["episodes"][0]["id"], "ep0001")
        self.assertEqual(context_injected["season_context"]["seasonId"], season["id"])
        stored = self.episodes._load("ep0001")
        self.assertEqual(stored["seasonId"], season["id"])
        self.assertEqual(stored["seasonEpisodeNo"], 1)
        self.assertEqual(stored["cast"][0]["designStatus"], "placeholder")
        self.assertIn("待补", stored["cast"][0]["appearance"])

    def test_season_gag_default_is_inherited_by_new_episodes(self):
        season = self.seasons.create(
            title="喜剧季", chapters=CHAPTERS, model="test-chat", gag_enabled=True
        )
        ok = wait_for(lambda: self.seasons.get(season["id"])["status"] in {"done", "failed"})
        self.assertTrue(ok, "扫描超时")
        stored = self.seasons.get(season["id"])
        self.assertTrue(stored["gagEnabled"])

        captured = {}

        def fake_analyze(**kwargs):
            captured.update(kwargs)
            episode = make_episode("ep0002", [])
            self.episodes._save(episode)
            return self.episodes._public(episode)

        self.episodes.analyze = fake_analyze  # type: ignore[assignment]
        self.seasons.build(season["id"])
        ok = wait_for(lambda: self.seasons.get(season["id"])["build"]["status"] == "done")
        self.assertTrue(ok, "建集超时")
        self.assertTrue(captured["gag_enabled"])
        self.assertTrue(captured["season_context"]["gagEnabled"])

    def test_season_gag_default_can_be_changed_later(self):
        season = self.seasons.create(title="普通季", chapters=CHAPTERS, model="test-chat")
        self.assertFalse(season["gagEnabled"])
        ok = wait_for(lambda: self.seasons.get(season["id"])["status"] in {"done", "failed"})
        self.assertTrue(ok, "扫描超时")
        updated = self.seasons.update(season["id"], gag_enabled=True)
        self.assertTrue(updated["gagEnabled"])
        self.assertTrue(self.seasons.get(season["id"])["gagEnabled"])
        self.assertFalse(self.seasons.update(season["id"], gag_enabled=False)["gagEnabled"])

    def test_placeholder_cast_blocks_reference_generation(self):
        cast = [
            {
                "index": 0,
                "name": "陈凡",
                "appearance": "原文未描写，待补：",
                "people": ["少年"],
                "designStatus": "placeholder",
                "status": "draft",
            }
        ]
        self.episodes._save(make_episode("ep0001", cast))
        with self.assertRaises(ValueError) as ctx:
            self.episodes.prepare_cast_member("ep0001", 0)
        self.assertIn("外形还没定", str(ctx.exception))

    def test_season_block_warns_about_pending_faces(self):
        block = _season_prompt_block(
            {
                "tone": {"visual": "暖色"},
                "cast": [
                    {"name": "陈凡", "designStatus": "placeholder", "appearance": "原文未描写"},
                    {"name": "林清玄", "designStatus": "confirmed", "appearance": "青衫"},
                ],
                "props": [],
            }
        )
        self.assertIn("未定形人物：陈凡", block)
        self.assertIn("不得露正脸", block)


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""叙述分诊（原文句子 → 画面/台词/画面文字/旁白/可删）的回归测试。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import EpisodeService, _narration_block  # noqa: E402
from darkroom.store import Library  # noqa: E402

NOW = "2026-01-01T00:00:00+08:00"
SENTENCES = [
    {"index": 1, "text": "长街两侧的价签又换了一遍。"},
    {"index": 2, "text": "报童在人群里喊着号外。"},
    {"index": 3, "text": "五十年过去，科贝伦已经换了三个王朝。"},
    {"index": 4, "text": "她把报纸折起来塞进怀里。"},
]


def make_episode() -> dict:
    beat = {
        "id": "b1",
        "index": 1,
        "title": "集市",
        "summary": "莉娜在集市看报纸。",
        "intent": "世界在她死后继续狂奔。",
        "setting": "外景·长街·烈日",
        "characters": ["莉娜"],
        "sentenceStart": 1,
        "sentenceEnd": 4,
        "sourceText": "".join(item["text"] for item in SENTENCES),
        "targetDuration": 10,
        "status": "planned",
        "sceneIds": [],
    }
    return {
        "id": "ep0001",
        "title": "集市日",
        "chapter": "".join(item["text"] for item in SENTENCES),
        "chapters": [],
        "summary": "",
        "visualStyle": "写实电影感",
        "ratio": "16:9",
        "targetSeconds": 30,
        "cast": [
            {"index": 0, "name": "莉娜", "people": ["少女"], "appearance": "黑发少女", "status": "draft"}
        ],
        "beats": [beat],
        "scenes": [],
        "takes": [],
        "sentences": [dict(item) for item in SENTENCES],
        "warnings": [],
        "adaptationNotes": "",
        "status": "plan",
        "audio": False,
        "settings": {"targetSeconds": 30, "duration": 5, "ratio": "16:9", "generateAudio": False, "style": ""},
        "chapterFile": "chapters/ep0001.md",
        "finalVideoFile": None,
        "finalDuration": 0,
        "created": NOW,
        "updated": NOW,
    }


class TriageClient:
    def __init__(self) -> None:
        self.calls = 0

    def chat_json(self, messages, **kwargs):
        self.calls += 1
        return {
            "lines": [
                {"s": 1, "kind": "visual", "note": "拍涨价的价签"},
                {"s": 2, "kind": "dialogue", "note": "报童喊"},
                {"s": 3, "kind": "voiceover", "note": "时间跨度拍不出来"},
                {"s": 2, "kind": "bogus", "note": "重复条目，忽略"},
                {"s": 99, "kind": "cut", "note": "越界序号"},
            ]
        }


class NarrationTriageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-triage-")
        self.addCleanup(self.tmp.cleanup)
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))
        self.client = TriageClient()
        self.service._text_llm = lambda settings: (self.client, "test-text", "deepseek")
        self.service._save(make_episode())

    def test_classifies_sentences_and_counts(self):
        episode = self.service.triage_narration("ep0001", 1)
        narration = episode["beats"][0]["narration"]
        kinds = {item["s"]: item["kind"] for item in narration["lines"]}
        self.assertEqual(kinds, {1: "visual", 2: "dialogue", 3: "voiceover"})
        self.assertEqual(narration["lines"][0]["text"], SENTENCES[0]["text"])
        self.assertEqual(
            narration["counts"],
            {"visual": 1, "dialogue": 1, "text": 0, "graphic": 0, "voiceover": 1, "cut": 0},
        )

    def test_second_run_is_cached_unless_forced(self):
        self.service.triage_narration("ep0001", 1)
        self.service.triage_narration("ep0001", 1)
        self.assertEqual(self.client.calls, 1, "已有分诊结果时不该再调模型")
        self.service.triage_narration("ep0001", 1, force=True)
        self.assertEqual(self.client.calls, 2, "force=True 才重做")

    def test_narration_block_becomes_a_hard_constraint(self):
        episode = self.service.triage_narration("ep0001", 1)
        block = _narration_block(episode["beats"][0])
        self.assertIn("必须拍成画面", block)
        self.assertIn("交给在场角色说出来", block)
        self.assertIn("只允许这些做旁白", block)
        self.assertIn(SENTENCES[2]["text"][:20], block)
        self.assertEqual(_narration_block({}), "", "没有分诊时不能凭空造约束")

    def test_missing_sentences_raise(self):
        episode = self.service._load("ep0001")
        episode["sentences"] = []
        episode["beats"][0]["sourceText"] = ""
        self.service._save(episode)
        with self.assertRaises(ValueError):
            self.service.triage_narration("ep0001", 1)


class SequenceClient:
    """按顺序吐出预设的分诊结果，用来测门禁重跑与降级。"""

    def __init__(self, payloads) -> None:
        self.payloads = list(payloads)
        self.calls = 0

    def chat_json(self, messages, **kwargs):
        self.calls += 1
        if self.payloads:
            return self.payloads.pop(0)
        return {"lines": []}


class VoiceoverGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-gate-")
        self.addCleanup(self.tmp.cleanup)
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))
        self.service._save(make_episode())

    def _use(self, client) -> None:
        self.service._text_llm = lambda settings: (client, "test-text", "deepseek")

    def test_more_than_one_voiceover_triggers_one_retry(self):
        client = SequenceClient(
            [
                {"lines": [{"s": 1, "kind": "voiceover"}, {"s": 2, "kind": "voiceover"}]},
                {"lines": [{"s": 1, "kind": "voiceover"}, {"s": 2, "kind": "visual"}]},
            ]
        )
        self._use(client)
        episode = self.service.triage_narration("ep0001", 1)
        self.assertEqual(client.calls, 2, "旁白超标应该自动重跑一次")
        counts = episode["beats"][0]["narration"]["counts"]
        self.assertEqual(counts["voiceover"], 1)
        self.assertEqual(counts["visual"], 1)

    def test_still_over_budget_is_demoted(self):
        twice = {"lines": [{"s": 1, "kind": "voiceover"}, {"s": 2, "kind": "voiceover"}]}
        self._use(SequenceClient([twice, twice]))
        episode = self.service.triage_narration("ep0001", 1)
        lines = episode["beats"][0]["narration"]["lines"]
        self.assertEqual(sum(1 for item in lines if item["kind"] == "voiceover"), 1)
        demoted = [item for item in lines if item["kind"] == "visual"]
        self.assertTrue(demoted and "门禁降级" in demoted[0]["note"])

    def test_episode_budget_is_recorded(self):
        self._use(TriageClient())
        episode = self.service.triage_narration("ep0001", 1)
        budget = episode["narrationBudget"]
        self.assertEqual(budget["budget"], 1)  # 30 秒成片 → 每 45 秒 1 句 → 1 句
        self.assertEqual(budget["used"], 1)


if __name__ == "__main__":
    unittest.main()

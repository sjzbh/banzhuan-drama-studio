"""Unit tests for the beat time-budget and the one-chapter-many-episodes split.

Run:  python -m unittest tests.test_budget_and_split -v
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from darkroom.config import Config
from darkroom.pipeline import EpisodeService, reconcile_durations
from darkroom.store import Library
from darkroom.utils import read_json

SENTENCES = [
    {"index": index, "text": f"这是第{index}句，站台雨声很轻。"}
    for index in range(1, 13)
]


def make_beat(index: int, start: int, end: int, **overrides) -> dict:
    beat = {
        "id": f"b{index}",
        "index": index,
        "title": f"节拍 {index}",
        "summary": f"第 {index} 个节拍。",
        "characters": ["顾青"],
        "sentenceStart": start,
        "sentenceEnd": end,
        "sourceText": "".join(item["text"] for item in SENTENCES[start - 1:end]),
        "setting": "外景·雨夜·站台",
        "estimatedShots": 2,
        "targetDuration": 10,
        "productionMode": "standard",
        "modeTags": [],
        "dialogueTurns": 0,
        "continuousTime": True,
        "locationChanges": 0,
        "status": "planned",
        "sceneIds": [],
        "serial": index,
        "error": "",
    }
    beat.update(overrides)
    return beat


def make_episode(beats: list[dict]) -> dict:
    now = "2026-01-01T00:00:00+08:00"
    return {
        "id": "ep0001",
        "title": "雨夜站台",
        "chapter": "".join(item["text"] for item in SENTENCES),
        "chapters": [],
        "summary": "",
        "visualStyle": "写实电影感",
        "ratio": "16:9",
        "targetSeconds": 60,
        "cast": [
            {
                "index": 0,
                "name": "顾青",
                "people": ["少女"],
                "appearance": "十七岁少女，齐肩黑发",
                "outfit": "灰色外套",
                "formChangeAt": 3,
                "identityCode": "CHR-00000001",
                "characterId": None,
                "referenceImageId": None,
                "status": "draft",
                "error": "",
            }
        ],
        "beats": beats,
        "scenes": [],
        "takes": [],
        "sentences": [dict(item) for item in SENTENCES],
        "warnings": [],
        "adaptationNotes": "",
        "status": "plan",
        "audio": False,
        "settings": {
            "targetSeconds": 60,
            "duration": 5,
            "ratio": "16:9",
            "generateAudio": False,
            "style": "",
        },
        "chapterFile": "chapters/ep0001.md",
        "finalVideoFile": None,
        "finalDuration": 0,
        "created": now,
        "updated": now,
    }


class FakeChatClient:
    """Minimal text client: returns the canned payload matching the prompt."""

    def __init__(self) -> None:
        self.director_payload = {
            "purpose": "establishing",
            "audienceTakeaway": "雨夜站台空着",
            "revealOrder": ["空间", "人物"],
            "focusObject": "灯牌",
            "coverage": [
                {
                    "function": "establishing",
                    "content": "远景建立雨夜站台，缓慢推近灯牌",
                    "actionKey": "establish_platform",
                    "duration": 5,
                    "sound": "雨声",
                    "transition": "切人物",
                }
            ],
        }
        self.breakdown_payload = {
            "shots": [
                {
                    "title": "站台雨光",
                    "function": "establishing",
                    "actionKey": "establish_platform",
                    "characters": ["顾青"],
                    "duration": 5,
                    "prompt": "雨夜站台，顾青站在灯牌下，中景，镜头缓慢推近，冷蓝雨光，写实电影感。",
                    "dialogue": [],
                },
                {
                    "title": "回望",
                    "function": "reaction",
                    "actionKey": "look_back",
                    "characters": ["顾青"],
                    "duration": 5,
                    "prompt": "雨夜站台，顾青侧头回望，近景，镜头停住，冷蓝雨光，写实电影感。",
                    "dialogue": [],
                },
            ]
        }

    def chat_json(self, messages, **kwargs):
        system = str(messages[0].get("content") or "") if messages else ""
        if "DIRECTOR_V1" in system:
            return json.loads(json.dumps(self.director_payload, ensure_ascii=False))
        if "BREAKDOWN_V1" in system:
            return json.loads(json.dumps(self.breakdown_payload, ensure_ascii=False))
        return {"ok": True, "issues": [], "shots": json.loads(json.dumps(self.breakdown_payload["shots"], ensure_ascii=False))}


class BudgetAndSplitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-budget-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))
        self.service._text_llm = lambda settings: (FakeChatClient(), "test-text", "deepseek")

    def tearDown(self):
        self.tmp.cleanup()

    def save_episode(self, episode: dict) -> dict:
        self.service._save(episode)
        return episode

    # ---------------------------------------------------------------- budget
    def test_reconcile_hits_budget_and_keeps_weights(self):
        self.assertEqual(reconcile_durations([5, 5], 10), [5, 5])
        self.assertEqual(sum(reconcile_durations([5, 5, 5], 30)), 30)
        self.assertEqual(reconcile_durations([5], 15), [15])
        stretched = reconcile_durations([5, 5], 15)
        self.assertEqual(sum(stretched), 15)
        self.assertIn(sorted(stretched), ([7, 8], [8, 7]))

    def test_reconcile_clamps_to_supported_window(self):
        self.assertEqual(reconcile_durations([5, 5, 5], 6), [4, 4, 4])
        self.assertEqual(reconcile_durations([5, 5], 60), [15, 15])
        self.assertEqual(reconcile_durations([], 10), [])

    def test_director_splits_beat_budget(self):
        episode = self.save_episode(
            make_episode([make_beat(1, 1, 4, targetDuration=15, estimatedShots=1)])
        )
        result = self.service.direct_beat("ep0001", 1)
        beat = result["beats"][0]
        self.assertEqual(beat["director"]["coverage"][0]["duration"], 15)
        self.assertEqual(beat["director"]["plannedSeconds"], 15)
        self.assertEqual(beat["budgetDrift"], 0)

    def test_breakdown_splits_beat_budget_across_shots(self):
        episode = self.save_episode(
            make_episode([make_beat(1, 1, 4, targetDuration=15, estimatedShots=2)])
        )
        self.service.direct_beat("ep0001", 1)
        result = self.service.breakdown_beat("ep0001", 1)
        durations = [scene["duration"] for scene in result["scenes"]]
        self.assertEqual(len(durations), 2)
        self.assertEqual(sum(durations), 15)
        self.assertTrue(all(4 <= value <= 15 for value in durations))
        self.assertEqual(result["beats"][0]["actualSeconds"], sum(durations))
        self.assertEqual(result["beats"][0]["budgetDrift"], 0)
        self.assertFalse(result["beats"][0]["budgetClamped"])

    def test_breakdown_reports_infeasible_budget(self):
        # 3 秒预算低于单镜 4 秒下限：只能给 1 镜，仍会漂 1 秒，必须报出来。
        episode = self.save_episode(
            make_episode([make_beat(1, 1, 4, targetDuration=3, estimatedShots=2)])
        )
        self.service.direct_beat("ep0001", 1)
        result = self.service.breakdown_beat("ep0001", 1)
        beat = result["beats"][0]
        self.assertEqual(len(result["scenes"]), 1)
        self.assertEqual(beat["actualSeconds"], 4)
        self.assertEqual(beat["budgetDrift"], 1)
        self.assertTrue(beat["budgetClamped"])

    def test_breakdown_caps_shots_to_budget(self):
        # 20 秒的节拍最多 5 镜（4 秒下限）：7 个 coverage 必须并成 5 个，
        # 而不是把这一拍悄悄撑成 28 秒。
        client = FakeChatClient()
        client.director_payload = {
            "purpose": "action",
            "audienceTakeaway": "站位清楚",
            "revealOrder": ["空间", "动作"],
            "focusObject": "灯牌",
            "coverage": [
                {
                    "function": "establishing" if index == 1 else "action",
                    "content": f"第 {index} 个连续动作，机位沿站台横移，雨光扫过灯牌。",
                    "actionKey": f"step_{index}",
                    "duration": 4,
                    "sound": "雨声",
                    "transition": "动作接",
                }
                for index in range(1, 8)
            ],
        }
        client.breakdown_payload = {
            "shots": [
                {
                    "title": f"第 {index} 镜",
                    "function": "establishing" if index == 1 else "action",
                    "actionKey": f"step_{index}",
                    "characters": ["顾青"],
                    "duration": 4,
                    "prompt": "雨夜站台，顾青沿站台走向灯牌，中景，镜头横移跟随，冷蓝雨光，写实电影感，雨水在灯罩边缘积成水线往下滴。",
                    "dialogue": [],
                }
                for index in range(1, 8)
            ]
        }
        self.service._text_llm = lambda settings: (client, "test-text", "deepseek")
        episode = self.save_episode(
            make_episode([make_beat(1, 1, 4, targetDuration=20, estimatedShots=7)])
        )
        directed = self.service.direct_beat("ep0001", 1)["beats"][0]
        self.assertEqual(len(directed["director"]["coverage"]), 5)
        self.assertEqual(directed["director"]["plannedSeconds"], 20)
        self.assertEqual(directed["director"]["shotCap"], 5)
        result = self.service.breakdown_beat("ep0001", 1)
        self.assertEqual(len(result["scenes"]), 5)
        self.assertEqual(sum(scene["duration"] for scene in result["scenes"]), 20)
        self.assertEqual(result["beats"][0]["actualSeconds"], 20)
        self.assertEqual(result["beats"][0]["budgetDrift"], 0)

    # -------------------------------------------------------------- chapters
    def test_multi_chapter_sentences_keep_boundaries(self):
        sentences = EpisodeService._split_chapters(
            [
                {"title": "第一章", "text": "甲在雨里走。乙在等。"},
                {"title": "第二章", "text": "丙来了。"},
            ]
        )
        self.assertEqual([item["chapter"] for item in sentences], [1, 1, 2])
        ranges = EpisodeService._chapter_ranges(sentences)
        self.assertEqual(len(ranges), 2)
        self.assertEqual(ranges[0]["startSentence"], 1)
        self.assertEqual(ranges[1]["startSentence"], 3)
        self.assertEqual(ranges[1]["title"], "第二章")

    # ----------------------------------------------------------------- split
    def test_split_into_three_episodes(self):
        beats = [
            make_beat(1, 1, 2),
            make_beat(2, 3, 4),
            make_beat(3, 5, 6),
            make_beat(4, 7, 8),
            make_beat(5, 9, 10),
            make_beat(6, 11, 12),
        ]
        self.save_episode(make_episode(beats))
        result = self.service.split_episode("ep0001", episodes=3)
        created = result["episodes"]
        self.assertEqual(len(created), 3)
        self.assertEqual([item["episodeNo"] for item in created], [1, 2, 3])
        self.assertTrue(all(item["seriesId"] == result["seriesId"] for item in created))
        self.assertEqual(result["source"]["seriesMaster"], True)
        self.assertEqual(result["source"]["episodeNo"], 0)
        # Every beat lands in exactly one slice, in order.
        picked = []
        for item in created:
            picked.extend(
                range(item["slice"]["beatStart"], item["slice"]["beatEnd"] + 1)
            )
        self.assertEqual(picked, [1, 2, 3, 4, 5, 6])
        # Sentence ranges are remapped to the slice, not to the master.
        first = created[0]
        self.assertEqual(first["beats"][0]["sentenceStart"], 1)
        third = created[2]
        self.assertEqual(third["beats"][0]["sentenceStart"], 1)
        self.assertEqual(third["beats"][0]["sentenceEnd"], 2)
        # Each slice has a saved project file and its own chapter file.
        for item in created:
            self.assertTrue((self.config.episodes_dir / f"{item['id']}.json").exists())
            self.assertTrue((self.config.chapters_dir / f"{item['id']}.md").exists())
            self.assertEqual(item["status"], "plan")
            self.assertEqual(item["scenes"], [])

    def test_split_with_explicit_ranges(self):
        beats = [make_beat(index, index * 2 - 1, index * 2) for index in range(1, 7)]
        self.save_episode(make_episode(beats))
        result = self.service.split_episode(
            "ep0001", beat_ranges=[[1, 2], [3, 5], [6, 6]]
        )
        self.assertEqual(
            [(item["slice"]["beatStart"], item["slice"]["beatEnd"]) for item in result["episodes"]],
            [(1, 2), (3, 5), (6, 6)],
        )
        self.assertEqual([len(item["beats"]) for item in result["episodes"]], [2, 3, 1])

    def test_split_rejects_overlapping_ranges(self):
        beats = [make_beat(index, index * 2 - 1, index * 2) for index in range(1, 5)]
        self.save_episode(make_episode(beats))
        with self.assertRaises(ValueError):
            self.service.split_episode("ep0001", beat_ranges=[[1, 3], [3, 4]])
        with self.assertRaises(ValueError):
            self.service.split_episode("ep0001", beat_ranges=[[1, 9]])

    def test_split_keeps_prepared_cast(self):
        episode = make_episode([make_beat(index, index * 2 - 1, index * 2) for index in range(1, 5)])
        episode["cast"][0].update({"referenceImageId": "0007", "status": "ready"})
        self.save_episode(episode)
        result = self.service.split_episode("ep0001", episodes=2)
        for item in result["episodes"]:
            self.assertEqual(item["cast"][0]["referenceImageId"], "0007")
            self.assertEqual(item["cast"][0]["status"], "ready")

    def test_split_from_a_slice_continues_the_series(self):
        beats = [make_beat(index, index * 2 - 1, index * 2) for index in range(1, 7)]
        self.save_episode(make_episode(beats))
        first = self.service.split_episode("ep0001", episodes=2)
        source_slice = first["episodes"][1]
        result = self.service.split_episode(source_slice["id"], episodes=2)
        self.assertEqual([item["episodeNo"] for item in result["episodes"]], [3, 4])
        self.assertEqual(result["source"]["seriesId"], first["seriesId"])
        self.assertFalse(result["source"].get("seriesMaster"))
        self.assertEqual(result["source"]["episodeNo"], 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)

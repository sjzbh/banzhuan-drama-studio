"""Narrative timeline planning and scene reorder tests (no LLM)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.narrative import NarrativeService, classify_beat, heuristic_plan  # noqa: E402


class FakeEpisodes:
    def __init__(self, episode):
        self.episode = episode

    def _load(self, _episode_id):
        return self.episode

    def _save(self, episode):
        self.episode = episode

    def _public(self, episode):
        return episode

    def _text_llm(self, _settings):
        raise RuntimeError("no LLM in unit test")


def beats():
    return [
        {"id": "b1", "index": 1, "title": "机舱", "summary": "现在，星瑕在飞行器里。", "productionMode": "dialogue"},
        {"id": "b2", "index": 2, "title": "入室抢人", "summary": "闪回几分钟前，老师踢开家门，把两人扛走。", "productionMode": "action"},
        {"id": "b3", "index": 3, "title": "回到机舱", "summary": "现在，星瑕回到机舱。", "productionMode": "dialogue"},
        {"id": "b4", "index": 4, "title": "填志愿", "summary": "回忆里，星瑕正在填报名表。", "productionMode": "standard"},
    ]


class NarrativeTests(unittest.TestCase):
    def test_classification(self):
        data = beats()
        self.assertEqual(classify_beat(data[0])["mode"], "present")
        self.assertEqual(classify_beat(data[1])["mode"], "flashback")
        mixed = {"title": "现在", "summary": "闪回几分钟前，现在回到机舱。"}
        self.assertEqual(classify_beat(mixed)["mode"], "mixed")

    def test_heuristic_plan_keeps_every_beat(self):
        data = beats()
        plan = heuristic_plan(data)
        self.assertEqual(sorted(plan["order"]), [1, 2, 3, 4])
        self.assertEqual(len(plan["beatNotes"]), 4)
        self.assertEqual(plan["recommendation"], "keep")

    def test_auto_apply_keeps_mixed_beat_order(self):
        data = beats()
        data[2]["summary"] = "现在机舱里，星瑕想起闪回里的报名表。"
        episode = {
            "id": "ep1",
            "beats": data,
            "scenes": [],
        }
        fake = FakeEpisodes(episode)
        service = NarrativeService.__new__(NarrativeService)
        service.config = None
        service.episodes = fake
        result = service.auto_apply("ep1")
        self.assertEqual([beat["id"] for beat in result["episode"]["beats"]], ["b1", "b2", "b3", "b4"])
        self.assertTrue(result["plan"]["autoApplied"])
        self.assertEqual(result["plan"]["autoDecision"], "keep_mixed_beat")

    def test_apply_reorders_beats_and_scenes(self):
        episode = {
            "id": "ep1",
            "beats": beats(),
            "scenes": [
                {"id": "s1", "beatId": "b1", "beatIndex": 1},
                {"id": "s2", "beatId": "b2", "beatIndex": 2},
                {"id": "s3", "beatId": "b3", "beatIndex": 3},
            ],
        }
        fake = FakeEpisodes(episode)
        service = NarrativeService.__new__(NarrativeService)
        service.config = None
        service.episodes = fake
        result = service.apply("ep1", strategy="heuristic", order=[2, 1, 3, 4])
        ordered = result["episode"]["beats"]
        self.assertEqual([beat["index"] for beat in ordered], [1, 2, 3, 4])
        self.assertEqual([beat["id"] for beat in ordered], ["b2", "b1", "b3", "b4"])
        self.assertEqual([scene["beatId"] for scene in result["episode"]["scenes"]][:3], ["b2", "b1", "b3"])
        self.assertEqual(ordered[0]["narrative"]["mode"], "flashback")


if __name__ == "__main__":
    unittest.main(verbosity=2)

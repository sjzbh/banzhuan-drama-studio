"""自动选帧 + 场景复用门槛。"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.autopick import choose_best, rank_candidates  # noqa: E402
from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import EpisodeService, _normalize_locations  # noqa: E402
from darkroom.store import Library  # noqa: E402


def cand(image_id: str, grade: str, composite: float) -> dict:
    return {"imageId": image_id, "grade": {"grade": grade, "composite": composite}}


class RankTests(unittest.TestCase):
    def test_grade_beats_composite(self):
        # 99 分的脸但景别错（B），不能赢过 82 分的 A
        rows = [cand("wide99", "B", 95.0), cand("tight82", "A", 82.0)]
        self.assertEqual(choose_best(rows)["imageId"], "tight82")

    def test_composite_orders_within_grade(self):
        rows = [cand("a1", "A", 88.0), cand("a2", "A", 91.0), cand("b1", "B", 99.0)]
        ranked = [row["imageId"] for row in rank_candidates(rows)]
        self.assertEqual(ranked, ["a2", "a1", "b1"])

    def test_unknown_grade_sinks(self):
        rows = [cand("bad", "", 100.0), cand("ok", "C", 10.0)]
        self.assertEqual(choose_best(rows)["imageId"], "ok")


class ReuseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-reuse-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))

    def tearDown(self):
        self.tmp.cleanup()

    def test_normalize_locations_keeps_reuse_flag(self):
        items = _normalize_locations(
            [
                {"name": "走廊", "description": "过道", "reuse": False},
                {"name": "主角家", "description": "客厅"},
            ]
        )
        self.assertFalse(items[0]["reuse"])
        self.assertTrue(items[1]["reuse"])  # 缺省当作要复用，宁多勿漏

    def test_one_off_location_skips_scene_card_image(self):
        episode = {
            "id": "ep0001",
            "locations": [{"name": "走廊", "reuse": False, "description": "过道"}],
            "cast": [],
            "beats": [],
            "scenes": [],
        }
        self.service._save(episode)
        result = self.service.generate_location_scene("ep0001", 0)
        self.assertEqual(result.get("images"), [])
        self.assertIn("一次性场景", result.get("skipped") or "")

    def test_scene_prompt_skips_card_for_one_off_location(self):
        episode = {
            "settings": {"styleKey": "cgcine"},
            "cast": [],
            "locations": [{"name": "走廊", "reuse": False, "description": "白光灯管"}],
            "props": [],
            "beats": [{"id": "b1", "location": "走廊"}],
        }
        scene = {"id": "s1", "beatId": "b1", "characters": [], "prompt": "走过走廊。"}
        prompt = self.service._scene_prompt(episode, scene, [], lean=False)
        self.assertNotIn("场景卡（走廊）", prompt)


if __name__ == "__main__":
    unittest.main(verbosity=2)

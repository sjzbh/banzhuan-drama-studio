"""场景卡 reuse 兜底：被多拍用到的地点不能被当成一次性场景跳过。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import (  # noqa: E402
    EpisodeService,
    _location_usage,
    _recompute_location_reuse,
)
from darkroom.store import Library  # noqa: E402


class LocationReuseTests(unittest.TestCase):
    def test_usage_counts_beats_and_scenes(self):
        episode = {
            "beats": [
                {"index": 1, "location": "集市"},
                {"index": 2, "location": "集市"},
                {"index": 3, "location": "主街"},
            ],
            "scenes": [
                {"id": "s1", "setting": "烈日·集市·外景"},
                {"id": "s2", "setting": "烈日·主街·外景"},
            ],
        }
        self.assertEqual(_location_usage(episode, "集市"), 3)
        self.assertEqual(_location_usage(episode, "主街"), 2)
        self.assertEqual(_location_usage(episode, "不存在"), 0)

    def test_recompute_reuse_for_multi_beat_location(self):
        locations = [
            {"name": "集市", "reuse": False},
            {"name": "一次性小屋", "reuse": False},
        ]
        beats = [{"location": "集市"}, {"location": "集市"}, {"location": "一次性小屋"}]
        _recompute_location_reuse(locations, beats)
        self.assertTrue(locations[0]["reuse"], "两拍用到的地点必须改成复用")
        self.assertFalse(locations[1]["reuse"], "只出现一次的地点保留一次性")


class SceneImageForceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-scene-reuse-")
        self.addCleanup(self.tmp.cleanup)
        self.config = Config(Path(self.tmp.name) / "vault")
        self.library = Library(self.config)
        self.service = EpisodeService(self.config, self.library)
        self.episode_id = "ep0001"
        episode = {
            "id": self.episode_id,
            "title": "测试",
            "targetSeconds": 120,
            "ratio": "16:9",
            "status": "planned",
            "cast": [],
            "scenes": [],
            "settings": {"styleKey": "semi"},
            "locations": [
                {
                    "name": "集市",
                    "time": "白昼",
                    "interiorExterior": "外景",
                    "description": "拥挤的长街，木板摊和人群",
                    "light": "正午硬光",
                    "setDressing": "木板摊、面包",
                    "reuse": False,
                }
            ],
            "beats": [{"index": 1, "location": "集市", "summary": "讨价还价"}],
        }
        self.config.episodes_dir.mkdir(parents=True, exist_ok=True)
        (self.config.episodes_dir / f"{self.episode_id}.json").write_text(
            json.dumps(episode, ensure_ascii=False), encoding="utf-8"
        )

    def test_one_off_scene_skips_without_force(self):
        result = self.service.generate_location_scene(self.episode_id, 0)
        self.assertTrue(result.get("skipped"))
        self.assertEqual(result.get("images"), [])
        self.assertEqual(result.get("usage"), 1)

    def test_force_bypasses_skip(self):
        with patch("darkroom.pipeline.ImageGenerationService") as fake_cls:
            fake_cls.return_value.generate.return_value = {"images": []}
            with self.assertRaises(ValueError):
                self.service.generate_location_scene(self.episode_id, 0, force=True)
            fake_cls.return_value.generate.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)

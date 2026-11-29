"""Subtitles and pre-flight validation.

Run:  python tests\test_subtitles.py -v
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import EpisodeService, build_subtitles  # noqa: E402
from darkroom.store import Library  # noqa: E402


def build_service() -> EpisodeService:
    config = Config(vault_dir=Path(tempfile.mkdtemp(prefix="darkroom-subs-")))
    library = Library(config)
    return EpisodeService(config, library)


class SubtitleTests(unittest.TestCase):
    def test_srt_timing_and_text(self) -> None:
        episode = {
            "scenes": [
                {
                    "id": "s1",
                    "selected": True,
                    "duration": 10,
                    "dialogue": [
                        {"speaker": "星瑕", "line": "你好"},
                        {"speaker": "织雪", "line": "别废话，快走"},
                    ],
                },
                {"id": "s2", "selected": True, "duration": 5, "dialogue": []},
                {
                    "id": "s3",
                    "selected": True,
                    "duration": 5,
                    "dialogue": [{"speaker": "老师", "line": "走吧"}],
                },
            ]
        }

        srt = build_subtitles(episode)

        self.assertTrue(srt.startswith("1\n00:00:00,200 -->"), srt)
        self.assertIn("星瑕：你好", srt)
        self.assertIn("织雪：别废话，快走", srt)
        self.assertIn("老师：走吧", srt)
        # s2 has no dialogue but still advances the clock: s3 starts at 15s.
        self.assertIn("00:00:15,200 -->", srt)

    def test_unselected_and_trashed_are_skipped(self) -> None:
        episode = {
            "scenes": [
                {"id": "s1", "selected": True, "duration": 5, "dialogue": [{"speaker": "A", "line": "一"}]},
                {"id": "s2", "selected": False, "duration": 5, "dialogue": [{"speaker": "B", "line": "二"}]},
                {"id": "s3", "selected": True, "trashed": True, "duration": 5, "dialogue": [{"speaker": "C", "line": "三"}]},
                {"id": "s4", "selected": True, "duration": 5, "dialogue": [{"speaker": "D", "line": "四"}]},
            ]
        }

        srt = build_subtitles(episode)

        self.assertIn("A：一", srt)
        self.assertIn("D：四", srt)
        self.assertNotIn("B：二", srt)
        self.assertNotIn("C：三", srt)
        self.assertIn("00:00:05,200 -->", srt)

    def test_no_dialogue_returns_empty(self) -> None:
        self.assertEqual(build_subtitles({"scenes": []}), "")
        self.assertEqual(
            build_subtitles(
                {"scenes": [{"id": "s1", "selected": True, "duration": 5, "dialogue": []}]}
            ),
            "",
        )


class SceneValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.service = build_service()
        self.episode = {
            "targetSeconds": 30,
            "cast": [
                {"name": "星瑕", "referenceImageId": "i0001"},
                {"name": "织雪", "referenceImageId": None},
            ],
            "scenes": [],
        }

    def scene(self, **overrides) -> dict:
        scene = {
            "id": "s1",
            "selected": True,
            "duration": 5,
            "lineType": "dialogue",
            "characters": ["星瑕"],
            "dialogue": [{"speaker": "星瑕", "line": "喂"}],
            "status": "draft",
        }
        scene.update(overrides)
        return scene

    def error_codes(self, report: dict) -> set[str]:
        return {item["code"] for item in report["issues"] if item["level"] == "error"}

    def test_ready_scene_passes(self) -> None:
        self.episode["scenes"] = [self.scene()]

        report = self.service.validate_scenes(self.episode)

        self.assertTrue(report["ok"], report)
        self.assertEqual(report["sceneCount"], 1)

    def test_missing_reference_blocks(self) -> None:
        self.episode["scenes"] = [self.scene(characters=["织雪"])]

        report = self.service.validate_scenes(self.episode)

        self.assertFalse(report["ok"])
        self.assertIn("missing_reference", self.error_codes(report))

    def test_dialogue_without_cast_blocks(self) -> None:
        self.episode["scenes"] = [self.scene(characters=[])]

        report = self.service.validate_scenes(self.episode)

        self.assertIn("dialogue_without_cast", self.error_codes(report))

    def test_visual_with_dialogue_blocks(self) -> None:
        self.episode["scenes"] = [self.scene(lineType="visual")]

        report = self.service.validate_scenes(self.episode)

        self.assertIn("visual_with_dialogue", self.error_codes(report))

    def test_too_many_characters_blocks(self) -> None:
        cast = [{"name": f"角色{i}", "referenceImageId": f"i{i}"} for i in range(5)]
        self.episode["cast"] = cast
        self.episode["scenes"] = [
            self.scene(characters=[item["name"] for item in cast])
        ]

        report = self.service.validate_scenes(self.episode)

        self.assertIn("too_many_references", self.error_codes(report))

    def test_duration_mismatch_is_warning_only(self) -> None:
        self.episode["targetSeconds"] = 120
        self.episode["scenes"] = [self.scene()]

        report = self.service.validate_scenes(self.episode)

        self.assertTrue(report["ok"])
        self.assertIn("duration_mismatch", {item["code"] for item in report["issues"]})

    def test_duration_range(self) -> None:
        self.episode["scenes"] = [self.scene(duration=3)]
        self.assertIn("bad_duration", self.error_codes(self.service.validate_scenes(self.episode)))

        self.episode["scenes"] = [self.scene(duration=15)]
        self.assertTrue(self.service.validate_scenes(self.episode)["ok"])

        self.episode["scenes"] = [self.scene(duration=16)]
        self.assertIn("bad_duration", self.error_codes(self.service.validate_scenes(self.episode)))

    def test_cost_estimate(self) -> None:
        self.episode["scenes"] = [
            self.scene(duration=10),
            self.scene(id="s2", duration=5),
        ]

        report = self.service.validate_scenes(self.episode)

        self.assertEqual(report["totalDuration"], 15)
        self.assertAlmostEqual(report["estimatedCostYuan"], 22.5)

    def test_succeeded_scenes_are_skipped_by_default(self) -> None:
        self.episode["scenes"] = [
            self.scene(),
            self.scene(id="s2", status="succeeded", characters=["织雪"]),
        ]

        report = self.service.validate_scenes(self.episode)

        self.assertTrue(report["ok"], report)
        self.assertEqual(report["sceneCount"], 1)


if __name__ == "__main__":
    unittest.main()

"""字幕时间轴：源片段时间 → 自动裁切后的成片时间。

Run:  python tests\test_timeline.py -v
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.timeline import estimate_cue, plan_subtitles, scale_cues  # noqa: E402

SEGMENTS = [
    {"id": "SEG1", "use": [3.2, 4.58], "onset": 3.5},   # 偏移 0，长 1.38
    {"id": "SEG2", "use": [0.0, 1.08], "onset": 0.0},   # 偏移 1.38，长 1.08
]


class PlanSubtitlesTests(unittest.TestCase):
    def test_source_time_maps_with_offset(self):
        result = plan_subtitles([{"seg": "SEG1", "at": 3.5, "text": "门开了"}], SEGMENTS)
        self.assertEqual(len(result["cues"]), 1)
        cue = result["cues"][0]
        self.assertAlmostEqual(cue["start"], 0.3, places=2)
        self.assertAlmostEqual(cue["end"], 1.2, places=2)
        self.assertEqual(result["total"], 2.46)

    def test_onset_anchor(self):
        result = plan_subtitles([{"seg": "SEG2", "at": "onset", "text": "站好"}], SEGMENTS)
        cue = result["cues"][0]
        self.assertAlmostEqual(cue["start"], 1.38, places=2)
        self.assertAlmostEqual(cue["end"], 2.28, places=2)

    def test_to_is_respected(self):
        result = plan_subtitles(
            [{"seg": "SEG2", "at": 0.2, "to": 0.9, "text": "别动"}], SEGMENTS
        )
        cue = result["cues"][0]
        self.assertAlmostEqual(cue["start"], 1.58, places=2)
        self.assertAlmostEqual(cue["end"], 2.28, places=2)

    def test_out_of_window_is_dropped_not_silent(self):
        result = plan_subtitles([{"seg": "SEG1", "at": 1.0, "text": "早没了"}], SEGMENTS)
        self.assertEqual(result["cues"], [])
        self.assertTrue(result["dropped"])
        self.assertIn("不在", result["dropped"][0])

    def test_unknown_segment_is_dropped(self):
        result = plan_subtitles([{"seg": "SEG9", "at": 0.2, "text": "?"}], SEGMENTS)
        self.assertEqual(result["cues"], [])
        self.assertIn("SEG9", result["dropped"][0])

    def test_estimated_duration_clamped_to_window(self):
        text = "这是一句非常非常长的台词" * 4
        result = plan_subtitles([{"seg": "SEG2", "at": 0.0, "text": text}], SEGMENTS)
        cue = result["cues"][0]
        self.assertLessEqual(cue["end"], 2.46)
        self.assertGreater(cue["end"], cue["start"])

    def test_legacy_absolute_is_scaled(self):
        result = plan_subtitles(
            [{"start": 0.0, "end": 2.46, "text": "旧字幕"}],
            SEGMENTS,
            legacy_total=4.7,
        )
        self.assertAlmostEqual(result["legacyScale"], round(2.46 / 4.7, 3), places=3)
        self.assertAlmostEqual(result["cues"][0]["end"], round(2.46 * 2.46 / 4.7, 2), places=2)
        self.assertTrue(result["notes"])

    def test_legacy_same_total_is_not_scaled(self):
        result = plan_subtitles(
            [{"start": 1.0, "end": 2.0, "text": "旧字幕"}],
            SEGMENTS,
            legacy_total=2.46,
        )
        self.assertEqual(result["legacyScale"], 1.0)
        self.assertAlmostEqual(result["cues"][0]["start"], 1.0, places=2)

    def test_cues_are_sorted(self):
        result = plan_subtitles(
            [
                {"seg": "SEG2", "at": 0.0, "text": "后"},
                {"seg": "SEG1", "at": 3.3, "text": "前"},
            ],
            SEGMENTS,
        )
        starts = [cue["start"] for cue in result["cues"]]
        self.assertEqual(starts, sorted(starts))

    def test_estimate_cue(self):
        self.assertAlmostEqual(estimate_cue("一", 0.0, 10.0), 0.9, places=2)
        self.assertAlmostEqual(estimate_cue("一二三四五六", 0.0, 10.0), 1.32, places=2)
        self.assertEqual(estimate_cue("很长" * 50, 0.0, 10.0), 4.0)
        self.assertEqual(estimate_cue("很长" * 50, 9.0, 10.0), 10.0)


class ScaleCuesTests(unittest.TestCase):
    def test_scale(self):
        cues = [{"start": 1.0, "end": 2.0, "text": "a"}]
        scaled = scale_cues(cues, 0.95)
        self.assertAlmostEqual(scaled[0]["start"], 0.95, places=2)
        self.assertAlmostEqual(scaled[0]["end"], 1.9, places=2)

    def test_near_one_is_noop(self):
        cues = [{"start": 1.0, "end": 2.0, "text": "a"}]
        self.assertEqual(scale_cues(cues, 1.001), cues)


if __name__ == "__main__":
    unittest.main(verbosity=2)

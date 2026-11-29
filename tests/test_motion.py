"""运动曲线：动作起点、有效时长、建议 use 窗口。

Run:  python tests\test_motion.py -v
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.motion import analyze_curve, motion_curve, sparkline  # noqa: E402


def curve(quiet_head: int, action: int, quiet_tail: int, *, still: float = 0.3, move: float = 6.0) -> list[float]:
    return [still] * quiet_head + [move] * action + [still] * quiet_tail


class AnalyzeCurveTests(unittest.TestCase):
    def test_late_action_is_flagged(self):
        # 5 秒 / 8fps：前 3.75 秒静止，动作 1 秒，尾部静止。
        result = analyze_curve(curve(30, 8, 2), 8.0)
        self.assertTrue(result["moving"])
        self.assertAlmostEqual(result["onset"], 3.75, places=2)
        self.assertTrue(result["lateOnset"])
        self.assertTrue(any("白生成" in note for note in result["notes"]))
        self.assertLess(result["usableRatio"], 0.4)

    def test_early_action_has_high_usable_ratio(self):
        result = analyze_curve(curve(0, 30, 10), 8.0)
        self.assertTrue(result["moving"])
        self.assertEqual(result["onset"], 0.0)
        self.assertFalse(result["lateOnset"])
        self.assertGreater(result["usableRatio"], 0.6)

    def test_still_clip(self):
        result = analyze_curve([0.2] * 40, 8.0)
        self.assertFalse(result["moving"])
        self.assertEqual(result["usableRatio"], 0.0)
        self.assertTrue(any("没有超过阈值" in note for note in result["notes"]))

    def test_single_frame_spike_is_noise(self):
        values = [0.2] * 20 + [9.0] + [0.2] * 19
        self.assertFalse(analyze_curve(values, 8.0)["moving"])

    def test_settle_extends_end_but_not_forever(self):
        values = [0.2] * 20 + [6.0] * 4 + [1.0] * 6 + [0.2] * 10
        result = analyze_curve(values, 8.0)
        self.assertTrue(result["moving"])
        self.assertGreater(result["end"], result["strongEnd"])
        self.assertLessEqual(result["end"] - result["strongEnd"], 1.0 + 1e-6)

    def test_use_window_clamped_to_duration(self):
        result = analyze_curve(curve(0, 8, 0), 8.0, duration=1.0)
        low, high = result["suggestedUse"]
        self.assertGreaterEqual(low, 0.0)
        self.assertLessEqual(high, 1.0)

    def test_too_few_frames(self):
        self.assertFalse(analyze_curve([1.0], 8.0)["ok"])

    def test_sparkline(self):
        line = sparkline([0, 1, 2, 3, 4])
        self.assertEqual(len(line), 5)
        self.assertTrue(all(char in "▁▂▃▄▅▆▇█" for char in line))


class MotionCurveTests(unittest.TestCase):
    def test_missing_video(self):
        result = motion_curve(Path(tempfile.gettempdir()) / "definitely-missing.mp4")
        self.assertFalse(result["ok"])
        self.assertIn("视频不存在", " ".join(result["problems"]))

    def test_ffmpeg_video_end_to_end(self):
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("没有 ffmpeg")
        workdir = Path(tempfile.mkdtemp(prefix="darkroom-motion-test-"))
        video = workdir / "moving.mp4"
        import subprocess

        subprocess.run(
            [
                ffmpeg, "-v", "error", "-y",
                "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=8:duration=3",
                "-pix_fmt", "yuv420p", str(video),
            ],
            check=True,
            capture_output=True,
            timeout=120,
        )
        result = motion_curve(video, ffmpeg=ffmpeg)
        self.assertTrue(result["ok"], result.get("problems"))
        self.assertGreater(result["frames"], 10)
        self.assertTrue(result["moving"])


class ChooseWindowTests(unittest.TestCase):
    """edit 阶段：自动窗口优先，手填只兜底。"""

    moving = {
        "ok": True,
        "moving": True,
        "suggestedUse": [2.0, 3.0],
        "onset": 2.2,
        "usableRatio": 0.2,
        "duration": 5.0,
    }

    def test_auto_wins_over_manual(self):
        from darkroom.motion import choose_use_window

        choice = choose_use_window(self.moving, fallback=[0.0, 1.5], duration=5.0)
        self.assertEqual(choice["source"], "auto")
        self.assertEqual([choice["start"], choice["end"]], [2.0, 3.0])

    def test_fallback_when_still(self):
        from darkroom.motion import choose_use_window

        choice = choose_use_window(
            {"ok": True, "moving": False},
            fallback=[0.0, 1.5],
            duration=5.0,
        )
        self.assertEqual(choice["source"], "manual")
        self.assertEqual([choice["start"], choice["end"]], [0.0, 1.5])

    def test_full_when_nothing_available(self):
        from darkroom.motion import choose_use_window

        choice = choose_use_window({"ok": False}, fallback=None, duration=5.0)
        self.assertEqual(choice["source"], "full")
        self.assertEqual([choice["start"], choice["end"]], [0.0, 5.0])

    def test_min_seconds_expands_around_center(self):
        from darkroom.motion import choose_use_window

        result = dict(self.moving, suggestedUse=[2.0, 2.3])
        choice = choose_use_window(result, duration=5.0, min_seconds=0.8)
        self.assertAlmostEqual(choice["start"], 1.75, places=2)
        self.assertAlmostEqual(choice["end"], 2.55, places=2)

    def test_clamped_to_real_duration(self):
        from darkroom.motion import choose_use_window

        result = dict(self.moving, suggestedUse=[4.5, 9.0])
        choice = choose_use_window(result, duration=5.0)
        self.assertEqual(choice["end"], 5.0)

    def test_strong_end_used_by_default(self):
        from darkroom.motion import choose_use_window

        result = dict(self.moving, strongEnd=2.8, end=3.3, onset=2.0)
        choice = choose_use_window(result, duration=5.0)
        self.assertAlmostEqual(choice["end"], 2.85, places=2)

    def test_settle_uses_full_end(self):
        from darkroom.motion import choose_use_window

        result = dict(self.moving, strongEnd=2.8, end=3.3, onset=2.0)
        choice = choose_use_window(result, duration=5.0, settle=True)
        self.assertAlmostEqual(choice["end"], 3.35, places=2)

    def test_negative_pre_roll_cuts_into_action(self):
        from darkroom.motion import choose_use_window

        result = dict(self.moving, strongEnd=2.8, end=3.3, onset=2.0)
        choice = choose_use_window(result, duration=5.0, pre_roll=-0.1)
        self.assertAlmostEqual(choice["start"], 2.1, places=2)

    def test_negative_pre_roll_ignored_at_zero_onset(self):
        from darkroom.motion import choose_use_window

        result = dict(self.moving, onset=0.0, strongEnd=1.0, end=1.2)
        choice = choose_use_window(result, duration=5.0, pre_roll=-0.2)
        self.assertEqual(choice["start"], 0.0)

    def test_manual_is_clamped(self):
        from darkroom.motion import choose_use_window

        choice = choose_use_window(
            {"ok": True, "moving": False}, fallback=[0.0, 9.0], duration=5.0
        )
        self.assertEqual(choice["end"], 5.0)


class MotionGateTests(unittest.TestCase):
    def test_late_motion_lowers_grade(self):
        from darkroom.scoring import grade_shot

        row = {
            "identity": {"avg": 90.0},
            "shotSize": {"label": "中近景", "faceRatio": 0.1},
            "presence": {"framesWithFace": 1, "expected": 1},
            "palette": {"avg": 80.0},
            "motion": {"ok": True, "moving": True, "usableRatio": 0.28, "lateOnset": True, "onset": 3.5},
        }
        grade = grade_shot(row, "中近景")
        self.assertEqual(grade["grade"], "B")
        self.assertIn("运动", grade["failed"])

    def test_healthy_motion_keeps_grade(self):
        from darkroom.scoring import grade_shot

        row = {
            "identity": {"avg": 90.0},
            "shotSize": {"label": "中近景", "faceRatio": 0.1},
            "presence": {"framesWithFace": 1, "expected": 1},
            "palette": {"avg": 80.0},
            "motion": {"ok": True, "moving": True, "usableRatio": 0.75, "lateOnset": False, "onset": 0.2},
        }
        self.assertEqual(grade_shot(row, "中近景")["grade"], "A")

    def test_expected_but_still_is_flagged(self):
        from darkroom.scoring import grade_shot

        row = {
            "identity": {"avg": 90.0},
            "shotSize": {"label": "中近景", "faceRatio": 0.1},
            "presence": {"framesWithFace": 1, "expected": 1},
            "palette": {"avg": 80.0},
            "motion": {"ok": True, "moving": False, "expectsMotion": True, "usableRatio": 0.0},
        }
        grade = grade_shot(row, "中近景")
        self.assertEqual(grade["grade"], "B")
        self.assertIn("运动", grade["failed"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

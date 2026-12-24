"""剪辑窗口 useWindow：生成时长与剪辑时长解耦。

Run:  python -m unittest tests.test_use_window -v
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom import timing, voice  # noqa: E402
from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import EpisodeService  # noqa: E402
from darkroom.store import Library  # noqa: E402


def make_episode(scene: dict | None = None) -> dict:
    return {
        "id": "ep0001",
        "title": "窗口",
        "status": "scenes_ready",
        "ratio": "16:9",
        "cast": [],
        "takes": [],
        "scenes": [scene or {"id": "s1", "title": "对坐", "duration": 5, "selected": True}],
        "settings": {"audioMode": "native", "ratio": "16:9"},
    }


class UseWindowHelperTests(unittest.TestCase):
    def test_accepts_dict_and_pair(self):
        self.assertEqual(
            timing.normalize_use_window({"start": 0.5, "end": 1.9}),
            {"start": 0.5, "end": 1.9},
        )
        self.assertEqual(
            timing.normalize_use_window([0.5, 1.9]),
            {"start": 0.5, "end": 1.9},
        )

    def test_rejects_bad_values(self):
        for raw in (None, {}, [], [1.0], "x", {"start": 2, "end": 1}, {"start": 1, "end": 1}, {"start": "a", "end": 2}):
            self.assertIsNone(timing.normalize_use_window(raw), raw)
        self.assertIsNone(timing.normalize_use_window({"start": float("nan"), "end": 2}))
        self.assertIsNone(timing.normalize_use_window({"start": 0, "end": 0.05}))

    def test_clamps_to_clip_length(self):
        window = timing.normalize_use_window({"start": -1, "end": 8}, clip_seconds=5)
        self.assertEqual(window, {"start": 0.0, "end": 5.0})
        self.assertIsNone(timing.normalize_use_window({"start": 5.5, "end": 8}, clip_seconds=5))
        self.assertEqual(timing.use_window_seconds({"useWindow": [1, 2.2]}, 5), 1.2)

    def test_window_seconds_without_window(self):
        self.assertIsNone(timing.use_window_seconds({"duration": 5}, 5))
        self.assertEqual(timing.describe_use_window({"start": 0.5, "end": 1.9}), "1.40s（0.50→1.90）")


class ScenePlaySecondsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-window-")
        self.config = Config(Path(self.tmp.name) / "vault")

    def tearDown(self):
        self.tmp.cleanup()

    def test_window_overrides_clip_length(self):
        episode = make_episode(
            {
                "id": "s1",
                "selected": True,
                "duration": 5,
                "videoFile": "s1.mp4",
                "useWindow": {"start": 1.0, "end": 2.5},
            }
        )
        with mock.patch.object(voice, "media_duration", return_value=5.0):
            play = voice.scene_play_seconds(episode, self.config)
        self.assertAlmostEqual(play["s1"], 1.5, places=3)

    def test_without_window_plays_full_clip(self):
        episode = make_episode(
            {"id": "s1", "selected": True, "duration": 4, "videoFile": "s1.mp4"}
        )
        with mock.patch.object(voice, "media_duration", return_value=5.0):
            play = voice.scene_play_seconds(episode, self.config)
        self.assertAlmostEqual(play["s1"], 5.0, places=3)

    def test_window_clamped_to_measured_clip(self):
        episode = make_episode(
            {
                "id": "s1",
                "selected": True,
                "duration": 4,
                "videoFile": "s1.mp4",
                "useWindow": {"start": 4.0, "end": 9.0},
            }
        )
        with mock.patch.object(voice, "media_duration", return_value=5.0):
            play = voice.scene_play_seconds(episode, self.config)
        self.assertAlmostEqual(play["s1"], 1.0, places=3)

    def test_no_clip_uses_window_inside_planned_duration(self):
        episode = make_episode(
            {
                "id": "s1",
                "selected": True,
                "duration": 5,
                "useWindow": {"start": 0.5, "end": 2.0},
            }
        )
        play = voice.scene_play_seconds(episode, self.config)
        self.assertAlmostEqual(play["s1"], 1.5, places=3)

    def test_invalid_window_falls_back(self):
        episode = make_episode(
            {
                "id": "s1",
                "selected": True,
                "duration": 5,
                "videoFile": "s1.mp4",
                "useWindow": {"start": 3, "end": 2},
            }
        )
        with mock.patch.object(voice, "media_duration", return_value=5.0):
            play = voice.scene_play_seconds(episode, self.config)
        self.assertAlmostEqual(play["s1"], 5.0, places=3)


class SceneWindowServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-window-svc-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))

    def tearDown(self):
        self.tmp.cleanup()

    def test_set_and_clear_window(self):
        self.service._save(make_episode())
        result = self.service.set_scene_window("ep0001", "s1", start=0.5, end=2.0)
        scene = result["scenes"][0]
        self.assertEqual(scene["useWindow"], {"start": 0.5, "end": 2.0})
        self.assertEqual(scene["useWindowSource"], "manual")
        stored = self.service._load("ep0001")
        self.assertEqual(stored["scenes"][0]["useWindow"], {"start": 0.5, "end": 2.0})
        cleared = self.service.set_scene_window("ep0001", "s1")
        self.assertNotIn("useWindow", cleared["scenes"][0])
        self.assertNotIn("useWindowSource", cleared["scenes"][0])

    def test_rejects_invalid_window(self):
        self.service._save(make_episode())
        with self.assertRaises(ValueError):
            self.service.set_scene_window("ep0001", "s1", start=2, end=1)
        with self.assertRaises(ValueError):
            self.service.set_scene_window("ep0001", "missing", start=0, end=1)


class MotionWindowAttachTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-window-motion-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))

    def tearDown(self):
        self.tmp.cleanup()

    def test_attach_records_suggestion_and_auto_adopts(self):
        from darkroom.motion import analyze_curve

        curve_result = analyze_curve(
            [0.3] * 30 + [6.0] * 8 + [0.3] * 2, 8.0, duration=5.0
        )
        episode = make_episode(
            {
                "id": "s1",
                "title": "一",
                "selected": True,
                "duration": 5,
                "videoFile": "s1.mp4",
                "useWindow": {"start": 0.2, "end": 1.2},
                "useWindowSource": "manual",
            }
        )
        episode["scenes"].append(
            {
                "id": "s2",
                "title": "二",
                "selected": True,
                "duration": 5,
                "videoFile": "s2.mp4",
            }
        )
        self.service._save(episode)
        targets = [("s1", Path("a.mp4"), 5.0), ("s2", Path("b.mp4"), 5.0)]
        with mock.patch("darkroom.motion.motion_curve", return_value=curve_result), mock.patch(
            "darkroom.drama.render.shutil.which", return_value="/usr/bin/ffmpeg"
        ):
            touched = self.service._attach_motion_windows("ep0001", targets, auto=True)
        self.assertEqual(set(touched), {"s1", "s2"})
        stored = self.service._load("ep0001")
        by_id = {scene["id"]: scene for scene in stored["scenes"]}
        # 手工窗口不被自动建议覆盖
        self.assertEqual(by_id["s1"]["useWindow"], {"start": 0.2, "end": 1.2})
        self.assertEqual(by_id["s1"]["useWindowSource"], "manual")
        self.assertIn("motionCurve", by_id["s1"])
        self.assertTrue(by_id["s1"]["motionWindow"]["source"] == "auto")
        # 没有窗口的镜头在 auto 打开时采用建议
        self.assertEqual(by_id["s2"]["useWindowSource"], "motion")
        self.assertAlmostEqual(
            by_id["s2"]["useWindow"]["end"] - by_id["s2"]["useWindow"]["start"],
            by_id["s2"]["motionWindow"]["end"] - by_id["s2"]["motionWindow"]["start"],
            places=3,
        )
        # 关掉 auto 再量一次：自动窗口被撤掉，但建议保留
        with mock.patch("darkroom.motion.motion_curve", return_value=curve_result), mock.patch(
            "darkroom.drama.render.shutil.which", return_value="/usr/bin/ffmpeg"
        ):
            self.service._attach_motion_windows("ep0001", targets, auto=False)
        stored = self.service._load("ep0001")
        by_id = {scene["id"]: scene for scene in stored["scenes"]}
        self.assertNotIn("useWindow", by_id["s2"])
        self.assertIn("motionWindow", by_id["s2"])

    def test_attach_skips_without_ffmpeg(self):
        self.service._save(make_episode())
        with mock.patch("darkroom.drama.render.shutil.which", return_value=None):
            self.assertEqual(
                self.service._attach_motion_windows(
                    "ep0001", [("s1", Path("a.mp4"), 5.0)], auto=True
                ),
                {},
            )


class SceneMotionFieldsTests(unittest.TestCase):
    def test_fields_are_compact(self):
        from darkroom.motion import analyze_curve, scene_motion_fields

        result = analyze_curve([0.3] * 30 + [6.0] * 8 + [0.3] * 2, 8.0, duration=5.0)
        fields = scene_motion_fields(result, duration=5.0, settle=False)
        self.assertEqual(fields["motionWindow"]["source"], "auto")
        self.assertIn("motionCurve", fields)
        self.assertNotIn("curve", fields["motionCurve"])
        self.assertNotIn("buckets", fields["motionCurve"])
        self.assertTrue(fields["motionCurve"]["moving"])


class ComposeUseWindowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-window-compose-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))

    def tearDown(self):
        self.tmp.cleanup()

    def test_compose_trims_to_window(self):
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("ffmpeg not installed")
        media = self.service._media_dir("ep0001")
        media.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "color=c=0x303e3f:s=160x120:r=24:d=6",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=6",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                str(media / "s1.mp4"),
            ],
            check=True,
            timeout=60,
        )
        episode = make_episode(
            {
                "id": "s1",
                "title": "对坐",
                "selected": True,
                "status": "succeeded",
                "videoFile": "s1.mp4",
                "duration": 6,
                "useWindow": {"start": 1.0, "end": 3.0},
            }
        )
        episode["subtitles"] = False
        self.service._save(episode)
        result = self.service.compose("ep0001", subtitles=False)
        self.assertEqual(result["status"], "composed")
        self.assertAlmostEqual(float(result["finalDuration"]), 2.0, delta=0.3)
        self.assertAlmostEqual(voice.media_duration(media / "final.mp4"), 2.0, delta=0.3)


if __name__ == "__main__":
    unittest.main()

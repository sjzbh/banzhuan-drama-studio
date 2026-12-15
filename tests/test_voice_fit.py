from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom import tone, voice  # noqa: E402
from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import EpisodeService  # noqa: E402
from darkroom.store import Library  # noqa: E402


def make_episode(*, lines: int = 3, duration: float = 4) -> dict:
    dialogue = [
        {"speaker": "甲", "line": "这一句台词足够长，用来把镜头塞满，测试时长适配。"}
        for _ in range(lines)
    ]
    return {
        "id": "ep0001",
        "title": "试音",
        "settings": {"audioMode": "tts_post"},
        "tone": tone.default_tone("intrigue"),
        "cast": [{"name": "甲", "characterId": "c1"}],
        "scenes": [
            {
                "id": "s1",
                "title": "对坐",
                "selected": True,
                "duration": duration,
                "characters": ["甲"],
                "dialogue": dialogue,
            }
        ],
    }


class VoiceFitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-fit-")
        self.config = Config(Path(self.tmp.name) / "vault")
        voice.save_card(self.config, "c1", {"name": "甲", "engine": "fake"})

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_fit_shortens_overlong_dialogue(self) -> None:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("ffmpeg not installed")
        # 画面已经生成：时长锁死在 4 秒，台词超了只能靠变速塞进去。
        media = self.config.episodes_dir / "ep0001"
        media.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "color=c=0x303e3f:s=160x120:r=24:d=4",
                "-c:v", "libx264", "-pix_fmt", "yuv420p",
                str(media / "s1.mp4"),
            ],
            check=True,
            timeout=60,
        )
        episode = make_episode(lines=3, duration=4)
        episode["scenes"][0]["status"] = "succeeded"
        episode["scenes"][0]["videoFile"] = "s1.mp4"
        episode["voicePlan"] = voice.build_plan(episode, self.config)
        voice.synthesize_plan(episode, self.config, engine=voice.FakeEngine())
        fit = episode["voiceFit"]
        self.assertEqual(len(fit["scenes"]), 1)
        row = fit["scenes"][0]
        self.assertEqual(row["mode"], "clip")
        self.assertGreater(row["need"], row["usable"])
        self.assertGreater(row["speed"], 1.0)
        self.assertLessEqual(row["speed"], voice.FIT_SPEED_MAX + 0.0001)
        for line in episode["voicePlan"]["lines"]:
            self.assertTrue(line.get("fitWav"), "over-long line should get a fitted copy")
            self.assertLess(line["fitDuration"], line["duration"])
        track = voice.build_episode_voice_track(episode, self.config)
        assert track is not None
        with wave.open(str(track), "rb") as handle:
            length = handle.getnframes() / handle.getframerate()
        self.assertAlmostEqual(length, 4.0, delta=0.2)

    def test_audio_first_scene_keeps_voice_natural(self) -> None:
        """No clip yet: the shot gets longer instead of the voice getting faster."""
        episode = make_episode(lines=2, duration=4)
        episode["voicePlan"] = voice.build_plan(episode, self.config)
        voice.synthesize_plan(episode, self.config, engine=voice.FakeEngine())
        row = episode["voiceFit"]["scenes"][0]
        self.assertEqual(row["mode"], "audio_first")
        self.assertEqual(row["speed"], 1.0)
        self.assertEqual(row["overflow"], 0.0)
        for line in episode["voicePlan"]["lines"]:
            self.assertFalse(line.get("fitWav"))
        self.assertGreaterEqual(episode["scenes"][0]["duration"], 4)
        self.assertEqual(episode["voiceQc"]["errors"], 0)

    def test_short_lines_are_not_touched(self) -> None:
        episode = make_episode(lines=1, duration=6)
        episode["voicePlan"] = voice.build_plan(episode, self.config)
        voice.synthesize_plan(episode, self.config, engine=voice.FakeEngine())
        line = episode["voicePlan"]["lines"][0]
        self.assertFalse(line.get("fitWav"))
        self.assertLessEqual(episode["voiceFit"]["scenes"][0]["speed"], 1.0001)

    def test_qc_flags_missing_voice(self) -> None:
        episode = make_episode(lines=1)
        episode["voicePlan"] = voice.build_plan(episode, self.config)
        report = voice.qc(episode, self.config)
        self.assertGreaterEqual(report["errors"], 1)
        self.assertTrue(any(item["code"] == "draft" for item in report["issues"]))

    def test_qc_reports_ready_lines(self) -> None:
        episode = make_episode(lines=2, duration=12)
        episode["voicePlan"] = voice.build_plan(episode, self.config)
        voice.synthesize_plan(episode, self.config, engine=voice.FakeEngine())
        report = episode["voiceQc"]
        self.assertEqual(report["ready"], 2)
        self.assertEqual(report["errors"], 0)
        self.assertGreater(report["seconds"], 0)


class VoiceCutAlignmentTests(unittest.TestCase):
    """The voice track follows the clip that is actually in the cut."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-cut-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_track_uses_clip_length_not_plan(self) -> None:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("ffmpeg not installed")
        media = self.service._media_dir("ep0001")
        media.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "color=c=0x303e3f:s=160x120:r=24:d=3",
                "-c:v", "libx264", "-pix_fmt", "yuv420p",
                str(media / "s1.mp4"),
            ],
            check=True,
            timeout=60,
        )
        voice.save_card(self.config, "c1", {"name": "甲", "engine": "fake"})
        episode = make_episode(lines=1, duration=6)
        episode["scenes"][0]["status"] = "succeeded"
        episode["scenes"][0]["videoFile"] = "s1.mp4"
        episode["voicePlan"] = voice.build_plan(episode, self.config)
        voice.synthesize_plan(episode, self.config, engine=voice.FakeEngine())
        play = voice.scene_play_seconds(episode, self.config)
        self.assertAlmostEqual(play["s1"], 3.0, delta=0.1)
        track = voice.build_episode_voice_track(episode, self.config)
        assert track is not None
        with wave.open(str(track), "rb") as handle:
            length = handle.getnframes() / handle.getframerate()
        self.assertAlmostEqual(length, 3.0, delta=0.2)


class VoiceBedTests(unittest.TestCase):
    """tts_post_keep_bed: the bed must follow the real clip lengths."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-bed-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.media = self.config.episodes_dir / "ep0001"
        self.media.mkdir(parents=True, exist_ok=True)
        self.stems = self.media / "stems"
        self.stems.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _clip(self, name: str, seconds: int) -> None:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("ffmpeg not installed")
        subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", f"color=c=0x303e3f:s=160x120:r=24:d={seconds}",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", str(self.media / name)],
            check=True, timeout=60,
        )

    def _stem(self, name: str, seconds: float) -> None:
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", f"sine=frequency=300:sample_rate=48000:duration={seconds}",
             "-ac", "2", "-c:a", "pcm_s16le", str(self.stems / name)],
            check=True, timeout=60,
        )

    def test_bed_tracks_clip_durations(self) -> None:
        self._clip("s1.mp4", 2)
        self._clip("s2.mp4", 3)
        self._stem("s1_sfx.wav", 2)
        self._stem("s2_sfx.wav", 3)
        episode = {
            "id": "ep0001",
            "scenes": [
                {"id": "s1", "selected": True, "videoFile": "s1.mp4", "duration": 5,
                 "stems": {"sfx": "episodes/ep0001/stems/s1_sfx.wav"}},
                {"id": "s2", "selected": True, "videoFile": "s2.mp4", "duration": 5,
                 "stems": {"sfx": "episodes/ep0001/stems/s2_sfx.wav"}},
            ],
        }
        bed = voice.build_scene_bed(episode, self.config, kind="sfx")
        self.assertIsNotNone(bed)
        assert bed is not None
        with wave.open(str(bed), "rb") as handle:
            seconds = handle.getnframes() / handle.getframerate()
        self.assertAlmostEqual(seconds, 5.0, delta=0.15)

    def test_missing_stem_returns_none(self) -> None:
        self._clip("s1.mp4", 2)
        episode = {
            "id": "ep0001",
            "scenes": [{"id": "s1", "selected": True, "videoFile": "s1.mp4", "duration": 2, "stems": {}}],
        }
        self.assertIsNone(voice.build_scene_bed(episode, self.config, kind="sfx"))


class VoiceJobTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-job-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))
        voice.save_card(self.config, "c1", {"name": "甲", "engine": "fake"})

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_background_synthesis_reports_progress(self) -> None:
        episode = make_episode(lines=1)
        episode["voicePlan"] = voice.build_plan(episode, self.config)
        self.service._save(episode)
        # 2026-12-11：整集配音要求先定稿（试配不受限制）。
        self.service.voice_lock("ep0001")
        job = self.service.voice_synthesize("ep0001")
        self.assertEqual(job["status"], "running")
        self.assertEqual(job["total"], 1)
        status = None
        for _ in range(80):
            status = self.service.voice_status("ep0001")
            if status["status"] != "running":
                break
            time.sleep(0.1)
        assert status is not None
        self.assertEqual(status["status"], "done", status.get("error"))
        self.assertEqual(status["done"], 1)
        self.assertEqual(status["qc"]["ready"], 1)
        stored = self.service._load("ep0001")
        self.assertEqual(stored["voicePlan"]["lines"][0]["status"], "ready")

    def test_voice_audio_only_serves_vault_files(self) -> None:
        episode = make_episode(lines=1)
        episode["voicePlan"] = voice.build_plan(episode, self.config)
        self.service._save(episode)
        self.service.voice_lock("ep0001")
        self.service.voice_synthesize("ep0001")
        for _ in range(80):
            if self.service.voice_status("ep0001")["status"] != "running":
                break
            time.sleep(0.1)
        path = self.service.voice_audio("ep0001", "v001")
        self.assertIsNotNone(path)
        assert path is not None
        self.assertTrue(path.is_file())
        self.assertIsNone(self.service.voice_audio("ep0001", "nope"))
        self.assertIsNone(self.service.voice_audio("ep0001", "../../etc/passwd"))

    def test_voice_mode_roundtrip(self) -> None:
        episode = make_episode(lines=1)
        self.service._save(episode)
        printed = self.service.voice_mode("ep0001", "tts_post")
        self.assertEqual(printed["settings"]["audioMode"], "tts_post")
        with self.assertRaises(ValueError):
            self.service.voice_mode("ep0001", "loud")


if __name__ == "__main__":
    unittest.main()

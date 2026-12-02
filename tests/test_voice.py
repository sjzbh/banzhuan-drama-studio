from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom import tone, voice  # noqa: E402
from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import EpisodeService, build_subtitles  # noqa: E402
from darkroom.store import Library  # noqa: E402


def make_episode() -> dict:
    return {
        "id": "ep0001",
        "title": "雪夜",
        "settings": {"audioMode": "tts_post"},
        "tone": tone.default_tone("intrigue"),
        "cast": [{"name": "甲", "characterId": "c1"}],
        "scenes": [
            {
                "id": "s1",
                "title": "对坐",
                "selected": True,
                "duration": 5,
                "characters": ["甲"],
                "dialogue": [{"speaker": "甲", "line": "茶凉了。", "delivery": ""}],
            }
        ],
    }


class VoiceCardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-voice-")
        self.config = Config(Path(self.tmp.name) / "vault")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_card_roundtrip_and_normalize(self) -> None:
        card = voice.save_card(
            self.config,
            "c1",
            {
                "name": "甲",
                "engine": "index-tts",
                "refAudio": "voices/refs/c1.wav",
                "home": {"calm": 0.6, "sad": 0.2},
                "range": {"rate": [0.9, 1.1], "alpha": [0.3, 0.7]},
                "never": ["播音腔"],
            },
        )
        self.assertEqual(card["characterId"], "c1")
        self.assertEqual(card["engine"], "index-tts")
        loaded = voice.load_card(self.config, "c1")
        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertAlmostEqual(loaded["home"]["calm"], 0.6, places=2)
        self.assertEqual(loaded["never"], ["播音腔"])

    def test_resolve_ref_audio_blocks_escape(self) -> None:
        outside = Path(self.tmp.name) / "outside.wav"
        outside.write_bytes(b"x")
        self.assertIsNone(voice.resolve_ref_audio(self.config, str(outside)))

    def test_voice_settings_roundtrip(self) -> None:
        self.config.save_settings(
            {
                "voiceRoot": "G:\\harness\\大肥鱼数字形象\\voice",
                "voiceEngine": "gpt-sovits",
                "voicePythons": {"gpt-sovits": "G:\\harness\\大肥鱼数字形象\\voice\\envs\\gptsovits\\Scripts\\python.exe"},
            }
        )
        settings = self.config.load_settings()
        self.assertEqual(settings["voiceEngine"], "gpt-sovits")
        self.assertTrue(settings["voicePythons"]["gpt-sovits"].endswith("python.exe"))


class VoicePlanTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-voice-")
        self.config = Config(Path(self.tmp.name) / "vault")
        voice.save_card(self.config, "c1", {"name": "甲", "engine": "fake"})

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_build_plan_uses_tone_emotion(self) -> None:
        episode = make_episode()
        plan = voice.build_plan(episode, self.config)
        self.assertEqual(len(plan["lines"]), 1)
        line = plan["lines"][0]
        self.assertEqual(line["speaker"], "甲")
        self.assertEqual(line["engine"], "fake")
        self.assertEqual(line["status"], "draft")
        self.assertGreater(sum(line["emotion"].values()), 0)
        self.assertIn("voiceLineIds", episode["scenes"][0])

    def test_synthesize_and_timing(self) -> None:
        episode = make_episode()
        episode["scenes"][0]["dialogue"][0]["line"] = "茶凉了。" * 20
        plan = voice.build_plan(episode, self.config)
        episode["voicePlan"] = plan
        result = voice.synthesize_plan(episode, self.config, engine=voice.FakeEngine())
        self.assertEqual(result["status"], "ready")
        line = result["lines"][0]
        self.assertTrue(line["wav"])
        self.assertGreater(line["duration"], 0)
        self.assertTrue((self.config.vault_dir / line["wav"]).is_file())
        self.assertGreater(episode["scenes"][0]["duration"], 5)
        subtitles = voice.build_voice_subtitles(episode)
        self.assertIn("甲：茶凉了", subtitles)

    def test_voice_track_matches_scene_duration(self) -> None:
        episode = make_episode()
        episode["scenes"][0]["dialogue"][0]["line"] = "茶凉了。" * 20
        episode["voicePlan"] = voice.build_plan(episode, self.config)
        voice.synthesize_plan(episode, self.config, engine=voice.FakeEngine())
        track = voice.build_episode_voice_track(episode, self.config)
        self.assertIsNotNone(track)
        assert track is not None
        with wave.open(str(track), "rb") as handle:
            duration = handle.getnframes() / float(handle.getframerate())
        self.assertAlmostEqual(duration, sum(scene["duration"] for scene in episode["scenes"]), delta=0.2)

    def test_replan_keeps_ready_lines(self) -> None:
        episode = make_episode()
        episode["voicePlan"] = voice.build_plan(episode, self.config)
        voice.synthesize_plan(episode, self.config, engine=voice.FakeEngine())
        rebuilt = voice.build_plan(episode, self.config)
        self.assertEqual(rebuilt["status"], "ready")
        self.assertTrue(rebuilt["lines"][0]["wav"])
        self.assertGreater(rebuilt["lines"][0]["duration"], 0)

    def test_plan_reads_performance_and_pauses(self) -> None:
        episode = make_episode()
        episode["scenes"][0]["dialogue"][0]["performance"] = {
            "intent": "压服",
            "listener": "星瑕",
            "direction": "半笑，尾音收住",
            "pauseBefore": 0.4,
            "pauseAfter": 0.6,
            "overlap": 0.15,
        }
        plan = voice.build_plan(episode, self.config)
        line = plan["lines"][0]
        self.assertEqual(line["performance"]["intent"], "压服")
        self.assertEqual(line["performance"]["listener"], "星瑕")
        self.assertAlmostEqual(line["pauseBefore"], 0.4, places=3)
        self.assertAlmostEqual(line["pauseAfter"], 0.6, places=3)
        self.assertAlmostEqual(line["overlap"], 0.15, places=3)

    def test_synthesize_creates_multiple_takes(self) -> None:
        self.config.save_settings({"voiceTakes": 2})
        episode = make_episode()
        episode["voicePlan"] = voice.build_plan(episode, self.config)
        plan = voice.synthesize_plan(episode, self.config, engine=voice.FakeEngine())
        line = plan["lines"][0]
        self.assertEqual(line["status"], "ready")
        self.assertEqual(len(line["takes"]), 2)
        self.assertTrue(any(take.get("selected") for take in line["takes"]))
        self.assertTrue(line["wav"])
        self.assertGreater(line["duration"], 0)

    def test_subtitles_follow_voice_duration(self) -> None:
        episode = make_episode()
        episode["voicePlan"] = voice.build_plan(episode, self.config)
        voice.synthesize_plan(episode, self.config, engine=voice.FakeEngine())
        srt = build_subtitles(episode)
        self.assertIn("甲：茶凉了", srt)
        self.assertIn("-->", srt)

    def test_missing_voice_is_reported(self) -> None:
        voice.save_card(self.config, "c1", {"name": "甲", "engine": "index-tts"})
        episode = make_episode()
        plan = voice.build_plan(episode, self.config)
        self.assertEqual(plan["lines"][0]["status"], "missing_voice")
        self.assertTrue(voice.validate_plan({"voicePlan": plan, "scenes": episode["scenes"]}))


class VoiceComposeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-voice-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_tts_post_compose_replaces_scene_audio(self) -> None:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("ffmpeg not installed")
        media = self.service._media_dir("ep0001")
        media.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "color=c=0x303e3f:s=320x240:r=24:d=1",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=1",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                str(media / "s1.mp4"),
            ],
            check=True,
            timeout=30,
        )
        voice.save_card(self.config, "c1", {"name": "甲", "engine": "fake"})
        episode = {
            "id": "ep0001",
            "title": "雪夜",
            "summary": "",
            "status": "scenes_ready",
            "ratio": "16:9",
            "targetSeconds": 1,
            "cast": [{"name": "甲", "characterId": "c1"}],
            "scenes": [
                {
                    "id": "s1",
                    "title": "对坐",
                    "selected": True,
                    "status": "succeeded",
                    "videoFile": "s1.mp4",
                    "duration": 1,
                    "characters": ["甲"],
                    "dialogue": [{"speaker": "甲", "line": "茶凉了。", "delivery": ""}],
                }
            ],
            "takes": [],
            "settings": {"audioMode": "tts_post", "duration": 1, "ratio": "16:9"},
            "tone": tone.default_tone("intrigue"),
        }
        episode["voicePlan"] = voice.build_plan(episode, self.config)
        voice.synthesize_plan(episode, self.config, engine=voice.FakeEngine())
        self.service._save(episode)
        result = self.service.compose("ep0001", subtitles=False)
        final = media / "final.mp4"
        self.assertTrue(final.is_file())
        self.assertEqual(result["status"], "composed")
        self.assertTrue(result["finalHasAudio"])


if __name__ == "__main__":
    unittest.main()

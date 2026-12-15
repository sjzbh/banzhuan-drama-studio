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
                "voiceRoot": r"C:\voice",
                "voiceEngine": "gpt-sovits",
                "voicePythons": {"gpt-sovits": r"C:\voice\envs\gptsovits\Scripts\python.exe"},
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

    def test_whole_episode_ignores_legacy_split_setting_and_only_refines_explicit_line(self) -> None:
        if not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg not installed")

        class ApiEngine(voice.FakeEngine):
            name = "doubao-api"

        episode = make_episode()
        episode["scenes"][0]["dialogue"][0]["line"] = "茶凉了。走吗？"
        plan = voice.build_plan(episode, self.config)
        line = plan["lines"][0]
        line["text"] = "茶凉了。走吗？"
        line["segments"] = [
            {"text": "茶凉了。", "rate": 0.9},
            {"text": "走吗？", "rate": 1.1},
        ]
        episode["voicePlan"] = plan
        self.config.save_settings({"voiceSegmentMode": "split"})

        normal = voice.synthesize_plan(episode, self.config, engine=ApiEngine())
        self.assertEqual(normal["lines"][0]["takes"][0]["segmentMode"], "prompt")

        refined = voice.synthesize_plan(
            episode,
            self.config,
            engine=ApiEngine(),
            only_missing=False,
            split_line_ids=[line["id"]],
        )
        self.assertEqual(refined["lines"][0]["takes"][0]["segmentMode"], "split")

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


class VoiceCastingTests(unittest.TestCase):
    """选角层：按角色性别挑音色，并拦住配错性别的卡。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-casting-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.config.save_settings(
            {
                "voiceLibrary": [
                    {"id": "zh_male_test_bigtts", "label": "男中低", "gender": "male", "ageBand": "middle", "default": True},
                    {"id": "zh_female_test_bigtts", "label": "女中", "gender": "female", "ageBand": "middle"},
                ]
            }
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_library_picks_voice_by_gender(self) -> None:
        episode = make_episode()
        episode["cast"] = [{"name": "甲", "characterId": "c1", "people": ["男性中年"]}]
        voice.save_card(self.config, "c1", {"name": "甲", "engine": "doubao-api"})
        line = voice.build_plan(episode, self.config)["lines"][0]
        self.assertEqual(line["characterGender"], "male")
        self.assertEqual(line["voiceId"], "zh_male_test_bigtts")
        self.assertFalse(line["voiceGenderConflict"])
        self.assertEqual(line["status"], "draft")

    def test_female_voice_is_auto_replaced_from_library(self) -> None:
        episode = make_episode()
        episode["cast"] = [{"name": "甲", "characterId": "c1", "people": ["男性中年"]}]
        voice.save_card(
            self.config,
            "c1",
            {"name": "甲", "engine": "doubao-api", "doubaoVoice": "zh_female_test_bigtts"},
        )
        plan = voice.build_plan(episode, self.config)
        line = plan["lines"][0]
        # 卡上写死女声、角色是男：音色库里有男声 → 计划阶段自动改配（卡不改）
        self.assertEqual(line["status"], "draft")
        self.assertTrue(line["voiceAutoFixed"])
        self.assertEqual(line["voiceId"], "zh_male_test_bigtts")
        self.assertFalse(line["voiceGenderConflict"])
        self.assertIn("自动改用音色库", line["voiceNote"])

    def test_female_voice_without_replacement_is_blocked(self) -> None:
        self.config.save_settings({"voiceLibrary": []})
        episode = make_episode()
        episode["cast"] = [{"name": "甲", "characterId": "c1", "people": ["男性中年"]}]
        voice.save_card(
            self.config,
            "c1",
            {"name": "甲", "engine": "doubao-api", "doubaoVoice": "zh_female_test_bigtts"},
        )
        plan = voice.build_plan(episode, self.config)
        line = plan["lines"][0]
        self.assertEqual(line["status"], "missing_voice")
        self.assertTrue(line["voiceGenderConflict"])
        self.assertIn("性别不符", line["error"])
        checks = voice.plan_checks({"voicePlan": plan})
        self.assertTrue(checks["blockers"])

    def test_uncast_speaker_without_gender_is_blocked(self) -> None:
        self.config.save_settings({"voiceEngine": "doubao-api"})
        episode = make_episode()
        episode["cast"] = []  # 旁白/南华老仙这类不在 cast 表里的说话人
        plan = voice.build_plan(episode, self.config)
        line = plan["lines"][0]
        self.assertEqual(line["status"], "missing_voice")
        self.assertIn("性别", line["error"])
        self.assertTrue(voice.plan_checks({"voicePlan": plan})["blockers"])

    def test_explicit_voice_without_gender_is_flagged(self) -> None:
        self.config.save_settings({"voiceEngine": "doubao-api"})
        episode = make_episode()
        episode["cast"] = [{"name": "甲", "characterId": "c1"}]  # 没有 people
        voice.save_card(
            self.config, "c1", {"name": "甲", "engine": "doubao-api", "doubaoVoice": "zh_male_test_bigtts"}
        )
        line = voice.build_plan(episode, self.config)["lines"][0]
        self.assertEqual(line["status"], "draft")
        self.assertTrue(line["voiceUncertain"])
        self.assertFalse(line["voiceGenderConflict"])

    def test_segments_flow_into_plan(self) -> None:
        episode = make_episode()
        episode["cast"] = [{"name": "甲", "characterId": "c1", "people": ["男性中年"]}]
        episode["scenes"][0]["dialogue"][0] = {
            "speaker": "甲",
            "line": "茶凉了。走吗？",
            "segments": [{"text": "茶凉了。", "rate": 0.9}, {"text": "走吗？", "rate": 1.15}],
        }
        voice.save_card(self.config, "c1", {"name": "甲", "engine": "fake"})
        plan = voice.build_plan(episode, self.config)
        line = plan["lines"][0]
        self.assertEqual(len(line["segments"]), 2)
        self.assertGreater(line["estimate"]["seconds"], 0)
        self.assertEqual(len(line["estimate"]["segments"]), 2)
        summary = voice.plan_summary({"voicePlan": plan})
        self.assertEqual(summary["paced"], 1)
        self.assertFalse(plan["locked"])
        # 改分段 → 计划签名变化（旧 take 应该变成「需重配」）
        stamp_before = line["stamp"]
        episode["scenes"][0]["dialogue"][0]["segments"] = [
            {"text": "茶凉了。走吗？", "rate": 0.95},
            {"text": "", "rate": 1.0},
        ]
        rebuilt = voice.build_plan(episode, self.config)
        self.assertNotEqual(rebuilt["lines"][0]["stamp"], stamp_before)


class VoiceLockTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-lock-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))
        voice.save_card(self.config, "c1", {"name": "甲", "engine": "fake"})

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_synthesize_requires_lock(self) -> None:
        import time

        episode = make_episode()
        episode["voicePlan"] = voice.build_plan(episode, self.config)
        self.service._save(episode)
        with self.assertRaises(ValueError):
            self.service.voice_synthesize("ep0001")
        locked = self.service.voice_lock("ep0001")
        self.assertTrue(locked["voicePlan"]["locked"])
        job = self.service.voice_synthesize("ep0001")
        self.assertEqual(job["status"], "running")
        # 等后台线程收尾，否则临时目录会在它写盘时被清掉（Windows 上会报目录非空）
        for _ in range(80):
            if self.service.voice_status("ep0001")["status"] != "running":
                break
            time.sleep(0.1)

    def test_performance_change_unlocks(self) -> None:
        episode = make_episode()
        episode["voicePlan"] = voice.build_plan(episode, self.config)
        self.service._save(episode)
        self.service.voice_lock("ep0001")
        self.service.voice_performance("ep0001", [{"id": "v001", "pauseBefore": 0.3}])
        stored = self.service._load("ep0001")
        self.assertFalse(stored["voicePlan"]["locked"])


class VoiceSplitTests(unittest.TestCase):
    """分段合成：每段单独出音，再按倍率变速拼接（确定性句内语速）。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-split-")
        self.config = Config(Path(self.tmp.name) / "vault")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_split_segments_concat(self) -> None:
        if not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg not installed")
        card = voice.default_card("c1", "甲", engine="fake")
        line = {
            "id": "v001",
            "text": "茶凉了。走吗？",
            "segments": [
                {"text": "茶凉了。", "rate": 0.9},
                {"text": "走吗？", "rate": 1.1},
            ],
            "emotion": {},
            "alpha": 0.6,
        }
        out = Path(self.tmp.name) / "split.wav"
        duration = voice.synthesize_split_segments(
            voice.FakeEngine(),
            line=line,
            card=card,
            config=self.config,
            out_path=out,
            direction="",
            rate_scale=1.0,
        )
        self.assertTrue(out.is_file())
        self.assertGreater(duration, 0.5)
        # 拼接成功后中间分段会被清掉，避免 audio/ 目录膨胀
        self.assertFalse((out.parent / "_segments" / "v001" / "split").exists())


class VoiceInferTests(unittest.TestCase):
    """不在 cast / 没有性别的角色：让文本模型推断，写回声音卡。"""

    class FakeClient:
        def __init__(self, payload):
            self.payload = payload
            self.calls = []

        def chat_json(self, messages, **kwargs):
            self.calls.append(messages)
            return self.payload

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-infer-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_infer_writes_gender_and_profile(self) -> None:
        episode = make_episode()
        episode["cast"] = []  # 说话人不在人物表
        self.service._save(episode)
        client = self.FakeClient(
            {
                "characters": [
                    {
                        "key": "甲",
                        "gender": "male",
                        "ageBand": "elder",
                        "archetype": "道门长者",
                        "pitch": "低",
                        "texture": "清癯略沙",
                        "energy": "气定神闲",
                        "accent": "文白夹杂",
                        "voiceHint": "语速慢，尾音收住",
                        "confidence": "high",
                        "reason": "台词文言",
                    }
                ]
            }
        )
        self.service._text_llm = lambda settings: (client, "fake-model", "fake")
        result = self.service.voice_infer("ep0001")
        self.assertEqual([row["name"] for row in result["inferred"]], ["甲"])
        card = voice.load_card(self.config, "甲", "甲")
        assert card is not None
        self.assertEqual(card["voiceGender"], "male")
        self.assertEqual(card["voiceAgeBand"], "elder")
        self.assertEqual(card["voiceType"], "道门长者")
        # 「道门长者」命中「仙风道骨」原型：AI 推断的泛值被升成窄音域/气声配方
        self.assertEqual(card["voicePreset"], "仙风道骨")
        self.assertTrue(card["voiceProfile"]["pitch"].startswith("中低"))
        self.assertAlmostEqual(card["voiceProfile"]["baseRate"], 0.88 * card["voiceVariant"]["rate"], places=3)
        self.assertTrue(card["voiceProfile"]["energy"].startswith("收着说，不疾不徐"))
        self.assertEqual(card["voiceInference"]["source"], "ai")
        self.assertEqual(card["voiceInference"]["model"], "fake-model")

    def test_voice_plan_auto_infers(self) -> None:
        episode = make_episode()
        episode["cast"] = []  # 说话人没有人物表信息
        self.service._save(episode)
        client = self.FakeClient(
            {"characters": [{"key": "甲", "gender": "male", "ageBand": "middle", "archetype": "路人", "confidence": "high"}]}
        )
        self.service._text_llm = lambda settings: (client, "fake-model", "fake")
        self.config.deepseek_api_key = lambda: ("test-key", "test")  # 让自动推断的前置检查通过
        result = self.service.voice_plan("ep0001")
        self.assertEqual([row["name"] for row in result.get("autoInferred") or []], ["甲"])
        card = voice.load_card(self.config, "甲", "甲")
        assert card is not None
        self.assertEqual(card["voiceGender"], "male")
        line = result["voicePlan"]["lines"][0]
        self.assertEqual(line["characterGender"], "male")

    def test_auto_casting_can_be_turned_off(self) -> None:
        self.config.save_settings({"autoVoiceCasting": False})
        episode = make_episode()
        episode["cast"] = []
        self.service._save(episode)
        client = self.FakeClient({"characters": []})
        self.service._text_llm = lambda settings: (client, "fake-model", "fake")
        self.config.deepseek_api_key = lambda: ("test-key", "test")
        result = self.service.voice_plan("ep0001")
        self.assertEqual(result.get("autoInferred") or [], [])
        self.assertEqual(client.calls, [])

    def test_infer_skips_complete_card(self) -> None:
        episode = make_episode()
        voice.save_card(
            self.config,
            "c1",
            {
                "name": "甲",
                "engine": "fake",
                "voiceGender": "female",
                "voiceAgeBand": "adult",
                "voiceType": "市井小贩",
                "voiceProfile": {"pitch": "中", "texture": "清亮", "energy": "外放", "accent": "口语"},
                "defaultEmotion": "热络",
            },
        )
        self.service._save(episode)
        client = self.FakeClient({"characters": []})
        self.service._text_llm = lambda settings: (client, "fake-model", "fake")
        result = self.service.voice_infer("ep0001")
        self.assertEqual(result["inferred"], [])
        self.assertEqual(client.calls, [])

    def test_infer_only_fills_missing_fields(self) -> None:
        episode = make_episode()
        voice.save_card(
            self.config,
            "c1",
            {
                "name": "甲",
                "engine": "fake",
                "voiceGender": "male",
                "voiceProfile": {"pitch": "低"},
            },
        )
        self.service._save(episode)
        client = self.FakeClient(
            {
                "characters": [
                    {
                        "key": "c1",
                        "gender": "female",  # 不应该覆盖已有的 male
                        "ageBand": "elder",
                        "archetype": "道门长者",
                        "pitch": "中高",  # 不应该覆盖已有的「低」
                        "texture": "清癯略沙",
                        "energy": "气定神闲",
                        "accent": "文白夹杂",
                        "voiceHint": "慢",
                        "defaultEmotion": "不骄不躁",
                        "confidence": "high",
                        "reason": "测试",
                    }
                ]
            }
        )
        self.service._text_llm = lambda settings: (client, "fake-model", "fake")
        result = self.service.voice_infer("ep0001")
        self.assertEqual(len(result["inferred"]), 1)
        card = voice.load_card(self.config, "c1", "甲")
        assert card is not None
        self.assertEqual(card["voiceGender"], "male")
        self.assertTrue(card["voiceProfile"]["pitch"].startswith("低"))  # 人工填过的音高不被原型冲掉
        self.assertTrue(card["voiceProfile"]["texture"].startswith("气声虚化，略带沙哑"))
        self.assertEqual(card["voiceAgeBand"], "elder")
        self.assertEqual(card["defaultEmotion"], "超脱，不骄不躁，慈悲中带告诫")
        self.assertEqual(card["voicePreset"], "仙风道骨")
        self.assertAlmostEqual(card["voiceProfile"]["baseRate"], 0.88 * card["voiceVariant"]["rate"], places=3)
        self.assertEqual(card["voiceInference"]["source"], "ai")
        self.assertIn("voiceProfile.texture", card["voiceInference"]["fields"])
        self.assertNotIn("voiceGender", card["voiceInference"]["fields"])


class VoiceDesignTests(unittest.TestCase):
    """提示词设计音色 → 存成 WAV → 当参考音频复用（不依赖官方 speaker ID）。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-design-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))
        voice.save_card(
            self.config,
            "c1",
            {
                "name": "甲",
                "engine": "doubao-api",
                "doubaoVoice": "zh_female_test_bigtts",
                "voiceGender": "male",
                "voiceAgeBand": "middle",
                "voiceType": "道门长者",
                "voiceProfile": {"pitch": "低", "texture": "清癯略沙", "energy": "气定神闲", "accent": "文白夹杂"},
                "defaultEmotion": "不骄不躁",
            },
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_design_writes_reference_asset(self) -> None:
        import darkroom.seed_audio as seed_audio

        class FakeSeed:
            def __init__(self, config):
                self.config = config

            def generate(self, *, text, out_path, ref_audio=None, voice_hint="", style_hint="", speech_rate=0):
                out_path.parent.mkdir(parents=True, exist_ok=True)
                with wave.open(str(out_path), "wb") as handle:
                    handle.setnchannels(1)
                    handle.setsampwidth(2)
                    handle.setframerate(24000)
                    handle.writeframes(b"\x00\x00" * 24000)
                return {"path": out_path}

        original = seed_audio.SeedAudioClient
        seed_audio.SeedAudioClient = FakeSeed
        self.service.voice_infer = lambda *args, **kwargs: {"inferred": []}
        try:
            episode = make_episode()
            episode["cast"] = [{"name": "甲", "characterId": "c1", "people": ["男性中年"]}]
            self.service._save(episode)
            result = self.service.voice_design("ep0001", "c1", sample_text="茶凉了。走吗？")
        finally:
            seed_audio.SeedAudioClient = original
        card = voice.load_card(self.config, "c1", "甲")
        assert card is not None
        self.assertIn("refs", card["refAudio"].replace("\\", "/"))
        self.assertIn("designs", card["refAudio"].replace("\\", "/"))
        self.assertEqual(card["doubaoVoice"], "")
        self.assertEqual(card["voiceDesign"]["previousSpeaker"], "zh_female_test_bigtts")
        self.assertGreater(card["voiceDesign"]["seconds"], 0)
        line = result["episode"]["voicePlan"]["lines"][0]
        self.assertEqual(line["status"], "draft")
        self.assertEqual(line["voiceSource"], "design")
        self.assertTrue(line["voiceRef"])

    def test_design_requires_hint(self) -> None:
        voice.save_card(self.config, "c2", {"name": "乙", "engine": "doubao-api"})
        self.service.voice_infer = lambda *args, **kwargs: {"inferred": []}
        episode = make_episode()
        episode["cast"] = [{"name": "甲", "characterId": "c1"}]
        self.service._save(episode)
        with self.assertRaises(ValueError):
            self.service.voice_design("ep0001", "c2")


class VoicePresetTests(unittest.TestCase):
    """音色卡库：15 张典型声线，可套用到任意角色卡。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-preset-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_library_has_core_fields(self) -> None:
        presets = voice.VOICE_PRESETS
        self.assertGreaterEqual(len(presets), 12)
        for key, preset in presets.items():
            self.assertTrue(preset.get("label"), key)
            self.assertTrue(preset.get("fields"), key)
            self.assertTrue(preset.get("designPrompt"), key)
            self.assertTrue(preset.get("styleHint"), key)
            self.assertLessEqual(len(preset["styleHint"]), 90, key)
            self.assertEqual(len(preset["keywords"]), len(set(preset["keywords"])), key)
        labels = [preset["label"] for preset in presets.values()]
        self.assertEqual(len(labels), len(set(labels)))

    def test_detect_respects_gender(self) -> None:
        self.assertEqual((voice.detect_voice_preset("公子", "文士", gender="male") or {}).get("label"), "书生文士")
        # 男声卡不会被套到女角色上
        self.assertIsNone(voice.detect_voice_preset("公子", "文士", gender="female"))

    def test_apply_preset_updates_card_and_pace(self) -> None:
        episode = make_episode()
        episode["cast"] = [{"name": "甲", "characterId": "c1", "people": ["男性中年"]}]
        self.service._save(episode)
        result = self.service.voice_apply_preset("ep0001", "c1", "emperor")
        card = voice.load_card(self.config, "c1", "甲")
        assert card is not None
        self.assertEqual(card["voicePreset"], "帝王威压")
        self.assertEqual(card["voiceType"], "帝王")
        self.assertTrue(card["voiceProfile"]["pitch"].startswith("低"))
        self.assertAlmostEqual(card["voiceProfile"]["baseRate"], 0.9 * card["voiceVariant"]["rate"], places=3)
        line = result["episode"]["voicePlan"]["lines"][0]
        self.assertAlmostEqual(line["pace"], card["voiceProfile"]["baseRate"], delta=0.02)
        self.assertTrue(result["applied"])

    def test_unknown_preset_is_rejected(self) -> None:
        episode = make_episode()
        self.service._save(episode)
        with self.assertRaises(ValueError):
            self.service.voice_apply_preset("ep0001", "c1", "nope")


    def test_cast_plan_tiers_and_pool(self) -> None:
        service = EpisodeService(self.config, Library(self.config))
        episode = make_episode()
        service._save(episode)
        service.voice_plan("ep0001")
        result = service.voice_cast_plan("ep0001")
        self.assertEqual(result["summary"]["total"], 1)
        row = result["rows"][0]
        self.assertEqual(row["tier"], "次要")
        self.assertIn(row["status"], {"pool-new", "pool", "unique"})
        card = voice.load_card(self.config, row["characterId"], row["name"])
        assert card is not None
        self.assertTrue(card.get("voiceVariant"))


class VoiceVariantPoolTests(unittest.TestCase):
    """原型之外的第二层：个体差异 + 群演音色池。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-variant-")
        self.config = Config(Path(self.tmp.name) / "vault")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_variant_is_stable_and_distinct(self) -> None:
        first = voice.voice_variant("c1")
        again = voice.voice_variant("c1")
        self.assertEqual(first, again)
        others = {tuple(sorted(voice.voice_variant(key).items())) for key in ("c2", "c3", "c4", "c5")}
        self.assertGreaterEqual(len(others), 2)

    def test_apply_variant_changes_card(self) -> None:
        card = voice.default_card("c1", "甲")
        card["voiceProfile"]["pitch"] = "中低"
        card["voiceProfile"]["texture"] = "清朗"
        card["voiceProfile"]["energy"] = "收着说"
        changed = voice.apply_voice_variant(card, voice.voice_variant("c1"))
        self.assertTrue(changed)
        self.assertEqual(card["voiceVariant"]["seed"], voice.voice_variant("c1")["seed"])
        self.assertEqual(card["voiceProfile"]["baseRate"], card["voiceVariant"]["rate"])

    def test_pool_reuse_is_capped(self) -> None:
        key = voice.pool_key("general", "male", "adult")
        asset = voice.register_pool_voice(self.config, key, "voices/refs/designs/x.wav", "c1", 8.0)
        self.assertEqual(asset["users"], ["c1"])
        second = voice.assign_pool_voice(self.config, key, "c2", 2)
        assert second is not None
        self.assertEqual(second["users"], ["c1", "c2"])
        self.assertIsNone(voice.assign_pool_voice(self.config, key, "c3", 2))
        # 已经分过的角色再来，还是同一把
        again = voice.assign_pool_voice(self.config, key, "c1", 2)
        assert again is not None
        self.assertTrue(again["reused"])
        self.assertEqual(again["wav"], "voices/refs/designs/x.wav")

    def test_design_registers_pool_asset(self) -> None:
        import darkroom.seed_audio as seed_audio

        class FakeSeed:
            calls = 0

            def __init__(self, config):
                self.config = config

            def generate(self, *, text, out_path, ref_audio=None, voice_hint="", style_hint="", speech_rate=0):
                FakeSeed.calls += 1
                out_path.parent.mkdir(parents=True, exist_ok=True)
                with wave.open(str(out_path), "wb") as handle:
                    handle.setnchannels(1)
                    handle.setsampwidth(2)
                    handle.setframerate(24000)
                    handle.writeframes(b"\x00\x00" * 24000)
                return {"path": out_path}

        original = seed_audio.SeedAudioClient
        seed_audio.SeedAudioClient = FakeSeed
        service = EpisodeService(self.config, Library(self.config))
        service.voice_infer = lambda *args, **kwargs: {"inferred": []}
        try:
            episode = make_episode()
            episode["cast"] = [{"name": "甲", "characterId": "c1", "people": ["男性中年"]}]
            service._save(episode)
            voice.save_card(
                self.config,
                "c1",
                {
                    "name": "甲",
                    "engine": "doubao-api",
                    "voiceGender": "male",
                    "voiceType": "武将",
                    "voiceProfile": {"pitch": "中低", "texture": "胸腔厚", "energy": "外放", "accent": "直白"},
                    "voicePreset": "武将猛将",
                    "voiceVariant": voice.voice_variant("c1"),
                },
            )
            result = service.voice_design("ep0001", "c1", sample_text="茶凉了。走吗？")
        finally:
            seed_audio.SeedAudioClient = original
        self.assertEqual(FakeSeed.calls, 1)
        pool = result["design"].get("pool") or {}
        self.assertTrue(pool.get("key"))
        self.assertFalse(result["design"]["shared"])
        card = voice.load_card(self.config, "c1", "甲")
        assert card is not None
        self.assertTrue(card.get("voiceVariant"))
        self.assertTrue(card.get("voicePool"))


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom import tone  # noqa: E402
from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import EpisodeService  # noqa: E402
from darkroom.store import Library  # noqa: E402


class TonePresetTests(unittest.TestCase):
    def test_normalize_known_keys_and_labels(self) -> None:
        self.assertEqual(tone.normalize_key("sweet"), "sweet")
        self.assertEqual(tone.normalize_key("甜宠"), "sweet")
        self.assertEqual(tone.normalize_key("甜宠轻喜"), "sweet")
        self.assertEqual(tone.normalize_key("权谋肃杀"), "intrigue")
        self.assertEqual(tone.normalize_key("权谋肃杀 · 第三集"), "intrigue")
        self.assertEqual(tone.normalize_key("nope"), "")

    def test_default_tone_has_bounded_band(self) -> None:
        value = tone.default_tone("intrigue")
        self.assertIsNotNone(value)
        assert value is not None
        self.assertEqual(value["label"], "权谋肃杀")
        for axis in tone.AXES:
            self.assertLessEqual(value["floor"][axis], value["home"][axis])
            self.assertGreaterEqual(value["ceiling"][axis], value["home"][axis])
            self.assertGreaterEqual(value["floor"][axis], 0.0)
            self.assertLessEqual(value["ceiling"][axis], 1.0)

    def test_custom_tone_keeps_home(self) -> None:
        value = tone.coerce_tone(
            {
                "key": "custom",
                "label": "自定义",
                "home": {"bright": 0.55, "energy": 0.4, "control": 0.5, "warmth": 0.6, "weight": 0.3, "stylization": 0.2},
            }
        )
        self.assertIsNotNone(value)
        assert value is not None
        self.assertEqual(value["home"]["bright"], 0.55)
        self.assertEqual(value["label"], "自定义")


class ToneMathTests(unittest.TestCase):
    def test_intrigue_relief_is_lightened_but_not_sweet(self) -> None:
        base = tone.default_tone("intrigue")
        assert base is not None
        scene = {"title": "庆功宴", "tone": {"function": "喘息"}}
        info = tone.scene_target(base, scene)
        assert info is not None
        target = info["target"]
        self.assertAlmostEqual(target["bright"], 0.43, places=2)
        self.assertAlmostEqual(target["energy"], 0.32, places=2)
        self.assertAlmostEqual(target["control"], 0.68, places=2)
        self.assertAlmostEqual(target["warmth"], 0.37, places=2)
        self.assertAlmostEqual(target["weight"], 0.63, places=2)
        self.assertAlmostEqual(target["stylization"], 0.27, places=2)

    def test_same_delta_on_sweet_home_is_much_lighter(self) -> None:
        base = tone.default_tone("sweet")
        assert base is not None
        info = tone.scene_target(base, {"tone": {"function": "喘息"}})
        assert info is not None
        target = info["target"]
        self.assertGreater(target["bright"], 0.9)
        self.assertGreater(target["warmth"], 0.95)
        self.assertLess(target["weight"], 0.1)

    def test_scene_cannot_escape_ceiling(self) -> None:
        base = tone.default_tone("intrigue")
        assert base is not None
        info = tone.scene_target(base, {"tone": {"delta": {"bright": 0.9, "weight": -0.9}}})
        assert info is not None
        self.assertLessEqual(info["target"]["bright"], base["ceiling"]["bright"])
        self.assertGreaterEqual(info["target"]["weight"], base["floor"]["weight"])

    def test_explicit_delta_wins_over_function(self) -> None:
        base = tone.default_tone("intrigue")
        assert base is not None
        info = tone.scene_target(
            base,
            {"tone": {"function": "喘息", "delta": {"bright": -0.05}}},
        )
        assert info is not None
        self.assertAlmostEqual(info["delta"]["bright"], -0.05, places=2)
        # A partial delta must leave the other axes at zero, not clamp them to
        # the negative excursion floor.
        self.assertAlmostEqual(info["delta"]["energy"], 0.0, places=2)
        self.assertAlmostEqual(info["delta"]["weight"], 0.0, places=2)


class ToneRenderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tone = tone.default_tone("intrigue")
        self.scene = {"title": "庆功宴", "tone": {"function": "喘息"}}

    def test_blocks_are_empty_without_tone(self) -> None:
        self.assertEqual(tone.season_block(None), "")
        self.assertEqual(tone.scene_block(None, self.scene), "")
        self.assertEqual(tone.keyframe_block(None, self.scene), "")
        self.assertEqual(tone.dialogue_clause(None, self.scene), "")
        self.assertEqual(tone.negative_for(None), "")

    def test_season_block_mentions_home_never_and_voice(self) -> None:
        text = tone.season_block(self.tone)
        self.assertIn("权谋肃杀", text)
        self.assertIn("绝不允许", text)
        self.assertIn("配音", text)

    def test_scene_block_has_ceiling_and_translation(self) -> None:
        text = tone.scene_block(self.tone, self.scene)
        self.assertIn("喘息", text)
        self.assertIn("上限", text)
        self.assertIn("翻译", text)

    def test_scene_block_renders_hinge_and_residual(self) -> None:
        scene = {
            "title": "庆功",
            "tone": {
                "function": "喘息",
                "hinge": "他把刀收回鞘，坐下倒茶",
                "residual": "笑过之后看了一眼门口",
                "invariants": ["固定机位", "色温不变"],
            },
        }
        text = tone.scene_block(self.tone, scene)
        self.assertIn("转折动作", text)
        self.assertIn("回岸残留", text)
        self.assertIn("固定机位", text)

    def test_keyframe_block_mentions_color_and_expression(self) -> None:
        text = tone.keyframe_block(self.tone, self.scene)
        self.assertIn("色温", text)
        self.assertIn("表情", text)

    def test_delivery_keeps_existing_and_fills_empty(self) -> None:
        existing = tone.delivery_for(self.tone, self.scene, {"line": "好", "delivery": "低声、停顿"})
        self.assertEqual(existing, "低声、停顿")
        filled = tone.delivery_for(self.tone, self.scene, {"line": "真的吗？"})
        self.assertTrue(filled)
        self.assertIn("尾音上挑", filled)
        self.assertNotIn("开心", filled)
        self.assertNotIn("悲伤", filled)


class ToneVoiceTests(unittest.TestCase):
    def test_voice_vector_is_bounded(self) -> None:
        base = tone.default_tone("tragic")
        assert base is not None
        values = tone.voice_vector(base)
        self.assertEqual(len(values), 8)
        for value in values:
            self.assertGreaterEqual(value, 0.0)
            self.assertLessEqual(value, 1.0)
        self.assertLessEqual(sum(values), 1.5 + 1e-6)

    def test_sweet_is_happier_than_tragic(self) -> None:
        sweet = tone.voice_named(tone.default_tone("sweet"))
        tragic = tone.voice_named(tone.default_tone("tragic"))
        self.assertGreater(sweet["happy"], tragic["happy"])
        self.assertGreater(tragic["sad"], sweet["sad"])

    def test_voice_params_are_reasonable(self) -> None:
        base = tone.default_tone("shonen")
        assert base is not None
        params = tone.voice_params(base)
        self.assertGreater(params["rate"], 0.8)
        self.assertLess(params["rate"], 1.2)
        self.assertGreater(params["durationFactor"], 0.8)
        self.assertLess(params["durationFactor"], 1.2)


class ToneEpisodeTests(unittest.TestCase):
    def test_tone_for_episode_reads_settings(self) -> None:
        episode = {"settings": {"toneKey": "sweet"}}
        value = tone.tone_for_episode(episode)
        self.assertIsNotNone(value)
        assert value is not None
        self.assertEqual(value["key"], "sweet")
        self.assertIsNone(tone.tone_for_episode({"settings": {}}))

    def test_budget_flags_big_jump(self) -> None:
        episode = {
            "tone": tone.default_tone("intrigue"),
            "scenes": [
                {"id": "s1", "title": "收束", "selected": True, "tone": {"function": "收束"}},
                {"id": "s2", "title": "爆发", "selected": True, "tone": {"function": "爆发"}},
            ],
        }
        warnings = tone.budget_check(episode)
        self.assertTrue(any("跳变" in item for item in warnings))

    def test_curve_contains_selected_scenes(self) -> None:
        episode = {
            "tone": tone.default_tone("healing"),
            "scenes": [
                {"id": "s1", "title": "开场", "selected": True},
                {"id": "s2", "title": "丢弃", "selected": False},
            ],
        }
        rows = tone.curve(episode)
        self.assertEqual([row["id"] for row in rows], ["s1"])


class TonePipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-tone-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.library = Library(self.config)
        self.service = EpisodeService(self.config, self.library)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    @staticmethod
    def _plan() -> dict:
        return {
            "episodeTitle": "雪夜",
            "summary": "两人在雪夜对坐。",
            "characters": [
                {
                    "name": "甲",
                    "people": ["青年"],
                    "face": "清瘦",
                    "hair": "黑发",
                    "body": "身高 180cm",
                    "outfit": "深色长衫",
                    "personality": "寡言",
                    "evidence": [1],
                }
            ],
            "beats": [
                {
                    "title": "对坐",
                    "summary": "两人对坐，茶凉了。",
                    "intent": "权力关系松动",
                    "dialogue": [{"speaker": "甲", "line": "茶凉了。", "delivery": ""}],
                    "characters": ["甲"],
                    "sentenceStart": 1,
                    "sentenceEnd": 2,
                    "setting": "书房·夜",
                    "estimatedShots": 1,
                    "targetDuration": 5,
                    "productionMode": "standard",
                    "modeTags": [],
                }
            ],
        }

    def _analyze(self) -> dict:
        class FakeChat:
            def chat_json(self, messages, **kwargs):
                return json.loads(json.dumps(self_plan, ensure_ascii=False))

        self_plan = self._plan()
        self.service._text_llm = lambda settings: (FakeChat(), "test-text", "deepseek")
        chapter = "雪落在窗外。两人对坐，茶凉了也没人添。甲说：“茶凉了。”" * 4
        return self.service.analyze(title="雪夜", chapter=chapter, target_seconds=30, tone_key="intrigue")

    def test_analyze_stores_tone_and_prompts_use_it(self) -> None:
        episode = self._analyze()
        self.assertEqual(episode["settings"]["toneKey"], "intrigue")
        self.assertEqual(episode["tone"]["key"], "intrigue")
        scene = {
            "id": "s1",
            "title": "庆功",
            "prompt": "两人坐下，给自己倒茶。",
            "videoPrompt": "中景，两人对坐，甲给自己倒茶。",
            "entryState": "两人坐着，茶壶在桌上。",
            "performance": "肩线放下，动作只做一半。",
            "duration": 5,
            "characters": [],
            "dialogue": [{"speaker": "甲", "line": "辛苦了。", "delivery": ""}],
            "tone": {"function": "喘息"},
        }
        prompt = self.service._scene_prompt(episode, scene, [])
        self.assertIn("本场基调", prompt)
        self.assertIn("权谋肃杀", prompt)
        self.assertIn("句尾", prompt)
        keyframe = self.service._keyframe_prompt(episode, scene, [])
        self.assertIn("关键帧基调", keyframe)

    def test_update_changes_home_and_scene_delta(self) -> None:
        episode = self._analyze()
        episode_id = episode["id"]
        raw = self.service._load(episode_id)
        raw["scenes"] = [
            {"id": "s1", "title": "庆功", "selected": True, "duration": 5, "characters": [], "dialogue": []}
        ]
        self.service._save(raw)
        updated = self.service.update(episode_id, {"toneKey": "sweet"})
        self.assertEqual(updated["tone"]["key"], "sweet")
        updated = self.service.update(
            episode_id,
            {"scenes": [{"id": "s1", "tone": {"function": "喘息", "scale": 1.2}}]},
        )
        scene = updated["scenes"][0]
        self.assertEqual(scene["tone"]["function"], "喘息")
        self.assertAlmostEqual(scene["tone"]["scale"], 1.2, places=2)

    def test_update_clears_tone(self) -> None:
        episode = self._analyze()
        updated = self.service.update(episode["id"], {"toneKey": ""})
        self.assertNotIn("tone", updated)
        self.assertEqual(updated["settings"]["toneKey"], "")

    def test_compose_with_local_music_keeps_dialogue_audible(self) -> None:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("ffmpeg not installed")
        episode = self._analyze()
        episode_id = episode["id"]
        media = self.service._media_dir(episode_id)
        media.mkdir(parents=True, exist_ok=True)
        for name, frequency in (("s1.mp4", 440), ("s2.mp4", 660)):
            subprocess.run(
                [
                    ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "color=c=0x303e3f:s=320x240:r=24:d=0.6",
                    "-f", "lavfi", "-i", f"sine=frequency={frequency}:sample_rate=48000:duration=0.6",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                    str(media / name),
                ],
                check=True,
                timeout=30,
            )
        music_dir = self.config.vault_dir / "music"
        music_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "sine=frequency=220:duration=3",
                "-c:a", "pcm_s16le", str(music_dir / "bgm.wav"),
            ],
            check=True,
            timeout=30,
        )
        raw = self.service._load(episode_id)
        raw["scenes"] = [
            {
                "id": "s1", "title": "一", "selected": True, "status": "succeeded",
                "videoFile": "s1.mp4", "duration": 0.6, "characters": [], "dialogue": [],
            },
            {
                "id": "s2", "title": "二", "selected": True, "status": "succeeded",
                "videoFile": "s2.mp4", "duration": 0.6, "characters": [], "dialogue": [],
            },
        ]
        raw["musicFile"] = "music/bgm.wav"
        raw["musicGainDb"] = -18
        raw["musicDucking"] = True
        self.service._save(raw)
        result = self.service.compose(episode_id, subtitles=False)
        final = self.service._media_dir(episode_id) / "final.mp4"
        self.assertTrue(final.is_file())
        self.assertEqual(result["status"], "composed")
        self.assertTrue(result["finalHasAudio"])
        ffprobe = shutil.which("ffprobe")
        if ffprobe:
            probe = subprocess.run(
                [ffprobe, "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(final)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertIn("audio", probe.stdout)


if __name__ == "__main__":
    unittest.main()

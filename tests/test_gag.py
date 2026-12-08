"""喜剧变形层：梗识别、提示词片段、画风接线。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from darkroom import gag
from darkroom.config import Config
from darkroom.pipeline import EpisodeService
from darkroom.store import Character, Library
from darkroom.styles import (
    STYLE_PRESETS,
    infer_style_key,
    normalize_style_key,
    style_negative,
    style_visual,
)


class GagMoveTest(unittest.TestCase):
    def test_detects_moves_in_stable_order(self):
        scene = {"prompt": "张三被点名，头啪地变成正方体，眼睛翻成白眼。"}
        self.assertEqual(gag.moves_in(scene), ["cube_head", "white_eyes"])

    def test_explicit_gag_field_wins_over_free_text(self):
        scene = {"gag": "缩小", "prompt": "两个人在会议室里吵架"}
        self.assertEqual(gag.moves_in(scene), ["shrink"])
        scene = {"gag": ["shrink", "汗滴"], "prompt": ""}
        self.assertEqual(gag.moves_in(scene), ["shrink", "symbol"])

    def test_non_comedy_style_adds_nothing(self):
        scene = {"prompt": "李四缩小成巴掌大，落在桌面上。"}
        self.assertEqual(gag.image_lines(scene, "semi"), [])
        self.assertEqual(gag.video_lines(scene, "semi"), [])
        self.assertEqual(gag.negative_extra(scene, "semi"), "")

    def test_comedy_style_builds_image_and_video_lines(self):
        scene = {"prompt": "李四说着说着缩小成巴掌大。", "duration": 5}
        image = gag.image_lines(scene, "gag3d")
        video = gag.video_lines(scene, "gag3d", seconds=5)
        self.assertTrue(image and video)
        self.assertIn("笑点本身", image[0])
        self.assertIn("15 厘米", image[0])
        self.assertIn("5 秒", video[0])
        self.assertIn("0.3–0.5 秒", video[0])

    def test_two_moves_split_the_shot_in_two_halves(self):
        scene = {"prompt": "王五缩成一小团，又猛地涨大顶到天花板。"}
        video = gag.video_lines(scene, "gag3d", seconds=8)
        self.assertIn("前半段", video[0])
        self.assertIn("后半段", video[0])

    def test_five_second_shot_keeps_only_one_move(self):
        scene = {"prompt": "王五缩成一小团，又猛地涨大顶到天花板。"}
        video = gag.video_lines(scene, "gag3d", seconds=5)
        self.assertNotIn("后半段", video[0])

    def test_negative_merge_dedupes(self):
        merged = gag.merge_negative("Q 版，水印", "水印，换脸")
        self.assertEqual(merged, "Q 版，水印，换脸")

    def test_normalize_gag_keeps_known_moves_only(self):
        self.assertEqual(gag.normalize_gag("缩小，方块头"), "shrink,cube_head")
        self.assertEqual(gag.normalize_gag(["white_eyes", "不存在的梗"]), "white_eyes")
        self.assertEqual(gag.normalize_gag(""), "")

    def test_ability_marker_on_character_card(self):
        character = Character(id="c1", seq=1, name="板砖", tags=["能力:随地大小变"])
        self.assertTrue(gag.has_size_morph(character))
        self.assertIn("随地大小变", gag.ability_line("板砖", character))
        plain = Character(id="c2", seq=2, name="顾青")
        self.assertFalse(gag.has_size_morph(plain))
        self.assertEqual(gag.ability_line("顾青", plain), "")

    def test_summarize_reports_move_labels(self):
        self.assertEqual(gag.summarize("他把自己压扁成一张纸"), ["压扁"])

    def test_catalog_moves_are_detected(self):
        self.assertEqual(gag.moves_in({"prompt": "她眼睛变成蚊香圈"}), ["spiral_eyes"])
        self.assertEqual(gag.moves_in({"prompt": "眼里全是星星眼"}), ["money_eyes"])
        self.assertEqual(gag.moves_in({"prompt": "她哇地大哭起来"}), ["tears"])
        self.assertEqual(gag.moves_in({"prompt": "头被一张表情包盖住"}), ["paper_face"])

    def test_check_expression_reads_device_and_emotion(self):
        reply = {"emotion": "无语", "devices": ["白眼"], "confidence": 0.9, "evidence": "纯白圆洞"}
        verdict = gag.check_expression(["white_eyes"], reply)
        self.assertTrue(verdict["ok"], verdict)
        self.assertEqual(verdict["expectedDevices"], ["白眼"])
        self.assertEqual(verdict["expectedEmotions"], ["无语", "呆滞", "平静", "惊讶"])

    def test_check_expression_flags_wrong_device_and_low_confidence(self):
        reply = {"emotion": "开心", "devices": ["Q版二头身"], "confidence": 0.4}
        verdict = gag.check_expression(["white_eyes"], reply)
        self.assertFalse(verdict["ok"])
        self.assertTrue(any("白眼" in problem for problem in verdict["problems"]))
        self.assertTrue(any("置信度" in problem for problem in verdict["problems"]))

    def test_size_moves_have_no_device_expectation(self):
        self.assertEqual(gag.expected_devices(["shrink", "grow"]), [])
        verdict = gag.check_expression(["shrink"], {"emotion": "惊讶", "devices": ["无"], "confidence": 0.9})
        self.assertTrue(verdict["ok"], verdict)

    def test_title_only_trigger_can_be_ignored(self):
        scene = {"title": "全员无语", "prompt": "两个人对视"}
        self.assertIn("symbol", gag.moves_in(scene))
        self.assertEqual(gag.moves_in(scene, include_title=False), [])

    def test_white_eyes_keeps_the_face(self):
        text = gag.GAG_MOVES["white_eyes"]["image"]
        self.assertIn("只替换眼球", text)
        self.assertIn("脸型、发型、皮肤、服装、光照和身体姿势全部保持", text)


class GagPipelineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-gag-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.library = Library(self.config)
        self.episodes = EpisodeService(self.config, self.library)

    def tearDown(self):
        self.tmp.cleanup()

    def test_scene_patch_accepts_gag_field(self):
        episode = {
            "id": "ep9001",
            "title": "会议室",
            "settings": {"styleKey": "gag3d", "gagEnabled": True},
            "cast": [],
            "beats": [],
            "scenes": [
                {"id": "s1", "prompt": "李四念报告。", "duration": 8, "characters": []},
            ],
        }
        self.episodes._save(episode)
        self.episodes.update("ep9001", {"scenes": [{"id": "s1", "gag": "缩小，方块头"}]})
        stored = self.episodes.get("ep9001")
        scene = stored["scenes"][0]
        self.assertEqual(scene["gag"], "shrink,cube_head")
        prompt = self.episodes._scene_prompt(stored, scene, [], lean=False)
        self.assertIn("喜剧变形", prompt)
        self.assertIn("前半段", prompt)

    def test_style_preset_is_registered(self):
        self.assertIn("gag3d", STYLE_PRESETS)
        self.assertIn("喜剧", STYLE_PRESETS["gag3d"]["label"])
        self.assertIn("三渲二", style_visual("gag3d"))
        # 2026-12-03（rev 8）：画风段不再自带「允许叠 2D 卡通符号」。
        # 那层符号是 gag 能力的分内事——关着梗的剧不该被要求画方块头。
        self.assertNotIn("2D", style_visual("gag3d"))
        self.assertIn("2D", gag.performance_clause())
        self.assertEqual(normalize_style_key("3D 国漫喜剧"), "gag3d")
        self.assertEqual(infer_style_key("沙雕 3D 国漫喜剧，方块头"), "gag3d")
        # 喜剧档不能把「Q 版」写进负向，否则笑点被自己的反向词掐死
        self.assertNotIn("Q 版", style_negative("gag3d"))

    def test_scene_prompt_switches_to_comedy_clause(self):
        episode = {"id": "ep9001", "settings": {"styleKey": "gag3d", "gagEnabled": True}, "cast": []}
        scene = {
            "id": "s1",
            "prompt": "李四说着说着缩小成巴掌大，落在桌面上。",
            "dialogue": [],
            "duration": 5,
        }
        prompt = self.episodes._scene_prompt(episode, scene, [], lean=False)
        self.assertIn("喜剧变形", prompt)
        self.assertIn("巴掌大小", prompt)
        self.assertNotIn("整场表演收着演", prompt)
        self.assertIn("换脸", prompt)

    def test_keyframe_prompt_draws_the_punchline(self):
        episode = {"id": "ep9002", "ratio": "16:9", "settings": {"styleKey": "gag3d", "gagEnabled": True}, "cast": []}
        scene = {
            "id": "s1",
            "setting": "内景·会议室",
            "videoPrompt": "中景，李四的头啪地变成标准正方体。",
            "characters": [],
        }
        prompt = self.episodes._keyframe_prompt(episode, scene, [])
        self.assertIn("笑点本身", prompt)
        self.assertIn("标准正方体", prompt)
        self.assertIn("纯白", prompt)

    def test_non_comedy_episode_keeps_restrained_performance(self):
        episode = {"id": "ep9003", "settings": {"styleKey": "semi"}, "cast": []}
        scene = {"id": "s1", "prompt": "李四站在窗边。", "dialogue": [], "duration": 5}
        prompt = self.episodes._scene_prompt(episode, scene, [], lean=False)
        self.assertNotIn("喜剧变形", prompt)

    def test_capability_is_off_by_default_even_with_gag3d(self):
        """软开关：画风只是画风，没开能力就不许注入梗。"""
        episode = {"id": "ep9004", "ratio": "16:9", "settings": {"styleKey": "gag3d"}, "cast": []}
        scene = {"id": "s1", "duration": 5, "prompt": "她被点名，眼睛翻成白眼。", "dialogue": [], "characters": []}
        self.assertFalse(gag.gag_enabled(episode))
        prompt = self.episodes._scene_prompt(episode, scene, [], lean=False)
        self.assertNotIn("喜剧变形", prompt)
        keyframe = self.episodes._keyframe_prompt(episode, scene, [])
        self.assertNotIn("笑点本身", keyframe)
        self.assertNotIn("喜剧演出", keyframe)

    def test_switch_can_be_turned_on_later(self):
        episode = {
            "id": "ep9005",
            "title": "喜剧集",
            "settings": {"styleKey": "gag3d"},
            "cast": [],
            "beats": [],
            "scenes": [{"id": "s1", "prompt": "她翻白眼", "duration": 5, "characters": []}],
        }
        self.episodes._save(episode)
        self.episodes.update("ep9005", {"gagEnabled": True})
        stored = self.episodes.get("ep9005")
        self.assertTrue(gag.gag_enabled(stored))
        prompt = self.episodes._scene_prompt(stored, stored["scenes"][0], [], lean=False)
        self.assertIn("喜剧变形", prompt)

    def test_switch_accepts_alias_and_strings(self):
        self.assertTrue(gag.gag_enabled({"settings": {"gag": "true"}}))
        self.assertTrue(gag.gag_enabled({"settings": {"comedy": 1}}))
        self.assertFalse(gag.gag_enabled({"settings": {"gagEnabled": "off"}}))
        self.assertFalse(gag.gag_enabled({}))


if __name__ == "__main__":
    unittest.main()


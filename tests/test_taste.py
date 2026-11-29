"""口味记忆：人工参与 → 可解释的偏好 → 注回提示词。

这一层的意义：流水线自己跑完（生成/打分/选片），人只负责偶尔点一下、
改一句；这些动作要能改变下一轮的提示词，否则「参与」就等于白干。
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from darkroom import pipeline as pipeline_module
from darkroom.config import Config
from darkroom.pipeline import EpisodeService
from darkroom.store import Character, Library
from darkroom.taste import (
    TasteStore,
    classify_clause,
    diff_clauses,
    extract_clauses,
)


class TasteUnitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-taste-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.taste = TasteStore(self.config)

    def tearDown(self):
        self.tmp.cleanup()

    def test_classify_splits_positive_and_negative(self):
        self.assertEqual(classify_clause("眼睛大而有神"), ("term", "眼睛大而有神"))
        self.assertEqual(classify_clause("不要高饱和"), ("ban", "高饱和"))
        self.assertEqual(classify_clause("禁止塑料皮肤"), ("ban", "塑料皮肤"))
        # 太长、太泛、带数字的都不收
        self.assertEqual(classify_clause("镜头从窗外缓缓推近到少年的侧脸然后再拉开"), ("", ""))
        self.assertEqual(classify_clause("画面"), ("", ""))
        self.assertEqual(classify_clause("36K"), ("", ""))

    def test_diff_clauses_finds_what_human_added_and_removed(self):
        added, removed = diff_clauses("电影感，暖光，低对比", "电影感，暖光，眼睛大而有神")
        self.assertIn("眼睛大而有神", added)
        self.assertIn("低对比", removed)

    def test_hint_needs_two_records(self):
        self.taste.record_terms(added=["眼睛大而有神"])
        self.assertEqual(self.taste.prompt_hint(), "")
        self.taste.record_terms(added=["眼睛大而有神"])
        self.assertEqual(self.taste.prompt_hint(), "眼睛大而有神")

    def test_removed_terms_cancel_out(self):
        self.taste.record_terms(added=["高饱和"])
        self.taste.record_terms(removed=["高饱和"])
        row = self.taste.load()["terms"].get("高饱和") or {}
        self.assertEqual(int(row.get("count") or 0), 0)

    def test_bans_go_to_negative_hint_and_cancel(self):
        self.taste.record_terms(removed=["不要塑料皮肤"])
        self.taste.record_terms(removed=["不要塑料皮肤"])
        self.assertEqual(self.taste.negative_hint(), "")

    def test_style_bias_prefers_most_used_style(self):
        self.taste.record_style("semi")
        self.taste.record_style("semi")
        self.taste.record_style("cel")
        self.assertEqual(self.taste.style_bias(), "semi")
        self.assertTrue(any(item["styleKey"] == "semi" for item in self.taste.summary()["styles"]))

    def test_pick_stats_expose_agreement(self):
        self.taste.record_pick(source="auto")
        self.taste.record_pick(source="human")
        self.taste.record_pick(source="human", override=True)
        summary = self.taste.summary()
        self.assertEqual(summary["picks"]["auto"], 1)
        self.assertEqual(summary["picks"]["human"], 2)
        self.assertEqual(summary["picks"]["override"], 1)
        self.assertEqual(summary["agreementRate"], 0.5)

    def test_feedback_like_bumps_style_and_counter(self):
        self.taste.record_feedback("like", style_key="semi")
        self.assertEqual(self.taste.style_bias(), "semi")
        self.assertEqual(self.taste.summary()["feedback"]["like"], 1)

    def test_feedback_dislike_reason_needs_two_hits(self):
        self.taste.record_feedback("dislike", reasons=["塑料感"])
        self.assertEqual(self.taste.negative_hint(), "")
        self.taste.record_feedback("dislike", reasons=["塑料感"])
        self.assertEqual(self.taste.negative_hint(), "塑料感")
        self.assertEqual(self.taste.summary()["feedback"]["dislike"], 2)

    def test_clear_resets_everything(self):
        self.taste.record_style("semi")
        self.taste.clear()
        self.assertEqual(self.taste.style_bias(), "")
        self.assertEqual(self.taste.load()["events"], 0)


class TastePromptTest(unittest.TestCase):
    """偏好必须真的进到提示词里，否则只是日志。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-taste-prompt-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.library = Library(self.config)
        self.taste = TasteStore(self.config)
        self.episodes = EpisodeService(self.config, self.library, taste=self.taste)

    def tearDown(self):
        self.tmp.cleanup()

    def test_character_prompt_carries_taste(self):
        self.taste.record_terms(added=["眼睛大而有神", "发丝极细"])
        self.taste.record_terms(added=["眼睛大而有神", "发丝极细"])
        self.taste.record_terms(added=["不要油光", "不要塑料皮肤"])
        character = Character(id="c1", seq=1, name="星瑕", appearance="十八岁少年", style_key="semi")
        prompt = self.episodes._character_image_prompt(character, "semi")
        self.assertIn("习惯偏好", prompt)
        self.assertIn("眼睛大而有神", prompt)
        self.assertIn("油光", prompt.split("反向约束")[-1])

    def test_scene_prompt_carries_taste(self):
        self.taste.record_terms(added=["暖光", "散景"])
        self.taste.record_terms(added=["暖光", "散景"])
        prompt = self.episodes._scene_asset_prompt(body="魔女学院走廊", style_key="semi")
        self.assertIn("习惯偏好", prompt)
        self.assertIn("暖光", prompt)
        self.assertIn("散景", prompt)

    def test_no_taste_no_noise(self):
        character = Character(id="c1", seq=1, name="星瑕", appearance="十八岁少年", style_key="semi")
        prompt = self.episodes._character_image_prompt(character, "semi")
        self.assertNotIn("习惯偏好", prompt)


class AutoRetryTest(unittest.TestCase):
    """人不再审批之后，被判掉的一镜必须自己再出一轮。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-retry-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.library = Library(self.config)
        self.episodes = EpisodeService(self.config, self.library)

    def tearDown(self):
        self.tmp.cleanup()

    def _episode(self):
        scene = {"id": "s1", "keyframePrompt": "单帧关键画面，单张图。", "keyframeCandidates": []}
        return {"id": "ep0001", "ratio": "16:9", "settings": {"styleKey": "semi"}, "cast": [], "scenes": [scene]}

    def test_corrective_note_carries_problems(self):
        note, problems = self.episodes._corrective_note(
            {"blocked": [{"problems": ["星瑕 没有出现在画面里", "多了一个人"]}]}
        )
        self.assertIn("本镜修正", note)
        self.assertIn("没有出现在画面里", note)
        self.assertEqual(problems, ["星瑕 没有出现在画面里", "多了一个人"])
        self.assertEqual(self.episodes._corrective_note({}), ("", []))

    def test_retry_round_regenerates_and_records(self):
        episode = self._episode()
        scene = episode["scenes"][0]
        blocked = {"blocked": [{"problems": ["多了一个人"]}]}
        fake = mock.Mock(return_value={"images": [{"id": "i9001"}]})
        with mock.patch.object(pipeline_module.ImageGenerationService, "generate", fake):
            generated = self.episodes._retry_keyframe_round(
                episode, scene, ["#f2e6d8"], blocked, round_index=1, count=2
            )
        self.assertEqual(generated, 2)
        self.assertEqual(fake.call_count, 2)
        self.assertEqual(len(scene["keyframeCandidates"]), 2)
        self.assertEqual(scene["keyframeRetry"]["round"], 1)
        self.assertIn("多了一个人", scene["keyframeRetry"]["problems"])
        prompt = fake.call_args.kwargs["prompt"]
        self.assertIn("本镜修正", prompt)
        self.assertIn("多了一个人", prompt)
        self.assertEqual(fake.call_args.kwargs["reference_image_ids"], [])

    def test_retry_switches_off_by_setting(self):
        from darkroom.config import DEFAULT_SETTINGS

        self.assertIn("auto_retry_keyframe", DEFAULT_SETTINGS)
        self.assertEqual(int(DEFAULT_SETTINGS["auto_retry_rounds"]), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)

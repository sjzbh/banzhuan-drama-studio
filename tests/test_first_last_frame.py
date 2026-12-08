# -*- coding: utf-8 -*-
"""首帧 / 尾帧必须分开：提示词按起幅 vs 落幅生成。

Run:  python -m unittest discover -s tests -p 'test_first_last_frame.py' -v
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from darkroom.config import Config
from darkroom.pipeline import EpisodeService
from darkroom.store import Library

SCENE = {
    "id": "s1",
    "index": 1,
    "title": "烈日集市俯冲落摊",
    "shotSize": "大远景转中景",
    "camera": "航拍大远景缓慢俯冲下降，穿过遮阳布与粉尘，末段前推落幅到摊前中景",
    "characters": ["莉娜", "面包商贩"],
    "setting": "烈日·奥斯尔洛集市·外景，木板面包摊与拥挤人群",
    "action": "商贩右手掌压住黑面包，莉娜在摊前左侧站定",
    "entryState": "正午烈日下的集市主街高空俯瞰，成排布棚与人流铺满画面；画面尚未落到摊前",
    "exitState": "落幅到木板面包摊中景：商贩在摊后正中，右手掌压着面包；莉娜在画面左前景半侧身，帽檐压低",
    "prompt": "正午烈日的集市，镜头从航拍俯冲下降，布角擦过镜头，落幅到摊前中景。",
}

EPISODE = {
    "id": "ep0001",
    "title": "集市",
    "ratio": "16:9",
    "visualStyle": "3D 国漫",
    "cast": [
        {"name": "莉娜", "characterId": "", "outfit": "黑色磨损连衣裙", "hair": "黑发", "appearance": "淡金色眼睛，右眼下泪痣"},
        {"name": "面包商贩", "characterId": "", "outfit": "粗布围裙", "appearance": "中年男人"},
    ],
    "scenes": [dict(SCENE)],
    "settings": {},
    "seasonContext": {},
}


class FirstLastFrameTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-frames-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))

    def tearDown(self):
        self.tmp.cleanup()

    def test_frame_plan_uses_start_for_first_and_end_for_last(self):
        first = self.service._frame_plan(SCENE, "first")
        last = self.service._frame_plan(SCENE, "last")
        self.assertEqual(first["scale"], "wide")
        self.assertEqual(last["scale"], "medium")
        self.assertIn("高空俯瞰", first["state"])
        self.assertIn("落幅到木板面包摊", last["state"])
        # 起幅写着「尚未落到摊前」：首帧不该把人物放大成特写
        self.assertFalse(first["castInFrame"])
        self.assertTrue(last["castInFrame"])

    def test_prompts_differ_and_name_the_frame(self):
        first = self.service._keyframe_prompt(EPISODE, SCENE, [], role="first")
        last = self.service._keyframe_prompt(EPISODE, SCENE, [], role="last")
        self.assertNotEqual(first, last)
        self.assertIn("第一帧", first)
        self.assertIn("高空俯瞰", first)
        self.assertIn("航拍", first)
        self.assertIn("最后一帧", last)
        self.assertIn("落幅到木板面包摊", last)
        # 起幅是航拍：明确要求「只给空间，不把绑定角色放大成特写」
        self.assertIn("起幅是大远景/航拍", first)
        self.assertNotIn("起幅是大远景/航拍", last)

    def test_last_frame_prompt_does_not_ask_for_first_frame(self):
        last = self.service._keyframe_prompt(EPISODE, SCENE, [], role="last")
        self.assertNotIn("只画这一镜的**第一帧**", last)
        self.assertIn("动作已经完成", last)

    def test_wide_first_frame_does_not_inherit_medium_staging_lock(self):
        # 起幅是航拍全景时，套用「中景 + 吧台遮挡」会直接把首帧画成人物特写
        first = self.service._keyframe_prompt(EPISODE, SCENE, [], role="first")
        self.assertIn("景别锁定：大远景/全景", first)
        self.assertNotIn("景别锁定：中景", first)
        self.assertNotIn("吧台", first)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class FrameModeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-mode-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))

    def tearDown(self):
        self.tmp.cleanup()

    def test_cross_scale_needs_warning(self):
        mode = self.service._frame_mode(SCENE)  # 大远景转中景 + 航拍
        self.assertEqual(mode["mode"], "cross_scale")
        self.assertIn("变形", mode["hint"])

    def test_fixed_shot_derives_last_from_first(self):
        shot = dict(SCENE, shotSize="过肩中近景", camera="固定机位带轻微手持")
        mode = self.service._frame_mode(shot)
        self.assertEqual(mode["mode"], "fixed")
        self.assertIn("首帧", mode["hint"])

    def test_same_scale_move(self):
        shot = dict(SCENE, shotSize="中景转近景", camera="缓慢推近")
        self.assertEqual(self.service._frame_mode(shot)["mode"], "same_scale")

    def test_anchor_note_reaches_last_frame_prompt(self):
        prompt = self.service._keyframe_prompt(
            EPISODE, SCENE, [], role="last", anchor_note="第 1 张是本镜首帧：只改动作。"
        )
        self.assertIn("与首帧一致：第 1 张是本镜首帧", prompt)

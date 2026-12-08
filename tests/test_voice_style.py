# -*- coding: utf-8 -*-
"""音色（人）与风格（这一刻）分开：同一把嗓子能吵架，也能撒娇。

Run:  python -m unittest discover -s tests -p 'test_voice_style.py' -v
"""

from __future__ import annotations

import unittest

from darkroom import voice_style


class VoiceStyleTest(unittest.TestCase):
    def test_infer_from_delivery(self):
        self.assertEqual(voice_style.infer("当街吵架、抬高音量、一句顶一句"), "quarrel")
        self.assertEqual(voice_style.infer("故意撒娇，带一点赖"), "sweet")
        self.assertEqual(voice_style.infer("累得说不出话，叹气"), "tired")
        self.assertEqual(voice_style.infer("很平静地陈述"), "daily")

    def test_resolve_falls_back_to_daily(self):
        self.assertEqual(voice_style.resolve("nope")["id"], "daily")
        self.assertEqual(voice_style.resolve("sweet")["id"], "sweet")

    def test_prompt_carries_style_and_ban(self):
        quarrel = voice_style.build_prompt(
            setting="集市面包摊前",
            role="十七八岁少女，嗓子偏硬",
            style=voice_style.resolve("quarrel"),
            line_text="两个？",
        )
        sweet = voice_style.build_prompt(
            setting="集市面包摊前",
            role="十七八岁少女，嗓子偏硬",
            style=voice_style.resolve("sweet"),
            line_text="两个？",
        )
        self.assertIn("禁止：撒娇", quarrel)
        self.assertIn("句尾往下砸", quarrel)
        # 同一句、同一音色，撒娇时禁止项换成「不许硬」
        self.assertIn("禁止：攻击性", sweet)
        self.assertIn("尾音上扬", sweet)
        self.assertNotEqual(quarrel, sweet)
        for prompt in (quarrel, sweet):
            self.assertIn("台词只说这一段：「两个？」", prompt)
            self.assertIn("不得增删台词", prompt)
        self.assertIn("说给", quarrel)      # 吵架：说给对面的人听，不是念给观众
        self.assertIn("气焰", sweet)        # 撒娇：把气焰收起来

    def test_options_cover_all_styles(self):
        ids = {item["id"] for item in voice_style.options()}
        self.assertTrue({"quarrel", "daily", "sweet", "plead", "tired", "proud", "cold", "threat"} <= ids)


if __name__ == "__main__":
    unittest.main(verbosity=2)

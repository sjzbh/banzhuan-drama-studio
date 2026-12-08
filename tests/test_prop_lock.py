# -*- coding: utf-8 -*-
"""道具保真：道具卡里的「必画 / 禁画」必须进提示词（黑面包不能被画成金黄面包）。

Run:  python -m unittest discover -s tests -p 'test_prop_lock.py' -v
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from darkroom.config import Config
from darkroom.pipeline import EpisodeService, prop_lock_lines
from darkroom.store import Library

PROP = {
    "id": "PRP-0001",
    "name": "黑面包棍",
    "description": "硬如板砖的黑面包",
    "material": "粗硬黑面包",
    "color": "深褐近黑",
    "state": "硬邦邦，可当武器",
    "visualLock": "长椭圆形粗面包，深褐近黑，硬壳干裂起壳，冷哑光不反光；无油亮表皮。",
    "forbidden": ["金黄色的松软面包", "法棍式斜切条纹", "雪白蓬松的内瓤"],
}

SCENE = {
    "id": "s1",
    "index": 1,
    "title": "面包摊",
    "shotSize": "中近景",
    "characters": ["莉娜"],
    "setting": "烈日集市",
    "propAssetIds": ["PRP-0001"],
    "prompt": "莉娜抱着黑面包棍。",
    "videoPrompt": "莉娜抱着硬邦邦的黑面包棍转身。",
    "entryState": "莉娜站在摊前",
    "exitState": "莉娜把黑面包夹在腋下",
    "duration": 5,
}

EPISODE = {
    "id": "ep0001",
    "title": "集市",
    "ratio": "16:9",
    "visualStyle": "3D 国漫",
    "cast": [{"name": "莉娜", "outfit": "黑色连衣裙", "hair": "黑发"}],
    "props": [PROP],
    "scenes": [SCENE],
    "settings": {},
    "seasonContext": {},
}


class PropLockTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-prop-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))

    def tearDown(self):
        self.tmp.cleanup()

    def test_lock_lines_use_the_card(self):
        lines, banned = prop_lock_lines(EPISODE, SCENE)
        self.assertTrue(any("深褐近黑" in line for line in lines))
        self.assertTrue(any("金黄色的松软面包" in item for item in banned))
        self.assertFalse(any("。。" in line for line in lines))

    def test_video_prompt_carries_lock_and_ban(self):
        prompt = self.service._scene_prompt(EPISODE, SCENE, [])
        self.assertIn("道具锁（黑面包棍）", prompt)
        self.assertIn("深褐近黑", prompt)
        self.assertIn("金黄色的松软面包", prompt, "禁画清单必须进视频提示词")

    def test_keyframe_prompts_carry_lock(self):
        first = self.service._keyframe_prompt(EPISODE, SCENE, [], role="first")
        last = self.service._keyframe_prompt(EPISODE, SCENE, [], role="last")
        for prompt in (first, last):
            self.assertIn("道具锁（黑面包棍）", prompt)
            self.assertIn("金黄色的松软面包", prompt, "首帧/尾帧都必须带禁画清单")


if __name__ == "__main__":
    unittest.main(verbosity=2)


class MotifTest(unittest.TestCase):
    def test_reports_used_motifs_and_skips_own_beat(self):
        from darkroom.pipeline import action_motifs

        episode = {
            "scenes": [
                {"id": "s1", "beatId": "b1", "action": "他指节敲了两下桌面", "trashed": False},
                {"id": "s2", "beatId": "b2", "action": "她挑眉，把硬币弹出去", "trashed": False},
                {"id": "s3", "beatId": "b2", "action": "点头", "trashed": True},
            ]
        }
        motifs = action_motifs(episode)
        self.assertIn("敲", motifs)
        self.assertIn("挑眉", motifs)
        self.assertNotIn("点头", motifs)  # 被回收的镜头不算
        self.assertEqual(action_motifs(episode, exclude_beat="b1"), ["挑眉"])

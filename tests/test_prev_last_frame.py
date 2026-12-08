# -*- coding: utf-8 -*-
"""长镜头首尾相连：这一镜的首帧可以沿用上一镜的尾帧。

Run:  python -m unittest discover -s tests -p 'test_prev_last_frame.py' -v
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from darkroom.config import Config
from darkroom.pipeline import EpisodeService
from darkroom.store import Library


def make_scene(scene_id: str, index: int, **overrides) -> dict:
    scene = {
        "id": scene_id,
        "index": index,
        "beatId": "b1",
        "beatIndex": 1,
        "title": f"镜头 {index}",
        "shotSize": "中近景",
        "camera": "固定机位",
        "characters": ["莉娜"],
        "setting": "烈日集市",
        "prompt": "莉娜站在摊前。",
        "entryState": "莉娜站在摊前",
        "exitState": "莉娜把面包夹到腋下",
        "duration": 5,
        "selected": True,
        "trashed": False,
        "keyframes": [],
    }
    scene.update(overrides)
    return scene


class PrevLastFrameTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-link-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))
        # 图片存在性检查：用桩顶掉真实图库
        self.service.library.get_image = lambda image_id: SimpleNamespace(id=image_id, file="x.jpg")

    def tearDown(self):
        self.tmp.cleanup()

    def save_episode(self, scenes: list[dict]) -> None:
        episode = {
            "id": "ep0001",
            "title": "集市",
            "beats": [{"id": "b1", "index": 1, "title": "砍价", "sceneIds": [s["id"] for s in scenes]}],
            "scenes": scenes,
            "cast": [{"name": "莉娜"}],
            "takes": [],
            "warnings": [],
            "settings": {},
        }
        self.service._save(episode)

    def test_links_previous_last_frame(self):
        first = make_scene("s1", 1, lastFrameImageId="i0100")
        second = make_scene("s2", 2)
        self.save_episode([first, second])
        self.service.link_prev_last_frame("ep0001", "s2")
        episode = self.service._load("ep0001")
        scene = episode["scenes"][1]
        self.assertEqual(scene["firstFrameImageId"], "i0100")
        self.assertEqual(scene["firstFrameKind"], "chain")
        self.assertEqual(scene["firstFrameSource"], "prev_last")
        self.assertEqual(scene["firstFrameFromSceneId"], "s1")
        self.assertEqual(scene["chainFromExitState"], "莉娜把面包夹到腋下")
        first_keyframe = next(k for k in scene["keyframes"] if k["role"] == "first")
        self.assertEqual(first_keyframe["imageId"], "i0100")

    def test_rejects_first_shot(self):
        self.save_episode([make_scene("s1", 1), make_scene("s2", 2)])
        with self.assertRaises(ValueError):
            self.service.link_prev_last_frame("ep0001", "s1")

    def test_rejects_when_previous_has_no_last_frame(self):
        self.save_episode([make_scene("s1", 1), make_scene("s2", 2)])
        with self.assertRaises(ValueError) as ctx:
            self.service.link_prev_last_frame("ep0001", "s2")
        self.assertIn("尾帧", str(ctx.exception))

    def test_generation_note_reaches_prompt(self):
        scene = make_scene("s2", 2)
        prompt = self.service._keyframe_prompt(
            {"id": "ep0001", "ratio": "16:9", "cast": [], "settings": {}},
            scene,
            [],
            role="first",
            prev_frame_note="第 1 张是上一镜（s1）的尾帧：延续构图。",
        )
        self.assertIn("镜头衔接：第 1 张是上一镜", prompt)


if __name__ == "__main__":
    unittest.main(verbosity=2)

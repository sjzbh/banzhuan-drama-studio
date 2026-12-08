# -*- coding: utf-8 -*-
"""首帧/尾帧候选：能删、能清空、能只解锁。

Run:  python -m unittest discover -s tests -p 'test_frame_candidates.py' -v
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from darkroom.config import Config
from darkroom.pipeline import EpisodeService
from darkroom.store import Library


def scene(**overrides) -> dict:
    item = {
        "id": "s1",
        "index": 1,
        "beatId": "b1",
        "beatIndex": 1,
        "title": "镜头 1",
        "characters": ["莉娜"],
        "duration": 5,
        "selected": True,
        "trashed": False,
        "keyframeCandidates": [
            {"imageId": "i1", "score": 0.5},
            {"imageId": "i2", "score": 0.6},
        ],
        "lastFrameCandidates": [{"imageId": "i3", "score": 0.7}],
        "keyframeImageId": "i2",
        "firstFrameImageId": "i2",
        "firstFrameKind": "chain",
        "firstFrameSource": "prev_last",
        "lastFrameImageId": "i3",
        "keyframes": [
            {"keyframeId": "kf1", "imageId": "i2", "role": "first", "order": 0},
            {"keyframeId": "kf2", "imageId": "i3", "role": "last", "order": 1},
        ],
    }
    item.update(overrides)
    return item


class FrameCandidatesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-frames2-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))

    def tearDown(self):
        self.tmp.cleanup()

    def save(self, item: dict) -> None:
        self.service._save(
            {
                "id": "ep0001",
                "title": "集市",
                "beats": [{"id": "b1", "index": 1, "sceneIds": ["s1"]}],
                "scenes": [item],
                "cast": [],
                "takes": [],
                "warnings": [],
                "settings": {},
            }
        )

    def load_scene(self) -> dict:
        return self.service._load("ep0001")["scenes"][0]

    def test_delete_candidate_removes_and_unlocks(self):
        self.save(scene())
        self.service.delete_frame_candidate("ep0001", "s1", "i2", role="first")
        item = self.load_scene()
        self.assertEqual([c["imageId"] for c in item["keyframeCandidates"]], ["i1"])
        self.assertEqual(item["firstFrameImageId"], "")
        self.assertNotIn("firstFrameKind", item)
        self.assertFalse(any(k["role"] == "first" for k in item["keyframes"]))

    def test_delete_keeps_other_role(self):
        self.save(scene())
        self.service.delete_frame_candidate("ep0001", "s1", "i3", role="last")
        item = self.load_scene()
        self.assertEqual(item["lastFrameCandidates"], [])
        self.assertEqual(item["lastFrameImageId"], "")
        # 首帧不受影响
        self.assertEqual(item["firstFrameImageId"], "i2")
        self.assertFalse(any(k["role"] == "last" for k in item["keyframes"]))

    def test_clear_candidates_allows_regenerate(self):
        self.save(scene())
        self.service.clear_frame_candidates("ep0001", "s1", role="last")
        item = self.load_scene()
        self.assertEqual(item["lastFrameCandidates"], [])
        self.assertEqual(item["lastFrameImageId"], "")
        self.assertEqual(item["lastFrameStatus"], "none")

    def test_lock_only_keeps_candidates(self):
        self.save(scene())
        self.service.clear_frame_candidates("ep0001", "s1", role="last", lock_only=True)
        item = self.load_scene()
        self.assertEqual([c["imageId"] for c in item["lastFrameCandidates"]], ["i3"])
        self.assertEqual(item["lastFrameImageId"], "")


if __name__ == "__main__":
    unittest.main(verbosity=2)

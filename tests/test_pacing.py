# -*- coding: utf-8 -*-
"""AI 自主配速：文本模型断句 + 给每段倍率，拼不回原句就丢弃。

Run:  python -m unittest discover -s tests -p 'test_pacing.py' -v
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from darkroom.config import Config
from darkroom.pipeline import EpisodeService
from darkroom.store import Library

LINE = "两个？价格一模一样却比隔壁镇子的小了一圈！"


class FakePacingClient:
    def __init__(self, segments):
        self.segments = segments

    def chat_json(self, messages, **kwargs):
        return {"lines": [{"scene": "s1", "index": 0, "segments": self.segments}]}


class PacingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-pacing-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))
        self.service._save(
            {
                "id": "ep0001",
                "title": "集市",
                "beats": [{"id": "b1", "index": 1, "intent": "她要用玩笑压价", "sceneIds": ["s1"]}],
                "scenes": [
                    {
                        "id": "s1",
                        "index": 1,
                        "beatId": "b1",
                        "beatIndex": 1,
                        "title": "回价",
                        "characters": ["莉娜"],
                        "dialogue": [
                            {"speaker": "莉娜", "line": LINE, "delivery": "当街顶嘴，音量抬高"}
                        ],
                    }
                ],
                "cast": [{"name": "莉娜"}],
                "takes": [],
                "warnings": [],
                "settings": {},
            }
        )

    def tearDown(self):
        self.tmp.cleanup()

    def _plan(self, segments):
        self.service._text_llm = lambda settings: (FakePacingClient(segments), "fake-text", "deepseek")
        return self.service.plan_line_pacing("ep0001", ["s1"], force=True)

    def test_ai_segments_are_saved(self):
        episode = self._plan(
            [
                {"text": "两个？", "rate": 0.95},
                {"text": "价格一模一样却比隔壁镇子的小了一圈！", "rate": 1.25},
            ]
        )
        line = episode["scenes"][0]["dialogue"][0]
        self.assertEqual(line["pacingSource"], "ai")
        self.assertEqual([seg["rate"] for seg in line["segments"]], [0.95, 1.25])

    def test_rewritten_text_is_rejected(self):
        episode = self._plan(
            [
                {"text": "两个？", "rate": 0.95},
                {"text": "价格一模一样，却比隔壁的小了一圈！", "rate": 1.25},  # 改字了
            ]
        )
        line = episode["scenes"][0]["dialogue"][0]
        self.assertNotIn("segments", line)
        self.assertIsNone(line.get("pacingSource"))
        self.assertTrue(any("分句配速" in str(item) for item in episode.get("warnings") or []))


if __name__ == "__main__":
    unittest.main(verbosity=2)

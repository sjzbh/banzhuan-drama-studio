"""小说名 + 项目编号：同一本书的新项目/新画风要能被区分。

编号规则：同一 novelTitle 下的项目从 P01 递增；空小说名归到 __untitled__。
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import EpisodeService  # noqa: E402
from darkroom.store import Library  # noqa: E402

CHAPTER = "老师笑着搂住星瑕的肩膀，把他夹在腋下往门外走。星瑕挣扎着喊：“放我下来！”" * 3

PLAN = {
    "characters": [
        {
            "name": "星瑕",
            "face": "清秀，眉眼温和",
            "hair": "黑色短发",
            "body": "身高178cm",
            "outfit": "浅色短袖衬衫",
            "appearance": "原文：清秀，眉眼温和；黑色短发；浅色短袖衬衫。",
            "personality": "表面怂",
            "background": "刚高中毕业",
            "tags": ["男主"],
            "evidence": [1],
        }
    ],
    "locations": [
        {
            "name": "星瑕家门口",
            "time": "白天",
            "interiorExterior": "外景",
            "description": "普通住宅门口",
            "light": "午后硬光",
            "setDressing": "门框",
            "evidence": [1],
        }
    ],
    "props": [
        {
            "name": "报名表",
            "description": "折过的报名表",
            "material": "纸",
            "color": "米白",
            "state": "被拿着",
            "evidence": [1],
        }
    ],
    "beats": [
        {
            "title": "强行带走",
            "summary": "老师搂住星瑕把他带走。",
            "intent": "权力关系。",
            "dialogue": [{"speaker": "老师", "line": "别客气，跟我走。", "delivery": "爽朗"}],
            "characters": ["星瑕"],
            "location": "星瑕家门口",
            "props": ["报名表"],
            "sentenceStart": 1,
            "sentenceEnd": 2,
            "setting": "星瑕家门口·日",
            "estimatedShots": 1,
            "targetDuration": 5,
            "productionMode": "standard",
            "modeTags": [],
        }
    ],
}


class ProjectNumberTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-project-")
        self.addCleanup(self.tmp.cleanup)
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))

        class FakeChat:
            def chat_json(self, messages, **kwargs):
                return json.loads(json.dumps(PLAN, ensure_ascii=False))

        self.service._text_llm = lambda settings: (FakeChat(), "test-text", "deepseek")

    def _analyze(self, title: str, novel: str) -> dict:
        return self.service.analyze(
            title=title, chapter=CHAPTER, novel_title=novel, target_seconds=30
        )

    def test_same_novel_gets_sequential_numbers(self):
        first = self._analyze("第一章", "咸鱼魔女的二周目生产法则")
        second = self._analyze("第一章 · 水彩风", "咸鱼魔女的二周目生产法则")
        other = self._analyze("别的书", "另一本书")
        self.assertEqual(first["novelTitle"], "咸鱼魔女的二周目生产法则")
        self.assertEqual(first["projectNo"], 1)
        self.assertEqual(second["projectNo"], 2, "同一本书的新项目应该是 P02")
        self.assertEqual(other["projectNo"], 1, "换一本书重新从 P01 开始")

    def test_untitled_projects_share_their_own_counter(self):
        first = self._analyze("未命名甲", "")
        second = self._analyze("未命名乙", "")
        self.assertEqual(first["projectNo"], 1)
        self.assertEqual(second["projectNo"], 2)

    def test_update_can_backfill_novel_and_number(self):
        episode = self._analyze("旧项目", "")
        updated = self.service.update(
            episode["id"],
            {"novelTitle": "咸鱼魔女的二周目生产法则", "projectNo": 7, "variant": "水彩风"},
        )
        self.assertEqual(updated["novelTitle"], "咸鱼魔女的二周目生产法则")
        self.assertEqual(updated["projectNo"], 7)
        self.assertEqual(updated["variant"], "水彩风")

    def test_replan_keeps_novel_and_takes_a_new_number(self):
        episode = self._analyze("第一章", "咸鱼魔女的二周目生产法则")
        replanned = self.service.replan(episode["id"], title="第一章 · 水彩风")
        self.assertEqual(replanned["novelTitle"], "咸鱼魔女的二周目生产法则")
        self.assertEqual(replanned["projectNo"], 2)
        self.assertEqual(replanned["variant"], "水彩风")
        self.assertEqual(replanned["basedOn"], episode["id"])

    def test_list_payload_carries_novel_fields(self):
        self._analyze("第一章", "咸鱼魔女的二周目生产法则")
        listed = {item["id"]: item for item in self.service.list_episodes()}
        self.assertEqual(len(listed), 1)
        only = next(iter(listed.values()))
        self.assertEqual(only["novelTitle"], "咸鱼魔女的二周目生产法则")
        self.assertEqual(only["projectNo"], 1)
        self.assertIn("variant", only)


if __name__ == "__main__":
    unittest.main()

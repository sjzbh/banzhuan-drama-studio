"""世界文化卡：标准化与提示词锁。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom import world_culture as wc  # noqa: E402

CARD = {
    "culture": "western_fantasy_industrial",
    "label": "西幻·魔导工业革命",
    "confidence": 0.92,
    "evidence": ["君主立宪制", "魔导列车", "铜鹿/银狮", "音译名"],
    "script": "latin_or_constructed",
    "architecture": "木石 + 黄铜半木构",
    "signage": {"policy": "画面内招牌用拉丁/构造文字或图形；中文只进字幕/台词"},
    "forbidden": ["画面内中文长句", "现代黑体", "霓虹字"],
}


class WorldCultureTests(unittest.TestCase):
    def test_normalize_reads_signage_policy(self):
        data = wc.normalize(CARD)
        self.assertEqual(data["culture"], "western_fantasy_industrial")
        self.assertIn("拉丁", data["signagePolicy"])
        self.assertEqual(data["confidence"], 0.92)
        self.assertEqual(len(data["evidence"]), 4)

    def test_lock_line_contains_culture_script_policy(self):
        line = wc.lock_line(CARD)
        self.assertIn("西幻", line)
        self.assertIn("拉丁字母或构造文字", line)
        self.assertIn("中文只进字幕", line)
        self.assertIn("不要：", line)

    def test_empty_card_returns_empty(self):
        self.assertEqual(wc.normalize(None), {})
        self.assertEqual(wc.lock_line({}), "")
        self.assertEqual(wc.landmark_lock_line({}), "")

    def test_landmark_lock_line(self):
        card = dict(CARD)
        card["landmarks"] = [
            {"name": "魔女协会塔", "lock": "圆形石塔 + 铜环；不要哥特尖顶"},
            {"name": "工业园", "lock": "圆柱高炉 + 环形塔"},
        ]
        line = wc.landmark_lock_line(card)
        self.assertIn("地标锁", line)
        self.assertIn("圆形石塔", line)
        self.assertIn("工业园", line)


if __name__ == "__main__":
    unittest.main(verbosity=2)

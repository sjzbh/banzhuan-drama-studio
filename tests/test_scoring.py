"""评分器的纯函数部分：不装模型也能测。"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.scoring import ShotScorer, palette_score, softmax  # noqa: E402


class SoftmaxTests(unittest.TestCase):
    def test_clear_winner_dominates(self):
        # 实测 0016：老师 0.46 / 星瑕 0.28 / 织雪 0.21
        probs = softmax([0.46, 0.29, 0.21])
        self.assertGreater(probs[0], 0.9)
        self.assertAlmostEqual(sum(probs), 1.0, places=6)

    def test_near_tie_is_not_confidence(self):
        # 实测 0002：三张脸只差 0.03，这种分数不能当成"认对了"
        probs = softmax([0.071, 0.067, 0.043])
        self.assertLess(probs[0], 0.5)
        self.assertGreater(probs[0], 0.33)


class VerdictTests(unittest.TestCase):
    def test_ok(self):
        self.assertEqual(ShotScorer._verdict(95.0, 0.95, 90.0), "ok")

    def test_warn_on_middling_identity(self):
        self.assertEqual(ShotScorer._verdict(60.0, 0.6, 90.0), "warn")

    def test_fail_on_low_identity(self):
        self.assertEqual(ShotScorer._verdict(40.0, 0.4, 90.0), "fail")

    def test_fail_on_bad_palette_even_without_identity(self):
        self.assertEqual(ShotScorer._verdict(None, 1.0, 40.0), "fail")


class PaletteTests(unittest.TestCase):
    def test_matching_color_scores_high(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "flat.jpg"
            Image.new("RGB", (32, 32), (200, 60, 50)).save(path)
            score, note = palette_score(path, ["#C83C32", "#1A1A1A"])
            self.assertGreater(score, 80)
            self.assertIn("色板", note)

    def test_missing_palette_is_not_a_pass(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "flat.jpg"
            Image.new("RGB", (32, 32), (200, 60, 50)).save(path)
            score, note = palette_score(path, [])
            self.assertEqual(score, 0.0)
            self.assertIn("无风格色板", note)


if __name__ == "__main__":
    unittest.main(verbosity=2)

# -*- coding: utf-8 -*-
"""首尾帧一致性：本地像素比较（不花钱）。

Run:  python -m unittest discover -s tests -p 'test_frame_check.py' -v
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from darkroom import frame_check


def make_frame(path: Path, base=(120, 90, 60), rect=(180, 120, 40), noise: bool = False) -> Path:
    img = Image.new("RGB", (320, 180), base)
    draw = ImageDraw.Draw(img)
    for x in range(0, 320, 16):
        draw.rectangle([x, 120, x + 8, 180], fill=(90, 70, 45))
    draw.rectangle([110, 60, 210, 140], fill=rect)  # "人物/道具"色块
    if noise:
        for index in range(0, 320, 7):
            draw.line([(index, 0), (index, 180)], fill=(index % 255, 40, 200), width=3)
    img.save(path)
    return path


class FrameCheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-framecmp-")
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_identical_frames_score_full(self):
        a = make_frame(self.dir / "a.png")
        result = frame_check.compare(a, a)
        self.assertGreaterEqual(result["score"], 0.98)
        self.assertEqual(result["verdict"], "一致")

    def test_local_detail_change_is_reported(self):
        a = make_frame(self.dir / "a.png")
        b = make_frame(self.dir / "b.png", rect=(235, 190, 40))  # 色块从深褐变金黄
        result = frame_check.compare(a, b)
        # 局部改动不会把整张图的分数拉很低，但必须在"最差格"和结论里露出来
        self.assertIn("局部", result["note"], f"应指出局部细节变了：{result}")
        self.assertLess(result["worstCellScore"], 0.88)
        self.assertEqual(result["verdict"], "有差异")

    def test_unrelated_frames_score_low(self):
        a = make_frame(self.dir / "a.png")
        b = make_frame(self.dir / "b2.png", base=(30, 60, 160), rect=(250, 250, 250), noise=True)
        result = frame_check.compare(a, b)
        self.assertLess(result["score"], 0.68)
        self.assertEqual(result["verdict"], "差异大")


if __name__ == "__main__":
    unittest.main(verbosity=2)

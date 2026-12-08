"""景别特征 LOD：远景允许丢细节，近景必须保留。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom import shot_lod as lod  # noqa: E402

LINA = {
    "name": "莉娜",
    "hair": "黑发",
    "outfit": "黑色磨损连衣裙",
    "accessories": "宽大塌檐魔女帽；胸前学徒铜章",
    "featureTiers": {
        "anchor": ["黑发", "宽大塌檐魔女帽", "黑色磨损连衣裙", "胸前学徒铜章"],
        "medium": ["淡金色眼睛", "右眼下泪痣", "帽檐红饰带"],
        "close": ["裙摆缝补针脚", "铜章刻字与高光", "皮肤质感"],
    },
}


class ShotLodTests(unittest.TestCase):
    def test_classify_shot_size(self):
        self.assertEqual(lod.classify("大全景"), "wide")
        self.assertEqual(lod.classify("中近景"), "medium")
        self.assertEqual(lod.classify("近景"), "close")
        self.assertEqual(lod.classify("中近景转特写"), "close")
        self.assertEqual(lod.classify(""), "medium")

    def test_wide_allows_detail_loss(self):
        data = lod.lod_for(LINA, "wide")
        self.assertIn("黑发", data["must"])
        self.assertIn("胸前学徒铜章", data["must"])
        self.assertNotIn("右眼下泪痣", data["must"])
        self.assertIn("右眼下泪痣", data["optional"])
        self.assertIn("允许丢失", data["line"])

    def test_medium_and_close_require_face_details(self):
        medium = lod.lod_for(LINA, "medium")
        self.assertIn("淡金色眼睛", medium["must"])
        self.assertIn("右眼下泪痣", medium["must"])
        self.assertNotIn("裙摆缝补针脚", medium["must"])
        close = lod.lod_for(LINA, "close")
        self.assertIn("裙摆缝补针脚", close["must"])
        self.assertIn("必须保留", close["line"])

    def test_fallback_tiers_from_fields(self):
        card = {
            "name": "路人",
            "hair": "棕色短发",
            "outfit": "粗布外套",
            "face": "圆脸，蓝眼睛",
            "appearance": "左眉有疤",
        }
        wide = lod.lod_for(card, "wide")
        self.assertIn("棕色短发", wide["must"])
        self.assertIn("蓝眼睛", wide["optional"])
        close = lod.lod_for(card, "close")
        self.assertIn("蓝眼睛", close["must"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

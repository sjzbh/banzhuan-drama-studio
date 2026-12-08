"""人物素材库：入库去重、bigram 检索、人群过滤、新卡回流入库。"""

from __future__ import annotations

import json
import random
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402

from darkroom.config import Config  # noqa: E402
from darkroom.gallery import Gallery, _tokens  # noqa: E402


def make_image(path: Path, seed: int) -> None:
    rng = random.Random(seed)
    data = bytes(rng.randrange(256) for _ in range(64 * 64))
    Image.frombytes("L", (64, 64), data).convert("RGB").save(path, format="JPEG")


class FakeVision:
    model = "fake-vision"

    def describe_look(self, path, **kwargs):
        return LOOKS.get(Path(path).stem, {})


LOOKS = {
    "a": {"people": "男性青年", "face": "圆脸，杏眼，二十岁上下", "hair": "黑色短发，齐耳", "body": "身形偏瘦", "outfitTop": "旧衬衫"},
    "b": {"people": "女性青年", "face": "鹅蛋脸，长眼，二十岁上下", "hair": "棕色长发，低马尾", "body": "身形匀称", "outfitTop": "连衣裙"},
    "c": {"people": "男性中年", "face": "方脸，粗眉，四十岁上下", "hair": "黑色短发，油亮", "body": "壮实，肩宽", "outfitTop": "围裙"},
}


class GalleryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-gallery-")
        self.addCleanup(self.tmp.cleanup)
        self.config = Config(Path(self.tmp.name) / "vault")
        self.gallery = Gallery(self.config)
        self.src = Path(self.tmp.name) / "src"
        self.src.mkdir()
        make_image(self.src / "a.jpg", 1)
        make_image(self.src / "b.jpg", 2)
        make_image(self.src / "c.jpg", 3)
        make_image(self.src / "a_copy.jpg", 1)  # 和 a 完全同一张图

    def test_tokens_are_cjk_bigrams(self):
        tokens = _tokens("黑色短发")
        self.assertIn("短发", tokens)
        self.assertIn("黑色", tokens)

    def test_ingest_skips_exact_duplicates(self):
        stats = self.gallery.ingest(self.src, vision=FakeVision())
        self.assertEqual(stats["scanned"], 4)
        self.assertEqual(stats["added"], 3)
        self.assertEqual(stats["duplicates"], 1)
        self.assertEqual(len(self.gallery.records()), 3)

    def test_records_carry_band_and_gender(self):
        self.gallery.ingest(self.src, vision=FakeVision())
        by_file = {item["file"]: item for item in self.gallery.records()}
        self.assertEqual(by_file["a.jpg"]["band"], "adult")
        self.assertEqual(by_file["a.jpg"]["gender"], "male")
        self.assertEqual(by_file["b.jpg"]["gender"], "female")
        self.assertEqual(by_file["c.jpg"]["band"], "middle")

    def test_search_ranks_by_attribute(self):
        self.gallery.ingest(self.src, vision=FakeVision())
        hits = self.gallery.search("短发")
        self.assertGreaterEqual(len(hits), 2)
        self.assertNotIn("长发", hits[0]["look"]["hair"], "短发查询不该把长发排第一")

    def test_structured_filters(self):
        self.gallery.ingest(self.src, vision=FakeVision())
        female = self.gallery.search("", band="adult", gender="female")
        self.assertEqual([item["file"] for item in female], ["b.jpg"])
        middle = self.gallery.search("短发", band="middle")
        self.assertEqual([item["file"] for item in middle], ["c.jpg"])

    def test_dry_run_does_not_touch_vision(self):
        stats = self.gallery.ingest(self.src, vision=FakeVision(), dry_run=True)
        self.assertEqual(stats["added"], 0)
        self.assertEqual(stats["skipped"], 3)
        self.assertEqual(len(self.gallery.records()), 0)

    def test_generated_image_is_stored_and_deduped(self):
        self.gallery.ingest(self.src, vision=FakeVision())
        generated = Path(self.tmp.name) / "new.jpg"
        make_image(generated, 9)
        record = self.gallery.add_generated(
            path=generated,
            look={"face": "圆脸", "hair": "银灰短发", "body": "高瘦"},
            character_id="c0099",
            character_name="新角色",
            style_key="gag3d",
        )
        self.assertTrue(record["id"].startswith("GAL-"))
        again = self.gallery.add_generated(path=generated, look={"face": "圆脸"})
        self.assertEqual(again, {}, "同一张图不能重复入库")

    def test_pick_reference_returns_none_when_empty(self):
        self.assertIsNone(self.gallery.pick_reference({"hair": "短发"}, band="elder"))

    def test_picks_up_external_appends(self):
        """别的进程入库后，正在跑的服务不重启也能看到新记录。"""
        self.gallery.ingest(self.src, vision=FakeVision())
        before = len(self.gallery.records())
        record = {
            "id": "GAL-999999",
            "path": "external.jpg",
            "sha1": "deadbeef",
            "look": {"hair": "银灰短发", "face": "方脸"},
            "band": "teen",
            "gender": "male",
        }
        with self.gallery.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        self.assertEqual(len(self.gallery.records()), before + 1)
        self.assertTrue(self.gallery.search("银灰短发"))


if __name__ == "__main__":
    unittest.main()

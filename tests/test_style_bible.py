"""P2 Style Bible: palette, prompt suffix, LUT upload and filter."""

from __future__ import annotations

import base64
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import EpisodeService  # noqa: E402
from darkroom.store import Character, Library  # noqa: E402
from darkroom.style_bible import StyleBibleService  # noqa: E402

CUBE = """TITLE "Test"
LUT_3D_SIZE 2
0.0 0.0 0.0
1.0 0.0 0.0
0.0 1.0 0.0
1.0 1.0 0.0
0.0 0.0 1.0
1.0 0.0 1.0
0.0 1.0 1.0
1.0 1.0 1.0
"""


class StyleBibleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-style-bible-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.bible = StyleBibleService(self.config)

    def tearDown(self):
        self.tmp.cleanup()

    def test_default_and_prompt_suffix(self):
        data = self.bible.summary()
        self.assertEqual(data["styleKey"], "semi")
        self.assertTrue(data["palette"])
        saved = self.bible.save(
            {
                "name": "暖调校园",
                "styleKey": "semi",
                "palette": ["#F4E9E4", "bad", "#d8a7b0"],
                "promptSuffix": "低饱和、柔和窗光",
                "negativeTerms": ["高饱和", "冷蓝"],
            }
        )
        self.assertEqual(saved["palette"], ["#F4E9E4", "#D8A7B0"])
        self.assertIn("暖调校园", self.bible.prompt_suffix())
        self.assertIn("#F4E9E4", self.bible.prompt_suffix())
        self.assertIn("高饱和", self.bible.negative_suffix())

    def test_project_override_merges_global(self):
        self.bible.save({"name": "全剧", "palette": ["#111111"]})
        self.bible.save({"name": "第一集", "promptSuffix": "雨夜"}, project_id="ep0001")
        project = self.bible.summary("ep0001")
        self.assertEqual(project["name"], "第一集")
        self.assertEqual(project["palette"], ["#111111"])
        self.assertIn("雨夜", project["promptSuffixPreview"])
        self.assertEqual(self.bible.summary()["name"], "全剧")

    def test_upload_lut_and_filter(self):
        encoded = base64.b64encode(CUBE.encode("utf-8")).decode("ascii")
        result = self.bible.upload_lut("warm.cube", data=f"data:text/plain;base64,{encoded}")
        self.assertEqual(result["status"], "ok")
        self.assertTrue(self.bible.lut_path())
        summary = self.bible.summary()
        self.assertTrue(summary["lutReady"])
        self.assertTrue(summary["lutPath"].endswith(".cube"))
        filt = self.bible.lut_filter("v0", "v1")
        self.assertIn("lut3d=file=", filt)
        self.assertIn("interp=trilinear", filt)
        self.assertIn("[v0]", filt)
        self.assertTrue(filt.endswith("[v1]"))

    def test_character_prompt_uses_bible_suffix(self):
        self.bible.save(
            {
                "promptSuffix": "低饱和窗光",
                "negativeTerms": ["高饱和"],
            }
        )
        library = Library(self.config)
        service = EpisodeService(self.config, library, style_bible=self.bible)
        character = Character(
            id="c1",
            seq=1,
            name="织雪",
            people=["少女"],
            face="清秀",
            hair="黑发",
            body="纤细",
            style_key="semi",
        )
        prompt = service._character_image_prompt(character, "semi")
        self.assertIn("低饱和窗光", prompt)
        self.assertIn("高饱和", prompt)

    def test_invalid_lut_rejected(self):
        with self.assertRaises(ValueError):
            self.bible.upload_lut("bad.cube", data=base64.b64encode(b"not a cube").decode("ascii"))


if __name__ == "__main__":
    unittest.main(verbosity=2)

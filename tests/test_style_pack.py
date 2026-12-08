"""电影/导演风格 PDF → 画风预设：解析与登记。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom import styles  # noqa: E402
from darkroom.config import Config  # noqa: E402
from darkroom.stylepack import parse_style_text  # noqa: E402

SAMPLE = """
1. 电影质感（Cinematic Film）
摄影机 Camera：Panavision Sphero 65
胶片制式 Film Stock：Vision3 500T 5219
滤镜 Filter：ND0.6
焦距 Focal Length：65mm
光圈 Aperture：f/2.0
提示词后缀 Prompt Suffix：shot on Panavision Sphero 65, cinematic film grain, shallow depth of field

2. 王家卫 & 杜可风（Wong Kar-wai）
代表作：《花样年华》《重庆森林》
核心风格：印象派霓虹 + 抽帧拖影
视觉特征：荧光绿与窗外冷蓝自然混色
调色启示：绿色通道混入少量蓝色
摄影机 Camera：Arriflex 535B
提示词后缀 Prompt Suffix：Wong Kar-wai film aesthetic, impressionist neon lighting, step-printing motion blur

3. 经典动漫（Anime Classic）
摄影机 Camera：Virtual Camera
提示词后缀 Prompt Suffix：anime style, cel shading, hand-drawn aesthetic
"""


class StylePackParseTests(unittest.TestCase):
    def test_parse_three_blocks(self):
        presets = parse_style_text(SAMPLE, pack="电影风格")
        self.assertEqual(len(presets), 3)
        first = presets[0]
        self.assertEqual(first["label"], "电影质感")
        self.assertIn("cinematic", first["key"])
        self.assertIn("Panavision", first["suffix"])
        self.assertIn("电影摄影", first["character"])
        self.assertEqual(first["anchor"], "", "实拍向的风格不写动画锚点")

    def test_director_fields(self):
        presets = parse_style_text(SAMPLE, pack="导演调色")
        second = presets[1]
        self.assertIn("印象派霓虹", second["visual"])
        self.assertIn("花样年华", second["note"])
        self.assertIn("step-printing", second["scene"])

    def test_anime_block_gets_anime_negative(self):
        presets = parse_style_text(SAMPLE)
        anime = presets[2]
        self.assertIn("手绘动画", anime["character"])
        self.assertIn("实拍", anime["negative"])


class StyleRegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-stylepack-")
        self.addCleanup(self.tmp.cleanup)
        styles.EXTRA_PRESETS.clear()

    def tearDown(self):
        styles.EXTRA_PRESETS.clear()

    def test_register_and_resolve(self):
        presets = parse_style_text(SAMPLE)
        added = styles.register_extra_presets(presets, source="测试包")
        self.assertEqual(added, 3)
        keys = [item["key"] for item in styles.style_options()]
        self.assertIn(presets[0]["key"], keys, "导入的预设要出现在画风下拉里")
        resolved = styles.resolve_style(presets[0]["key"])
        self.assertEqual(resolved["label"], "电影质感")
        self.assertEqual(styles.normalize_style_key("电影质感"), presets[0]["key"])
        self.assertEqual(styles.style_visual(presets[0]["key"]), presets[0]["visual"])

    def test_builtin_keys_are_not_overwritten(self):
        added = styles.register_extra_presets(
            [{"key": "semi", "label": "假的半写实", "visual": "x"}]
        )
        self.assertEqual(added, 0)
        self.assertNotEqual(styles.resolve_style("semi")["label"], "假的半写实")

    def test_load_from_vault_file(self):
        config = Config(Path(self.tmp.name) / "vault")
        target = Path(config.vault_dir) / "styles" / "extra_styles.json"
        target.parent.mkdir(parents=True)
        target.write_text(
            json.dumps(
                {"version": 1, "pack": "文件包", "presets": parse_style_text(SAMPLE)},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        loaded = styles.load_user_styles(config)
        self.assertEqual(loaded, 3)
        self.assertTrue(styles.style_options()[-1].get("source"))

    def test_broken_file_is_ignored(self):
        config = Config(Path(self.tmp.name) / "vault")
        target = Path(config.vault_dir) / "styles" / "extra_styles.json"
        target.parent.mkdir(parents=True)
        target.write_text("{not json", encoding="utf-8")
        self.assertEqual(styles.load_user_styles(config), 0)
        self.assertTrue(styles.style_options(), "内置预设不受影响")


if __name__ == "__main__":
    unittest.main()

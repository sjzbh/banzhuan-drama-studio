"""提示词包接入：txt 合集解析、素材包 zip 解析、按需解图。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.config import Config  # noqa: E402
from darkroom.gallery import (  # noqa: E402
    Gallery,
    _iter_prompt_blocks,
    parse_look,
)

PROMPT_TXT = """这是2段生图提示词，给我生成2张图片
正向提示词：
8K超高清专业人像摄影，真实皮肤纹理，柔和自然磨皮。高端短剧现代豪门逆袭甜虐风女主，真千金女主，23岁左右。五官精致对称，极致精致鹅蛋脸。现代精致发型，柔顺披肩发。身着浅杏简洁连衣裙，配饰精致克制。
负面提示词（必须添加）：二次元，插画，水印

正向提示词：
一位40岁手艺人，男性中年。五官粗犷，方脸。短发，鬓角灰。身着粗布围裙，袖口磨白。
负面提示词（必须添加）：水印
"""

BOILERPLATE = "画面严格按指定分区排版，1.画面左侧区域:正面全身视图，鞋子细节特写，皮肤纹理真实。"


class PromptParseTests(unittest.TestCase):
    def test_split_blocks(self):
        blocks = list(_iter_prompt_blocks(PROMPT_TXT))
        self.assertEqual(len(blocks), 2)
        self.assertIn("鹅蛋脸", blocks[0][0])
        self.assertIn("水印", blocks[0][1])

    def test_parse_look_ignores_layout_boilerplate(self):
        parsed = parse_look(PROMPT_TXT.split("正向提示词：")[1] + BOILERPLATE)
        self.assertIn("鹅蛋脸", parsed["look"]["face"])
        self.assertNotIn("分区排版", parsed["look"]["face"])
        self.assertIn("披肩发", parsed["look"]["hair"])
        self.assertIn("浅杏", parsed["look"]["outfitTop"])
        self.assertEqual(parsed["band"], "adult")
        self.assertEqual(parsed["gender"], "female")

    def test_parse_manual_laborer(self):
        parsed = parse_look(PROMPT_TXT.split("正向提示词：")[2])
        self.assertEqual(parsed["band"], "middle")
        self.assertEqual(parsed["gender"], "male")
        self.assertIn("围裙", parsed["look"]["outfitTop"])


class PromptIngestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-gprompt-")
        self.addCleanup(self.tmp.cleanup)
        self.config = Config(Path(self.tmp.name) / "vault")
        self.gallery = Gallery(self.config)

    def test_ingest_txt_collection(self):
        src = Path(self.tmp.name) / "合集" / "提示词"
        src.mkdir(parents=True)
        (src / "人物提示词_第1份_1-2.txt").write_text(PROMPT_TXT, encoding="utf-8")
        stats = self.gallery.ingest_prompts(src.parent)
        self.assertEqual(stats["added"], 2)
        records = self.gallery.records()
        self.assertEqual({item["kind"] for item in records}, {"prompt"})
        self.assertEqual(records[0]["band"], "adult")
        hits = self.gallery.search("鹅蛋脸 披肩发")
        self.assertTrue(hits, "解析出的字段要能被检索到")
        self.assertIsNone(self.gallery.materialize(records[0]), "txt 记录没有图可解")

    def test_ingest_pack_zip(self):
        zip_path = Path(self.tmp.name) / "人物包.zip"
        manifest = {
            "items": [
                {"f": "full/g01-0001.webp", "p": "prompt/g01-0001.json", "title": "001", "cat": "武侠人物"},
            ]
        }
        with zipfile.ZipFile(zip_path, "w") as archive:
            archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
            archive.writestr(
                "prompt/g01-0001.json",
                json.dumps(
                    {"pos": "一位18岁男性青年，五官清俊，黑色短发，身着青衫。", "neg": "水印"},
                    ensure_ascii=False,
                ),
            )
            archive.writestr("full/g01-0001.webp", b"fake-image-bytes")
        stats = self.gallery.ingest_pack(zip_path)
        self.assertEqual(stats["added"], 1)
        record = self.gallery.records()[0]
        self.assertEqual(record["kind"], "pack")
        self.assertIn("短发", record["look"]["hair"])
        pos, neg = self.gallery.read_prompt(record)
        self.assertIn("青衫", pos)
        self.assertEqual(neg, "水印")
        materialized = self.gallery.materialize(record)
        self.assertIsNotNone(materialized)
        self.assertEqual(materialized.read_bytes(), b"fake-image-bytes")


if __name__ == "__main__":
    unittest.main()

class FakeVisionBytes:
    model = "fake-vision"

    def describe_look_bytes(self, data, **kwargs):
        return {"people": "男童", "face": "圆脸，大眼睛", "hair": "黑色短发", "body": "瘦小", "outfitTop": "旧衬衫"}


class PackVisionFallbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-packvision-")
        self.addCleanup(self.tmp.cleanup)
        self.config = Config(Path(self.tmp.name) / "vault")
        self.gallery = Gallery(self.config)
        self.zip_path = Path(self.tmp.name) / "无提示词包.zip"
        manifest = {"items": [{"f": "full/a.webp", "title": "001", "cat": "古代人物"}]}
        with zipfile.ZipFile(self.zip_path, "w") as archive:
            archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
            archive.writestr("full/a.webp", b"fake-webp-bytes")

    def test_images_without_prompt_use_vision(self):
        stats = self.gallery.ingest_pack(self.zip_path, vision=FakeVisionBytes())
        self.assertEqual(stats["added"], 1)
        self.assertEqual(stats["vision"], 1)
        record = self.gallery.records()[0]
        self.assertEqual(record["kind"], "pack-image")
        self.assertEqual(record["band"], "child")
        self.assertEqual(record["gender"], "male")
        self.assertIn("短发", record["look"]["hair"])

    def test_without_vision_they_are_skipped(self):
        stats = self.gallery.ingest_pack(self.zip_path)
        self.assertEqual(stats["added"], 0)
        self.assertEqual(stats["skipped"], 1)

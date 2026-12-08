"""导演风格库：MD 解析、按工序切片、接入导演计划。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom import director_styles as ds  # noqa: E402
from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import EpisodeService  # noqa: E402
from darkroom.store import Library  # noqa: E402

SAMPLE = """---
key: ang-lee
label: 李安
english: Ang Lee
works: 《卧虎藏龙》《断背山》
negative: 卡通，插画，动漫
---

# 李安 · Ang Lee

## 核心风格
东西方柔和色彩融合，温润低反差，自然光诗意氛围感

## 视觉特征
低对比柔和光影，绿色 / 暖棕为主调；肤色通透温润

## 调色启示
降低全局对比度，高光柔滚，阴影提亮加浅绿 / 暖棕

## 摄影机
Sony VENICE 2

## 胶片制式
ARRI LogC

## 滤镜
Soft FX 1/2，Skylight 1A

## 焦距
80mm

## 光圈
f/1.8

## 提示词后缀
Ang Lee aesthetic, east-west blended soft color grading
"""


class ParseTests(unittest.TestCase):
    def test_parse_all_fields(self):
        style = ds.parse_markdown(SAMPLE, fallback_key="fallback")
        self.assertEqual(style.key, "ang-lee")
        self.assertEqual(style.label, "李安")
        self.assertEqual(style.english, "Ang Lee")
        self.assertEqual(style.core, "东西方柔和色彩融合，温润低反差，自然光诗意氛围感")
        self.assertIn("绿色 / 暖棕", style.visual)
        self.assertIn("降低全局对比度", style.grade)
        self.assertEqual(style.camera, "Sony VENICE 2")
        self.assertEqual(style.stock, "ARRI LogC")
        self.assertEqual(style.filter, "Soft FX 1/2，Skylight 1A")
        self.assertEqual(style.focal, "80mm")
        self.assertEqual(style.aperture, "f/1.8")
        self.assertIn("Ang Lee aesthetic", style.suffix)

    def test_stage_slices_do_not_leak(self):
        style = ds.parse_markdown(SAMPLE)
        plan = ds.compose(style, ds.STAGE_DIRECTOR)
        self.assertEqual(plan, style.core)
        for forbidden in ("Sony", "f/1.8", "调色", "Soft FX"):
            self.assertNotIn(forbidden, plan, f"导演计划不该出现技术字段：{forbidden}")

        image = ds.compose(style, ds.STAGE_IMAGE)
        self.assertIn("视觉：", image)
        self.assertIn("调色：", image)
        self.assertIn("Sony VENICE 2", image)
        self.assertIn("f/1.8", image)
        self.assertIn("Ang Lee aesthetic", image)

        grade = ds.compose(style, ds.STAGE_GRADE)
        self.assertEqual(grade, style.grade)
        self.assertNotIn("Sony", grade)

        video = ds.compose(style, ds.STAGE_VIDEO)
        self.assertIn("视觉：", video)
        self.assertIn("调色：", video)
        self.assertNotIn("Sony", video, "视频阶段不重复机型")

    def test_missing_fields_are_skipped(self):
        text = """---
key: sparse
label: 精简
---
## 核心风格
一句话风格
## 摄影机
ARRI
"""
        style = ds.parse_markdown(text)
        self.assertEqual(ds.compose(style, ds.STAGE_DIRECTOR), "一句话风格")
        image = ds.compose(style, ds.STAGE_IMAGE)
        self.assertIn("摄影机 ARRI", image)
        self.assertNotIn("None", image)
        self.assertEqual(ds.compose(None, ds.STAGE_DIRECTOR), "")


class BundledLibraryTests(unittest.TestCase):
    def test_bundled_library_has_all_directors(self):
        config = Config(ROOT / "vault")
        library = ds.library_for(config)
        styles = library.all()
        self.assertGreaterEqual(len(styles), 15)
        keys = {style.key for style in styles}
        self.assertIn("ang-lee", keys)
        self.assertIn("zhang-yimou", keys)
        for style in styles:
            self.assertTrue(style.core, f"{style.key} 缺核心风格")
            self.assertTrue(style.suffix, f"{style.key} 缺英文后缀")
            self.assertFalse(style.missing(), f"{style.key} 字段不全：{style.missing()}")
        self.assertFalse(library.errors, library.errors)

    def test_filename_is_human_readable(self):
        paths = sorted((ROOT / "提示词包" / "导演风格库").glob("*.md"))
        self.assertGreaterEqual(len(paths), 16, "15 位导演 + README")
        self.assertTrue(any("李安" in path.name for path in paths))


class ServiceIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-director-style-")
        self.addCleanup(self.tmp.cleanup)
        self.config = Config(Path(self.tmp.name) / "vault")
        self.library = Library(self.config)
        self.service = EpisodeService(self.config, self.library)
        self.episode_id = "ep0001"
        episode = {
            "id": self.episode_id,
            "title": "测试章",
            "targetSeconds": 120,
            "ratio": "16:9",
            "status": "planned",
            "cast": [],
            "scenes": [],
            "settings": {"styleKey": "realistic", "directorStyle": "ang-lee"},
            "beats": [
                {
                    "index": 1,
                    "id": "b1",
                    "title": "桌边对话",
                    "summary": "两人在桌前低声交谈，气氛克制。",
                    "intent": "交代关系",
                    "dialogue": [],
                    "setting": "旧木桌，窗外有雨",
                    "status": "planned",
                    "targetDuration": 10,
                }
            ],
        }
        (self.config.episodes_dir).mkdir(parents=True, exist_ok=True)
        (self.config.episodes_dir / f"{self.episode_id}.json").write_text(
            json.dumps(episode, ensure_ascii=False), encoding="utf-8"
        )

    def test_plan_line_is_core_only(self):
        episode = self.service._load(self.episode_id)
        line = self.service._director_plan_line(episode)
        self.assertEqual(line, "导演风格：东西方柔和色彩融合，温润低反差，自然光诗意氛围感")
        for forbidden in ("Sony", "f/1.8", "ARRI LogC", "Soft FX", "降低全局对比度"):
            self.assertNotIn(forbidden, line, f"导演计划混入技术字段：{forbidden}")

    def test_image_block_has_technical_fields(self):
        episode = self.service._load(self.episode_id)
        block = self.service._director_image_block(episode)
        self.assertIn("Sony VENICE 2", block)
        self.assertIn("Ang Lee aesthetic", block)
        self.assertIn("调色：", block)

    def test_update_sets_and_clears_director_style(self):
        self.service.update(self.episode_id, {"directorStyle": "ang-lee"})
        episode = json.loads((self.config.episodes_dir / f"{self.episode_id}.json").read_text(encoding="utf-8"))
        self.assertEqual(episode["settings"]["directorStyle"], "ang-lee")

        self.service.update(self.episode_id, {"directorStyle": "does-not-exist"})
        episode = json.loads((self.config.episodes_dir / f"{self.episode_id}.json").read_text(encoding="utf-8"))
        self.assertEqual(episode["settings"]["directorStyle"], "")

    def test_direct_beat_prompt_gets_only_core(self):
        captured = {}

        class FakeClient:
            def chat_json(self, messages, **kwargs):
                captured["messages"] = messages
                return {
                    "purpose": "coverage",
                    "audienceTakeaway": "两人关系紧张",
                    "subtext": "",
                    "performanceNotes": "",
                    "revealOrder": [],
                    "mustNotDo": [],
                    "coverage": [
                        {
                            "function": "establishing",
                            "shotSize": "中景",
                            "camera": "固定机位",
                            "content": "两人隔桌坐着，窗外雨声。",
                            "duration": 5,
                        }
                    ],
                }

        fake = FakeClient()
        self.service._text_llm = lambda settings: (fake, "fake-model", "deepseek")
        self.service.direct_beat(self.episode_id, 1)

        user_text = captured["messages"][1]["content"]
        self.assertIn("导演风格：东西方柔和色彩融合", user_text)
        self.assertNotIn("Sony VENICE 2", user_text)
        self.assertNotIn("f/1.8", user_text)
        self.assertNotIn("ARRI LogC", user_text)
        self.assertNotIn("统一视觉：", user_text, "选了导演风格后不应再拼画风预设的长描述")


if __name__ == "__main__":
    unittest.main(verbosity=2)

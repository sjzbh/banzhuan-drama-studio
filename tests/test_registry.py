"""P0 registry: idempotent vault import, licensing, relations, manifest."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.config import Config  # noqa: E402
from darkroom.registry import Registry  # noqa: E402


class RegistryImportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-registry-")
        self.config = Config(Path(self.tmp.name) / "vault")
        vault = self.config.vault_dir
        (vault / "characters").mkdir(parents=True, exist_ok=True)
        (vault / "images").mkdir(parents=True, exist_ok=True)
        (vault / "prompts").mkdir(parents=True, exist_ok=True)
        (vault / "episodes").mkdir(parents=True, exist_ok=True)
        (vault / "chapters").mkdir(parents=True, exist_ok=True)
        (vault / "assets").mkdir(parents=True, exist_ok=True)

        (vault / "characters" / "0001-星瑕.md").write_text(
            "# 星瑕\n\n编号: c0001\n标签: 男主, 少年\n参考图: i0001\n基础图: i0001\n风格锁: semi\n\n## 外观特征\n\n黑色短发\n",
            encoding="utf-8",
        )
        (vault / "images" / "0001-星瑕.jpg").write_bytes(b"fake-jpeg-bytes")
        (vault / "images" / "0001-星瑕.json").write_text(
            json.dumps(
                {
                    "id": "i0001",
                    "file": "0001-星瑕.jpg",
                    "title": "星瑕角色图",
                    "source": "seedream",
                    "model": "doubao-seedream-5.5",
                    "styleKey": "semi",
                    "tags": ["男主"],
                    "provider": {"characterId": "c0001", "styleKey": "semi"},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (vault / "images" / "0002-上传参考.jpg").write_bytes(b"uploaded-reference")
        (vault / "images" / "0002-上传参考.json").write_text(
            json.dumps(
                {
                    "id": "i0002",
                    "file": "0002-上传参考.jpg",
                    "title": "上传参考",
                    "source": "upload",
                    "tags": ["参考"],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (vault / "prompts" / "0001-测试提示词.md").write_text("# 测试提示词\n\n正文\n", encoding="utf-8")
        (vault / "episodes" / "ep0001.json").write_text(
            json.dumps(
                {
                    "id": "ep0001",
                    "title": "测试剧集",
                    "status": "plan",
                    "settings": {"styleKey": "semi"},
                    "cast": [{"name": "星瑕", "characterId": "c0001"}],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (vault / "assets" / "assets.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "seq": {"FACE": 1},
                    "items": {"FACE-0001": {"name": "清秀脸", "category": "face", "prompt": "清秀，脸型偏长"}},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (vault / "chapters" / "ep0001.md").write_text("第一章\n\n正文", encoding="utf-8")
        self.registry = Registry(self.config)

    def tearDown(self):
        self.tmp.cleanup()

    def test_import_is_idempotent_and_builds_relations(self):
        first = self.registry.import_vault()
        self.assertEqual(first["characters"], 1)
        self.assertEqual(first["images"], 2)
        self.assertEqual(first["prompts"], 1)
        self.assertEqual(first["episodes"], 1)
        self.assertEqual(first["chapters"], 1)
        self.assertEqual(first["asset_cards"], 1)
        stats = self.registry.stats()
        self.assertEqual(stats["total"], 7)
        self.assertGreaterEqual(stats["files"], 7)

        second = self.registry.import_vault()
        self.assertEqual(self.registry.stats()["total"], 7)
        self.assertEqual(first["characters"], second["characters"])

        character = self.registry.find_external("character", "c0001")
        self.assertIsNotNone(character)
        image = self.registry.find_external("image", "i0001")
        self.assertIsNotNone(image)
        self.assertTrue(any(rel["toId"] == image["id"] for rel in character["relations"]))
        self.assertTrue(any(rel["fromId"] == image["id"] for rel in character["backlinks"]))
        episode = self.registry.find_external("episode", "ep0001")
        self.assertTrue(any(rel["toId"] == character["id"] for rel in episode["relations"]))

    def test_license_and_search(self):
        self.registry.import_vault()
        unknown = self.registry.list_assets(license="unknown")
        self.assertEqual(unknown["total"], 1)  # uploaded image is unknown; generated is own
        found = self.registry.list_assets(q="星瑕")
        self.assertGreaterEqual(found["total"], 2)  # character + image

    def test_manifest_and_versions(self):
        self.registry.import_vault()
        manifest = self.registry.export_manifest()
        self.assertTrue(Path(manifest["path"]).exists())
        self.assertEqual(manifest["assets"][0]["version"], 1)
        character = self.registry.find_external("character", "c0001")
        updated = self.registry.update_asset(character["id"], {"notes": "研究卡"})
        self.assertEqual(updated["version"], 2)
        self.assertEqual(updated["notes"], "研究卡")

    def test_duplicate_bytes_are_hashed(self):
        self.registry.import_vault()
        first = self.registry.find_external("image", "i0001")
        second_image = self.config.vault_dir / "images" / "0002-copy.jpg"
        second_image.write_bytes(b"fake-jpeg-bytes")
        self.registry.register_asset(
            {
                "type": "image",
                "name": "副本",
                "license": "unknown",
            },
            files=[{"role": "image", "path": second_image}],
            namespace="image",
            external_id="i0099",
        )
        second = self.registry.find_external("image", "i0099")
        self.assertEqual(
            first["files"][0]["sha256"],
            second["files"][0]["sha256"],
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)

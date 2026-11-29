"""P1 Character Bible: canonical, reference group, LoRA export."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.bible import CharacterBibleService  # noqa: E402
from darkroom.config import Config  # noqa: E402
from darkroom.store import Library  # noqa: E402


def png_bytes(color: str = "white") -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (96, 128), color).save(buffer, format="PNG")
    return buffer.getvalue()


class CharacterBibleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-bible-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.library = Library(self.config)
        self.bibles = CharacterBibleService(self.config, self.library)
        created = self.library.create_character(
            {
                "name": "织雪",
                "people": ["少女"],
                "tags": ["女主"],
                "face": "清秀，长椭圆脸",
                "hair": "深棕色双丸子",
                "body": "身高 160cm",
                "outfitTop": "粉色针织开衫",
                "styleKey": "semi",
            }
        )
        self.character = self.library.get_character(str(created["id"]))
        self.image_a = self.library.add_image_bytes(
            png_bytes("white"), title="正面", source="seedream", style_key="semi"
        )
        self.image_b = self.library.add_image_bytes(
            png_bytes("pink"), title="侧面", source="seedream", style_key="semi"
        )
        self.library.update_character(
            self.character.id,
            {"imageIds": [self.image_a["id"], self.image_b["id"]], "baseImageId": self.image_a["id"]},
        )
        self.character = self.library.get_character(self.character.id)

    def tearDown(self):
        self.tmp.cleanup()

    def test_bible_canonical_reference_group_and_export(self):
        initial = self.bibles.summary(self.character)
        self.assertEqual(initial["canonicalImageId"], self.image_a["id"])
        self.assertEqual(initial["items"], [])

        self.bibles.add_item(
            self.character,
            kind="view",
            label="正面",
            role="front",
            image_id=self.image_a["id"],
            prompt="正面视图",
        )
        self.bibles.add_item(
            self.character,
            kind="view",
            label="侧面",
            role="side",
            image_id=self.image_b["id"],
            prompt="侧面视图",
        )
        summary = self.bibles.summary(self.character)
        self.assertEqual(summary["counts"]["view"], 2)
        self.assertIn(self.image_a["id"], summary["referenceIds"])
        self.assertIn(self.image_b["id"], summary["referenceIds"])

        updated = self.bibles.set_canonical(self.character, self.image_b["id"])
        self.assertEqual(updated["canonicalImageId"], self.image_b["id"])
        self.library.reload(force=True)
        character = self.library.get_character(self.character.id)
        self.assertEqual(character.base_image_id, self.image_b["id"])

        exported = self.bibles.export_lora(character)
        self.assertTrue(Path(exported["zip"]).exists())
        with zipfile.ZipFile(exported["zip"]) as archive:
            names = archive.namelist()
            self.assertIn("metadata.jsonl", names)
            self.assertIn("manifest.json", names)
            metadata = [json.loads(line) for line in archive.read("metadata.jsonl").decode("utf-8").splitlines()]
            self.assertEqual(len(metadata), 2)
            self.assertTrue(metadata[0]["text"].startswith(exported["trigger"]))

    def test_export_without_images_fails(self):
        empty = self.library.create_character({"name": "空卡"})
        character = self.library.get_character(str(empty["id"]))
        with self.assertRaises(ValueError):
            self.bibles.export_lora(character)


if __name__ == "__main__":
    unittest.main(verbosity=2)

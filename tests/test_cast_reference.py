"""漫剧流水线里直接换参考图 / 换人物卡。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import EpisodeService  # noqa: E402
from darkroom.store import Library  # noqa: E402

NOW = "2026-01-01T00:00:00+08:00"


def make_episode() -> dict:
    return {
        "id": "ep0001",
        "title": "集市日",
        "chapter": "第一句。第二句。",
        "chapters": [],
        "summary": "",
        "visualStyle": "3D 国漫喜剧",
        "ratio": "16:9",
        "targetSeconds": 30,
        "cast": [
            {
                "index": 0,
                "name": "面包商贩",
                "people": ["男性中年"],
                "characterId": "",
                "referenceImageId": "",
                "status": "draft",
                "face": "",
                "hair": "",
                "body": "",
                "outfit": "",
                "appearance": "",
            }
        ],
        "beats": [],
        "scenes": [],
        "takes": [],
        "sentences": [],
        "warnings": [],
        "adaptationNotes": "",
        "status": "plan",
        "audio": False,
        "settings": {"styleKey": "gag3d", "targetSeconds": 30, "duration": 5, "ratio": "16:9"},
        "created": NOW,
        "updated": NOW,
    }


class CastReferenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-castref-")
        self.addCleanup(self.tmp.cleanup)
        self.config = Config(Path(self.tmp.name) / "vault")
        self.config.images_dir.mkdir(parents=True, exist_ok=True)
        (self.config.vault_dir / "characters").mkdir(parents=True, exist_ok=True)
        self.library = Library(self.config)
        self.service = EpisodeService(self.config, self.library)
        self.service._save(make_episode())

    def _add_image(self, image_id: str, style: str, seq: int) -> None:
        name = f"{seq:04d}-{image_id}.jpg"
        (self.config.images_dir / name).write_bytes(b"x")
        meta = {
            "id": image_id,
            "seq": seq,
            "file": name,
            "thumb": name,
            "title": image_id,
            "categories": {},
            "tags": [],
            "source": "seedream",
            "model": "test",
            "styleKey": style,
            "styleRevision": 0,
        }
        (self.config.images_dir / f"{seq:04d}-{image_id}.json").write_text(
            json.dumps(meta, ensure_ascii=False), encoding="utf-8"
        )
        self.library.reload(force=True)

    def _make_card(self, name: str, image_ids: list[str], base: str) -> str:
        created = self.library.create_character(
            {
                "name": name,
                "people": ["男性中年"],
                "face": "方脸，粗眉",
                "hair": "短发",
                "outfit": "围裙",
                "styleKey": "gag3d",
            }
        )
        character_id = str(created["id"])
        self.library.update_character(
            character_id, {"imageIds": image_ids, "baseImageId": base}
        )
        return character_id

    def test_set_reference_switches_project_image(self):
        self._add_image("i-old", "gag3d", 1)
        self._add_image("i-new", "gag3d", 2)
        character_id = self._make_card("面包商贩", ["i-old", "i-new"], "i-old")
        episode = self.service._load("ep0001")
        episode["cast"][0]["characterId"] = character_id
        self.service._save(episode)

        result = self.service.set_cast_reference("ep0001", 0, "i-new")
        member = result["cast"][0]
        self.assertEqual(member["referenceImageId"], "i-new")
        self.assertEqual(member["status"], "ready")
        card = self.library.get_character(character_id)
        self.assertEqual(card.base_image_id, "i-new", "同卡片的图要顺手把封面也换过去")

    def test_set_reference_rejects_placeholder(self):
        name = "0009-x.jpg"
        (self.config.images_dir / name).write_bytes(b"x")
        (self.config.images_dir / "0009-x.json").write_text(
            json.dumps(
                {
                    "id": "i-bad", "seq": 9, "file": name, "thumb": name,
                    "title": "占位", "source": "placeholder",
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        self.library.reload(force=True)
        with self.assertRaises(ValueError):
            self.service.set_cast_reference("ep0001", 0, "i-bad")

    def test_relink_to_another_card_copies_look(self):
        self._add_image("i-a", "gag3d", 1)
        character_id = self._make_card("摊主乙", ["i-a"], "i-a")
        result = self.service.relink_cast_character("ep0001", 0, character_id)
        member = result["cast"][0]
        self.assertEqual(member["characterId"], character_id)
        self.assertEqual(member["face"], "方脸，粗眉")
        self.assertEqual(member["referenceImageId"], "i-a")
        self.assertEqual(member["status"], "ready")


if __name__ == "__main__":
    unittest.main()

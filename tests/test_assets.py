"""Asset warehouse: codes, character binding, prompt expansion."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from darkroom.assets import AssetService, normalize_assets
from darkroom.config import Config
from darkroom.pipeline import EpisodeService
from darkroom.store import Character, Library


class AssetWarehouseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-assets-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.library = Library(self.config)
        self.assets = AssetService(self.config)
        self.episodes = EpisodeService(self.config, self.library)

    def tearDown(self):
        self.tmp.cleanup()

    def make_face(self, name: str = "清俊瓜子脸", **params) -> dict:
        return self.assets.create(
            {
                "category": "face",
                "name": name,
                "params": params or {"脸型": "瓜子脸", "眼型": "杏眼", "肤色": "冷白"},
            }
        )

    def test_codes_are_sequential_per_category(self):
        face = self.make_face()
        hair = self.assets.create({"category": "hair", "name": "束发", "params": {"发型": "高马尾"}})
        prop = self.assets.create({"category": "prop", "name": "缺角玉牌", "params": {"材质": "青玉"}})
        self.assertEqual(face["id"], "FACE-0001")
        self.assertEqual(hair["id"], "HAIR-0001")
        self.assertEqual(prop["id"], "PROP-0001")
        second = self.make_face("冷艳长脸", **{"脸型": "长脸"})
        self.assertEqual(second["id"], "FACE-0002")

    def test_prompt_defaults_from_params_and_search(self):
        face = self.make_face()
        self.assertIn("瓜子脸", face["prompt"])
        self.assertIn("杏眼", face["prompt"])
        found = self.assets.list(query="杏眼")
        self.assertEqual([item["id"] for item in found], ["FACE-0001"])
        summary = self.assets.summary()
        self.assertEqual(summary["counts"]["face"], 1)
        self.assertEqual(summary["categories"][0]["key"], "face")

    def test_update_and_delete(self):
        face = self.make_face()
        updated = self.assets.update(face["id"], {"name": "清冷瓜子脸", "summary": "改过的"})
        self.assertEqual(updated["name"], "清冷瓜子脸")
        self.assertEqual(self.assets.get(face["id"])["summary"], "改过的")
        self.assets.delete(face["id"])
        self.assertIsNone(self.assets.get(face["id"]))
        with self.assertRaises(KeyError):
            self.assets.delete("FACE-9999")

    def test_character_roundtrip_and_identity_change(self):
        face = self.make_face()
        hair = self.assets.create({"category": "hair", "name": "高马尾"})
        created = self.library.create_character(
            {
                "name": "陈凡",
                "appearance": "少年",
                "assets": {"face": face["id"], "hair": hair["id"]},
            }
        )
        stored = self.library.get_character(created["id"])
        self.assertEqual(stored.assets["face"], "FACE-0001")
        self.assertEqual(stored.assets["hair"], "HAIR-0001")
        self.assertEqual(created["assets"]["face"], "FACE-0001")
        code_before = stored.identity_code
        other = self.make_face("冷艳长脸", **{"脸型": "长脸"})
        self.library.update_character(
            created["id"], {"assets": {"face": other["id"], "hair": hair["id"]}}
        )
        code_after = self.library.get_character(created["id"]).identity_code
        self.assertNotEqual(code_before, code_after)

    def test_character_prompt_expands_assets(self):
        face = self.make_face()
        costume = self.assets.create(
            {"category": "costume", "name": "灰布短打", "params": {"形制": "短打", "主色": "灰"}}
        )
        character = Character(
            id="c0001",
            seq=1,
            name="陈凡",
            appearance="十七岁少年",
            style_key="semi",
            assets={"face": face["id"], "costumes": [costume["id"]]},
        )
        prompt = self.episodes._character_image_prompt(character, "semi")
        self.assertIn("瓜子脸", prompt)
        self.assertIn("短打", prompt)
        self.assertIn("2.5D", prompt)

    def test_scene_prompt_injects_character_assets(self):
        face = self.make_face()
        created = self.library.create_character(
            {"name": "陈凡", "appearance": "少年", "assets": {"face": face["id"]}}
        )
        episode = {
            "cast": [{"name": "陈凡", "characterId": created["id"]}],
            "settings": {"styleKey": "semi"},
            "visualStyle": "",
        }
        scene = {"id": "s1", "characters": ["陈凡"], "prompt": "雨夜站台。"}
        prompt = self.episodes._scene_prompt(episode, scene, [], lean=False)
        self.assertIn("角色资产（陈凡）", prompt)
        self.assertIn("瓜子脸", prompt)

    def test_normalize_assets_accepts_singular_keys(self):
        normalized = normalize_assets({"face": " FACE-1 ", "costume": "COST-1", "prop": ["PROP-1"]})
        self.assertEqual(normalized["face"], "FACE-1")
        self.assertEqual(normalized["costumes"], ["COST-1"])
        self.assertEqual(normalized["props"], ["PROP-1"])

    def test_identity_ignores_hair_and_costume(self):
        face = self.make_face()
        body = self.assets.create({"category": "body", "name": "清瘦", "params": {"体态": "清瘦"}})
        hair_a = self.assets.create({"category": "hair", "name": "束发", "params": {"发型": "高马尾"}})
        hair_b = self.assets.create({"category": "hair", "name": "披发", "params": {"发型": "披发"}})
        costume_a = self.assets.create({"category": "costume", "name": "短打", "params": {"形制": "短打"}})
        costume_b = self.assets.create({"category": "costume", "name": "长袍", "params": {"形制": "长袍"}})
        created = self.library.create_character(
            {
                "name": "陈凡",
                "people": ["少年"],
                "appearance": "十七岁少年",
                "assets": {"face": face["id"], "body": body["id"], "hair": hair_a["id"], "costumes": [costume_a["id"]]},
            }
        )
        identity = self.library.get_character(created["id"]).identity_code
        self.library.update_character(
            created["id"],
            {"assets": {"face": face["id"], "body": body["id"], "hair": hair_b["id"], "costumes": [costume_b["id"]]}},
        )
        self.assertEqual(self.library.get_character(created["id"]).identity_code, identity)
        other_face = self.make_face("冷艳长脸", **{"脸型": "长脸"})
        self.library.update_character(
            created["id"],
            {"assets": {"face": other_face["id"], "body": body["id"], "hair": hair_b["id"], "costumes": [costume_b["id"]]}},
        )
        self.assertNotEqual(self.library.get_character(created["id"]).identity_code, identity)

    def test_variant_code_and_base_card_roundtrip(self):
        face = self.make_face()
        body = self.assets.create({"category": "body", "name": "清瘦", "params": {"体态": "清瘦"}})
        hair = self.assets.create({"category": "hair", "name": "束发", "params": {"发型": "高马尾"}})
        costume = self.assets.create({"category": "costume", "name": "短打", "params": {"形制": "短打"}})
        created = self.library.create_character(
            {
                "name": "陈凡",
                "people": ["少年"],
                "appearance": "十七岁少年",
                "assets": {"face": face["id"], "body": body["id"], "hair": hair["id"], "costumes": [costume["id"]]},
            }
        )
        character = self.library.get_character(created["id"])
        self.assertEqual(character.base_code, f"{character.identity_code}@H00@C00")
        variant = {
            "code": character.variant_code(hair=hair["id"], costumes=[costume["id"]]),
            "imageId": "0001",
            "name": "雨夜短打",
            "hair": hair["id"],
            "costumes": [costume["id"]],
            "created": "2026-01-01T00:00:00+08:00",
        }
        self.assertTrue(variant["code"].startswith(character.identity_code + "@HAIR-"))
        self.library.update_character(
            created["id"], {"baseImageId": "0001", "variants": [variant]}
        )
        detail = self.library.character_detail(self.library.get_character(created["id"]))
        self.assertEqual(detail["baseImageId"], "0001")
        self.assertEqual(detail["variantCount"], 1)
        self.assertEqual(detail["baseCode"], character.base_code)
        fresh = Library(self.config)
        reread = fresh.get_character(created["id"])
        self.assertEqual(reread.base_image_id, "0001")
        self.assertEqual(len(reread.variants), 1)
        self.assertEqual(reread.variants[0]["code"], variant["code"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""Scene wardrobe: situation -> short, image-ready look drafts.

The wardrobe engine is pure rules — no provider, no key, no vault.  These tests
pin the parts that matter: scene matching, gender/age/era inference, the
conservative fallbacks, the "every scene can be drawn" invariant, and the
multiple wardrobe options each scene must offer.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.wardrobe import (  # noqa: E402
    ERAS,
    SCENES,
    design_look,
    detect_era,
    detect_gender,
    hair_length,
    is_child,
    match_scene,
    scene_catalog,
)

STYLE_WORDS = ("写实", "二次元", "漫画", "画风", "厚涂", "赛璐璐", "水墨", "Q 版")

FEMALE_LONG = {
    "name": "林晚",
    "people": ["少女"],
    "hair": "黑色长发及腰",
    "face": "清秀，眉眼温和",
    "body": "身高 165cm",
}
MALE_SHORT = {
    "name": "沈砚",
    "people": ["少年"],
    "hair": "黑色短发",
    "face": "冷峻",
}
CLASSICAL = {
    "name": "阿禾",
    "people": ["少年"],
    "hair": "黑发半束",
    "background": "江湖镖局的趟子手，穿长衫，佩剑",
}
REPUBLIC = {
    "name": "苏曼",
    "people": ["少女"],
    "hair": "黑色长卷发",
    "background": "民国上海滩的留学生，穿旗袍",
}
CHILD = {
    "name": "小满",
    "people": ["孩童"],
    "hair": "黑色短发",
    "body": "8 岁",
}
UNLABELLED = {"name": "无名", "hair": "", "face": "", "body": ""}


class DetectTests(unittest.TestCase):
    def test_gender_from_people(self):
        self.assertEqual(detect_gender(FEMALE_LONG), "female")
        self.assertEqual(detect_gender(MALE_SHORT), "male")
        self.assertEqual(detect_gender(UNLABELLED), "neutral")

    def test_gender_prefers_explicit_word(self):
        card = {"name": "林晚", "people": ["少女"], "background": "带着一个弟弟"}
        self.assertEqual(detect_gender(card), "female")

    def test_child(self):
        self.assertTrue(is_child(CHILD))
        self.assertFalse(is_child(MALE_SHORT))

    def test_era(self):
        self.assertEqual(detect_era(FEMALE_LONG), "modern")
        self.assertEqual(detect_era(CLASSICAL), "classical")
        self.assertEqual(detect_era(REPUBLIC), "republic")
        self.assertEqual(detect_era({"background": "星际舰队的机械师，义体", "hair": ""}), "scifi")

    def test_era_prefers_modern_when_only_one_ancient_word(self):
        card = {"background": "学校里有人说他像古人", "hair": ""}
        self.assertEqual(detect_era(card), "modern")

    def test_hair_length(self):
        self.assertEqual(hair_length(FEMALE_LONG), "long")
        self.assertEqual(hair_length(MALE_SHORT), "short")
        self.assertEqual(hair_length({"hair": ""}), "unknown")


class MatchTests(unittest.TestCase):
    def test_explicit_key_wins(self):
        scene, matched = match_scene("bath", "淋雨回家")
        self.assertEqual(scene["key"], "bath")
        self.assertIn("指定", matched)

    def test_free_text_longest_trigger(self):
        scene, _ = match_scene("", "他刚从浴室出来，头发还在滴水")
        self.assertEqual(scene["key"], "bath")

    def test_free_text_morning_beats_nothing(self):
        scene, _ = match_scene("", "清晨刚醒，窗帘没拉开")
        self.assertEqual(scene["key"], "morning")

    def test_no_match(self):
        scene, matched = match_scene("", "他在算一道很难的题")
        self.assertIsNone(scene)
        self.assertEqual(matched, "")


class CatalogTests(unittest.TestCase):
    def test_catalog_shape(self):
        catalog = scene_catalog()
        keys = [item["key"] for item in catalog["scenes"]]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual([item["key"] for item in catalog["eras"]], [item["key"] for item in ERAS])
        self.assertIn("bath", keys)
        for item in catalog["scenes"]:
            self.assertTrue(item["label"])
            self.assertTrue(item["group"])
            self.assertTrue(item["triggers"])
            self.assertIn("modern", item["eras"])
            self.assertGreaterEqual(item["optionCount"], 2)

    def test_every_scene_has_two_or_three_options(self):
        # The request: every scene must offer at least two looks per gender,
        # and the pajama/daily scenes three.
        for scene in SCENES:
            modern = scene["modern"]
            for gender, expected_min in (("female", 2), ("male", 2)):
                options = modern.get(gender) or []
                self.assertGreaterEqual(len(options), expected_min, f"{scene['key']}/{gender}")
                for part in options:
                    self.assertTrue(part["outfit"], scene["key"])
                    self.assertTrue(part["hair"], scene["key"])
                    self.assertTrue(part["state"], scene["key"])
                    self.assertTrue(part["label"], scene["key"])
        for key in ("base", "sleep"):
            scene = next(item for item in SCENES if item["key"] == key)
            self.assertEqual(len(scene["modern"]["female"]), 3, key)

    def test_every_scene_and_variant_designs(self):
        cards = (FEMALE_LONG, MALE_SHORT, CLASSICAL, CHILD, UNLABELLED)
        for scene in SCENES:
            for card in cards:
                for era in ("modern", "classical", "republic", "scifi"):
                    for option in range(4):
                        design = design_look(card, scene_key=scene["key"], era=era, option=option)
                        self.assertTrue(design["outfit"], f"{scene['key']}/{era}/{card['name']}")
                        self.assertTrue(design["hair"], f"{scene['key']}/{era}/{card['name']}")
                        self.assertTrue(design["state"], f"{scene['key']}/{era}/{card['name']}")

    def test_options_have_distinct_outfits(self):
        for scene in SCENES:
            for gender in ("female", "male"):
                options = scene["modern"].get(gender) or []
                outfits = [part["outfit"] for part in options]
                self.assertEqual(len(outfits), len(set(outfits)), f"{scene['key']}/{gender}")


class OptionTests(unittest.TestCase):
    def test_default_is_first_option(self):
        design = design_look(FEMALE_LONG, scene_key="sleep")
        self.assertEqual(design["optionIndex"], 0)
        self.assertEqual(design["outfit"], design["options"][0]["outfit"])

    def test_explicit_option(self):
        design = design_look(FEMALE_LONG, scene_key="sleep", option=2)
        self.assertEqual(design["optionIndex"], 2)
        self.assertEqual(design["outfit"], design["options"][2]["outfit"])
        self.assertNotEqual(design["outfit"], design["options"][0]["outfit"])

    def test_out_of_range_falls_back_to_first(self):
        for option in (-3, 99, "x", None):
            design = design_look(FEMALE_LONG, scene_key="sleep", option=option)
            self.assertEqual(design["optionIndex"], 0)

    def test_options_carry_labels_and_are_plural(self):
        design = design_look(FEMALE_LONG, scene_key="base")
        self.assertGreaterEqual(design["optionCount"], 3)
        self.assertEqual(len(design["options"]), design["optionCount"])
        for option in design["options"]:
            self.assertTrue(option["label"])
            self.assertTrue(option["promptLine"])


class DesignTests(unittest.TestCase):
    def test_bath_female_wet_hair_is_pinned(self):
        design = design_look(FEMALE_LONG, scene_key="bath")
        self.assertEqual(design["sceneKey"], "bath")
        self.assertIn("浴巾", design["outfit"])
        self.assertIn("湿", design["hair"])
        self.assertIn("鲨鱼夹", design["hair"] + design["accessories"])
        self.assertIn("赤脚", design["outfit"])

    def test_bath_male_uses_waist_towel(self):
        design = design_look(MALE_SHORT, scene_key="bath")
        self.assertIn("腰间", design["outfit"])
        self.assertNotIn("鲨鱼夹", design["hair"])

    def test_bath_short_hair_variant(self):
        card = {"name": "林晚", "people": ["少女"], "hair": "黑色短发"}
        design = design_look(card, scene_key="bath")
        self.assertIn("贴在耳廓", design["hair"])
        self.assertNotIn("水珠顺着发尾", design["hair"])

    def test_sleep_has_three_sets(self):
        design = design_look(FEMALE_LONG, scene_key="sleep")
        self.assertEqual(design["optionCount"], 3)
        outfits = " ".join(option["outfit"] for option in design["options"])
        self.assertIn("睡衣", outfits)
        self.assertIn("睡裙", outfits)
        self.assertIn("T 恤", outfits)

    def test_unlabelled_card_gets_conservative_bath(self):
        design = design_look(UNLABELLED, scene_key="bath")
        self.assertIn("浴袍", design["outfit"])
        self.assertNotIn("上身", design["outfit"])
        self.assertIn("没有写明性别", design["note"])

    def test_child_bath_is_fully_covered(self):
        design = design_look(CHILD, scene_key="bath")
        self.assertIn("浴袍", design["outfit"])
        self.assertIn("儿童", design["note"])
        for word in ("赤裸", "锁骨", "肩颈"):
            self.assertNotIn(word, design["outfit"])

    def test_classical_card_gets_chinese_bath(self):
        design = design_look(CLASSICAL, scene_key="bath")
        self.assertEqual(design["era"], "classical")
        self.assertIn("中衣", design["outfit"])
        self.assertEqual(design["lookName"], "古风出浴")

    def test_republic_falls_back_to_modern_with_tip(self):
        design = design_look(REPUBLIC, scene_key="bath")
        self.assertEqual(design["requestedEra"], "republic")
        self.assertEqual(design["era"], "modern")
        self.assertIn("民国版", design["note"])
        self.assertIn("旗袍", design["note"])

    def test_force_era(self):
        design = design_look(REPUBLIC, scene_key="bath", era="modern")
        self.assertEqual(design["era"], "modern")
        self.assertIn("浴巾", design["outfit"])

    def test_unknown_era_raises(self):
        with self.assertRaises(ValueError):
            design_look(FEMALE_LONG, scene_key="bath", era="宋朝")

    def test_free_text_fill(self):
        design = design_look(FEMALE_LONG, scene_text="刚从浴室出来")
        self.assertEqual(design["sceneKey"], "bath")
        self.assertIn("关键词", design["matchedBy"])

    def test_unmatched_text_falls_back_to_base(self):
        design = design_look(FEMALE_LONG, scene_text="他在算一道很难的题")
        self.assertEqual(design["sceneKey"], "base")
        self.assertIn("没认出", design["note"])

    def test_prompt_line_has_no_empty_seam(self):
        design = design_look(FEMALE_LONG, scene_key="rain")
        self.assertEqual(
            design["promptLine"],
            "；".join(item for item in (design["outfit"], design["hair"], design["accessories"]) if item),
        )
        self.assertNotIn("；；", design["promptLine"])

    def test_design_never_carries_style_words(self):
        for scene in SCENES:
            for option in range(len(scene["modern"]["female"])):
                design = design_look(FEMALE_LONG, scene_key=scene["key"], option=option)
                blob = design["promptLine"] + design["note"]
                for word in STYLE_WORDS:
                    self.assertNotIn(word, blob, f"{scene['key']}#{option} 带画风词 {word}")

    def test_scene_table_notes_are_short(self):
        for scene in SCENES:
            self.assertLessEqual(len(scene["note"]), 62, scene["key"])


if __name__ == "__main__":
    unittest.main()

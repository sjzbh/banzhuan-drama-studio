"""Parameter lab: one slider maps to one inspectable prompt fragment."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.lab import PRESETS, compose_fields, default_name, normalize_params, prompt_suffix  # noqa: E402
from darkroom.store import Character  # noqa: E402


class LabParameterTests(unittest.TestCase):
    def setUp(self):
        self.base = Character(
            id="c0007",
            seq=7,
            name="织雪",
            people=["少女"],
            tags=["女主"],
            one_liner="天才少女",
            face="清秀",
            hair="黑色长发",
            body="身形纤细",
            outfit="藏青校服",
            personality="傲娇",
            background="魔女学院",
            style_key="semi",
        )

    def test_original_preset_composes_exact_named_parts(self):
        values = normalize_params(PRESETS["原剧织雪"])
        fields = compose_fields(self.base, values, "织雪·原剧参考")
        self.assertIn("深棕色头发", fields["hair"])
        self.assertIn("低双丸子头", fields["hair"])
        self.assertIn("粉色缎带发饰", fields["hair"])
        self.assertIn("粉色针织开衫", fields["outfit"])
        self.assertIn("粉色蝴蝶结", fields["outfit"])
        self.assertIn("眉毛纤细", fields["face"])
        self.assertIn("眼睛偏大", fields["face"])
        self.assertIn("冷白皮", fields["face"])
        self.assertEqual(fields["name"], "织雪·原剧参考")
        self.assertEqual(fields["people"], ["少女"])
        self.assertIn("LAB参数", fields["notes"])

    def test_each_parameter_changes_its_own_fragment(self):
        thin = normalize_params({**PRESETS["原剧织雪"], "browThickness": 1})
        thick = normalize_params({**PRESETS["原剧织雪"], "browThickness": 3})
        thin_fields = compose_fields(self.base, thin, "细眉")
        thick_fields = compose_fields(self.base, thick, "粗眉")
        self.assertIn("眉毛纤细", thin_fields["face"])
        self.assertNotIn("眉毛略粗", thin_fields["face"])
        self.assertIn("眉毛略粗", thick_fields["face"])
        self.assertNotIn("眉毛纤细", thick_fields["face"])
        # Only the face text should move; outfit/hair stay put.
        self.assertEqual(thin_fields["outfit"], thick_fields["outfit"])
        self.assertEqual(thin_fields["hair"], thick_fields["hair"])

    def test_age_and_gender_overrides_derive_a_new_person(self):
        values = normalize_params({**PRESETS["原剧织雪"], "ageStage": 5, "gender": 1})
        fields = compose_fields(self.base, values, "织雪·老年男体")
        self.assertIn("老年", fields["face"])
        self.assertIn("男性", fields["face"])
        self.assertEqual(fields["people"], ["老年"])
        self.assertIn("LAB性别:男", fields["tags"])
        self.assertNotIn("女主", fields["tags"])

    def test_template_can_start_without_a_base_look(self):
        blank = Character(id="", seq=0, name="新角色", style_key="semi")
        fields = compose_fields(blank, normalize_params({"ageStage": 2, "gender": 1}), "沈砚·少年")
        self.assertIn("少年", fields["face"])
        self.assertIn("男性", fields["face"])
        self.assertTrue(fields["hair"])
        self.assertTrue(fields["outfit"])
        self.assertIn("女性化", fields["negative"])

    def test_young_male_preset_uses_short_hair_and_male_guard(self):
        values = normalize_params(PRESETS["青年男性"])
        fields = compose_fields(Character(id="", seq=0, name="新角色"), values, "青年男")
        self.assertIn("短发", fields["hair"])
        self.assertIn("男性", fields["face"])
        self.assertNotIn("长发", fields["hair"])

    def test_base_source_stays_out_of_prompt_and_body_moves_out_of_face(self):
        base = Character(
            id="c0036",
            seq=36,
            name="莉娜",
            face="漂亮清冷，身高178，身材瘦，胸有D罩杯，眼睛细长",
            body="",
            hair="深棕色长发",
            outfit="白色女仆装",
            appearance="原文：漂亮清冷，身高178，身材瘦，胸有D罩杯。深棕色长发，白色女仆装。",
        )
        fields = compose_fields(base, normalize_params({}), "莉娜·参数")
        # The source paragraph is kept for verification only; it must not be
        # concatenated with the parameter fragments.
        self.assertEqual(fields["appearance"], base.appearance)
        self.assertNotIn("原文：", fields["face"])
        self.assertNotIn("身高178", fields["face"])
        self.assertNotIn("胸有D罩杯", fields["face"])
        self.assertNotIn("漂亮清冷", fields["face"])
        self.assertIn("身高178", fields["body"])
        self.assertIn("胸有D罩杯", fields["body"])

    def test_default_render_params_stay_out_of_the_prompt(self):
        """默认档 = 跟随画风：背景/光/皮肤/眼神光不再各写一句，跟尾句抢同一格。"""
        fields = compose_fields(self.base, normalize_params({}), "默认档")
        self.assertEqual(fields["render"], "")
        self.assertEqual(prompt_suffix(fields), "")
        # 「圆脸」已写在年龄护栏里，「长睫毛」是部位词：都不再重复写
        male = compose_fields(self.base, normalize_params({"gender": 1}), "男性档")
        self.assertNotIn("长睫毛", male["negative"])
        self.assertNotIn("圆脸", male["negative"])
        self.assertIn("女性化", male["negative"])

        chosen = compose_fields(self.base, normalize_params({"background": 3}), "浅米底")
        self.assertIn("浅米色无缝背景", chosen["render"])
        self.assertIn("渲染参数：", prompt_suffix(chosen))

    def test_normalize_params_ignores_unknown_and_out_of_range(self):
        values = normalize_params({"browThickness": 9, "unknown": 1, "hairColor": "3"})
        self.assertNotEqual(values["browThickness"], 9)
        self.assertNotIn("unknown", values)
        self.assertEqual(values["hairColor"], 3)

    def test_default_name_contains_choices(self):
        values = normalize_params(PRESETS["原剧织雪"])
        name = default_name(self.base, values)
        self.assertIn("织雪", name)
        self.assertIn("细", name)
        self.assertIn("深棕", name)


if __name__ == "__main__":
    unittest.main(verbosity=2)

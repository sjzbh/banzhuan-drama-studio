"""视觉审核的判定逻辑：按「每个角色恰好一次」核对，路人只允许在背景。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.vision import VisualAuditor, judge, normalize_expression, normalize_look  # noqa: E402


def person(who, position="中景", facing=False, seated=False, desc=""):
    return {
        "who": who,
        "desc": desc,
        "position": position,
        "back": False,
        "facingCamera": facing,
        "seated": seated,
    }


def audit(people, facing_each_other=False, issues=None):
    return {
        "people": people,
        "count": len(people),
        "facingEachOther": facing_each_other,
        "issues": issues or [],
    }


class JudgeTests(unittest.TestCase):
    def test_all_characters_once_is_ok(self):
        result = judge(audit([person("星瑕"), person("织雪"), person("红发老师")]),
                       ["星瑕", "织雪", "红发老师"])
        self.assertTrue(result["ok"], result["problems"])

    def test_background_stranger_is_allowed(self):
        result = judge(audit([person("星瑕"), person("红发老师"), person("路人", "背景")]),
                       ["星瑕", "红发老师"])
        self.assertTrue(result["ok"])
        self.assertIn("路人", result["notes"][0])

    def test_foreground_stranger_is_rejected(self):
        result = judge(audit([person("星瑕"), person("红发老师"), person("路人", "前景", desc="后脑勺")]),
                       ["星瑕", "红发老师"])
        self.assertFalse(result["ok"])
        self.assertTrue(any("前景" in item for item in result["problems"]))

    def test_missing_character_is_rejected(self):
        result = judge(audit([person("星瑕"), person("红发老师")]), ["星瑕", "织雪", "红发老师"])
        self.assertFalse(result["ok"])
        self.assertTrue(any("织雪" in item and "没有出现" in item for item in result["problems"]))

    def test_duplicate_character_is_rejected_even_if_count_matches(self):
        # 本应 星瑕/织雪/老师 三人，但织雪的位置被星瑕顶替 → 人数刚好 3，角色错了
        people = [person("星瑕"), person("星瑕"), person("红发老师")]
        result = judge(audit(people), ["星瑕", "织雪", "红发老师"])
        self.assertFalse(result["ok"])
        self.assertTrue(any("星瑕" in item and "重复" in item for item in result["problems"]))
        self.assertTrue(any("织雪" in item and "没有出现" in item for item in result["problems"]))

    def test_facing_camera_is_rejected_unless_allowed(self):
        people = [person("星瑕", facing=True), person("红发老师")]
        self.assertFalse(judge(audit(people), ["星瑕", "红发老师"])["ok"])
        self.assertTrue(
            judge(audit(people), ["星瑕", "红发老师"], allow_facing_camera=True)["ok"]
        )

    def test_two_seated_facing_each_other_is_rejected(self):
        people = [person("星瑕", seated=True), person("红发老师", seated=True)]
        result = judge(audit(people, facing_each_other=True), ["星瑕", "红发老师"])
        self.assertFalse(result["ok"])
        self.assertTrue(any("对坐" in item for item in result["problems"]))

    def test_one_seated_one_standing_is_fine(self):
        people = [person("星瑕", seated=True), person("红发老师", seated=False)]
        result = judge(audit(people, facing_each_other=True), ["星瑕", "红发老师"])
        self.assertTrue(result["ok"], result["problems"])


class LookParseTests(unittest.TestCase):
    def test_normalize_look_keeps_known_fields_and_trims(self):
        result = normalize_look(
            {
                "face": "  清秀，眼睛细长  ",
                "hair": "黑色短发",
                "body": "",
                "outfitTop": "藏青校服",
                "unknown": "忽略",
            }
        )
        self.assertEqual(result["face"], "清秀，眼睛细长")
        self.assertEqual(result["hair"], "黑色短发")
        self.assertEqual(result["body"], "")
        self.assertEqual(result["outfitTop"], "藏青校服")
        self.assertNotIn("unknown", result)
        self.assertEqual(len(result), 8)

    def test_describe_look_uses_vision_json(self):
        import tempfile

        from PIL import Image

        with tempfile.TemporaryDirectory(prefix="look-") as tmp:
            path = Path(tmp) / "ref.png"
            Image.new("RGB", (16, 16), (100, 80, 60)).save(path)
            auditor = VisualAuditor.__new__(VisualAuditor)
            auditor.key = "test"
            auditor._chat = lambda prompt, encoded, budget: '{"face":"清秀","hair":"黑发","unknown":"x"}'
            look = auditor.describe_look(path)
        self.assertEqual(look["face"], "清秀")
        self.assertEqual(look["hair"], "黑发")
        self.assertNotIn("unknown", look)
        self.assertEqual(len(look), 8)


class ExpressionTests(unittest.TestCase):
    def test_keeps_known_values(self):
        data = normalize_expression(
            {"emotion": "愤怒", "intensity": 9, "devices": ["白眼", "乱写"], "confidence": 1.7}
        )
        self.assertEqual(data["emotion"], "愤怒")
        self.assertEqual(data["intensity"], 5)
        self.assertEqual(data["devices"], ["白眼"])
        self.assertEqual(data["confidence"], 1.0)

    def test_unknown_emotion_falls_back(self):
        data = normalize_expression({"emotion": "暴躁", "intensity": "x"})
        self.assertEqual(data["emotion"], "不确定")
        self.assertEqual(data["intensity"], 3)
        self.assertEqual(data["devices"], [])

    def test_missing_fields_are_defaults(self):
        data = normalize_expression({})
        self.assertEqual(data["emotion"], "不确定")
        self.assertEqual(data["evidence"], "")


if __name__ == "__main__":
    unittest.main(verbosity=2)

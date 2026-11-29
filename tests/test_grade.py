"""多维度评级：先过门槛，再同级比较。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.scoring import grade_shot, requested_shot_size, size_distance  # noqa: E402


def row(identity=95.0, size="中景", palette=85.0, faces=4, expected=1):
    return {
        "identity": {"avg": identity} if identity is not None else None,
        "shotSize": {"label": size, "faceRatio": 0.1},
        "palette": {"avg": palette},
        "presence": {"expected": expected, "framesWithFace": faces},
    }


class GradeTests(unittest.TestCase):
    def test_exact_size_and_identity_is_grade_a(self):
        result = grade_shot(row(identity=82.0, size="中景"), "中景")
        self.assertEqual(result["grade"], "A")
        self.assertEqual(result["failed"], [])

    def test_high_identity_with_wrong_framing_cannot_win(self):
        # 99 分的脸 + 全景，但这一镜要中景 → 只能是 B
        result = grade_shot(row(identity=99.0, size="全景"), "中景")
        self.assertEqual(result["grade"], "B")
        self.assertIn("景别", result["failed"])

    def test_middling_identity_is_c(self):
        result = grade_shot(row(identity=70.0, size="中景"), "中景")
        self.assertEqual(result["grade"], "C")

    def test_low_identity_is_f(self):
        result = grade_shot(row(identity=45.0, size="中景"), "中景")
        self.assertEqual(result["grade"], "F")

    def test_expected_people_but_no_face_is_f(self):
        result = grade_shot(row(identity=None, faces=0, expected=1), "中景")
        self.assertEqual(result["grade"], "F")

    def test_empty_shot_without_characters_is_not_penalised(self):
        result = grade_shot(row(identity=None, faces=0, expected=0), "")
        self.assertNotEqual(result["grade"], "F")

    def test_composite_is_only_for_ordering_inside_grade(self):
        a = grade_shot(row(identity=99.0, size="全景"), "中景")
        b = grade_shot(row(identity=82.0, size="中景"), "中景")
        self.assertGreater(a["composite"], b["composite"])
        self.assertEqual((a["grade"], b["grade"]), ("B", "A"))


class SizeHelperTests(unittest.TestCase):
    def test_requested_size_prefers_longest_match(self):
        self.assertEqual(requested_shot_size("双人中近景，机位略低"), "中近景")
        self.assertEqual(requested_shot_size("中景过肩"), "中景")
        self.assertEqual(requested_shot_size("大远景航拍"), "大远景")
        self.assertEqual(requested_shot_size("没有写景别"), "")

    def test_distance(self):
        self.assertEqual(size_distance("中景", "中景"), 0)
        self.assertEqual(size_distance("全景", "中景"), 1)
        self.assertEqual(size_distance("远景", "特写"), 5)
        self.assertEqual(size_distance("", "中景"), 9)


if __name__ == "__main__":
    unittest.main(verbosity=2)

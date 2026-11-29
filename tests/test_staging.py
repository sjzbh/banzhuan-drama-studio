"""几何级调度检查：同一角色被画两次 / 陌生人。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.scoring import staging_from_owners  # noqa: E402


class StagingTests(unittest.TestCase):
    def test_same_character_twice_is_duplicate(self):
        owners = [(0, "星瑕", 0.52, 0.12), (1, "星瑕", 0.47, 0.08)]
        result = staging_from_owners(owners)
        self.assertTrue(result["duplicate"])
        self.assertEqual(result["perOwner"]["星瑕"], 2)

    def test_two_different_characters_is_fine(self):
        owners = [(0, "星瑕", 0.55, 0.2), (1, "红发老师", 0.51, 0.15)]
        result = staging_from_owners(owners)
        self.assertFalse(result["duplicate"])

    def test_weak_match_is_a_stranger_not_a_duplicate(self):
        owners = [(0, "星瑕", 0.55, 0.2), (1, "星瑕", 0.18, 0.01)]
        result = staging_from_owners(owners)
        self.assertFalse(result["duplicate"])
        self.assertEqual(result["strangers"], 1)

    def test_close_call_does_not_count_as_identity(self):
        # 两分只差 0.01，属于「说不清是谁」，不应算成同一个人两次
        owners = [(0, "星瑕", 0.40, 0.01), (1, "星瑕", 0.39, 0.0)]
        self.assertFalse(staging_from_owners(owners)["duplicate"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

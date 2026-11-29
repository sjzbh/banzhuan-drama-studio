"""重跑计划的纯逻辑：不装模型、不花钱也能测。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.retry import plan_retries  # noqa: E402


def row(scene_id: str, verdict: str, **extra) -> dict:
    base = {
        "sceneId": scene_id,
        "beatIndex": 1,
        "verdict": verdict,
        "seconds": 4,
        "retries": 0,
        "identity": {"avg": 40.0},
        "palette": {"avg": 80.0},
        "styleHint": False,
        "notes": [],
    }
    base.update(extra)
    return base


class PlanRetriesTests(unittest.TestCase):
    def test_ok_is_left_alone(self):
        plan = plan_retries([row("s1", "ok")])
        self.assertEqual(plan["targets"], [])
        self.assertEqual(plan["skipped"], [])

    def test_fail_is_retried_and_costed(self):
        plan = plan_retries([row("s3", "fail")], price_per_second=1.5)
        self.assertEqual([item["sceneId"] for item in plan["targets"]], ["s3"])
        self.assertEqual(plan["targets"][0]["costYuan"], 6.0)
        self.assertEqual(plan["estimatedCostYuan"], 6.0)
        self.assertEqual(plan["totalSeconds"], 4)

    def test_warn_needs_opt_in(self):
        plan = plan_retries([row("s3", "warn")])
        self.assertEqual(plan["targets"], [])
        self.assertEqual(plan["skipped"][0]["sceneId"], "s3")
        opted = plan_retries([row("s3", "warn")], include_warn=True)
        self.assertEqual(len(opted["targets"]), 1)

    def test_style_mismatch_is_never_retried(self):
        # 跨画风时重跑等于给数据问题交学费——必须拦住。
        plan = plan_retries([row("s4", "fail", styleHint=True)])
        self.assertEqual(plan["targets"], [])
        self.assertIn("跨画风", plan["skipped"][0]["reason"])

    def test_retry_cap_is_respected(self):
        plan = plan_retries([row("s5", "fail", retries=1)], max_retries=1)
        self.assertEqual(plan["targets"], [])
        self.assertIn("上限", plan["skipped"][0]["reason"])

    def test_no_material_is_skipped_not_scored(self):
        plan = plan_retries([row("s6", "no-material", identity=None)])
        self.assertEqual(plan["targets"], [])
        self.assertEqual(plan["skipped"][0]["reason"], "没有可评素材")

    def test_unknown_verdict_is_not_a_retry(self):
        plan = plan_retries([row("s7", "unknown")])
        self.assertEqual(plan["targets"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)

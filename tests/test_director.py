"""Director knowledge base + deterministic action coverage tests."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.config import Config  # noqa: E402
from darkroom.director import (  # noqa: E402
    action_plan_for_beat,
    format_action_plan,
    format_rules,
    rules_for,
)
from darkroom.pipeline import EpisodeService  # noqa: E402
from darkroom.store import Library  # noqa: E402


class DirectorKnowledgeTests(unittest.TestCase):
    def test_breach_grab_carry_is_recognised(self):
        beat = {
            "title": "破门抢人",
            "summary": "老师踹门而入，抄起星瑕扛上肩，又夹住织雪带走。",
            "intent": "强行带走两人",
            "productionMode": "action",
            "targetDuration": 20,
        }
        plan = action_plan_for_beat(beat)
        self.assertIsNotNone(plan)
        self.assertEqual(plan["id"], "breach_grab_carry")
        self.assertGreaterEqual(plan["minCoverage"], 4)
        self.assertEqual(plan["coverage"][0]["function"], "establishing")
        self.assertIn("门", plan["coverage"][0]["content"])
        text = format_action_plan(plan)
        self.assertIn("破门抢人", text)
        self.assertIn("至少 4 个 coverage", text)

    def test_generic_kidnapping_does_not_force_breach_template(self):
        beat = {
            "title": "万米高空上的绑架",
            "summary": "绑架发生后两人被控制在机舱里。",
            "productionMode": "action",
        }
        self.assertIsNone(action_plan_for_beat(beat))

    def test_montage_does_not_force_action_template(self):
        beat = {
            "title": "万米高空上的绑架",
            "summary": "闪回几分钟前老师踢开家门、把两人扛走；现在她在飞行器里推来气泡水。",
            "productionMode": "montage",
        }
        self.assertIsNone(action_plan_for_beat(beat))

    def test_rules_include_axis_and_one_action(self):
        beat = {
            "title": "对话",
            "summary": "两人对话",
            "productionMode": "dialogue",
            "dialogue": [{"line": "你来了。"}],
        }
        rules = rules_for(beat, limit=12)
        ids = {rule["id"] for rule in rules}
        self.assertIn("grammar-180", ids)
        self.assertIn("coverage-one-action", ids)
        self.assertIn("dialogue-natural", ids)
        self.assertIn("机位", format_rules(beat, limit=12))

    def test_under_split_action_coverage_is_rebuilt(self):
        with tempfile.TemporaryDirectory(prefix="darkroom-director-") as tmp:
            config = Config(Path(tmp) / "vault")
            library = Library(config)
            service = EpisodeService(config, library)
            beat = {
                "title": "破门抢人",
                "summary": "破门、抄起星瑕、夹住织雪、冲出楼道",
                "targetDuration": 20,
            }
            plan = action_plan_for_beat(beat)
            director = {
                "coverage": [
                    {
                        "function": "action",
                        "content": "老师一镜完成破门抓人扛人冲出。",
                        "actionKey": "one_shot",
                        "duration": 20,
                    }
                ]
            }
            result = service._ensure_action_coverage(director, plan, beat)
            self.assertEqual(len(result["coverage"]), plan["minCoverage"])
            self.assertEqual(result["coverage"][0]["function"], "establishing")
            self.assertEqual(result["plannedSeconds"], 20)


if __name__ == "__main__":
    unittest.main(verbosity=2)

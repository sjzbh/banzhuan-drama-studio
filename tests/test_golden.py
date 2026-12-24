"""黄金集离线回归：固定夹具、稳定报告与期望比对。

Run:  python -m unittest tests.test_golden -v
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.golden import (  # noqa: E402
    DEFAULT_GOLDEN_DIR,
    compare_report,
    load_json,
    run_regression,
)


def _snapshot(root: Path) -> dict[str, str]:
    files: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            files[path.relative_to(root).as_posix()] = hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
    return files


class GoldenRegressionTests(unittest.TestCase):
    def test_report_matches_expected(self):
        report = run_regression(DEFAULT_GOLDEN_DIR)
        expected = load_json(DEFAULT_GOLDEN_DIR / "expected.json")
        self.assertEqual(compare_report(report, expected), [])

    def test_report_is_stable_between_runs(self):
        first = run_regression(DEFAULT_GOLDEN_DIR)
        second = run_regression(DEFAULT_GOLDEN_DIR)
        self.assertEqual(first, second)
        self.assertEqual(
            json.dumps(first, ensure_ascii=False, sort_keys=True),
            json.dumps(second, ensure_ascii=False, sort_keys=True),
        )

    def test_key_metrics_are_present(self):
        report = run_regression(DEFAULT_GOLDEN_DIR)
        self.assertEqual(report["schemaVersion"], 1)

        costs = report["costs"]
        self.assertEqual(costs["episodeId"], "ep-golden")
        self.assertEqual(costs["events"], 6)
        self.assertAlmostEqual(costs["spendTotalYuan"], 30.84, places=4)
        self.assertEqual(costs["generatedSeconds"], 20.0)
        self.assertEqual(costs["usableSeconds"], 3.5)
        self.assertAlmostEqual(costs["yuanPerUsableSecond"], 8.8114, places=4)
        self.assertAlmostEqual(costs["yuanPerMinute"], 528.69, places=2)
        self.assertEqual(costs["video"]["attempts"], 4)
        self.assertEqual(costs["video"]["rerolls"], 1)
        self.assertAlmostEqual(costs["video"]["reworkRate"], 0.25, places=4)

        preflight = report["quality"]["preflight"]
        delivery = report["quality"]["delivery"]
        self.assertTrue(preflight["ready"])
        self.assertEqual(preflight["errors"], 0)
        self.assertEqual(preflight["warnings"], 1)
        self.assertEqual(preflight["issueCounts"], {"unknown_license": 1})
        self.assertFalse(delivery["ready"])
        self.assertEqual(delivery["errors"], 4)
        self.assertEqual(
            delivery["issueCounts"],
            {
                "missing_final": 1,
                "scene_not_rendered": 1,
                "unknown_license": 1,
                "video_missing": 1,
            },
        )

        summary = report["scoring"]["summary"]
        self.assertEqual(summary["count"], 8)
        self.assertEqual(summary["grades"], {"A": 1, "B": 3, "C": 2, "F": 2})
        self.assertEqual(summary["identityEligible"], 7)
        self.assertEqual(summary["identityHits"], 4)
        self.assertAlmostEqual(summary["identityHitRate"], 0.5714, places=4)
        grades = {row["id"]: row["grade"] for row in report["scoring"]["shots"]}
        self.assertEqual(grades["b_size"], "B")
        self.assertEqual(grades["c_empty"], "C")
        failed = {row["id"]: row["failed"] for row in report["scoring"]["shots"]}
        self.assertIn("景别", failed["b_size"])
        self.assertIn("在场", failed["f_missing"])

        motion = {case["id"]: case for case in report["motion"]["cases"]}
        self.assertEqual(
            set(motion), {"early_action", "late_action", "settle", "still", "noise_spike"}
        )
        self.assertTrue(motion["late_action"]["lateOnset"])
        self.assertAlmostEqual(motion["late_action"]["onset"], 3.75, places=2)
        self.assertLess(motion["late_action"]["usableRatio"], 0.3)
        self.assertFalse(motion["still"]["moving"])
        self.assertFalse(motion["noise_spike"]["moving"])

        pairs = {row["id"]: row for row in report["keyframes"]["pairs"]}
        self.assertEqual(pairs["identical"]["verdict"], "一致")
        self.assertEqual(pairs["detail_change"]["verdict"], "有差异")
        self.assertEqual(pairs["drift"]["verdict"], "差异大")
        self.assertLess(pairs["drift"]["score"], 0.68)
        palette = {row["id"]: row["score"] for row in report["keyframes"]["palette"]}
        self.assertGreaterEqual(palette["matches"], 90.0)
        self.assertLessEqual(palette["mismatch"], 60.0)

        contracts = report["contracts"]
        self.assertEqual(contracts["episodeId"], "ep-golden")
        self.assertEqual(contracts["issues"], [])
        csummary = contracts["summary"]
        self.assertEqual(csummary["sceneCount"], 2)
        self.assertEqual(csummary["inferredContracts"], 2)
        self.assertEqual(csummary["declaredContracts"], 0)
        self.assertEqual(csummary["errors"], 0)
        self.assertEqual(csummary["warnings"], 0)
        for key in (
            "timeJumps",
            "wardrobeChanges",
            "propChanges",
            "axisFlips",
            "locationJumps",
            "anchorDrifts",
            "frameDrifts",
        ):
            self.assertEqual(csummary[key], 0)
        contract_scenes = {row["id"]: row for row in contracts["scenes"]}
        self.assertEqual(contract_scenes["s1"]["source"], "inferred")
        self.assertEqual(contract_scenes["s1"]["shotSize"], "中景")
        self.assertEqual(contract_scenes["s1"]["focalLengthMm"], 35)
        self.assertEqual(contract_scenes["s1"]["cameraMove"], "push_in")
        self.assertEqual(contract_scenes["s1"]["timeOfDay"], "night")
        self.assertEqual(contract_scenes["s2"]["shotSize"], "中近景")
        self.assertEqual(contract_scenes["s2"]["focalLengthMm"], 50)
        self.assertEqual(contract_scenes["s2"]["timeOfDay"], "unknown")
        self.assertEqual([row["id"] for row in contracts["ledger"]], ["s1", "s2"])
        self.assertEqual(contracts["ledger"][0]["locationId"], "SCN-0001")
        self.assertEqual(contracts["ledger"][0]["cast"][0]["name"], "织雪")

    def test_fixture_directory_stays_read_only(self):
        before = _snapshot(DEFAULT_GOLDEN_DIR)
        run_regression(DEFAULT_GOLDEN_DIR)
        after = _snapshot(DEFAULT_GOLDEN_DIR)
        self.assertEqual(before, after)

    def test_cli_json_and_human_output(self):
        script = str(ROOT / "tools" / "golden_regression.py")
        as_json = subprocess.run(
            [sys.executable, script, "--json"],
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(as_json.returncode, 0, as_json.stderr)
        parsed = json.loads(as_json.stdout)
        self.assertEqual(parsed, run_regression(DEFAULT_GOLDEN_DIR))
        self.assertIn("PASS", as_json.stderr)

        human = subprocess.run(
            [sys.executable, script],
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(human.returncode, 0, human.stderr)
        self.assertIn("结果：PASS", human.stdout)
        self.assertIn("元/可用秒", human.stdout)
        self.assertIn("[镜头契约]", human.stdout)
        self.assertIn("[身份/评级]", human.stdout)
        self.assertIn("[可用窗口]", human.stdout)

    def test_cli_fails_when_expected_regresses(self):
        with tempfile.TemporaryDirectory(prefix="darkroom-golden-cli-") as tmp:
            golden = Path(tmp) / "golden"
            shutil.copytree(DEFAULT_GOLDEN_DIR, golden)
            expected_path = golden / "expected.json"
            expected = json.loads(expected_path.read_text(encoding="utf-8"))
            expected["costs"]["spendTotalYuan"] = 999.0
            expected_path.write_text(
                json.dumps(expected, ensure_ascii=False, indent=2), encoding="utf-8"
            )

            proc = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "tools" / "golden_regression.py"),
                    "--golden",
                    str(golden),
                    "--json",
                ],
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(proc.returncode, 1, proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertAlmostEqual(payload["costs"]["spendTotalYuan"], 30.84, places=4)
            self.assertIn("FAIL", proc.stderr)
            self.assertIn("report.costs.spendTotalYuan", proc.stderr)

    def test_cli_missing_expected_returns_2(self):
        with tempfile.TemporaryDirectory(prefix="darkroom-golden-missing-") as tmp:
            golden = Path(tmp) / "golden"
            shutil.copytree(DEFAULT_GOLDEN_DIR, golden)
            (golden / "expected.json").unlink()
            proc = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "tools" / "golden_regression.py"),
                    "--golden",
                    str(golden),
                ],
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(proc.returncode, 2)
            self.assertIn("无法读取期望文件", proc.stderr)


class CompareReportTests(unittest.TestCase):
    def test_subset_and_tolerance(self):
        actual = {"a": 1.00001, "b": {"c": True, "extra": 1}, "list": [1, 2]}
        expected = {"a": 1.0, "b": {"c": True}}
        self.assertEqual(compare_report(actual, expected), [])
        diffs = compare_report({"a": 1.2}, {"a": 1.0})
        self.assertTrue(any("report.a" in line for line in diffs))

    def test_ranges(self):
        self.assertEqual(compare_report({"score": 0.95}, {"score": {"min": 0.9, "max": 1.0}}), [])
        low = compare_report({"score": 0.5}, {"score": {"min": 0.9}})
        high = compare_report({"score": 1.2}, {"score": {"max": 1.0}})
        self.assertTrue(any("下限" in line for line in low))
        self.assertTrue(any("上限" in line for line in high))
        wrong_type = compare_report({"score": True}, {"score": {"min": 0.9}})
        self.assertTrue(wrong_type)

    def test_bool_is_not_number(self):
        self.assertTrue(compare_report({"ok": 1}, {"ok": True}))
        self.assertTrue(compare_report({"value": True}, {"value": 1}))

    def test_id_lists_align_and_detect_missing(self):
        actual = {"rows": [{"id": "b", "n": 2}, {"id": "a", "n": 1}]}
        expected = {"rows": [{"id": "a", "n": 1}, {"id": "b", "n": 2}]}
        self.assertEqual(compare_report(actual, expected), [])
        missing = compare_report(actual, {"rows": [{"id": "c", "n": 1}]})
        self.assertTrue(any("id 集合不一致" in line for line in missing))

    def test_plain_lists_compare_elementwise(self):
        self.assertEqual(compare_report({"use": [0.0, 3.8]}, {"use": [0.0, 3.8]}), [])
        self.assertTrue(compare_report({"use": [0.0, 3.8]}, {"use": [0.0, 4.0]}))


if __name__ == "__main__":
    unittest.main(verbosity=2)

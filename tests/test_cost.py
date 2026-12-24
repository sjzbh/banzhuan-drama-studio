"""成本账本与单集成本报告：单价可配置、元/可用秒、每分钟成片、重抽/返工率。

Run:  python -m unittest tests.test_cost -v
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.config import Config  # noqa: E402
from darkroom.cost import CostService, DEFAULT_PRICES, format_report  # noqa: E402
from darkroom.pipeline import EpisodeService  # noqa: E402
from darkroom.store import Library  # noqa: E402


def make_episode() -> dict:
    return {
        "id": "ep0001",
        "title": "成本测试集",
        "finalDuration": 0,
        "scenes": [
            {
                "id": "s1",
                "duration": 5,
                "selected": True,
                "videoFile": "s1.mp4",
                "useWindow": {"start": 1.0, "end": 2.5},
            },
            {
                "id": "s2",
                "duration": 10,
                "selected": True,
                "segments": [
                    {
                        "segmentId": "seg1",
                        "duration": 5,
                        "frameSeconds": 1.0,
                        "videoFile": "segment-02-seg1-t.mp4",
                    },
                    {
                        "segmentId": "seg2",
                        "duration": 5,
                        "frameSeconds": 1.0,
                        "videoFile": "segment-02-seg2-t.mp4",
                    },
                ],
            },
        ],
    }


class CostLedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-cost-")
        self.addCleanup(self.tmp.cleanup)
        self.config = Config(Path(self.tmp.name) / "vault")
        self.costs = CostService(self.config)

    def test_record_stores_price_seconds_and_amount(self):
        image = self.costs.record(
            "image", provider="ark", model="seedream", units=3, episode_id="ep0001"
        )
        video = self.costs.record(
            "video",
            provider="ark",
            model="seedance",
            units=1,
            episode_id="ep0001",
            scene_id="s1",
            seconds=5,
        )
        self.assertEqual(image["metadata"]["unitPrice"], DEFAULT_PRICES["image"])
        self.assertEqual(image["metadata"]["amountYuan"], 0.75)
        self.assertEqual(video["metadata"]["billableSeconds"], 5.0)
        self.assertEqual(video["metadata"]["amountYuan"], 7.5)

        summary = self.costs.summary("ep0001")
        self.assertEqual(summary["events"], 2)
        self.assertEqual(summary["totals"], {"image": 3, "video": 1})
        self.assertEqual(summary["byProvider"], {"ark": 4})
        self.assertEqual(summary["billable"]["videoSeconds"], 5.0)
        self.assertAlmostEqual(summary["spend"]["totalYuan"], 8.25, places=4)
        self.assertAlmostEqual(summary["spend"]["byKind"]["image"], 0.75, places=4)
        self.assertAlmostEqual(summary["spend"]["byKind"]["video"], 7.5, places=4)
        self.assertEqual(summary["estimatedEvents"], 0)

    def test_record_accepts_explicit_price_and_metadata_seconds(self):
        event = self.costs.record(
            "video",
            units=1,
            seconds=4,
            price=2.0,
            episode_id="ep0001",
            scene_id="s1",
        )
        self.assertEqual(event["metadata"]["unitPrice"], 2.0)
        self.assertEqual(event["metadata"]["amountYuan"], 8.0)
        # 短视频路径把秒数放在 metadata 里：一样能算钱。
        another = self.costs.record(
            "video",
            units=1,
            metadata={"seconds": 6},
            episode_id="ep0001",
            scene_id="s2",
        )
        self.assertEqual(another["metadata"]["billableSeconds"], 6.0)
        self.assertEqual(another["metadata"]["amountYuan"], 9.0)

    def test_legacy_events_stay_readable_and_use_configured_prices(self):
        self.config.save_settings(
            {"costPrices": {"image": 0.5, "video": 2.0, "audio": -1, "bogus": 3}}
        )
        self.assertEqual(
            self.config.public_settings()["costPrices"], {"image": 0.5, "video": 2.0}
        )
        self.assertEqual(self.costs.prices()["video"], 2.0)
        self.assertEqual(self.costs.prices()["audio"], DEFAULT_PRICES["audio"])

        legacy = [
            {
                "at": "2026-01-01T00:00:00+08:00",
                "kind": "image",
                "provider": "ark",
                "model": "seedream",
                "units": 2,
                "episodeId": "epL",
                "sceneId": "",
                "label": "",
                "metadata": {},
            },
            {
                "at": "2026-01-01T00:00:01+08:00",
                "kind": "video",
                "provider": "ark",
                "model": "seedance",
                "units": 1,
                "episodeId": "epL",
                "sceneId": "s1",
                "label": "",
                "metadata": {},
            },
        ]
        with self.costs.path.open("a", encoding="utf-8") as handle:
            for event in legacy:
                handle.write(json.dumps(event, ensure_ascii=False) + "\n")

        summary = self.costs.summary("epL")
        self.assertEqual(summary["totals"], {"image": 2, "video": 1})
        self.assertEqual(summary["estimatedEvents"], 2)
        # 旧视频事件没有秒数：按 default_video_duration(5s) 估。
        self.assertEqual(summary["billable"]["videoSeconds"], 5.0)
        self.assertAlmostEqual(summary["spend"]["byKind"]["image"], 1.0, places=4)
        self.assertAlmostEqual(summary["spend"]["byKind"]["video"], 10.0, places=4)
        self.assertAlmostEqual(summary["spend"]["totalYuan"], 11.0, places=4)

        # 旧事件按读取时配置算；新事件锁住写入时单价。
        self.costs.record("video", units=1, seconds=4, episode_id="epL", scene_id="s2")
        after = self.costs.summary("epL")
        self.assertAlmostEqual(after["spend"]["byKind"]["video"], 18.0, places=4)
        self.assertEqual(after["estimatedEvents"], 2)


class EpisodeCostReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-cost-report-")
        self.addCleanup(self.tmp.cleanup)
        self.config = Config(Path(self.tmp.name) / "vault")
        self.costs = CostService(self.config)
        self.episode = make_episode()
        for _ in range(2):
            self.costs.record(
                "video",
                provider="ark",
                units=1,
                episode_id="ep0001",
                scene_id="s1",
                seconds=5,
            )
        self.costs.record(
            "video", provider="ark", units=1, episode_id="ep0001", scene_id="s2:seg1", seconds=5
        )
        self.costs.record(
            "video", provider="ark", units=1, episode_id="ep0001", scene_id="s2:seg2", seconds=5
        )
        self.costs.record("image", provider="ark", units=3, episode_id="ep0001")

    def test_unit_economics_from_use_window_and_segments(self):
        report = self.costs.episode_report(self.episode)
        # s1 useWindow 1.5s + seg1 帧距 1.0s + seg2 帧距 1.0s
        self.assertAlmostEqual(report["usableSeconds"], 3.5, places=3)
        self.assertAlmostEqual(report["finalSeconds"], 3.5, places=3)
        self.assertAlmostEqual(report["generatedSeconds"], 20.0, places=3)
        self.assertAlmostEqual(report["usableRatio"], 0.175, places=4)
        self.assertAlmostEqual(report["spend"]["totalYuan"], 30.75, places=4)
        self.assertAlmostEqual(report["yuanPerUsableSecond"], 8.7857, places=4)
        self.assertAlmostEqual(report["yuanPerMinute"], 527.14, places=2)
        self.assertEqual(report["video"]["attempts"], 4)
        self.assertEqual(report["video"]["rerolls"], 1)
        self.assertAlmostEqual(report["video"]["reworkRate"], 0.25, places=4)
        self.assertEqual(report["video"]["plannedClips"], 3)
        self.assertEqual(report["video"]["usableClips"], 3)

        text = format_report(report)
        self.assertIn("ep0001 成本报告", text)
        self.assertIn("¥30.75", text)
        self.assertIn("元/可用秒 ¥8.79", text)
        self.assertIn("每分钟成片 ¥527.14", text)
        self.assertIn("返工率 25.0%", text)

    def test_final_duration_wins_over_planned_window(self):
        episode = dict(self.episode, finalDuration=3.2)
        report = self.costs.episode_report(episode)
        self.assertAlmostEqual(report["usableSeconds"], 3.2, places=3)
        self.assertAlmostEqual(report["finalSeconds"], 3.2, places=3)
        self.assertAlmostEqual(report["yuanPerUsableSecond"], 30.75 / 3.2, places=4)

    def test_empty_episode_has_no_division_errors(self):
        report = self.costs.episode_report({"id": "epEmpty", "title": "空集"})
        self.assertEqual(report["usableSeconds"], 0.0)
        self.assertEqual(report["generatedSeconds"], 0.0)
        self.assertIsNone(report["yuanPerUsableSecond"])
        self.assertIsNone(report["yuanPerMinute"])
        self.assertIsNone(report["usableRatio"])
        self.assertEqual(report["video"]["rerolls"], 0)
        self.assertEqual(report["video"]["reworkRate"], 0.0)
        self.assertIn("—", format_report(report))

    def test_service_report_and_cli(self):
        service = EpisodeService(self.config, Library(self.config))
        service._save(self.episode)
        report = service.cost_report("ep0001")
        self.assertEqual(report["episodeId"], "ep0001")
        self.assertAlmostEqual(report["usableSeconds"], 3.5, places=3)

        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tools" / "cost_report.py"),
                "--vault",
                str(self.config.vault_dir),
                "--episode",
                "ep0001",
                "--json",
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["episodeId"], "ep0001")
        self.assertAlmostEqual(data["spend"]["totalYuan"], 30.75, places=4)

        plain = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tools" / "cost_report.py"),
                "--vault",
                str(self.config.vault_dir),
                "--episode",
                "ep0001",
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(plain.returncode, 0, plain.stderr)
        self.assertIn("元/可用秒", plain.stdout)

        missing = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tools" / "cost_report.py"),
                "--vault",
                str(self.config.vault_dir),
                "--episode",
                "ep9999",
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(missing.returncode, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)

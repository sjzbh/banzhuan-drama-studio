"""校准 + 分档：把人改选的数据变成评分权重，把口味按书分开存。

这一层要解决的问题：
1. 自动选片用的 composite 系数是拍的（0.5/0.2/0.3），人一直改选说明系数不对；
2. 一个人拍两本书，口味不该混在一起。
"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from darkroom import calibration
from darkroom.autopick import rank_candidates
from darkroom.config import Config
from darkroom.pipeline import EpisodeService
from darkroom.store import Library
from darkroom.taste import TasteStore
from darkroom.utils import now_iso


def _image_bytes(color=(40, 40, 40)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), color).save(buffer, "JPEG")
    return buffer.getvalue()


def _row(image_id: str, grade: str, identity: float, size_fit: float, palette: float) -> dict:
    return {
        "imageId": image_id,
        "grade": {
            "grade": grade,
            "composite": round(identity * 0.5 + size_fit * 0.2 + palette * 0.3, 1),
            "dimensions": {"identity": identity, "sizeFit": size_fit, "palette": palette},
        },
    }


class CalibrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-cal-")
        self.config = Config(Path(self.tmp.name) / "vault")

    def tearDown(self):
        self.tmp.cleanup()

    def test_defaults_when_no_file(self):
        self.assertEqual(calibration.load_weights(self.config), calibration.DEFAULT_WEIGHTS)
        summary = calibration.summary(self.config)
        self.assertFalse(summary["ready"])
        self.assertEqual(summary["pairs"], 0)

    def test_fit_refuses_small_samples(self):
        for index in range(3):
            calibration.record_pair(
                self.config,
                episode_id="ep0001",
                scene_id=f"s{index}",
                auto=_row("a", "A", 90, 80, 40),
                human=_row("b", "B", 70, 80, 90),
            )
        result = calibration.fit(self.config)
        self.assertFalse(result["ok"])
        self.assertEqual(result["weights"], calibration.DEFAULT_WEIGHTS)

    def test_fit_moves_weight_toward_what_human_picks(self):
        # 人每次都选「身份低一点、色板高很多」的那张 → 色板权重该涨，身份该降
        for index in range(calendar_pairs := 6):
            calibration.record_pair(
                self.config,
                episode_id="ep0001",
                scene_id=f"s{index}",
                auto=_row("a", "A", 92, 80, 35),
                human=_row("b", "B", 72, 80, 95),
            )
        self.assertEqual(calendar_pairs, 6)
        result = calibration.fit(self.config)
        self.assertTrue(result["ok"])
        weights = result["weights"]
        self.assertGreater(weights["palette"], calibration.DEFAULT_WEIGHTS["palette"])
        self.assertLess(weights["identity"], calibration.DEFAULT_WEIGHTS["identity"])
        self.assertAlmostEqual(sum(weights.values()), 1.0, places=3)
        # 落盘后能被 read 回来
        self.assertEqual(calibration.load_weights(self.config), weights)

    def test_ranking_uses_weights(self):
        rows = [_row("id_high", "B", 95, 80, 30), _row("palette_high", "B", 40, 80, 95)]
        palette_weights = {"identity": 0.3, "sizeFit": 0.2, "palette": 0.5}
        ranked = rank_candidates(rows, palette_weights)
        self.assertEqual(ranked[0]["imageId"], "palette_high")
        default_ranked = rank_candidates(rows)
        self.assertEqual(default_ranked[0]["imageId"], "id_high")


class TasteScopeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-scope-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.global_store = TasteStore(self.config)
        self.book = TasteStore(self.config, "se0001")

    def tearDown(self):
        self.tmp.cleanup()

    def test_book_signal_does_not_leak_to_global(self):
        self.book.record_terms(added=["暖光", "散景"])
        self.book.record_terms(added=["暖光", "散景"])
        self.assertEqual(set(self.book.prompt_hint().split("、")), {"暖光", "散景"})
        self.assertEqual(self.global_store.prompt_hint(), "")
        self.assertEqual(self.global_store.summary()["scope"], "")

    def test_global_signal_is_inherited_by_book(self):
        self.global_store.record_terms(added=["眼睛大而有神"])
        self.global_store.record_terms(added=["眼睛大而有神"])
        self.assertEqual(self.book.prompt_hint(), "眼睛大而有神")

    def test_clear_only_touches_own_scope(self):
        self.book.record_style("semi")
        self.global_store.record_style("cel")
        self.book.clear()
        self.assertEqual(self.book.style_bias(), "cel")  # 只剩全局继承
        self.assertEqual(self.global_store.style_bias(), "cel")

    def test_legacy_flat_file_migrates_to_global_scope(self):
        # 时间戳必须用「现在」：权重按天衰减（30 天半衰），写死成昨天就会掉到 MIN_COUNT 以下，
        # 这条测试会变成「只在当天过」的定时炸弹。
        stamp = now_iso()
        legacy = {
            "schemaVersion": 1,
            "terms": {"暖光": {"count": 2, "last": stamp}},
            "bans": {},
            "styles": {"semi": {"count": 2, "last": stamp}},
            "picks": {"auto": 1, "human": 0, "override": 0},
            "events": 3,
        }
        path = Path(self.tmp.name) / "vault" / "taste.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
        store = TasteStore(self.config)
        self.assertEqual(store.prompt_hint(), "暖光")
        self.assertEqual(store.load()["events"], 3)


class OverridePairTest(unittest.TestCase):
    """人改选一张，就该留下一条可供校准的 pair。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-pair-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.library = Library(self.config)
        self.episodes = EpisodeService(self.config, self.library)
        self.auto_image = self.library.add_image_bytes(_image_bytes((10, 10, 10)), title="自动选")
        self.human_image = self.library.add_image_bytes(_image_bytes((60, 60, 60)), title="人选")
        self.episode = {
            "id": "ep0001",
            "title": "测试集",
            "ratio": "16:9",
            "settings": {"styleKey": "semi"},
            "cast": [],
            "scenes": [
                {
                    "id": "s1",
                    "title": "镜1",
                    "prompt": "单帧关键画面。",
                    "characters": [],
                    "autoPickedFrame": self.auto_image["id"],
                    "autoPickReport": [
                        {
                            "imageId": self.auto_image["id"],
                            "grade": "A",
                            "composite": 90.0,
                            "dimensions": {"identity": 92, "sizeFit": 80, "palette": 35},
                        },
                        {
                            "imageId": self.human_image["id"],
                            "grade": "B",
                            "composite": 84.0,
                            "dimensions": {"identity": 72, "sizeFit": 80, "palette": 95},
                        },
                    ],
                }
            ],
        }
        self.episodes._save(self.episode)

    def tearDown(self):
        self.tmp.cleanup()

    def test_human_override_records_pair(self):
        self.episodes.set_keyframe(
            "ep0001", "s1", self.human_image["id"], role="first", source="human"
        )
        pairs = calibration.read_pairs(self.config)
        self.assertEqual(len(pairs), 1)
        pair = pairs[0]
        self.assertEqual(pair["autoImageId"], self.auto_image["id"])
        self.assertEqual(pair["humanImageId"], self.human_image["id"])
        self.assertEqual(pair["human"]["palette"], 95.0)

    def test_auto_pick_does_not_record_pair(self):
        self.episodes.set_keyframe(
            "ep0001", "s1", self.human_image["id"], role="first", source="auto"
        )
        self.assertEqual(calibration.read_pairs(self.config), [])


class AlertTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-alert-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.library = Library(self.config)
        self.episodes = EpisodeService(self.config, self.library)

    def tearDown(self):
        self.tmp.cleanup()

    def test_alert_is_appended_and_capped(self):
        episode = {"id": "ep0001", "title": "t", "scenes": []}
        for index in range(25):
            self.episodes._push_alert(
                episode, {"kind": "auto_retry_exhausted", "count": 1, "scenes": []}
            )
        self.assertEqual(len(episode["autoAlerts"]), 20)
        self.assertEqual(episode["autoAlerts"][-1]["kind"], "auto_retry_exhausted")


if __name__ == "__main__":
    unittest.main(verbosity=2)

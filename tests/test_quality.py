"""P5 quality gates, delivery blocking and cost ledger."""

from __future__ import annotations

import io
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.config import Config  # noqa: E402
from darkroom.cost import CostService  # noqa: E402
from darkroom.quality import DeliveryService, QualityGateService  # noqa: E402
from darkroom.store import Library  # noqa: E402


def png_bytes() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (64, 64), "white").save(buffer, format="PNG")
    return buffer.getvalue()


class StubEpisodes:
    def __init__(self, episode):
        self.episode = episode

    def get(self, _episode_id):
        return self.episode


class QualityGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-quality-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.library = Library(self.config)
        created = self.library.create_character({"name": "织雪", "people": ["少女"]})
        self.character_id = str(created["id"])
        image = self.library.add_image_bytes(png_bytes(), title="参考", source="seedream", style_key="semi")
        self.image_id = image["id"]
        self.library.update_character(
            self.character_id,
            {"imageIds": [self.image_id], "baseImageId": self.image_id},
        )
        self.episode = {
            "id": "ep0001",
            "title": "测试集",
            "profile": "delivery",
            "settings": {"styleKey": "semi"},
            "targetSeconds": 5,
            "cast": [
                {
                    "name": "织雪",
                    "characterId": self.character_id,
                    "referenceImageId": self.image_id,
                    "referenceImageIds": [self.image_id],
                }
            ],
            "locations": [{"id": "SCN-0001", "name": "教室"}],
            "props": [],
            "scenes": [
                {
                    "id": "s1",
                    "title": "开场",
                    "duration": 5,
                    "sceneAssetId": "SCN-0001",
                    "propAssetIds": [],
                    "castRefs": [{"name": "织雪", "characterId": self.character_id, "lookId": self.image_id}],
                    "styleId": "semi",
                    "status": "draft",
                    "prompt": "少女走进教室",
                }
            ],
        }
        self.stub = StubEpisodes(self.episode)
        self.quality = QualityGateService(self.config, self.library, self.stub)

    def tearDown(self):
        self.tmp.cleanup()

    def test_preflight_passes_and_delivery_blocks_unrendered_scene(self):
        preflight = self.quality.audit("ep0001", mode="preflight")
        self.assertTrue(preflight["ready"], preflight)
        self.assertGreaterEqual(preflight["warnings"], 1)  # unknown license without registry
        delivery = self.quality.audit("ep0001", mode="delivery")
        self.assertFalse(delivery["ready"])
        codes = {issue["code"] for issue in delivery["issues"]}
        self.assertIn("scene_not_rendered", codes)
        self.assertIn("unknown_license", codes)

    def test_private_profile_blocks_both_modes(self):
        self.episode["profile"] = "private"
        report = self.quality.audit("ep0001", mode="preflight")
        self.assertFalse(report["ready"])
        self.assertIn("private_project", {issue["code"] for issue in report["issues"]})

    def test_delivery_build_refuses_failed_gate(self):
        service = DeliveryService(self.config, self.quality, self.stub)
        with self.assertRaises(ValueError):
            service.build("ep0001")

    def test_cost_ledger(self):
        costs = CostService(self.config)
        costs.record("image", provider="ark", model="seedream", units=2, episode_id="ep0001")
        costs.record("video", provider="ark", model="seedance", units=1, episode_id="ep0001")
        summary = costs.summary("ep0001")
        self.assertEqual(summary["totals"]["image"], 2)
        self.assertEqual(summary["totals"]["video"], 1)
        self.assertEqual(summary["events"], 2)


class FakeAuditor:
    """假视觉模型：只回一条固定结果，记录被调了几次。"""

    def __init__(self, reply, available=True):
        self.reply = dict(reply)
        self.available_flag = available
        self.calls = []

    def available(self):
        return self.available_flag

    def expression(self, path, **_kwargs):
        self.calls.append(str(path))
        return dict(self.reply)


class ExpressionGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-gag-quality-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.library = Library(self.config)
        image = self.library.add_image_bytes(png_bytes(), title="关键帧", source="seedream", style_key="gag3d")
        self.image_id = str(image["id"])
        self.episode = {
            "id": "ep9002",
            "title": "喜剧集",
            "profile": "delivery",
            "settings": {"styleKey": "gag3d", "gagEnabled": True},
            "targetSeconds": 5,
            "cast": [],
            "locations": [],
            "props": [],
            "scenes": [
                {
                    "id": "s1",
                    "title": "点名",
                    "duration": 5,
                    "keyframeImageId": self.image_id,
                    "prompt": "她被点名，眼睛翻成白眼",
                }
            ],
        }

    def tearDown(self):
        self.tmp.cleanup()

    def _service(self, reply, available=True):
        auditor = FakeAuditor(reply, available=available)
        quality = QualityGateService(self.config, self.library, StubEpisodes(self.episode), auditor=auditor)
        return quality, auditor

    def test_matching_expression_passes(self):
        quality, auditor = self._service(
            {"emotion": "无语", "devices": ["白眼"], "confidence": 0.92, "evidence": "纯白圆洞眼"}
        )
        report = quality.audit("ep9002", mode="preflight")
        self.assertEqual(len(auditor.calls), 1)
        self.assertEqual(report["expressionChecks"]["checked"], 1)
        item = report["expressionChecks"]["items"][0]
        self.assertTrue(item["ok"], item)
        self.assertEqual(item["moves"], ["white_eyes"])
        self.assertNotIn("gag_mismatch", {issue["code"] for issue in report["issues"]})
        self.assertTrue(report["ready"])

    def test_mismatch_is_warning_not_error(self):
        quality, _ = self._service(
            {"emotion": "开心", "devices": ["Q版二头身"], "confidence": 0.55}
        )
        report = quality.audit("ep9002", mode="preflight")
        codes = {issue["code"] for issue in report["issues"]}
        self.assertIn("gag_mismatch", codes)
        self.assertTrue(report["ready"])  # 软检查，不挡交付
        gate = next(item for item in report["gates"] if item["id"] == "expression")
        self.assertEqual(gate["status"], "warn")
        item = report["expressionChecks"]["items"][0]
        self.assertFalse(item["ok"])
        self.assertTrue(any("白眼" in problem for problem in item["problems"]))

    def test_non_comedy_style_skips_vision(self):
        self.episode["settings"] = {"styleKey": "semi"}
        self.episode["scenes"][0]["styleId"] = "semi"
        quality, auditor = self._service(
            {"emotion": "无语", "devices": ["白眼"], "confidence": 0.9}
        )
        report = quality.audit("ep9002", mode="preflight")
        self.assertEqual(auditor.calls, [])
        self.assertEqual(report["expressionChecks"]["checked"], 0)

    def test_capability_off_skips_even_with_gag3d(self):
        self.episode["settings"] = {"styleKey": "gag3d"}
        quality, auditor = self._service(
            {"emotion": "无语", "devices": ["白眼"], "confidence": 0.9}
        )
        report = quality.audit("ep9002", mode="preflight")
        self.assertEqual(auditor.calls, [])
        self.assertIn("没有开启喜剧变形能力", report["expressionChecks"]["skipped"])

    def test_missing_key_is_reported_as_skipped(self):
        quality, auditor = self._service({}, available=False)
        report = quality.audit("ep9002", mode="preflight")
        self.assertEqual(auditor.calls, [])
        self.assertIn("skipped", report["expressionChecks"])
        self.assertTrue(report["ready"])

    def test_delivery_mode_does_not_call_vision_again(self):
        quality, auditor = self._service(
            {"emotion": "无语", "devices": ["白眼"], "confidence": 0.9}
        )
        quality.audit("ep9002", mode="delivery")
        self.assertEqual(auditor.calls, [])
        self.assertIn("skipped", self.quality_report(quality)["expressionChecks"])

    @staticmethod
    def quality_report(quality):
        return quality.last("ep9002") or {}


if __name__ == "__main__":
    unittest.main(verbosity=2)


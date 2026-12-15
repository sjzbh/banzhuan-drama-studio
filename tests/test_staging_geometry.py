"""镜头语言的几何层：距离/间距/遮挡/画幅 → 合法景别 + 头高 + 遮挡预算。

Run:  python tests\test_staging_geometry.py -v
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom import staging  # noqa: E402
from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import EpisodeService  # noqa: E402
from darkroom.store import Library  # noqa: E402


def two_shot(**overrides) -> dict:
    base = {
        "distance": 1.4,
        "separation": 1.2,
        "between": "none",
        "castCount": 2,
        "subjectCount": 2,
        "shotSize": "中近景",
        "aspect": "16:9",
        "function": "action",
    }
    base.update(overrides)
    return base


class ShotGrammarTests(unittest.TestCase):
    def test_longest_match(self):
        self.assertEqual(staging.shot_index("中近景"), staging.shot_index("中近景"))
        self.assertNotEqual(staging.shot_index("中近景"), staging.shot_index("近景"))
        self.assertEqual(staging.shot_index("大远景"), 0)
        self.assertEqual(staging.shot_index("中全景"), 3)
        self.assertEqual(staging.shot_of("侧向双人中近景，镜头固定"), "中近景")

    def test_parse_between(self):
        self.assertEqual(staging.parse_between("两人隔着餐桌对坐"), "table")
        self.assertEqual(staging.parse_between("吧台后面调酒"), "counter")
        self.assertEqual(staging.parse_between("牢门外的走廊"), "rail")
        self.assertEqual(staging.parse_between("车内后视镜"), "car")
        self.assertEqual(staging.parse_between("门口站着"), "none")

    def test_parse_separation(self):
        self.assertEqual(staging.parse_separation("两人隔着长桌对坐")[0], 4.0)
        self.assertEqual(staging.parse_separation("两人面对面站着")[0], 1.5)
        self.assertEqual(staging.parse_separation("并排坐在长椅上")[0], 0.7)

    def test_vertical_aspect(self):
        self.assertTrue(staging._aspect_is_vertical("9:16"))
        self.assertTrue(staging._aspect_is_vertical("9：16"))
        self.assertFalse(staging._aspect_is_vertical("16:9"))


class DeriveTests(unittest.TestCase):
    def test_face_to_face_medium_close_up_is_legal(self):
        geometry = staging.derive(two_shot())
        self.assertIn("中近景", geometry["feasible"])
        self.assertEqual(geometry["head"], (0.22, 0.3))
        self.assertEqual(staging.check(two_shot()), [])

    def test_long_table_two_shot_is_impossible(self):
        geometry = staging.derive(two_shot(distance=3.4, separation=4.0, between="table"))
        self.assertNotIn("中近景", geometry["feasible"])
        codes = {item["code"] for item in staging.check(two_shot(distance=3.4, separation=4.0, between="table"))}
        self.assertIn("staging_no_two_shot", codes)
        self.assertTrue(any("长焦压缩" in item["message"] for item in staging.check(
            two_shot(distance=3.4, separation=4.0, between="table")
        )))

    def test_table_does_not_shrink_head(self):
        """桌子只吃下缘预算，不该让人物变小——这是这条链最容易被写错的一环。"""
        plain = staging.derive(two_shot(distance=1.8, separation=1.5))
        with_table = staging.derive(two_shot(distance=1.8, separation=1.5, between="table"))
        self.assertEqual(plain["head"], with_table["head"])
        self.assertEqual(plain["feasible"], with_table["feasible"])
        self.assertEqual(with_table["bottomBudget"], 0.3)
        self.assertEqual(with_table["topLimit"], 0.6)

    def test_vertical_two_shot_needs_wide_lens(self):
        wide = staging.derive(two_shot(aspect="16:9"))
        vertical = staging.derive(two_shot(aspect="9:16"))
        # 景别由机位距离决定，竖屏不改变景别，只改变“要多广的镜头”。
        self.assertEqual(wide["feasible"], vertical["feasible"])
        self.assertTrue(wide["fits"])
        self.assertFalse(vertical["fits"])
        codes = {item["code"] for item in staging.check(two_shot(aspect="9:16"))}
        self.assertIn("staging_wide_angle_needed", codes)

    def test_two_people_cannot_use_close_up(self):
        codes = {item["code"] for item in staging.check(two_shot(shotSize="近景"))}
        self.assertIn("staging_two_shot_too_tight", codes)
        codes = {item["code"] for item in staging.check(two_shot(shotSize="特写"))}
        self.assertIn("staging_two_shot_too_tight", codes)

    def test_divider_changes_what_you_see_not_the_size(self):
        # 普通餐桌：中景/中近景都还在；吧台（110cm）会挡到胸，所以特写不成立。
        table = staging.derive(two_shot(distance=1.8, separation=1.5, between="table"))
        self.assertIn("中近景", table["feasible"])
        counter = staging.check(
            {"distance": 1.2, "separation": 0.0, "between": "counter", "castCount": 1,
             "shotSize": "特写", "aspect": "16:9"}
        )
        self.assertIn("staging_counter_blocks", {item["code"] for item in counter})

    def test_framing_lock_has_range_not_constant(self):
        lock = staging.framing_lock(two_shot())
        self.assertIn("22%–30%", lock)
        self.assertIn("70%–86%", lock)
        self.assertNotIn("60% 以上", lock)
        self.assertIn("遮挡预算", staging.framing_lock(two_shot(between="table")))

    def test_framing_lock_falls_back_to_feasible_size(self):
        lock = staging.framing_lock(two_shot(distance=3.4, separation=4.0, between="table"))
        self.assertNotIn("中近景（", lock)
        self.assertIn("中景", lock)


class ReactionTests(unittest.TestCase):
    def test_wide_shot_reaction_pixels(self):
        # 全景人物约 486px 高：10cm ≈ 28px，读得到，不报警。
        self.assertGreater(staging.react_shift_px(0.06, 0.10), staging.MIN_REACTION_PX)
        # 大远景（人数十像素）：10cm < 8px，必须报警。
        self.assertLess(staging.react_shift_px(0.01, 0.10), staging.MIN_REACTION_PX)

    def test_extreme_wide_reaction_is_flagged(self):
        issues = staging.check(
            {"distance": 6.0, "separation": 0.0, "between": "none", "castCount": 1,
             "shotSize": "大远景", "aspect": "16:9", "function": "reaction"}
        )
        self.assertIn("staging_reaction_too_wide", {item["code"] for item in issues})

    def test_facial_reaction_needs_tighter_shot(self):
        issues = staging.check(
            {"distance": 2.5, "separation": 0.0, "between": "none", "castCount": 1,
             "shotSize": "全景", "aspect": "16:9", "sourceText": "她皱眉，眼角发红"}
        )
        self.assertIn("staging_reaction_facial_wide", {item["code"] for item in issues})


class SceneInferenceTests(unittest.TestCase):
    def setUp(self):
        self.episode = {"ratio": "16:9"}

    def test_inferred_problem_is_warning(self):
        scene = {
            "characters": ["A", "B"],
            "prompt": "双人中近景，两人隔着长桌两端对坐。",
            "shotSize": "中近景",
        }
        issues = staging.validate_scene(scene, self.episode)
        self.assertTrue(issues)
        self.assertTrue(all(item["level"] == "warning" for item in issues))
        self.assertIn("按镜头文字推断", issues[0]["message"])

    def test_explicit_problem_is_error(self):
        scene = {
            "characters": ["A", "B"],
            "prompt": "双人中近景对坐。",
            "shotSize": "中近景",
            "staging": {"distance": 3.4, "separation": 4.0, "between": "table"},
        }
        issues = staging.validate_scene(scene, self.episode)
        self.assertEqual(issues[0]["level"], "error")
        self.assertEqual(issues[0]["code"], "staging_no_two_shot")

    def test_wider_than_needed_is_fine(self):
        """更宽的景别只是多给环境，不该报 drift——只有“比空间允许的更紧”才是问题。"""
        codes = {
            item["code"]
            for item in staging.check(
                {"distance": 1.4, "separation": 0.0, "between": "none", "castCount": 1,
                 "shotSize": "中景", "aspect": "16:9"}
            )
        }
        self.assertNotIn("staging_size_drift", codes)

    def test_single_person_is_not_treated_as_two_shot(self):
        scene = {
            "characters": ["A"],
            "prompt": "中近景，坐在书桌前抬头。",
            "shotSize": "中近景",
            "setting": "书房，一张书桌",
        }
        codes = {item["code"] for item in staging.validate_scene(scene, self.episode)}
        self.assertNotIn("staging_two_shot_too_tight", codes)
        self.assertNotIn("staging_no_two_shot", codes)


class FramingJudgeTests(unittest.TestCase):
    """L1：首帧量出来的头高/留白，和这一镜该有的景别对齐。"""

    def make(self, **overrides) -> dict:
        scene = {
            "characters": overrides.pop("characters", ["A"]),
            "shotSize": overrides.pop("shotSize", "中近景"),
            "prompt": overrides.pop("prompt", ""),
            "staging": {
                "distance": overrides.pop("distance", 1.3),
                "between": overrides.pop("between", "none"),
            },
        }
        scene.update(overrides)
        return staging.staging_from_scene(scene, {"ratio": overrides.pop("aspect", "16:9")})

    def test_head_inside_band_passes(self):
        verdict = staging.judge_framing({"faces": 1, "head": 0.26, "headroom": 0.10}, self.make())
        self.assertTrue(verdict["ok"], verdict["problems"])
        self.assertEqual(verdict["size"], "中近景")

    def test_too_loose_and_too_tight(self):
        loose = staging.judge_framing({"faces": 1, "head": 0.14, "headroom": 0.10}, self.make())
        self.assertFalse(loose["ok"])
        self.assertIn("偏松", " ".join(loose["problems"]))
        tight = staging.judge_framing({"faces": 1, "head": 0.45, "headroom": 0.10}, self.make())
        self.assertFalse(tight["ok"])
        self.assertIn("偏紧", " ".join(tight["problems"]))

    def test_headroom(self):
        cropped = staging.judge_framing({"faces": 1, "head": 0.26, "headroom": 0.01}, self.make())
        self.assertIn("留白", " ".join(cropped["problems"]))
        low = staging.judge_framing({"faces": 1, "head": 0.26, "headroom": 0.40}, self.make())
        self.assertIn("空太多", " ".join(low["problems"]))

    def test_missing_face_is_flagged(self):
        verdict = staging.judge_framing({"faces": 0, "head": None, "headroom": None}, self.make())
        self.assertFalse(verdict["ok"])
        self.assertIn("没检出人脸", verdict["problems"][0])

    def test_two_shot_with_one_face_is_flagged(self):
        two = self.make(characters=["A", "B"], prompt="双人对坐")
        verdict = staging.judge_framing({"faces": 1, "head": 0.26, "headroom": 0.10}, two)
        self.assertIn("双人同框", " ".join(verdict["problems"]))

    def test_grade_shot_adds_framing_gate(self):
        from darkroom.scoring import grade_shot

        row = {
            "identity": {"avg": 90.0},
            "shotSize": {"label": "中近景", "faceRatio": 0.1},
            "presence": {"framesWithFace": 1, "expected": 1},
            "palette": {"avg": 80.0},
            "framing": {"ok": False, "head": 0.14, "target": [0.22, 0.3], "problems": ["偏松"]},
        }
        grade = grade_shot(row, "中近景")
        self.assertEqual(grade["grade"], "B")
        self.assertIn("构图", grade["failed"])
        row["framing"]["ok"] = True
        self.assertEqual(grade_shot(row, "中近景")["grade"], "A")


class PipelineIntegrationTests(unittest.TestCase):
    def setUp(self):
        config = Config(vault_dir=Path(tempfile.mkdtemp(prefix="darkroom-stage-")))
        self.service = EpisodeService(config, Library(config))

    def scene(self, **overrides) -> dict:
        scene = {
            "id": "s1",
            "characters": ["星瑕", "老师"],
            "beatId": "b1",
            "setting": "傍晚的房间，一张木质长桌",
            "prompt": "双人中近景，两人隔着长桌两端对坐。",
            "entryState": "星瑕在桌左，老师在桌右",
            "shotSize": "中近景",
            "function": "action",
            "duration": 5,
            "selected": True,
            "status": "draft",
            "lineType": "visual",
        }
        scene.update(overrides)
        return scene

    def episode(self, scene: dict) -> dict:
        return {
            "ratio": "16:9",
            "cast": [
                {"name": "星瑕", "referenceImageId": "i0001"},
                {"name": "老师", "referenceImageId": "i0002"},
            ],
            "beats": [{"id": "b1", "index": 1, "sourceText": "两人隔着长桌对坐。"}],
            "scenes": [scene],
        }

    def test_long_table_blocks_generation(self):
        scene = self.scene(staging={"distance": 3.4, "separation": 4.0, "between": "table"})
        report = self.service.validate_scenes(self.episode(scene), ["s1"])
        codes = {item["code"] for item in report["issues"] if item["level"] == "error"}
        self.assertIn("staging_no_two_shot", codes)
        self.assertFalse(report["ok"])

    def test_keyframe_prompt_uses_geometry_not_constant(self):
        prompt = self.service._keyframe_prompt(self.episode(self.scene()), self.scene(), [])
        self.assertIn("景别锁定", prompt)
        self.assertIn("遮挡预算", prompt)
        self.assertNotIn("60% 以上", prompt)

    def test_public_exposes_staging_issues(self):
        scene = self.scene(staging={"distance": 3.4, "separation": 4.0, "between": "table"})
        public = self.service._public(self.episode(scene))
        issues = public["scenes"][0].get("stagingIssues") or []
        self.assertTrue(issues)
        self.assertEqual(issues[0]["code"], "staging_no_two_shot")
        self.assertEqual(issues[0]["level"], "error")


class MeasureFrameTests(unittest.TestCase):
    """measure_frame 是本地测量，不调用模型；模型没下载时跳过。"""

    def test_box_to_head_math(self):
        from PIL import Image
        try:
            import cv2  # noqa: F401
        except Exception:
            self.skipTest("cv2 不可用（可选重依赖）")
        from darkroom import scoring

        config = Config(vault_dir=Path(tempfile.mkdtemp(prefix="darkroom-measure-")))
        scorer = scoring.ShotScorer(config)
        path = Path(config.vault_dir) / "frame.png"
        Image.new("RGB", (1920, 1080), (30, 30, 30)).save(path)
        # 脸框：y=10%、高=30% → 头高 30%/0.78 = 38.5%，头顶留白 10% − 0.22×30% = 3.4%
        scorer._detect_boxes = lambda image: [(0.4, 0.1, 0.1, 0.3)]  # noqa: ARG005
        measure = scorer.measure_frame(path)
        self.assertEqual(measure["faces"], 1)
        self.assertAlmostEqual(measure["head"], 0.385, places=3)
        self.assertAlmostEqual(measure["headroom"], 0.034, places=3)

    def test_plain_image_has_no_face(self):
        try:
            import cv2  # noqa: F401
            from PIL import Image
        except Exception:
            self.skipTest("cv2 / Pillow 不可用")
        from darkroom import scoring

        config = Config(vault_dir=Path(tempfile.mkdtemp(prefix="darkroom-measure-")))
        model = Path(config.vault_dir) / "models" / scoring.MODELS["detect"][0]
        if not model.exists():
            self.skipTest("人脸模型未下载")
        path = Path(config.vault_dir) / "plain.png"
        Image.new("RGB", (640, 360), (30, 30, 30)).save(path)
        measure = scoring.ShotScorer(config).measure_frame(path)
        self.assertEqual(measure["faces"], 0)
        self.assertIsNone(measure["head"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

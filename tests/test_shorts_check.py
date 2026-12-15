"""短视频体检与时长预算的纯函数测试（不联网、不花钱）。"""

from __future__ import annotations

import unittest

from darkroom import shorts_check


def shot(**overrides):
    data = {
        "id": "s01",
        "duration": 5,
        "narration": "",
        "onScreenText": "",
        "imagePrompt": "便利店门口的少年，攥着零钱",
        "videoPrompt": "镜头从背后缓慢推近",
        "castIds": [],
        "imageId": "",
        "status": "pending",
    }
    data.update(overrides)
    return data


def project(shots, **overrides):
    data = {
        "id": "sv0001",
        "title": "社恐的第一次开口",
        "topic": "便利店社恐",
        "kind": "drama",
        "ratio": "9:16",
        "targetDuration": 30,
        "styleKey": "semi",
        "hook": "他练习了 37 次「你好」。",
        "caption": "今晚他终于说出口。",
        "hashtags": ["社恐", "AI短片", "反转"],
        "cast": [],
        "shots": shots,
    }
    data.update(overrides)
    return data


class SpeechFloorTestCase(unittest.TestCase):
    def test_long_narration_raises_floor(self) -> None:
        info = shorts_check.shot_floor(shot(narration="他在门口站了整整十分钟，手里的零钱被汗浸湿，还是没有推开门。"))
        self.assertGreaterEqual(info["floor"], 7)
        self.assertEqual(info["driver"], "speech")

    def test_short_narration_keeps_minimum(self) -> None:
        info = shorts_check.shot_floor(shot(narration="你好。"))
        self.assertEqual(info["floor"], 4)
        self.assertLess(info["speech"], 1.5)

    def test_speaker_labels_are_not_counted_as_speech(self) -> None:
        labeled = "旁白：他在门口站了十分钟。阿强：我的饭呢？"
        plain = "他在门口站了十分钟。我的饭呢？"
        self.assertAlmostEqual(
            shorts_check.speech_seconds(labeled),
            shorts_check.speech_seconds(plain),
            places=2,
        )

    def test_motion_and_action_raise_floor(self) -> None:
        quiet = shorts_check.shot_floor(shot(videoPrompt="固定机位，人物站着。"))
        moving = shorts_check.shot_floor(
            shot(videoPrompt="航拍俯冲穿过走廊，人物转身推门跑出去，抓起包冲向街道。")
        )
        self.assertEqual(quiet["floor"], 4)
        self.assertGreater(moving["floor"], quiet["floor"])


class ReconcileDurationsTestCase(unittest.TestCase):
    def test_shrinks_over_budget(self) -> None:
        shots = [shot(id=f"s{index:02d}", narration="") for index in range(1, 6)]
        result = shorts_check.reconcile_durations([10] * 5, shots, 30)
        self.assertEqual(sum(result["durations"]), 30)
        self.assertTrue(all(4 <= value <= 12 for value in result["durations"]))

    def test_does_not_stretch_short_content(self) -> None:
        shots = [shot(id="s01"), shot(id="s02")]
        result = shorts_check.reconcile_durations([5, 5], shots, 30)
        self.assertEqual(result["durations"], [5, 5])
        self.assertTrue(result["underBudget"])
        self.assertFalse(result["changed"])

    def test_speech_floor_is_never_squeezed(self) -> None:
        long_line = "他在门口站了十分钟，手里的零钱被汗浸湿，还是没有推开门，最后转身走了。"
        shots = [shot(id="s01", narration=long_line), shot(id="s02")]
        result = shorts_check.reconcile_durations([10, 10], shots, 6)
        self.assertGreaterEqual(result["durations"][0], shorts_check.shot_floor(shots[0])["floor"])
        self.assertGreaterEqual(result["durations"][0], 4)


class AuditScriptTestCase(unittest.TestCase):
    def test_clean_script_passes(self) -> None:
        report = shorts_check.audit_script(project([shot(id="s01"), shot(id="s02")]))
        self.assertTrue(report["ok"], report["issues"])
        self.assertEqual(report["stage"], "script")

    def test_too_short_for_narration_blocks(self) -> None:
        report = shorts_check.audit_script(
            project([shot(id="s01", duration=4, narration="他在门口站了十分钟，手里的零钱被汗浸湿，还是没有推开门。"), shot(id="s02")])
        )
        codes = {item["code"] for item in report["issues"]}
        self.assertIn("too_short_for_content", codes)
        self.assertFalse(report["ok"])

    def test_prompt_writes_motion_and_text(self) -> None:
        report = shorts_check.audit_script(
            project(
                [
                    shot(id="s01", imagePrompt="镜头推近，画面里有字幕", duration=6),
                    shot(id="s02", duration=6),
                ]
            )
        )
        codes = {item["code"] for item in report["issues"]}
        self.assertIn("prompt_motion_words", codes)
        self.assertIn("prompt_text_words", codes)

    def test_missing_hook_blocks(self) -> None:
        report = shorts_check.audit_script(
            project([shot(id="s01"), shot(id="s02")], hook="")
        )
        # 首镜有 imagePrompt 但没旁白/大字，所以没有钩子
        codes = {item["code"] for item in report["issues"]}
        self.assertIn("no_hook", codes)

    def test_speech_longer_than_single_shot_blocks(self) -> None:
        report = shorts_check.audit_script(
            project(
                [
                    shot(id="s01", duration=12, narration="字" * 80),
                    shot(id="s02", duration=6),
                ]
            )
        )
        codes = {item["code"] for item in report["issues"]}
        self.assertIn("speech_too_long", codes)


class AuditGenerationTestCase(unittest.TestCase):
    def test_missing_frame_blocks(self) -> None:
        report = shorts_check.audit_generation(project([shot(id="s01"), shot(id="s02")]), {})
        codes = {item["code"] for item in report["issues"]}
        self.assertIn("no_frame", codes)
        self.assertFalse(report["ok"])

    def test_style_mismatch_blocks(self) -> None:
        shots = [
            shot(id="s01", imageId="i0001", status="image"),
            shot(id="s02", imageId="i0002", status="image"),
        ]
        images = {
            "i0001": {"exists": True, "styleKey": "cel"},
            "i0002": {"exists": True, "styleKey": "semi"},
        }
        report = shorts_check.audit_generation(project(shots), images)
        codes = {item["code"] for item in report["issues"]}
        self.assertIn("frame_style_mismatch", codes)

    def test_cast_without_reference_blocks(self) -> None:
        shots = [shot(id="s01", imageId="i0001", status="image", castIds=["c01"]), shot(id="s02")]
        images = {"i0001": {"exists": True, "styleKey": "semi"}}
        report = shorts_check.audit_generation(
            project(shots, cast=[{"id": "c01", "name": "阿强", "candidates": []}]),
            images,
        )
        codes = {item["code"] for item in report["issues"]}
        self.assertIn("cast_without_reference", codes)


class AuditDeliveryTestCase(unittest.TestCase):
    def test_missing_final_blocks(self) -> None:
        report = shorts_check.audit_delivery(project([shot()]), {}, final_duration=0)
        codes = {item["code"] for item in report["issues"]}
        self.assertIn("no_final", codes)
        self.assertFalse(report["ok"])

    def test_title_limit_and_tags(self) -> None:
        data = project([shot()])
        data["title"] = "长" * 81
        data["hashtags"] = ["a", "b", "c", "d", "e", "f", "g", "h", "i", "j", "k"]
        report = shorts_check.audit_delivery(
            data,
            {"final": True, "subtitles": True, "cover": True, "coverBili": True, "package": True},
            final_duration=20,
        )
        codes = {item["code"] for item in report["issues"]}
        self.assertIn("title_too_long", codes)
        self.assertIn("too_many_tags", codes)

    def test_short_final_blocks(self) -> None:
        report = shorts_check.audit_delivery(
            project([shot()]),
            {"final": True, "subtitles": True, "cover": True, "coverBili": True, "package": True},
            final_duration=3,
        )
        codes = {item["code"] for item in report["issues"]}
        self.assertIn("final_too_short", codes)


if __name__ == "__main__":
    unittest.main()

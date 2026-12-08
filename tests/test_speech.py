# -*- coding: utf-8 -*-
"""语速模型与「按台词定时长」的分配器。

Run:  python -m unittest discover -s tests -p 'test_speech.py' -v
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from darkroom import speech
from darkroom.config import Config
from darkroom.pipeline import EpisodeService, allocate_shot_durations
from darkroom.store import Library

FAST_LINE = "我知道你这面包硬的和铁锤一样，但铁匠卖锤子也不会缺斤少两啊！"


class SpeechModelTest(unittest.TestCase):
    def test_cps_follows_delivery(self):
        self.assertEqual(speech.cps_for("语速偏快，一句接一句"), speech.CPS_FAST)
        self.assertEqual(speech.cps_for("压低声音，慢慢说"), speech.CPS_SLOW)
        self.assertEqual(speech.cps_for("冷冷开口"), speech.CPS_NORMAL)
        # 两边都有线索时按常态，别乱猜
        self.assertEqual(speech.cps_for("偏快但慢慢说"), speech.CPS_NORMAL)
        # 压低声音只是音量，不等于慢
        self.assertEqual(speech.cps_for("压低声音，带着好奇"), speech.CPS_NORMAL)

    def test_line_seconds_counts_chars_and_pauses(self):
        short = speech.line_seconds("要就要，不要我走人。")
        long = speech.line_seconds(FAST_LINE, "语速偏快")
        self.assertGreater(short, 2.0)
        self.assertLess(short, 4.0)
        self.assertGreater(long, 4.8, "28 字的快嘴反驳也要 5 秒左右")
        # 标点要额外算时间
        self.assertGreater(
            speech.line_seconds("喂，这打扮……应该是魔女吧？"),
            speech.line_seconds("喂这打扮应该是魔女吧"),
        )
        # 语速快的同一句更短
        self.assertLess(
            speech.line_seconds(FAST_LINE, "语速偏快"),
            speech.line_seconds(FAST_LINE, "慢慢说"),
        )

    def test_speakerless_lines_are_not_spoken(self):
        beat = {
            "dialogue": [
                {"speaker": "", "line": "拉维妮娅", "delivery": ""},
                {"speaker": "莉娜", "line": "要就要，不要我走人。", "delivery": "漫不经心"},
            ]
        }
        from darkroom.pipeline import beat_speech_seconds

        seconds = beat_speech_seconds(beat)
        self.assertGreater(seconds, 2.0)
        self.assertLess(seconds, 4.5)


class TimingModelTest(unittest.TestCase):
    def test_aerial_to_close_earns_its_seconds(self):
        from darkroom import timing

        shot = {
            "shotSize": "大远景转中近景",
            "camera": "航拍俯瞰集市，俯冲下降穿过布棚擦镜，落幅停在摊前中近景",
            "action": "莉娜站在摊前左侧，商贩手掌压着面包",
            "dialogue": [{"speaker": "面包商贩", "line": "两个铜鹿。", "delivery": "冷冷开口"}],
        }
        info = timing.shot_floor(shot)
        self.assertGreaterEqual(info["floor"], 5, "航拍落到人物的运镜自己就该挣到 5 秒以上")
        self.assertEqual(info["driver"], "move")
        self.assertTrue(info["needsLastFrame"], "起幅落幅差 4 级，需要尾帧兜住")

    def test_close_up_gets_its_own_time(self):
        from darkroom import timing

        insert = {"shotSize": "特写", "function": "insert", "camera": "固定", "action": "帽檐滑开，眼睛露出来"}
        self.assertEqual(timing.shot_floor(insert)["floor"], 4)
        read = {"shotSize": "中近景", "camera": "极缓前推", "action": "指腹沿字行下滑",
                "readableText": ["EXAM · EQUIPMENT"]}
        self.assertGreaterEqual(timing.shot_floor(read)["floor"], 5, "读图要给读完的时间")

    def test_static_line_floor_is_speech(self):
        from darkroom import timing

        shot = {
            "shotSize": "近景",
            "camera": "固定机位",
            "action": "她抬下巴",
            "dialogue": [{"speaker": "莉娜", "line": FAITH_LINE, "delivery": "语速偏快"}],
        }
        info = timing.shot_floor(shot)
        self.assertEqual(info["driver"], "speech")
        self.assertGreaterEqual(info["floor"], 6, "28 字的快嘴台词本身就要 5 秒多")


FAITH_LINE = "我知道你这面包硬的和铁锤一样，但铁匠卖锤子也不会缺斤少两啊！"


class PlanDurationsTest(unittest.TestCase):
    def test_plan_never_squeezes_below_speech(self):
        from darkroom.pipeline import plan_beat_durations

        beats = [
            {"id": "b1", "title": "砍价", "targetDuration": 20,
             "dialogue": [{"speaker": "莉娜", "line": FAST_LINE, "delivery": "语速偏快"}]},
            {"id": "b2", "title": "走开", "targetDuration": 10,
             "dialogue": []},
        ]
        warnings: list[str] = []
        planned, speech = plan_beat_durations(beats, 5, warnings=warnings)
        self.assertGreater(speech, 4.8)
        self.assertGreaterEqual(beats[0]["targetDuration"], int(speech) + 2)
        self.assertEqual(planned, sum(b["targetDuration"] for b in beats))
        self.assertGreater(planned, 5, "目标 5 秒装不下这句台词，计划必然变长")
        # 装不下的那句必须说出来
        self.assertTrue(any("删/合并台词" in str(item) for item in warnings))

    def test_plan_keeps_target_when_it_fits(self):
        from darkroom.pipeline import plan_beat_durations

        beats = [
            {"id": "b1", "title": "空镜", "targetDuration": 10, "dialogue": []},
            {"id": "b2", "title": "反应", "targetDuration": 10, "dialogue": []},
        ]
        warnings: list[str] = []
        planned, speech = plan_beat_durations(beats, 20, warnings=warnings)
        self.assertEqual(planned, 20)
        self.assertEqual(speech, 0.0)
        self.assertEqual(warnings, [])


class AllocateTest(unittest.TestCase):
    def test_dialogue_gets_its_seconds(self):
        shots = [
            {"dialogue": [], "duration": 4},
            {"dialogue": [{"speaker": "莉娜", "line": FAST_LINE, "delivery": "语速偏快"}], "duration": 4},
        ]
        durations, total = allocate_shot_durations(shots, 12)
        self.assertEqual(total, 12)
        need = speech.line_seconds(FAST_LINE, "语速偏快") + 0.5
        self.assertGreaterEqual(durations[1], need, "有台词的镜头不能短于台词时长")

    def test_budget_smaller_than_speech_expands_the_beat(self):
        shots = [{"dialogue": [{"speaker": "莉娜", "line": FAST_LINE, "delivery": "语速偏快"}]}]
        durations, total = allocate_shot_durations(shots, 4)
        self.assertGreater(total, 4, "台词装不下时应该加长这一拍，而不是压语速")
        self.assertGreaterEqual(durations[0], 6)

    def test_maximum_is_respected_and_sum_matches(self):
        shots = [{"dialogue": [], "duration": 5} for _ in range(6)]
        durations, total = allocate_shot_durations(shots, 90)
        self.assertEqual(total, 90)
        self.assertTrue(all(4 <= value <= 15 for value in durations))


FAKE_SHOTS = {
    "shots": [
        {
            "title": "面包摊前",
            "function": "dialogue",
            "actionKey": "mock_price",
            "characters": ["莉娜", "面包商贩"],
            "duration": 4,
            "prompt": "烈日集市，莉娜站在木板面包摊前，近景，她抬手指节敲面包，语速利落地说话，暖黄硬光，浮尘在光柱里翻动。",
            "dialogue": [
                {"speaker": "莉娜", "line": FAST_LINE, "delivery": "语速偏快，一句接一句"},
                {"speaker": "围观者甲", "line": "喂，这打扮……应该是魔女吧？", "delivery": "压低声音，带着好奇"},
            ],
        }
    ]
}


class FakeChatClient:
    def chat_json(self, messages, **kwargs):
        system = str(messages[0].get("content") or "") if messages else ""
        if "DIRECTOR_V1" in system:
            return {
                "purpose": "dialogue",
                "coverage": [
                    {
                        "function": "dialogue",
                        "content": "面包摊前反打，莉娜连珠回击。",
                        "actionKey": "mock_price",
                        "duration": 8,
                    }
                ],
            }
        if "BREAKDOWN_V1" in system:
            return json.loads(json.dumps(FAKE_SHOTS, ensure_ascii=False))
        return {"ok": True, "issues": [], "shots": json.loads(json.dumps(FAKE_SHOTS["shots"], ensure_ascii=False))}


class SpeechAwareBreakdownTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-speech-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))
        self.service._text_llm = lambda settings: (FakeChatClient(), "test-text", "deepseek")

    def tearDown(self):
        self.tmp.cleanup()

    def _episode(self, target: int) -> dict:
        now = "2026-01-01T00:00:00+08:00"
        return {
            "id": "ep0001",
            "title": "集市",
            "chapter": "莉娜在集市砍价。" * 20,
            "chapters": [],
            "summary": "",
            "visualStyle": "3D 国漫",
            "ratio": "16:9",
            "targetSeconds": 60,
            "cast": [{"index": 0, "name": "莉娜", "outfit": "黑裙", "identityCode": "CHR-1"}],
            "beats": [
                {
                    "id": "b1",
                    "index": 1,
                    "title": "砍价",
                    "summary": "莉娜用玩笑压价。",
                    "characters": ["莉娜"],
                    "sentenceStart": 1,
                    "sentenceEnd": 1,
                    "sourceText": "莉娜在集市砍价。",
                    "setting": "烈日集市",
                    "targetDuration": target,
                    "dialogue": [
                        {"speaker": "莉娜", "line": FAST_LINE, "delivery": "语速偏快"},
                        {"speaker": "围观者甲", "line": "喂，这打扮……应该是魔女吧？", "delivery": "压低声音"},
                    ],
                    "status": "planned",
                    "sceneIds": [],
                    "serial": 1,
                    "error": "",
                }
            ],
            "scenes": [],
            "takes": [],
            "sentences": [{"index": 1, "text": "莉娜在集市砍价。"}],
            "warnings": [],
            "status": "plan",
            "settings": {"targetSeconds": 60, "duration": 5, "ratio": "16:9"},
            "created": now,
            "updated": now,
        }

    def test_director_raises_budget_to_fit_speech(self):
        self.service._save(self._episode(8))
        self.service.direct_beat("ep0001", 1)
        beat = self.service._load("ep0001")["beats"][0]
        # 导演层已经把预算抬到台词装得下（台词 ≈9.4s + 呼吸）
        self.assertGreater(beat["targetDuration"], 8)
        self.assertGreater(beat["speechSeconds"], 5.5)
        self.assertEqual(beat["durationPlanned"], 8)

    def test_breakdown_grows_the_beat_instead_of_speeding_up(self):
        episode = self._episode(8)
        # 手写一个「预算只有 8 秒」的导演计划，跳过导演层，直接验拆镜分配
        episode["beats"][0]["director"] = {
            "purpose": "dialogue",
            "coverage": [
                {
                    "function": "dialogue",
                    "content": "面包摊前反打，莉娜连珠回击。",
                    "actionKey": "mock_price",
                    "duration": 8,
                }
            ],
            "plannedSeconds": 8,
            "durationBudget": 8,
        }
        self.service._save(episode)
        result = self.service.breakdown_beat("ep0001", 1)
        scene = result["scenes"][0]
        need = speech.line_seconds(FAST_LINE, "语速偏快") + speech.line_seconds(
            "喂，这打扮……应该是魔女吧？", "压低声音"
        )
        self.assertGreaterEqual(scene["duration"], need, "镜头必须念得完这两句")
        self.assertEqual(scene["duration"], sum(s["duration"] for s in result["scenes"]))
        self.assertEqual(result["beats"][0]["durationSource"], "speech")
        self.assertGreater(result["beats"][0]["targetDuration"], 8)
        self.assertTrue(any("台词按语速" in str(w) for w in result.get("warnings") or []))

    def test_uncast_line_is_kept(self):
        self.service._save(self._episode(8))
        self.service.direct_beat("ep0001", 1)
        result = self.service.breakdown_beat("ep0001", 1)
        scenes = result["scenes"]
        speakers = [line["speaker"] for scene in scenes for line in (scene.get("dialogue") or [])]
        self.assertIn("围观者甲", speakers, "不在 cast 里的说话人不能静默丢掉")
        self.assertTrue(any(line.get("uncast") for scene in scenes for line in (scene.get("dialogue") or [])))


if __name__ == "__main__":
    unittest.main(verbosity=2)


class SegmentRateTest(unittest.TestCase):
    def test_per_phrase_rates_change_total_and_contour(self):
        from darkroom import speech

        line = "两个？价格一模一样，却比隔壁镇子的小了一圈！大叔，我知道你这面包硬的和铁锤一样，但铁匠卖锤子也不会缺斤少两啊！"
        segments = [
            {"text": "两个？", "rate": 1.0},
            {"text": "价格一模一样，却比隔壁镇子的小了一圈！", "rate": 1.25},
            {"text": "大叔，我知道你这面包硬的和铁锤一样，", "rate": 1.1},
            {"text": "但铁匠卖锤子也不会缺斤少两啊！", "rate": 1.15},
        ]
        flat = speech.line_seconds(line, "语速偏快 1.15×、一句顶一句")
        segmented = speech.line_seconds(line, "语速偏快、一句顶一句", segments)
        self.assertLess(segmented, flat, "吐槽段加速应该比整句 1.15× 更短")
        note = speech.segment_note({"segments": segments})
        self.assertIn("1.25×", note)
        self.assertIn("慢半拍", note)

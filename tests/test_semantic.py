"""语义 beat（S1）与停顿归属（S2）：规范化、时长、导演/拆镜落盘。

Run:  python -m unittest tests.test_semantic -v
"""

from __future__ import annotations

import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom import semantic  # noqa: E402
from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import EpisodeService  # noqa: E402
from darkroom.store import Library  # noqa: E402


def semantic_rows() -> list[dict]:
    return [
        {"line": "别哭丧着脸", "speaker": "老师", "intent": "通知式安抚", "pause": 0},
        {"line": "", "speaker": "", "intent": "制造落差", "pause": "尾后 0.4", "reaction": True},
        {
            "line": "土木工程，死路一条！",
            "speaker": "老师",
            "intent": "补刀",
            "pause": 0.3,
            "turn": "他闭嘴了",
        },
    ]


def beat_with_semantic(index: int = 1, **overrides) -> dict:
    beat = {
        "id": "b1",
        "index": index,
        "title": "入室抢劫般的招生",
        "summary": "老师把星瑕夹在腋下带走。",
        "intent": "强势与弱势的权力关系；观众感到荒诞和受胁迫。",
        "dialogue": [{"speaker": "老师", "line": "别客气，跟我走。", "delivery": "爽朗"}],
        "characters": ["星瑕"],
        "sentenceStart": 1,
        "sentenceEnd": 1,
        "sourceText": "老师笑着搂住星瑕的肩膀，把他夹在腋下往门外走。",
        "setting": "星瑕家门口·日",
        "targetDuration": 5,
        "estimatedShots": 1,
        "productionMode": "standard",
        "modeTags": [],
        "status": "planned",
        "sceneIds": [],
        "semanticBeats": semantic_rows(),
    }
    beat.update(overrides)
    return beat


def make_episode(beats: list[dict] | None = None) -> dict:
    return {
        "id": "ep0001",
        "title": "绑架式招生",
        "chapter": "老师笑着搂住星瑕的肩膀，把他夹在腋下往门外走。星瑕挣扎着喊：“放我下来！”",
        "visualStyle": "",
        "targetSeconds": 30,
        "settings": {"styleKey": "semi"},
        "cast": [
            {
                "index": 0,
                "name": "星瑕",
                "people": ["少年"],
                "identityCode": "CHR-TEST",
                "face": "清秀",
                "hair": "黑色短发",
                "body": "身高178cm",
                "outfit": "浅色短袖衬衫",
                "status": "ready",
                "referenceImageId": "i0001",
            }
        ],
        "beats": beats if beats is not None else [beat_with_semantic()],
        "scenes": [],
        "takes": [],
    }


class SemanticHelperTests(unittest.TestCase):
    def test_normalizes_pause_reaction_and_turn(self):
        rows = semantic.normalize_semantic_beats(semantic_rows())
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["intent"], "通知式安抚")
        self.assertFalse(rows[0]["reaction"])
        self.assertTrue(rows[1]["reaction"])
        self.assertEqual(rows[1]["pause"], 0.4)
        self.assertEqual(rows[1]["line"], "")
        self.assertEqual(rows[2]["turn"], "他闭嘴了")
        self.assertEqual(rows[2]["pause"], 0.3)
        self.assertEqual([row["index"] for row in rows], [1, 2, 3])
        for row in rows:
            self.assertGreaterEqual(row["duration"], 0.4)

    def test_aliases_and_empty_rows(self):
        rows = semantic.normalize_semantic_beats(
            [
                {},
                {"台词": "要就要，不要我走人。", "说话人": "莉娜", "意图": "最后报价", "停顿": "0"},
                {"line": "x", "duration": 1.5, "pause": 9},
            ]
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["line"], "要就要，不要我走人。")
        self.assertEqual(rows[0]["speaker"], "莉娜")
        self.assertEqual(rows[0]["pause"], 0.0)
        self.assertEqual(rows[1]["duration"], 1.5)
        self.assertEqual(rows[1]["pause"], 2.5)

    def test_duration_estimate_and_totals(self):
        self.assertAlmostEqual(semantic.estimate_duration("一二三四五六七八九", 0.4), 2.4, places=2)
        self.assertEqual(semantic.estimate_duration("", 0.0, True), 0.6)
        beat = {"semanticBeats": semantic_rows()}
        rows = semantic.beats_of(beat)
        self.assertAlmostEqual(semantic.total_seconds(beat), sum(r["duration"] for r in rows), places=2)
        self.assertAlmostEqual(semantic.pause_seconds(beat), 0.7, places=2)
        self.assertEqual(semantic.total_seconds({}), 0.0)

    def test_covers_and_coverage_seconds(self):
        beat = {"semanticBeats": semantic_rows()}
        self.assertEqual(semantic.normalize_covers("1,2", beat), [1, 2])
        self.assertEqual(semantic.normalize_covers([2, 9, 2, "x"], beat), [2])
        self.assertEqual(semantic.normalize_covers(None, beat), [])
        seconds = semantic.coverage_seconds(beat, [1, 2])
        rows = semantic.beats_of(beat)
        self.assertAlmostEqual(seconds, rows[0]["duration"] + rows[1]["duration"], places=2)
        fields = semantic.scene_fields(beat, [1, 2])
        self.assertEqual(fields["semanticBeatIndexes"], [1, 2])
        self.assertAlmostEqual(fields["semanticSeconds"], seconds, places=2)
        self.assertEqual(semantic.scene_fields(beat, []), {})

    def test_normalize_bearer_and_head_plan(self):
        self.assertEqual(semantic.normalize_bearer("pause"), "停顿")
        self.assertEqual(semantic.normalize_bearer("反应镜"), "反应")
        self.assertEqual(semantic.normalize_bearer("乱写"), "")
        self.assertEqual(semantic.normalize_head_plan("只对嘴"), "只对嘴+剪辑")
        self.assertEqual(semantic.normalize_head_plan("lock"), "锁死")
        self.assertEqual(semantic.normalize_head_plan(""), "")

    def test_ensure_pause_bearer_plan_and_fallback(self):
        beat = {"semanticBeats": semantic_rows()}
        director = {
            "coverage": [
                {"function": "action", "bearer": "说话"},
                {"function": "reaction", "bearer": "反应"},
            ]
        }
        semantic.ensure_pause_bearer(director, beat)
        self.assertEqual(director["coverage"][1]["bearer"], "停顿")
        self.assertEqual(director["pauseBearer"], {"shot": 2, "seconds": 0.7, "source": "auto"})

        planned = {
            "coverage": [
                {"function": "action", "bearer": "停顿"},
                {"function": "reaction", "bearer": "反应"},
            ]
        }
        semantic.ensure_pause_bearer(planned, beat)
        self.assertEqual(planned["pauseBearer"]["shot"], 1)
        self.assertEqual(planned["pauseBearer"]["source"], "plan")

        no_pause = {"coverage": [{"function": "action", "bearer": "说话"}], "pauseBearer": {"shot": 1}}
        semantic.ensure_pause_bearer(no_pause, {"semanticBeats": [{"line": "走。", "pause": 0}]})
        self.assertNotIn("pauseBearer", no_pause)

    def test_prompt_blocks_and_empty_without_semantic(self):
        beat = {"semanticBeats": semantic_rows()}
        block = semantic.prompt_block(beat)
        for text in ("语义 beat 表",  "无（纯反应）", "制造落差", "停顿：0.4s", "局面变化：他闭嘴了", "停顿合计 0.70s"):
            self.assertIn(text, block)
        self.assertEqual(semantic.prompt_block({}), "")
        self.assertEqual(semantic.director_instruction({}), "")
        self.assertEqual(semantic.breakdown_instruction({}), "")
        self.assertIn("bearer=停顿", semantic.director_instruction(beat))
        director = {"coverage": [{"bearer": "停顿"}], "pauseBearer": {"shot": 1, "seconds": 0.7, "source": "plan"}}
        hint = semantic.breakdown_instruction(beat, director)
        self.assertIn("停顿承担：第 1 镜", hint)
        self.assertIn("0.7s", hint)
        self.assertIn("第 1 镜", semantic.pause_bearer_line(director))


class SemanticServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-semantic-")
        self.addCleanup(self.tmp.cleanup)
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))
        self.service._save(make_episode())

    def _director_response(self) -> dict:
        return {
            "purpose": "action",
            "audienceTakeaway": "强势带走",
            "subtext": "",
            "performanceNotes": "",
            "revealOrder": [],
            "mustNotDo": [],
            "coverage": [
                {
                    "function": "action",
                    "actionKey": "carry_xingxia_out",
                    "shotSize": "中景",
                    "camera": "横向跟移",
                    "content": "老师把星瑕夹在腋下往门外走，星瑕双脚离地。",
                    "duration": 5,
                    "covers": [1],
                    "bearer": "speak",
                    "headPlan": "lock",
                },
                {
                    "function": "reaction",
                    "actionKey": "xingxia_shock",
                    "shotSize": "近景",
                    "camera": "固定",
                    "content": "星瑕愣住，嘴唇动了动没说话。",
                    "duration": 5,
                    "covers": [2, 3],
                    "bearer": "reaction",
                    "headPlan": "只对嘴",
                },
            ],
        }

    def test_director_normalization_keeps_semantic_fields_and_pause_bearer(self):
        beat = beat_with_semantic(targetDuration=10)
        director = self.service._normalize_director(self._director_response(), beat, False)
        first, second = director["coverage"]
        self.assertEqual(first["covers"], [1])
        self.assertEqual(first["bearer"], "说话")
        self.assertEqual(first["headPlan"], "锁死")
        self.assertEqual(second["covers"], [2, 3])
        self.assertEqual(second["headPlan"], "只对嘴+剪辑")
        # 模型没指定停顿承担 → 兜底落在反应镜（第 2 镜），bearer 由「反应」改「停顿」
        self.assertEqual(second["bearer"], "停顿")
        self.assertEqual(director["pauseBearer"]["shot"], 2)
        self.assertEqual(director["pauseBearer"]["source"], "auto")
        self.assertEqual(director["durationBudget"], 10)

    def test_semantic_total_raises_director_budget(self):
        long_line = "这一句话非常非常长，长到必须占用超过五秒钟的剪辑时间才念得完。"
        beat = beat_with_semantic(
            targetDuration=5,
            dialogue=[],
            semanticBeats=[{"line": long_line, "intent": "抬价", "pause": 0.4}, {"line": long_line, "intent": "补刀", "pause": 0.4}],
        )
        total = semantic.total_seconds(beat)
        self.assertGreater(total, 5)
        director = self.service._normalize_director(self._director_response(), beat, False)
        self.assertGreaterEqual(director["durationBudget"], math.ceil(total))

    def test_director_prompt_includes_semantic_table_and_fields(self):
        captured = {}

        class FakeClient:
            def chat_json(self, messages, **kwargs):
                captured["messages"] = messages
                return {
                    "purpose": "action",
                    "audienceTakeaway": "",
                    "coverage": [
                        {
                            "function": "establishing",
                            "actionKey": "carry",
                            "content": "老师把星瑕夹在腋下往门外走。",
                            "duration": 5,
                            "covers": [1],
                            "bearer": "说话",
                            "headPlan": "锁死",
                        }
                    ],
                }

        neutral = beat_with_semantic(
            title="桌边对话",
            summary="两人隔着桌子一问一答。",
            intent="老师试探，星瑕防备。",
            sourceText="老师坐在桌边开口。",
        )
        self.service._save(make_episode(beats=[neutral]))
        self.service._text_llm = lambda settings: (FakeClient(), "fake", "deepseek")
        self.service.direct_beat("ep0001", 1)
        user_text = captured["messages"][1]["content"]
        self.assertIn("语义 beat 表", user_text)
        self.assertIn("无（纯反应）", user_text)
        self.assertIn("局面变化：他闭嘴了", user_text)
        self.assertIn("covers", user_text)
        self.assertIn("bearer=停顿", user_text)
        stored = self.service._load("ep0001")
        beat = stored["beats"][0]
        self.assertEqual(beat["director"]["coverage"][0]["covers"], [1])
        self.assertEqual(beat["director"]["pauseBearer"]["shot"], 1)

    def test_breakdown_attaches_semantic_fields_to_scene_and_prompt(self):
        class FakeClient:
            def __init__(self):
                self.calls = []

            def chat_json(self, messages, **kwargs):
                self.calls.append(messages)
                system = messages[0]["content"]
                if system.startswith("DIRECTOR_V1"):
                    return {
                        "purpose": "action",
                        "audienceTakeaway": "",
                        "coverage": [
                            {
                                "function": "action",
                                "actionKey": "carry_xingxia_out",
                                "content": "老师把星瑕夹在腋下往门外走。",
                                "duration": 5,
                                "covers": [1],
                                "bearer": "说话",
                                "headPlan": "锁死",
                            }
                        ],
                    }
                if system.startswith("BREAKDOWN_V1"):
                    return {
                        "shots": [
                            {
                                "title": "夹在腋下带走",
                                "function": "action",
                                "actionKey": "carry_xingxia_out",
                                "characters": ["星瑕"],
                                "duration": 5,
                                "readableText": [],
                                "shotSize": "中景",
                                "camera": "横向跟移",
                                "action": "老师把星瑕夹在腋下往门外走",
                                "performance": "星瑕双脚离地，手抓门框",
                                "subtext": "以招生为名的强行带走",
                                "entryState": "星瑕站在门口",
                                "exitState": "星瑕被带出门外",
                                "sound": "鞋底摩擦地面",
                                "transition": "切到门外",
                                "covers": [1, 2, 3],
                                "bearer": "说话",
                                "prompt": "中景，门口，老师侧身用一只手臂把星瑕夹在腋下往门外走……" * 8,
                                "dialogue": [
                                    {"speaker": "老师", "line": "别客气，跟我走。", "delivery": "爽朗"}
                                ],
                            }
                        ]
                    }
                if system.startswith("CRITIC_V1"):
                    return {"ok": True, "issues": [], "shots": []}
                return {}

        fake = FakeClient()
        self.service._text_llm = lambda settings: (fake, "fake", "deepseek")
        self.service.breakdown_beat("ep0001", 1)
        breakdown_calls = [
            messages for messages in fake.calls
            if messages[0]["content"].startswith("BREAKDOWN_V1")
        ]
        self.assertTrue(breakdown_calls)
        user_text = breakdown_calls[0][1]["content"]
        self.assertIn("语义 beat 表", user_text)
        self.assertIn("无（纯反应）", user_text)
        self.assertIn("停顿承担：第 1 镜", user_text)
        self.assertIn("covers", user_text)
        stored = self.service._load("ep0001")
        scene = stored["scenes"][0]
        self.assertEqual(scene["semanticBeatIndexes"], [1, 2, 3])
        rows = semantic.beats_of(stored["beats"][0])
        self.assertAlmostEqual(scene["semanticSeconds"], sum(r["duration"] for r in rows), places=2)
        self.assertEqual(scene["bearer"], "说话")


class AnalyzeSemanticTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-semantic-analyze-")
        self.addCleanup(self.tmp.cleanup)
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))

    def test_analyze_keeps_semantic_beats_with_pause_and_reaction(self):
        plan = {
            "episodeTitle": "绑架式招生",
            "summary": "老师把星瑕带走。",
            "characters": [
                {
                    "name": "星瑕",
                    "people": ["少年"],
                    "face": "清秀，眉眼温和",
                    "hair": "黑色短发",
                    "body": "身高178cm",
                    "outfit": "浅色短袖衬衫、深色休闲长裤、旧帆布鞋",
                    "personality": "表面怂、反应真实",
                    "background": "刚高中毕业",
                    "tags": ["男主"],
                    "evidence": [1],
                }
            ],
            "locations": [
                {
                    "name": "星瑕家门口",
                    "time": "白天",
                    "interiorExterior": "外景",
                    "description": "普通住宅门口，台阶与门框",
                    "light": "午后硬光",
                    "setDressing": "门框、门槛",
                    "evidence": [1, 2],
                }
            ],
            "props": [],
            "beats": [
                {
                    "title": "强行带走",
                    "summary": "老师搂住星瑕把他带走，星瑕挣扎但无法脱身。",
                    "intent": "强势与弱势的权力关系；观众感到荒诞和受胁迫。",
                    "dialogue": [
                        {"speaker": "老师", "line": "别客气，跟我走。", "delivery": "爽朗"},
                        {"speaker": "星瑕", "line": "放我下来！", "delivery": "挣扎"},
                    ],
                    "characters": ["星瑕"],
                    "location": "星瑕家门口",
                    "props": [],
                    "sentenceStart": 1,
                    "sentenceEnd": 2,
                    "setting": "星瑕家门口·日",
                    "estimatedShots": 1,
                    "targetDuration": 5,
                    "productionMode": "standard",
                    "modeTags": [],
                    "semanticBeats": [
                        {"line": "别客气，跟我走。", "speaker": "老师", "intent": "通知", "pause": 0, "turn": "", "reaction": False},
                        {"line": "", "speaker": "", "intent": "制造落差", "pause": 0.4, "turn": "", "reaction": True},
                        {"line": "放我下来！", "speaker": "星瑕", "intent": "反抗", "pause": 0.4, "turn": "星瑕被带走", "reaction": False},
                    ],
                }
            ],
        }

        class FakeChat:
            def chat_json(self, messages, **kwargs):
                return json.loads(json.dumps(plan, ensure_ascii=False))

        self.service._text_llm = lambda settings: (FakeChat(), "test-text", "deepseek")
        chapter = "老师笑着搂住星瑕的肩膀，把他夹在腋下往门外走。星瑕挣扎着喊：“放我下来！”" * 3
        episode = self.service.analyze(title="绑架式招生", chapter=chapter, target_seconds=30)
        rows = episode["beats"][0]["semanticBeats"]
        self.assertEqual(len(rows), 3)
        self.assertTrue(rows[1]["reaction"])
        self.assertEqual(rows[1]["pause"], 0.4)
        self.assertEqual(rows[2]["turn"], "星瑕被带走")
        self.assertGreaterEqual(rows[0]["duration"], 0.4)

    def test_update_beat_accepts_semantic_beats(self):
        self.service._save(make_episode(beats=[beat_with_semantic()]))
        updated = self.service.update_beat(
            "ep0001", 1, {"semanticBeats": [{"line": "走。", "pause": 0.2, "intent": "催促"}]}
        )
        rows = updated["beats"][0]["semanticBeats"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["line"], "走。")
        cleared = self.service.update_beat("ep0001", 1, {"semanticBeats": []})
        self.assertNotIn("semanticBeats", cleared["beats"][0])


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""局面账本：schema、按场次生效、读写服务与提示词注入。

Run:  python -m unittest tests.test_situation -v
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom import situation  # noqa: E402
from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import EpisodeService  # noqa: E402
from darkroom.store import Library  # noqa: E402


def make_entry(beat: int = 1, **overrides) -> dict:
    entry = {
        "beatIndex": beat,
        "sceneNo": "一·1",
        "location": "飞艇甲板",
        "present": ["老师", "男主"],
        "ahead": "老师",
        "done": "人已上船、退路已断",
        "pending": "男主情绪",
        "nature": "争夺",
        "linkPrev": "上一场在舱门口被堵住",
    }
    entry.update(overrides)
    return entry


def make_episode() -> dict:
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
                "identityCode": "CHR-TEST",
                "face": "清秀",
                "hair": "黑色短发",
                "body": "身高178cm",
                "outfit": "浅色短袖衬衫",
                "status": "ready",
                "referenceImageId": "i0001",
            }
        ],
        "beats": [
            {
                "id": "b1",
                "index": 1,
                "title": "强行带走",
                "summary": "老师搂住星瑕把他带走，星瑕挣扎但无法脱身。",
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
            }
        ],
        "scenes": [],
        "takes": [],
    }


class LedgerSchemaTests(unittest.TestCase):
    def test_normalizes_aliases_and_lists(self):
        entry = situation.normalize_entry(
            {
                "beat": "2",
                "场次": "二·2",
                "地点": "飞艇甲板",
                "在场": "老师、男主，老师",
                "谁占上风": "老师",
                "已完成": "人已上船",
                "还悬着": "男主情绪",
                "性质": "收尾",
            }
        )
        self.assertEqual(entry["beatIndex"], 2)
        self.assertEqual(entry["sceneNo"], "二·2")
        self.assertEqual(entry["present"], ["老师", "男主"])
        self.assertEqual(entry["nature"], "收尾")
        self.assertEqual(entry["linkPrev"], "")

    def test_rejects_missing_and_invalid_nature(self):
        with self.assertRaises(ValueError) as ctx:
            situation.normalize_entry(make_entry(nature="搞笑"))
        self.assertIn("性质", str(ctx.exception))
        with self.assertRaises(ValueError) as ctx:
            situation.normalize_entry(make_entry(present=[]))
        self.assertIn("present", str(ctx.exception))
        with self.assertRaises(ValueError):
            situation.normalize_entry(make_entry(beatIndex=0))
        with self.assertRaises(ValueError):
            situation.normalize_entry({"location": "甲板"})

    def test_ledger_sorted_and_duplicates_rejected(self):
        entries = situation.normalize_ledger(
            {"entries": [make_entry(5), make_entry(1)]}
        )
        self.assertEqual([item["beatIndex"] for item in entries], [1, 5])
        with self.assertRaises(ValueError) as ctx:
            situation.normalize_ledger([make_entry(1), make_entry(1)])
        self.assertIn("重复", str(ctx.exception))
        self.assertEqual(situation.normalize_ledger(None), [])

    def test_entry_for_beat_uses_latest_starting_row(self):
        entries = [
            situation.normalize_entry(make_entry(1, nature="争夺")),
            situation.normalize_entry(make_entry(3, nature="收尾")),
        ]
        self.assertEqual(situation.entry_for_beat(entries, 1)["nature"], "争夺")
        self.assertEqual(situation.entry_for_beat(entries, 2)["nature"], "争夺")
        self.assertEqual(situation.entry_for_beat(entries, 4)["nature"], "收尾")
        self.assertIsNone(situation.entry_for_beat(entries, 0))
        self.assertIsNone(situation.entry_for_beat([], 1))

    def test_prompt_block_has_amplitude_and_link(self):
        entry = situation.normalize_entry(make_entry(nature="争夺"))
        block = situation.prompt_block(entry)
        for text in (
            "本场局面账本",
            "场次：一·1",
            "地点：飞艇甲板",
            "在场：老师、男主",
            "谁占上风：老师",
            "已完成：人已上船、退路已断",
            "还悬着：男主情绪",
            "性质：争夺 → 动作幅度默认 80%",
            "上一场衔接：上一场在舱门口被堵住",
        ):
            self.assertIn(text, block)
        self.assertEqual(situation.prompt_block(None), "")
        self.assertEqual(situation.prompt_block(make_entry(nature="戏弄")), situation.prompt_block(situation.normalize_entry(make_entry(nature="戏弄"))))
        self.assertIn("20%", situation.prompt_block(situation.normalize_entry(make_entry(nature="戏弄"))))
        self.assertIn("30%", situation.prompt_block(situation.normalize_entry(make_entry(nature="收尾"))))

    def test_entries_of_skips_broken_rows(self):
        episode = {
            "situationLedger": {
                "entries": [
                    make_entry(2),
                    {"beatIndex": 1, "nature": "瞎写"},
                    "not-a-row",
                ]
            }
        }
        entries = situation.entries_of(episode)
        self.assertEqual([item["beatIndex"] for item in entries], [2])


class LedgerServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-situation-")
        self.addCleanup(self.tmp.cleanup)
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))
        self.service._save(make_episode())

    def test_upsert_query_and_delete_by_beat(self):
        public = self.service.upsert_situation_entry("ep0001", make_entry(2, sceneNo="二·2"))
        self.assertEqual(public["situationLedger"]["entries"][0]["beatIndex"], 2)
        self.service.upsert_situation_entry("ep0001", make_entry(4, sceneNo="二·4", nature="收尾"))
        self.service.upsert_situation_entry("ep0001", make_entry(2, sceneNo="二·2", nature="戏弄"))

        ledger = self.service.situation_ledger("ep0001")
        self.assertEqual([item["beatIndex"] for item in ledger["entries"]], [2, 4])
        self.assertEqual(ledger["entries"][0]["nature"], "戏弄")

        resolved = self.service.situation_ledger("ep0001", beat=3)
        self.assertEqual(resolved["entry"]["beatIndex"], 2)
        self.assertIn("动作幅度默认 20%", resolved["prompt"])
        self.assertIsNone(self.service.situation_ledger("ep0001", beat=1)["entry"])
        with self.assertRaises(ValueError):
            self.service.situation_ledger("ep0001", beat="x")

        cleared = self.service.delete_situation_entry("ep0001", 2)
        self.assertEqual([item["beatIndex"] for item in cleared["situationLedger"]["entries"]], [4])
        with self.assertRaises(ValueError):
            self.service.delete_situation_entry("ep0001", 2)

    def test_replace_and_clear_ledger(self):
        public = self.service.set_situation_ledger(
            "ep0001", {"entries": [make_entry(3), make_entry(1)]}
        )
        self.assertEqual(
            [item["beatIndex"] for item in public["situationLedger"]["entries"]], [1, 3]
        )
        self.assertIn("situationLedger", self.service._load("ep0001"))
        cleared = self.service.set_situation_ledger("ep0001", [])
        self.assertNotIn("situationLedger", cleared)
        with self.assertRaises(ValueError):
            self.service.set_situation_ledger("ep0001", "oops")


class PromptInjectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-situation-prompt-")
        self.addCleanup(self.tmp.cleanup)
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))
        self.service._save(make_episode())

        director = {
            "purpose": "coverage",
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
                    "content": "老师把星瑕夹在腋下往门外走",
                    "duration": 5,
                }
            ],
        }
        shots = {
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
                    "prompt": "中景，门口，老师侧身用一只手臂把星瑕夹在腋下……" * 8,
                    "dialogue": [
                        {"speaker": "老师", "line": "别客气，跟我走。", "delivery": "爽朗"}
                    ],
                }
            ]
        }

        class CaptureChat:
            def __init__(self):
                self.calls = []

            def chat_json(self, messages, **kwargs):
                self.calls.append(messages)
                system = messages[0]["content"]
                if "DIRECTOR_V1" in system:
                    return json.loads(json.dumps(director, ensure_ascii=False))
                if "BREAKDOWN_V1" in system:
                    return json.loads(json.dumps(shots, ensure_ascii=False))
                if "CRITIC_V1" in system:
                    return {"ok": True, "issues": [], "shots": shots["shots"]}
                return {}

        self.chat = CaptureChat()
        self.service._text_llm = lambda settings: (self.chat, "test-text", "deepseek")

    def _user_texts(self) -> str:
        return "\n".join(
            message["content"]
            for call in self.chat.calls
            for message in call
            if message.get("role") == "user"
        )

    def test_director_and_breakdown_prompts_carry_situation(self):
        self.service.upsert_situation_entry(
            "ep0001", make_entry(1, location="星瑕家门口", nature="争夺")
        )
        self.service.direct_beat("ep0001", 1)
        director_text = self._user_texts()
        self.assertIn("本场局面账本", director_text)
        self.assertIn("地点：星瑕家门口", director_text)
        self.assertIn("谁占上风：老师", director_text)
        self.assertIn("性质：争夺 → 动作幅度默认 80%", director_text)

        self.chat.calls.clear()
        self.service.breakdown_beat("ep0001", 1)
        breakdown_text = self._user_texts()
        self.assertIn("本场局面账本", breakdown_text)
        self.assertIn("还悬着：男主情绪", breakdown_text)
        self.assertIn("性质：争夺 → 动作幅度默认 80%", breakdown_text)

    def test_prompt_unchanged_without_ledger(self):
        self.service.direct_beat("ep0001", 1)
        self.assertNotIn("本场局面账本", self._user_texts())
        self.chat.calls.clear()
        self.service.breakdown_beat("ep0001", 1)
        self.assertNotIn("本场局面账本", self._user_texts())

    def test_later_ledger_row_does_not_leak_backwards(self):
        self.service.upsert_situation_entry(
            "ep0001", make_entry(5, sceneNo="三·1", nature="收尾", location="飞艇甲板")
        )
        self.service.direct_beat("ep0001", 1)
        self.assertNotIn("本场局面账本", self._user_texts())


if __name__ == "__main__":
    unittest.main(verbosity=2)

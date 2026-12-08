"""剧本化按节拍分批调用的回归测试（不发网络请求）。"""

from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import EpisodeService, build_subtitles  # noqa: E402
from darkroom.store import Library  # noqa: E402

NOW = "2026-01-01T00:00:00+08:00"


def make_scene(scene_id: str, beat_id: str, title: str) -> dict:
    return {
        "id": scene_id,
        "beatId": beat_id,
        "title": title,
        "characters": ["顾青"],
        "dialogue": [],
        "duration": 5,
        "prompt": f"{title} 的原始画面提示词",
        "videoPrompt": "",
        "script": "",
        "selected": True,
    }


def make_beat(index: int, beat_id: str, title: str) -> dict:
    return {
        "id": beat_id,
        "index": index,
        "title": title,
        "summary": f"{title} 的摘要",
        "intent": f"{title} 的意图",
        "dialogue": [],
        "characters": ["顾青"],
        "setting": "外景·雨夜·站台",
        "targetDuration": 10,
        "status": "expanded",
        "sceneIds": [],
    }


def make_episode() -> dict:
    return {
        "id": "ep0001",
        "title": "雨夜站台",
        "chapter": "第1句。第2句。",
        "chapters": [],
        "summary": "",
        "visualStyle": "写实电影感",
        "ratio": "16:9",
        "targetSeconds": 30,
        "cast": [],
        "beats": [make_beat(1, "b1", "第一拍"), make_beat(2, "b2", "第二拍")],
        "scenes": [
            make_scene("s1", "b1", "站台全景"),
            make_scene("s2", "b1", "回望"),
            make_scene("s3", "b2", "走上台阶"),
            make_scene("s4", "b2", "推门"),
        ],
        "takes": [],
        "sentences": [{"index": 1, "text": "第1句。"}, {"index": 2, "text": "第2句。"}],
        "warnings": [],
        "adaptationNotes": "",
        "status": "plan",
        "audio": False,
        "settings": {"targetSeconds": 30, "duration": 5, "ratio": "16:9", "generateAudio": False, "style": ""},
        "chapterFile": "chapters/ep0001.md",
        "finalVideoFile": None,
        "finalDuration": 0,
        "created": NOW,
        "updated": NOW,
    }


class BatchScriptClient:
    """按输入里的 scene id 回剧本；fail_on 可以指定第几批失败，或 "all" 全失败。"""

    def __init__(self, fail_on=None) -> None:
        self.calls: list[str] = []
        self.fail_on = fail_on

    def chat_json(self, messages, **kwargs):
        instruction = str(messages[-1].get("content") or "")
        self.calls.append(instruction)
        waiting = self.fail_on == "all" or (
            isinstance(self.fail_on, int) and len(self.calls) == self.fail_on
        )
        if waiting:
            raise RuntimeError("模拟这一批失败")
        ids = re.findall(r'"id":\s*"(s\d+)"', instruction)
        return {
            "scenes": [
                {
                    "id": scene_id,
                    "script": f"【场景】雨夜站台\n【动作】{scene_id} 的动作\n【镜头】中景",
                    "videoPrompt": f"{scene_id} 的可见画面，雨夜，中景，缓慢推近，冷蓝光线。",
                }
                for scene_id in dict.fromkeys(ids)
            ]
        }


class ScriptifyBatchingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-scriptify-")
        self.addCleanup(self.tmp.cleanup)
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))
        self.service._save(make_episode())

    def _use(self, client) -> None:
        self.service._text_llm = lambda settings: (client, "test-text", "deepseek")

    def test_one_call_per_beat_and_only_that_beats_scenes(self):
        client = BatchScriptClient()
        self._use(client)
        episode = self.service.scriptify("ep0001")
        self.assertEqual(len(client.calls), 2, "两个节拍应该各一次调用")
        self.assertIn("s1", client.calls[0])
        self.assertIn("s2", client.calls[0])
        self.assertNotIn("s3", client.calls[0], "第二批的镜头不能混进第一批")
        self.assertIn("s3", client.calls[1])
        by_id = {scene["id"]: scene for scene in episode["scenes"]}
        for scene_id in ("s1", "s2", "s3", "s4"):
            self.assertTrue(by_id[scene_id]["script"], scene_id)
            self.assertTrue(by_id[scene_id]["videoPrompt"], scene_id)
            self.assertTrue(by_id[scene_id]["sourcePrompt"], scene_id)
        self.assertTrue(episode["scriptifiedAt"])

    def test_second_batch_gets_previous_shot_context(self):
        client = BatchScriptClient()
        self._use(client)
        self.service.scriptify("ep0001")
        self.assertIn("上一镜", client.calls[1])
        self.assertIn("s2 的可见画面", client.calls[1], "第二批要带上一批最后一镜的画面，保证镜头连贯")

    def test_failed_batch_keeps_finished_batches(self):
        client = BatchScriptClient(fail_on=2)
        self._use(client)
        episode = self.service.scriptify("ep0001")
        by_id = {scene["id"]: scene for scene in episode["scenes"]}
        self.assertTrue(by_id["s1"]["script"], "第一批应该已经落盘")
        self.assertFalse(by_id["s3"]["script"], "失败的那批不该有剧本")

    def test_all_batches_failing_raises(self):
        client = BatchScriptClient(fail_on="all")
        self._use(client)
        with self.assertRaises(ValueError):
            self.service.scriptify("ep0001")

    def test_report_flags_narration_and_silent_scenes(self):
        class NoisyClient(BatchScriptClient):
            def chat_json(self, messages, **kwargs):
                payload = super().chat_json(messages, **kwargs)
                for item in payload["scenes"]:
                    item["script"] = "【旁白】五十年过去了。\n【动作】她把报纸折起来。"
                return payload

        self._use(NoisyClient())
        episode = self.service.scriptify("ep0001")
        report = episode["scriptifyReport"]
        self.assertEqual(report["total"], 4)
        self.assertEqual(report["scripted"], 4)
        self.assertEqual(report["narrationHits"], 4, "每场一处旁白段都该被数到")
        self.assertEqual(report["noDialogue"], 4, "这组 fixture 的镜头都没有台词")
        self.assertEqual(report["noDialogueRatio"], 1.0)
        self.assertEqual(report["narrationLines"], 0, "旁白段不等于 narration 字段")

    def test_narration_field_is_kept_and_counted(self):
        class NarrationClient(BatchScriptClient):
            def chat_json(self, messages, **kwargs):
                payload = super().chat_json(messages, **kwargs)
                for item in payload["scenes"]:
                    item["narration"] = "五十年过去，她死后的世界换了三个王朝。"
                return payload

        self._use(NarrationClient())
        episode = self.service.scriptify("ep0001")
        by_id = {scene["id"]: scene for scene in episode["scenes"]}
        self.assertTrue(by_id["s1"]["narration"].startswith("五十年过去"))
        self.assertEqual(episode["scriptifyReport"]["narrationLines"], 4)


class SubtitleNarrationTests(unittest.TestCase):
    def test_narration_becomes_a_cue_with_prefix(self):
        scenes = [
            {
                "id": "s1",
                "duration": 10,
                "dialogue": [],
                "narration": "五十年过去，科贝伦换了三个王朝。",
            },
            {"id": "s2", "duration": 5, "dialogue": [{"speaker": "莉娜", "line": "走了。"}]},
        ]
        srt = build_subtitles({"scenes": scenes, "voicePlan": {}}, scenes)
        self.assertIn("旁白：五十年过去", srt)
        self.assertIn("莉娜：走了。", srt)
        self.assertLess(srt.index("旁白："), srt.index("莉娜："), "旁白在本场开头，对白在后")

    def test_no_narration_no_cue(self):
        scenes = [{"id": "s1", "duration": 5, "dialogue": [{"speaker": "莉娜", "line": "走了。"}]}]
        srt = build_subtitles({"scenes": scenes}, scenes)
        self.assertNotIn("旁白", srt)


if __name__ == "__main__":
    unittest.main()

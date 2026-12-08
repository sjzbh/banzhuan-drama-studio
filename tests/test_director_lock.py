"""回归测试：生成导演计划时模型调用必须在锁外，否则页面会假死。

以前 direct_beat 把整段 chat_json（几十秒到几分钟）包在 `with self.lock` 里，
期间 GET /api/episodes/{id} 等请求全部排队；这里用一个会阻塞的假文本客户端
验证：模型正在跑的时候，get() 仍然能立刻返回。
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import EpisodeService  # noqa: E402
from darkroom.store import Library  # noqa: E402

SENTENCES = [{"index": index, "text": f"第{index}句，雨声很轻。"} for index in range(1, 5)]


def make_beat() -> dict:
    return {
        "id": "b1",
        "index": 1,
        "title": "节拍 1",
        "summary": "她走进雨夜站台。",
        "characters": ["顾青"],
        "sentenceStart": 1,
        "sentenceEnd": 2,
        "sourceText": "第1句，雨声很轻。第2句，雨声很轻。",
        "setting": "外景·雨夜·站台",
        "estimatedShots": 1,
        "targetDuration": 10,
        "productionMode": "standard",
        "modeTags": [],
        "dialogueTurns": 0,
        "continuousTime": True,
        "locationChanges": 0,
        "status": "planned",
        "sceneIds": [],
        "serial": 1,
        "error": "",
    }


def make_episode() -> dict:
    now = "2026-01-01T00:00:00+08:00"
    return {
        "id": "ep0001",
        "title": "雨夜站台",
        "chapter": "".join(item["text"] for item in SENTENCES),
        "chapters": [],
        "summary": "",
        "visualStyle": "写实电影感",
        "ratio": "16:9",
        "targetSeconds": 30,
        "cast": [
            {
                "index": 0,
                "name": "顾青",
                "people": ["少女"],
                "appearance": "十七岁少女，齐肩黑发",
                "outfit": "灰色外套",
                "formChangeAt": 0,
                "identityCode": "CHR-00000001",
                "characterId": None,
                "referenceImageId": None,
                "status": "draft",
                "error": "",
            }
        ],
        "beats": [make_beat()],
        "scenes": [],
        "takes": [],
        "sentences": [dict(item) for item in SENTENCES],
        "warnings": [],
        "adaptationNotes": "",
        "status": "plan",
        "audio": False,
        "settings": {
            "targetSeconds": 30,
            "duration": 5,
            "ratio": "16:9",
            "generateAudio": False,
            "style": "",
        },
        "chapterFile": "chapters/ep0001.md",
        "finalVideoFile": None,
        "finalDuration": 0,
        "created": now,
        "updated": now,
    }


class BlockingChatClient:
    """chat_json 进去就卡住，直到测试放行——模拟一次几十秒的真实生成。"""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.payload = {
            "purpose": "establishing",
            "audienceTakeaway": "雨夜站台空着",
            "coverage": [
                {
                    "function": "establishing",
                    "content": "远景建立雨夜站台，缓慢推近灯牌",
                    "duration": 10,
                    "sound": "雨声",
                }
            ],
        }

    def chat_json(self, messages, **kwargs):
        self.started.set()
        self.release.wait(15)
        return json.loads(json.dumps(self.payload, ensure_ascii=False))


class DirectorLockTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-lock-")
        self.addCleanup(self.tmp.cleanup)
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))
        self.client = BlockingChatClient()
        self.service._text_llm = lambda settings: (self.client, "test-text", "deepseek")
        self.service._save(make_episode())

    def test_get_is_not_blocked_while_the_model_runs(self):
        result: dict = {}
        worker = threading.Thread(
            target=lambda: result.update(episode=self.service.direct_beat("ep0001", 1)),
            daemon=True,
        )
        worker.start()
        self.assertTrue(self.client.started.wait(5), "导演请求没有进入模型调用")

        probe: dict = {}

        def reader():
            started = time.time()
            probe["episode"] = self.service.get("ep0001")
            probe["elapsed"] = time.time() - started

        reader_thread = threading.Thread(target=reader, daemon=True)
        reader_thread.start()
        reader_thread.join(2.0)
        blocked = reader_thread.is_alive()

        self.client.release.set()
        worker.join(15)
        reader_thread.join(15)

        self.assertFalse(blocked, "模型还在跑的时候 get() 被锁住了：模型调用必须放在锁外")
        self.assertLess(probe.get("elapsed", 99), 1.0)
        beat = result["episode"]["beats"][0]
        self.assertTrue(beat["director"])
        self.assertEqual(beat["director"]["coverage"][0]["duration"], 10)


class BlockingBreakdownClient:
    """导演/自审立刻返回，拆镜头的模型调用卡住——模拟一次 30–40 秒的拆镜。"""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.breakdown_payload = {
            "shots": [
                {
                    "title": "站台雨光",
                    "function": "establishing",
                    "actionKey": "establish_platform",
                    "characters": ["顾青"],
                    "duration": 10,
                    "prompt": "雨夜站台，顾青站在灯牌下，中景，镜头缓慢推近，冷蓝雨光。",
                    "dialogue": [],
                }
            ]
        }

    def chat_json(self, messages, **kwargs):
        system = str(messages[0].get("content") or "") if messages else ""
        if "BREAKDOWN_V1" in system:
            self.started.set()
            self.release.wait(15)
            return json.loads(json.dumps(self.breakdown_payload, ensure_ascii=False))
        if "CRITIC_V1" in system:
            return {"ok": True, "issues": [], "shots": json.loads(json.dumps(self.breakdown_payload["shots"], ensure_ascii=False))}
        return {
            "purpose": "establishing",
            "coverage": [
                {"function": "establishing", "content": "建立雨夜站台", "duration": 10}
            ],
        }


class BreakdownLockTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-breakdown-lock-")
        self.addCleanup(self.tmp.cleanup)
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))
        self.client = BlockingBreakdownClient()
        self.service._text_llm = lambda settings: (self.client, "test-text", "deepseek")
        episode = make_episode()
        episode["beats"][0]["director"] = {
            "purpose": "establishing",
            "coverage": [
                {"function": "establishing", "content": "建立雨夜站台", "duration": 10}
            ],
            "plannedSeconds": 10,
            "durationBudget": 10,
        }
        self.service._save(episode)

    def test_get_is_not_blocked_while_the_shot_model_runs(self):
        result: dict = {}
        worker = threading.Thread(
            target=lambda: result.update(episode=self.service.breakdown_beat("ep0001", 1)),
            daemon=True,
        )
        worker.start()
        self.assertTrue(self.client.started.wait(5), "拆镜头没有进入模型调用")

        probe: dict = {}

        def reader():
            started = time.time()
            probe["episode"] = self.service.get("ep0001")
            probe["elapsed"] = time.time() - started

        reader_thread = threading.Thread(target=reader, daemon=True)
        reader_thread.start()
        reader_thread.join(2.0)
        blocked = reader_thread.is_alive()

        self.client.release.set()
        worker.join(15)
        reader_thread.join(15)

        self.assertFalse(blocked, "拆镜头跑模型时 get() 被锁住了：模型调用必须放在锁外")
        self.assertLess(probe.get("elapsed", 99), 1.0)
        beat = result["episode"]["beats"][0]
        self.assertEqual(beat["status"], "expanded")
        self.assertEqual(len(beat["sceneIds"]), 1)
        self.assertEqual(beat["actualSeconds"], 10)


if __name__ == "__main__":
    unittest.main()

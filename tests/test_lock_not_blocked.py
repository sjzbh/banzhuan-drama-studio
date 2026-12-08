# -*- coding: utf-8 -*-
"""网络调用不能占着 self.lock：生成中改首尾帧不该排队等 30 秒。

Run:  python -m unittest discover -s tests -p 'test_lock_not_blocked.py' -v
"""

from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from darkroom import pipeline as pipeline_module
from darkroom.config import Config
from darkroom.pipeline import EpisodeService
from darkroom.store import Library


class SlowClient:
    """模拟慢网络：查询/建任务各耗 0.6 秒。"""

    def __init__(self, *args, **kwargs):
        pass

    def get_video_task(self, task_id, channel="ark"):
        time.sleep(0.6)
        return {"id": task_id, "status": "running"}

    def create_video_task(self, *args, **kwargs):
        time.sleep(0.6)
        return {"id": "task-1", "status": "queued", "_channel": "ark"}


def make_episode(scene: dict) -> dict:
    return {
        "id": "ep0001",
        "title": "集市",
        "beats": [{"id": "b1", "index": 1, "title": "砍价", "sceneIds": [scene["id"]]}],
        "scenes": [scene],
        "takes": [],
        "warnings": [],
        "cast": [{"name": "莉娜", "referenceImageId": "i0323"}],
        "settings": {},
        "ratio": "16:9",
    }


class LockNotBlockedTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-lock-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))
        self._real_client = pipeline_module.ArkClient
        pipeline_module.ArkClient = SlowClient
        self.service.library.get_image = lambda image_id: SimpleNamespace(id=image_id, file="x.jpg")

    def tearDown(self):
        pipeline_module.ArkClient = self._real_client
        self.tmp.cleanup()

    def _measure_locked_call(self, worker) -> float:
        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        time.sleep(0.1)  # 让 worker 先进到网络调用
        started = time.time()
        self.service._load("ep0001")  # 只读，但要拿同一把锁
        elapsed = time.time() - started
        thread.join(timeout=5)
        return elapsed

    def test_poll_does_not_hold_the_lock(self):
        scene = {
            "id": "s1", "index": 1, "beatId": "b1", "beatIndex": 1, "title": "镜头 1",
            "status": "queued", "providerTaskId": "T1", "providerChannel": "ark",
            "duration": 5, "selected": True, "trashed": False, "characters": ["莉娜"],
            "keyframes": [],
        }
        self.service._save(make_episode(scene))
        elapsed = self._measure_locked_call(lambda: self.service.poll_scenes("ep0001"))
        self.assertLess(elapsed, 0.4, f"轮询占着锁 {elapsed:.2f}s，别的操作会排队")

    def test_generate_does_not_hold_the_lock(self):
        scene = {
            "id": "s1", "index": 1, "beatId": "b1", "beatIndex": 1, "title": "镜头 1",
            "status": "draft", "duration": 5, "selected": True, "trashed": False,
            "characters": ["莉娜"], "firstFrameImageId": "i1", "keyframes": [],
            "prompt": "莉娜站在摊前。", "shotSize": "中近景", "camera": "固定机位",
            "entryState": "莉娜站在摊前", "exitState": "莉娜抱着面包",
        }
        self.service._save(make_episode(scene))
        self.service.validate_scenes = lambda episode, ids=None: {"issues": []}
        elapsed = self._measure_locked_call(lambda: self.service.generate_scenes("ep0001"))
        self.assertLess(elapsed, 0.4, f"建任务占着锁 {elapsed:.2f}s，别的操作会排队")


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""End-to-end API test for the short-video pipeline with a fake Ark/DeepSeek."""

from __future__ import annotations

import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import requests
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SAMPLE_KEY = "test-key"


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


PNG_BUFFER = io.BytesIO()
Image.new("RGB", (720, 1280), (48, 62, 63)).save(PNG_BUFFER, "PNG")
PNG_BYTES = PNG_BUFFER.getvalue()


def make_video() -> bytes:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise unittest.SkipTest("ffmpeg not found")
    result = subprocess.run(
        [
            ffmpeg, "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=0x303e3f:s=320x240:r=24:d=1",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=1",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
            "-movflags", "frag_keyframe+empty_moov", "-f", "mp4", "pipe:1",
        ],
        capture_output=True,
        timeout=60,
    )
    if result.returncode != 0 or not result.stdout:
        raise unittest.SkipTest("ffmpeg failed")
    return result.stdout


VIDEO_BYTES = make_video()

SCRIPT_RESPONSE = {
    "title": "社恐的第一次开口",
    "hook": "他练习了 37 次「你好」。",
    "caption": "今晚他终于说出口。",
    "hashtags": ["社恐", "AI短片"],
    "shots": [
        {
            "narration": "他在门口站了十分钟。",
            "onScreenText": "第 37 次练习",
            "imagePrompt": "便利店门口的少年，攥着零钱",
            "videoPrompt": "镜头从背后缓慢推近",
            "duration": 5,
        },
        {
            "narration": "店员说：没关系，慢慢来。",
            "onScreenText": "原来不难",
            "imagePrompt": "收银台后的店员抬头微笑",
            "videoPrompt": "两人对视，镜头轻轻停住",
            "duration": 5,
        },
        {
            "narration": "他终于说出了那句练习很久的话。",
            "onScreenText": "你好",
            "imagePrompt": "便利店暖光下的少年侧脸，轻轻张口",
            "videoPrompt": "浅景深，镜头缓慢靠近",
            "duration": 5,
        },
    ],
}


class FakeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    task_polls: dict[str, int] = {}

    def log_message(self, fmt, *args):  # noqa: A003
        return

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}"

    def _send(self, status: int, payload, content_type: str = "application/json") -> None:
        if not isinstance(payload, bytes):
            payload = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):  # noqa: N802
        path = urllib.parse.urlsplit(self.path).path
        if path == "/api/v3/files/sample.png":
            self._send(200, PNG_BYTES, "image/png")
            return
        if path == "/api/v3/files/sample.mp4":
            self._send(200, VIDEO_BYTES, "video/mp4")
            return
        if path.startswith("/api/v3/contents/generations/tasks/"):
            task_id = path.rsplit("/", 1)[-1]
            count = FakeHandler.task_polls.get(task_id, 0) + 1
            FakeHandler.task_polls[task_id] = count
            if count < 2:
                self._send(200, {"id": task_id, "status": "running"})
            else:
                self._send(
                    200,
                    {
                        "id": task_id,
                        "status": "succeeded",
                        "content": {"video_url": f"{self.base}/api/v3/files/sample.mp4"},
                    },
                )
            return
        self._send(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        path = urllib.parse.urlsplit(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        if path == "/api/v3/chat/completions":
            self._send(
                200,
                {
                    "id": "chat-shorts",
                    "model": "test-text",
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": json.dumps(SCRIPT_RESPONSE, ensure_ascii=False),
                            },
                            "finish_reason": "stop",
                        }
                    ],
                },
            )
            return
        if path == "/api/v3/images/generations":
            self._send(
                200,
                {
                    "model": "test-image",
                    "created": int(time.time()),
                    "data": [{"url": f"{self.base}/api/v3/files/sample.png", "size": "720x1280"}],
                },
            )
            return
        if path == "/api/v3/contents/generations/tasks":
            self._send(200, {"id": "cgt-shorts", "status": "queued", "model": "test-video"})
            return
        self._send(404, {"error": "not found"})


class ShortVideoApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.tmp = tempfile.TemporaryDirectory(prefix="short-api-")
        cls.vault = Path(cls.tmp.name) / "vault"
        cls.port = free_port()
        env = os.environ.copy()
        env["ARK_API_KEY"] = SAMPLE_KEY
        env["DEEPSEEK_API_KEY"] = SAMPLE_KEY
        env["PYTHONIOENCODING"] = "utf-8"
        env["BANZHUAN_VAULT"] = str(cls.vault)
        env["BANZHUAN_JOB_WORKER"] = "0"
        cls.proc = subprocess.Popen(
            [sys.executable, "server.py", "--no-browser", "--no-seed", "--port", str(cls.port)],
            cwd=str(ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
        )
        cls.base = f"http://127.0.0.1:{cls.port}"
        for _ in range(100):
            try:
                if requests.get(f"{cls.base}/api/health", timeout=1).ok:
                    break
            except requests.RequestException:
                pass
            time.sleep(0.2)
        else:
            raise RuntimeError("app did not start")
        fake_base = f"http://127.0.0.1:{cls.server.server_port}/api/v3"
        settings = requests.put(
            f"{cls.base}/api/settings",
            json={
                "baseUrl": fake_base,
                "deepseekBaseUrl": fake_base,
                "imageModel": "test-image",
                "videoModel": "test-video",
                "textProvider": "deepseek",
                "deepseekModel": "test-text",
                "requestTimeout": 60,
            },
            timeout=10,
        )
        assert settings.ok, settings.text

    @classmethod
    def tearDownClass(cls) -> None:
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def _approve_shot(self, project_id: str, shot_id: str) -> None:
        review = requests.post(
            f"{self.base}/api/shorts/{project_id}/shots/{shot_id}/review",
            json={},
            timeout=60,
        )
        self.assertTrue(review.ok, review.text)
        approved = requests.post(
            f"{self.base}/api/shorts/{project_id}/shots/{shot_id}/review/approve",
            json={},
            timeout=10,
        )
        self.assertTrue(approved.ok, approved.text)
        shot = next(
            item for item in approved.json()["project"]["shots"] if item["id"] == shot_id
        )
        self.assertEqual(shot["reviewStatus"], "approved")

    def test_short_video_flow(self) -> None:
        page = requests.get(f"{self.base}/shorts", timeout=10)
        self.assertTrue(page.ok)
        self.assertIn("短视频工坊", page.text)
        meta = requests.get(f"{self.base}/api/shorts/meta", timeout=10).json()
        self.assertEqual(len(meta["kinds"]), 6)
        self.assertEqual(meta["defaults"]["kind"], "drama")
        self.assertTrue(any(item["key"] == "drama" and item["label"] == "剧情短片" for item in meta["kinds"]))
        self.assertEqual(meta["ratios"][0]["key"], "9:16")

        created = requests.post(
            f"{self.base}/api/shorts",
            json={
                "topic": "一个社恐第一次在便利店开口说话",
                "kind": "story",
                "ratio": "9:16",
                "targetDuration": 15,
                "styleKey": "semi",
                "platforms": ["bilibili", "douyin"],
            },
            timeout=10,
        )
        self.assertEqual(created.status_code, 201, created.text)
        project = created.json()["project"]
        project_id = project["id"]
        self.assertEqual(project["status"], "draft")

        cast = requests.post(
            f"{self.base}/api/shorts/{project_id}/cast",
            json={"name": "阿强", "role": "主角", "description": "格子衫，一脸倒霉"},
            timeout=10,
        )
        self.assertEqual(cast.status_code, 201, cast.text)
        cast_id = cast.json()["project"]["cast"][0]["id"]
        gacha = requests.post(
            f"{self.base}/api/shorts/{project_id}/cast/{cast_id}/candidates",
            json={"count": 1},
            timeout=60,
        )
        self.assertTrue(gacha.ok, gacha.text)
        candidate = gacha.json()["project"]["cast"][0]["candidates"][0]
        selected = requests.post(
            f"{self.base}/api/shorts/{project_id}/cast/{cast_id}/select",
            json={"imageId": candidate},
            timeout=10,
        )
        self.assertTrue(selected.ok, selected.text)
        self.assertEqual(selected.json()["project"]["cast"][0]["selectedImageId"], candidate)

        references = requests.post(
            f"{self.base}/api/shorts/{project_id}/cast/{cast_id}/references",
            json={"referenceImageIds": [candidate]},
            timeout=10,
        )
        self.assertTrue(references.ok, references.text)
        self.assertEqual(references.json()["project"]["cast"][0]["referenceImageIds"], [candidate])

        scripted = requests.post(f"{self.base}/api/shorts/{project_id}/script", json={}, timeout=60)
        self.assertTrue(scripted.ok, scripted.text)
        project = scripted.json()["project"]
        self.assertEqual(len(project["shots"]), 3)
        self.assertEqual(project["status"], "scripted")
        self.assertEqual(project["hashtags"], ["社恐", "AI短片"])

        for shot in project["shots"]:
            shot_id = shot["id"]
            image = requests.post(
                f"{self.base}/api/shorts/{project_id}/shots/{shot_id}/image", json={}, timeout=60
            )
            self.assertTrue(image.ok, image.text)
            self.assertTrue(image.json()["project"]["shots"][int(shot_id[1:]) - 1]["imageId"])
            self._approve_shot(project_id, shot_id)
            video = requests.post(
                f"{self.base}/api/shorts/{project_id}/shots/{shot_id}/video", json={}, timeout=60
            )
            self.assertTrue(video.ok, video.text)
            self.assertEqual(video.json()["project"]["shots"][int(shot_id[1:]) - 1]["status"], "queued")

        for _ in range(3):
            polled = requests.post(f"{self.base}/api/shorts/{project_id}/poll", json={}, timeout=60)
            self.assertTrue(polled.ok, polled.text)
            project = polled.json()["project"]
            if all(shot["status"] == "succeeded" for shot in project["shots"]):
                break
        self.assertTrue(all(shot["status"] == "succeeded" for shot in project["shots"]))

        composed = requests.post(
            f"{self.base}/api/shorts/{project_id}/compose", json={"subtitles": True}, timeout=120
        )
        self.assertTrue(composed.ok, composed.text)
        project = composed.json()["project"]
        self.assertTrue(project["finalUrl"])
        self.assertGreater(project["finalDuration"], 0)
        media = requests.get(f"{self.base}{project['finalUrl']}", timeout=20)
        self.assertTrue(media.ok)
        self.assertGreater(len(media.content), 1000)
        self.assertTrue(media.content[4:8] == b"ftyp")
        subtitles = requests.get(f"{self.base}/shorts-media/{project_id}/subtitles.srt", timeout=10)
        self.assertTrue(subtitles.ok)
        self.assertIn("他在门口站了十分钟", subtitles.text)

        prepared = requests.post(
            f"{self.base}/api/shorts/{project_id}/publish/prepare", json={}, timeout=30
        )
        self.assertTrue(prepared.ok, prepared.text)
        self.assertEqual(prepared.json()["id"], project_id)
        package = prepared.json()["package"]
        self.assertTrue(Path(package["video"]).is_file())
        metadata = json.loads(Path(package["metadata"]).read_text(encoding="utf-8"))
        self.assertEqual(metadata["projectId"], project_id)

        status = requests.get(f"{self.base}/api/publish/status", timeout=10).json()
        self.assertIn("bilibili", status)
        self.assertIn("douyin", status)
        self.assertFalse(status["bilibili"]["loggedIn"])

        # Keep-alive regression: routes that ignore the JSON body must still
        # drain it, or the next request on the same session is parsed as "{}POST".
        session = requests.Session()
        drained = session.post(f"{self.base}/api/publish/bilibili/logout", json={}, timeout=10)
        self.assertTrue(drained.ok, drained.text)
        follow_up = session.get(f"{self.base}/api/health", timeout=10)
        self.assertTrue(follow_up.ok, follow_up.text)

    def test_short_video_preflight_candidates_takes(self) -> None:
        created = requests.post(
            f"{self.base}/api/shorts",
            json={
                "topic": "便利店社恐的第二条",
                "kind": "drama",
                "ratio": "9:16",
                "targetDuration": 20,
                "styleKey": "semi",
            },
            timeout=10,
        )
        self.assertEqual(created.status_code, 201, created.text)
        project_id = created.json()["project"]["id"]
        shots = [
            {
                "id": "s01",
                "duration": 5,
                "narration": "他在门口站了十分钟。",
                "onScreenText": "第 37 次",
                "imagePrompt": "便利店门口的少年",
                "videoPrompt": "镜头从背后缓慢推近",
            },
            {
                "id": "s02",
                "duration": 5,
                "narration": "店员说：没关系。",
                "onScreenText": "原来不难",
                "imagePrompt": "收银台后的店员抬头",
                "videoPrompt": "两人对视",
            },
        ]
        saved = requests.put(
            f"{self.base}/api/shorts/{project_id}", json={"shots": shots}, timeout=10
        )
        self.assertTrue(saved.ok, saved.text)

        checked = requests.post(
            f"{self.base}/api/shorts/{project_id}/check", json={"stage": "script"}, timeout=10
        )
        self.assertTrue(checked.ok, checked.text)
        self.assertEqual(checked.json()["stage"], "script")
        self.assertIn("issues", checked.json())

        image = requests.post(
            f"{self.base}/api/shorts/{project_id}/shots/s01/image",
            json={"count": 2},
            timeout=60,
        )
        self.assertTrue(image.ok, image.text)
        shot = image.json()["project"]["shots"][0]
        self.assertEqual(len(shot["imageCandidates"]), 2)
        first_image = shot["imageId"]
        other = next(item for item in shot["imageCandidates"] if item["imageId"] != first_image)
        selected = requests.post(
            f"{self.base}/api/shorts/{project_id}/shots/s01/select-image",
            json={"imageId": other["imageId"]},
            timeout=10,
        )
        self.assertTrue(selected.ok, selected.text)
        self.assertEqual(selected.json()["project"]["shots"][0]["imageId"], other["imageId"])

        self._approve_shot(project_id, "s01")
        created_video = requests.post(
            f"{self.base}/api/shorts/{project_id}/shots/s01/video", json={}, timeout=30
        )
        self.assertTrue(created_video.ok, created_video.text)
        for _ in range(5):
            polled = requests.post(
                f"{self.base}/api/shorts/{project_id}/poll", json={}, timeout=60
            )
            project = polled.json()["project"]
            if project["shots"][0]["status"] == "succeeded":
                break
        shot = project["shots"][0]
        self.assertEqual(shot["status"], "succeeded")
        first_video = shot["videoId"]

        again = requests.post(
            f"{self.base}/api/shorts/{project_id}/shots/s01/video", json={}, timeout=30
        )
        self.assertTrue(again.ok, again.text)
        for _ in range(5):
            polled = requests.post(
                f"{self.base}/api/shorts/{project_id}/poll", json={}, timeout=60
            )
            project = polled.json()["project"]
            if project["shots"][0]["status"] == "succeeded" and project["shots"][0]["videoId"] != first_video:
                break
        shot = project["shots"][0]
        self.assertEqual(len(shot["takes"]), 1)
        take_id = shot["takes"][0]["id"]
        self.assertEqual(shot["takes"][0]["videoId"], first_video)
        second_video = shot["videoId"]

        primary = requests.post(
            f"{self.base}/api/shorts/{project_id}/shots/s01/takes/primary",
            json={"takeId": take_id},
            timeout=10,
        )
        self.assertTrue(primary.ok, primary.text)
        shot = primary.json()["project"]["shots"][0]
        self.assertEqual(shot["videoId"], first_video)
        self.assertEqual(shot["takes"][0]["videoId"], second_video)

        trashed = requests.post(
            f"{self.base}/api/shorts/{project_id}/shots/s01/takes/trash",
            json={"takeId": take_id},
            timeout=10,
        )
        self.assertTrue(trashed.ok, trashed.text)
        self.assertTrue(trashed.json()["project"]["shots"][0]["takes"][0]["trashed"])
        restored = requests.post(
            f"{self.base}/api/shorts/{project_id}/shots/s01/takes/restore",
            json={"takeId": take_id},
            timeout=10,
        )
        self.assertTrue(restored.ok, restored.text)
        self.assertFalse(restored.json()["project"]["shots"][0]["takes"][0]["trashed"])

        music = requests.get(f"{self.base}/api/shorts/music", timeout=10)
        self.assertTrue(music.ok, music.text)
        self.assertIsInstance(music.json()["items"], list)

        costs = requests.get(f"{self.base}/api/shorts/{project_id}/costs", timeout=10)
        self.assertTrue(costs.ok, costs.text)
        summary = costs.json()
        self.assertGreaterEqual(summary["totals"].get("image", 0), 2)
        self.assertGreaterEqual(summary["totals"].get("video", 0), 2)
        self.assertGreater(summary["videoSeconds"], 0)


if __name__ == "__main__":
    unittest.main()

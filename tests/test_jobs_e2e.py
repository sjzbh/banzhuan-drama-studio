"""End-to-end resume test for the persistent job worker (Fake Ark).

Flow:
  fake Ark (task starts as running) + app server with worker disabled
  -> create image/video task -> job is persisted in registry.sqlite
  -> kill the app server, fake Ark switches to succeeded
  -> restart the app server with worker enabled
  -> worker finishes the unfinished job and stores the video.

No real keys or paid APIs are used.
"""

from __future__ import annotations

import base64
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
IMAGE_BUFFER = io.BytesIO()
Image.new("RGB", (320, 240), (60, 80, 90)).save(IMAGE_BUFFER, "PNG")
IMAGE_BYTES = IMAGE_BUFFER.getvalue()


def make_test_video() -> bytes:
    ffmpeg = shutil.which("ffmpeg")
    fallback = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 2048
    if not ffmpeg:
        return fallback
    result = subprocess.run(
        [
            ffmpeg, "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=0x303e3f:s=320x240:r=24:d=0.65",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=0.65",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
            "-movflags", "frag_keyframe+empty_moov", "-f", "mp4", "pipe:1",
        ],
        capture_output=True,
        timeout=30,
    )
    return result.stdout if result.returncode == 0 and result.stdout else fallback


VIDEO_BYTES = make_test_video()


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class FakeArkHandler(BaseHTTPRequestHandler):
    server_version = "FakeArkJobTest"
    complete = False
    get_count = 0

    def log_message(self, *args):  # noqa: D401
        pass

    def _send(self, status: int, payload, content_type: str = "application/json"):
        if isinstance(payload, (dict, list)):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        elif isinstance(payload, str):
            body = payload.encode("utf-8")
        else:
            body = payload
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}

    def do_GET(self):  # noqa: N802
        path = urllib.parse.urlsplit(self.path).path
        if path == "/api/v3/files/sample.mp4":
            self._send(200, VIDEO_BYTES, "video/mp4")
            return
        if path.startswith("/api/v3/contents/generations/tasks/"):
            FakeArkHandler.get_count += 1
            if not FakeArkHandler.complete:
                self._send(200, {"id": "cgt-job-1", "status": "running", "model": "test-video"})
            else:
                self._send(
                    200,
                    {
                        "id": "cgt-job-1",
                        "status": "succeeded",
                        "model": "test-video",
                        "content": {
                            "video_url": f"http://127.0.0.1:{self.server.server_port}/api/v3/files/sample.mp4"
                        },
                        "usage": {"completion_tokens": 10},
                    },
                )
            return
        self._send(404, {"error": {"message": "not found"}})

    def do_POST(self):  # noqa: N802
        path = urllib.parse.urlsplit(self.path).path
        if path == "/api/v3/contents/generations/tasks":
            self._body()
            self._send(200, {"id": "cgt-job-1", "status": "queued", "model": "test-video"})
            return
        self._send(404, {"error": {"message": "not found"}})


class FakeArk:
    def __init__(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeArkHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    @property
    def base_url(self):
        return f"http://127.0.0.1:{self.server.server_port}/api/v3"


class WorkerResumeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fake = FakeArk().start()
        cls.tmp = tempfile.TemporaryDirectory(prefix="darkroom-jobs-e2e-")
        cls.vault = Path(cls.tmp.name) / "vault"
        cls.base = ""
        cls.proc: subprocess.Popen | None = None

    @classmethod
    def tearDownClass(cls):
        cls._stop_server()
        cls.fake.stop()
        cls.tmp.cleanup()

    @classmethod
    def _start_server(cls, port: int, worker: bool) -> None:
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        env["BANZHUAN_VAULT"] = str(cls.vault)
        env["BANZHUAN_JOB_WORKER"] = "1" if worker else "0"
        env["ARK_API_KEY"] = "fake-key-job-test"
        cls.base = f"http://127.0.0.1:{port}"
        cls.proc = subprocess.Popen(
            [sys.executable, "server.py", "--no-browser", "--no-seed", "--port", str(port)],
            cwd=str(ROOT),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
        )
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                response = requests.get(f"{cls.base}/api/health", timeout=1)
                if response.ok:
                    return
            except requests.RequestException:
                pass
            if cls.proc.poll() is not None:
                raise AssertionError(f"server exited early with {cls.proc.returncode}")
            time.sleep(0.2)
        raise AssertionError("server did not become healthy")

    @classmethod
    def _stop_server(cls) -> None:
        proc = cls.proc
        cls.proc = None
        if proc is None or proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)

    def test_worker_resumes_unfinished_video_after_restart(self):
        FakeArkHandler.complete = False
        FakeArkHandler.get_count = 0
        port = free_port()
        self._start_server(port, worker=False)

        settings = requests.put(
            f"{self.base}/api/settings",
            json={"baseUrl": self.fake.base_url, "planBaseUrl": self.fake.base_url},
            timeout=10,
        )
        self.assertEqual(settings.status_code, 200, settings.text)
        uploaded = requests.post(
            f"{self.base}/api/images/upload",
            json={
                "dataUrl": "data:image/png;base64," + base64.b64encode(IMAGE_BYTES).decode("ascii"),
                "filename": "job-e2e.png",
                "title": "持久任务测试首帧",
            },
            timeout=20,
        )
        self.assertEqual(uploaded.status_code, 201, uploaded.text)
        image = uploaded.json()["image"]

        created = requests.post(
            f"{self.base}/api/generate/video",
            json={
                "imageId": image["id"],
                "prompt": "镜头缓慢推近。",
                "model": "test-video",
                "resolution": "720p",
                "duration": 5,
                "ratio": "adaptive",
                "generateAudio": False,
            },
            timeout=30,
        )
        self.assertEqual(created.status_code, 202, created.text)
        task_id = created.json()["task"]["id"]

        jobs = requests.get(f"{self.base}/api/jobs", params={"kind": "library_video"}, timeout=10)
        self.assertEqual(jobs.status_code, 200, jobs.text)
        payload = jobs.json()
        matching = [item for item in payload["jobs"] if item["kind"] == "library_video"]
        self.assertEqual(len(matching), 1, payload)
        job = matching[0]
        self.assertEqual(job["status"], "queued")
        self.assertEqual(job["provider_task_id"], "cgt-job-1")
        self.assertEqual(job["payload"]["taskId"], task_id)

        # Simulate closing the app while the Seedance task is still running.
        self._stop_server()
        self.assertEqual(FakeArkHandler.get_count, 0, "worker-disabled server must not poll")
        FakeArkHandler.complete = True

        # New process, same vault.  Startup recovery + worker must finish the job.
        self._start_server(free_port(), worker=True)
        job_status = ""
        deadline = time.time() + 20
        while time.time() < deadline:
            jobs = requests.get(f"{self.base}/api/jobs", params={"kind": "library_video"}, timeout=10)
            self.assertEqual(jobs.status_code, 200, jobs.text)
            rows = [item for item in jobs.json()["jobs"] if item["kind"] == "library_video"]
            if rows:
                job_status = str(rows[0]["status"])
                if job_status in {"succeeded", "failed"}:
                    break
            time.sleep(0.25)
        self.assertEqual(job_status, "succeeded", rows if rows else "no job")
        self.assertGreaterEqual(FakeArkHandler.get_count, 1)

        task = requests.get(f"{self.base}/api/video/tasks/{task_id}", timeout=30)
        self.assertEqual(task.status_code, 200, task.text)
        done = task.json()["task"]
        self.assertEqual(done["status"], "succeeded", done)
        self.assertTrue(done["video"]["videoUrl"].startswith("/media/videos/"))
        video_path = self.vault / "videos" / urllib.parse.unquote(Path(done["video"]["videoUrl"]).name)
        self.assertTrue(video_path.is_file())
        self.assertEqual(video_path.read_bytes(), VIDEO_BYTES)


if __name__ == "__main__":
    unittest.main(verbosity=2)

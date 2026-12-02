"""Publishing channel tests against a local fake Bilibili/Douyin server."""

from __future__ import annotations

import io
import json
import shutil
import socket
import subprocess
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image

from darkroom.config import Config
from darkroom.errors import ProviderError
from darkroom.publish import BilibiliPublisher, DouyinPublisher


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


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
        raise unittest.SkipTest(f"ffmpeg failed: {result.stderr[:300]}")
    return result.stdout


class FakePlatformHandler(BaseHTTPRequestHandler):
    server_version = "FakePlatform/1.0"
    protocol_version = "HTTP/1.1"
    state: dict = {}

    def log_message(self, fmt, *args):  # noqa: A003
        return

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}"

    def _send(self, status: int, payload, content_type: str = "application/json", headers=None) -> None:
        if not isinstance(payload, bytes):
            payload = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        for key, value in (headers or []):
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(payload)

    def _body(self) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def do_GET(self):  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        if path == "/x/passport-login/web/qrcode/generate":
            self._send(200, {"code": 0, "message": "OK", "data": {"url": "https://example.test/qr", "qrcode_key": "qrkey"}})
            return
        if path == "/x/passport-login/web/qrcode/poll":
            self._send(
                200,
                {"code": 0, "message": "OK", "data": {"code": 0, "message": "OK"}},
                headers=[
                    ("Set-Cookie", "SESSDATA=test-sess; Path=/; HttpOnly"),
                    ("Set-Cookie", "bili_jct=test-csrf; Path=/"),
                ],
            )
            return
        if path == "/x/web-interface/nav":
            cookie = self.headers.get("Cookie") or ""
            logged = "SESSDATA=test-sess" in cookie
            self._send(
                200,
                {
                    "code": 0,
                    "data": {
                        "isLogin": logged,
                        "uname": "测试UP" if logged else "",
                        "mid": 12345,
                        "face": "",
                    },
                },
            )
            return
        if path == "/preupload":
            self._send(
                200,
                {
                    "OK": 1,
                    "auth": "test-auth",
                    "biz_id": 5001,
                    "chunk_size": 1048576,
                    "endpoint": self.base,
                    "upos_uri": "upos://bucket/testfile.mp4",
                    "threads": 1,
                },
            )
            return
        self._send(404, {"error": "not found"})

    def do_PUT(self):  # noqa: N802
        body = self._body()
        FakePlatformHandler.state.setdefault("chunks", []).append(body)
        self._send(200, b"MULTIPART_PUT_SUCCESS", "text/plain", headers=[("ETag", '"etag-1"')])

    def do_POST(self):  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        body = self._body()
        if path == "/x/vupre/web/archive/types/predict":
            self._send(200, {"code": 0, "data": [{"id": 21}]})
            return
        if path == "/x/vu/web/cover/up":
            self._send(200, {"code": 0, "data": {"url": "https://example.test/cover.jpg"}})
            return
        if path == "/x/vu/web/add/v3":
            payload = json.loads(body.decode("utf-8"))
            FakePlatformHandler.state["add"] = payload
            self._send(200, {"code": 0, "data": {"aid": 1001, "bvid": "BV1test"}})
            return
        if path == "/bucket/testfile.mp4":
            if "uploads" in query:
                self._send(200, {"OK": 1, "bucket": "bucket", "key": "/testfile.mp4", "upload_id": "upload-1"})
                return
            if "uploadId" in query:
                FakePlatformHandler.state["finish"] = json.loads(body.decode("utf-8"))
                self._send(200, {"OK": 1, "location": "bucket/testfile.mp4"})
                return
        if path == "/api/douyin/v1/video/upload_video/":
            FakePlatformHandler.state["douyin_upload"] = {
                "open_id": query.get("open_id", [""])[0],
                "has_video": b'name="video"' in body,
                "token": self.headers.get("access-token"),
            }
            self._send(200, {"data": {"error_code": 0, "description": "", "video": {"video_id": "v123"}}})
            return
        if path == "/api/douyin/v1/video/create_video/":
            payload = json.loads(body.decode("utf-8"))
            FakePlatformHandler.state["douyin_create"] = payload
            self._send(200, {"data": {"error_code": 0, "description": "", "item_id": "item-1"}})
            return
        self._send(404, {"error": "not found"})


class PublishTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakePlatformHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        cls.video_bytes = make_video()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self) -> None:
        FakePlatformHandler.state = {}
        self.temp = Path(tempfile.mkdtemp(prefix="publish-test-"))
        self.config = Config(self.temp / "vault")
        self.video = self.temp / "clip.mp4"
        self.video.write_bytes(self.video_bytes)
        cover_buffer = io.BytesIO()
        Image.new("RGB", (1146, 717), (48, 62, 63)).save(cover_buffer, "JPEG")
        self.cover = self.temp / "cover.jpg"
        self.cover.write_bytes(cover_buffer.getvalue())

    def tearDown(self) -> None:
        shutil.rmtree(self.temp, ignore_errors=True)

    def test_bilibili_login_and_upload(self) -> None:
        publisher = BilibiliPublisher(
            self.config,
            endpoints={"PASSPORT": self.base, "API": self.base, "MEMBER": self.base},
        )
        session = publisher.login_start()
        self.assertEqual(session["key"], "qrkey")
        polled = publisher.login_poll(session["key"])
        self.assertEqual(polled["status"], "ok")
        self.assertTrue(polled["loggedIn"])
        status = publisher.status()
        self.assertTrue(status["loggedIn"])
        self.assertEqual(status["name"], "测试UP")

        result = publisher.upload(
            video=self.video,
            title="一条测试短片",
            description="简介 #AI短片",
            tags=["AI短片", "测试"],
            cover=self.cover,
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["bvid"], "BV1test")
        payload = FakePlatformHandler.state.get("add") or {}
        self.assertEqual(payload.get("title"), "一条测试短片")
        self.assertEqual(payload.get("tid"), 21)
        self.assertEqual(payload.get("copyright"), 1)
        self.assertEqual(payload.get("videos", [{}])[0].get("filename"), "testfile")
        self.assertEqual(payload.get("videos", [{}])[0].get("cid"), 5001)
        self.assertEqual(payload.get("cover"), "https://example.test/cover.jpg")
        self.assertTrue(FakePlatformHandler.state.get("chunks"))
        self.assertEqual(FakePlatformHandler.state.get("finish", {}).get("parts", [{}])[0].get("partNumber"), 1)

    def test_bilibili_requires_login(self) -> None:
        publisher = BilibiliPublisher(
            self.config,
            endpoints={"PASSPORT": self.base, "API": self.base, "MEMBER": self.base},
        )
        with self.assertRaises(ProviderError):
            publisher.upload(
                video=self.video,
                title="未登录",
                description="",
                tags=["测试"],
            )

    def test_douyin_credentials_and_publish(self) -> None:
        publisher = DouyinPublisher(self.config, endpoints={"BASE": self.base})
        self.assertFalse(publisher.status()["configured"])
        publisher.save_credentials("token-123", "openid-456")
        status = publisher.status()
        self.assertTrue(status["configured"])
        self.assertTrue(status["hasToken"])
        result = publisher.publish(video=self.video, text="抖音测试 #AI短片")
        self.assertTrue(result["ok"])
        self.assertEqual(result["itemId"], "item-1")
        upload = FakePlatformHandler.state.get("douyin_upload") or {}
        self.assertTrue(upload.get("has_video"))
        self.assertEqual(upload.get("token"), "token-123")
        create = FakePlatformHandler.state.get("douyin_create") or {}
        self.assertEqual(create.get("video_id"), "v123")
        self.assertEqual(create.get("text"), "抖音测试 #AI短片")

    def test_douyin_requires_credentials(self) -> None:
        publisher = DouyinPublisher(self.config, endpoints={"BASE": self.base})
        with self.assertRaises(ProviderError):
            publisher.publish(video=self.video, text="没有凭证")


if __name__ == "__main__":
    unittest.main()

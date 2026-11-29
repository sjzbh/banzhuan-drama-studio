"""A tiny fake Volcengine Ark service for local UI tests.

No network, no paid API calls.  Serves a PNG for Seedream and a minimal MP4
for Seedance, including a two-step task status transition.
"""

from __future__ import annotations

import argparse
import io
import json
import shutil
import subprocess
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image

PNG_BUFFER = io.BytesIO()
Image.new("RGB", (960, 1200), (62, 73, 68)).save(PNG_BUFFER, "PNG")
PNG_BYTES = PNG_BUFFER.getvalue()


def _make_video() -> bytes:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 4096
    result = subprocess.run(
        [
            ffmpeg, "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=0x303e3f:s=480x270:r=24:d=1.2",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-movflags", "frag_keyframe+empty_moov", "-f", "mp4", "pipe:1",
        ],
        capture_output=True,
        timeout=30,
    )
    return result.stdout if result.returncode == 0 and result.stdout else b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 4096


VIDEO_BYTES = _make_video()
BEAT_PLAN = {
    "episodeTitle": "雨夜末班车",
    "summary": "雨夜站台上，顾青等一辆可能不会来的末班车。",
    "visualStyle": "写实电影感，低饱和雨夜，克制表演",
    "characters": [
        {
            "name": "顾青",
            "people": ["少女"],
            "oneLiner": "总在雨里等车的人",
            "appearance": "十七岁，清瘦，黑发齐肩，眉骨有一道浅疤",
            "outfit": "深灰连帽外套，旧帆布鞋，背一只磨旧的黑色书包",
            "personality": "习惯把情绪收在喉咙里，紧张时捏住书包肩带",
            "background": "城南高中学生，雨夜常坐末班车回家",
            "tags": ["测试角色", "雨夜"],
        }
    ],
    "beats": [
        {
            "title": "站台尽头",
            "summary": "顾青站在灯牌下，雨水沿棚顶落下，听见身后有人叫她的名字。",
            "characters": ["顾青"],
            "estimatedShots": 2,
            "targetDuration": 10,
        },
        {
            "title": "末班车驶来",
            "summary": "她握紧肩带走向站台边缘，车灯照亮侧脸，最后没有上车。",
            "characters": ["顾青"],
            "estimatedShots": 2,
            "targetDuration": 10,
        },
    ],
}
BREAKDOWN_RESPONSE = {
    "shots": [
        {
            "title": "站台雨光",
            "characters": ["顾青"],
            "duration": 5,
            "shotSize": "中景",
            "camera": "镜头从侧后方缓慢推近",
            "action": "顾青站在灯牌下，握紧书包肩带，侧头看向道路尽头。",
            "prompt": "雨夜公交站台，顾青站在灯牌下，雨水沿棚顶落下，握紧书包肩带，侧头看向道路尽头，中景，镜头缓慢推近，冷蓝雨光，写实电影感。",
        }
    ]
}
SCRIPT_RESPONSE = {
    "scenes": [
        {
            "id": "s1",
            "script": "【场景】外景·雨夜·公交站台\n【动作】顾青站在灯牌下，雨水沿棚顶落下。\n【镜头】中景缓慢推近。",
            "videoPrompt": "雨夜公交站台，顾青站在灯牌下，侧头望向道路尽头，中景，镜头缓慢推近，冷蓝雨光。",
        }
    ]
}


class Handler(BaseHTTPRequestHandler):
    server_version = "FakeArk/1.0"
    protocol_version = "HTTP/1.1"
    poll_count = 0

    def log_message(self, fmt, *args):  # noqa: A003
        return

    @property
    def base(self):
        return f"http://127.0.0.1:{self.server.server_port}"

    def _send(self, status, payload, content_type="application/json"):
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
            Handler.poll_count += 1
            if Handler.poll_count < 3:
                self._send(200, {"id": "cgt-ui-1", "status": "running", "model": "test-video"})
            else:
                self._send(200, {
                    "id": "cgt-ui-1",
                    "status": "succeeded",
                    "model": "test-video",
                    "content": {"video_url": f"{self.base}/api/v3/files/sample.mp4"},
                })
            return
        self._send(404, {"error": {"message": "not found"}})

    def do_POST(self):  # noqa: N802
        path = urllib.parse.urlsplit(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._send(400, {"error": {"message": "bad json"}})
            return
        if path == "/api/v3/chat/completions":
            text = json.dumps(body.get("messages", []), ensure_ascii=False)
            if "SCRIPTIFY_V1" in text:
                payload = SCRIPT_RESPONSE
            elif "BREAKDOWN_V1" in text:
                payload = BREAKDOWN_RESPONSE
            else:
                payload = BEAT_PLAN
            self._send(200, {
                "id": "chatcmpl-ui",
                "model": body.get("model"),
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": json.dumps(payload, ensure_ascii=False)},
                    "finish_reason": "stop",
                }],
                "usage": {"prompt_tokens": 100, "completion_tokens": 300},
            })
            return
        if path == "/api/v3/images/generations":
            self._send(200, {
                "model": body.get("model"),
                "created": int(time.time()),
                "data": [{"url": f"{self.base}/api/v3/files/sample.png", "size": body.get("size")}],
                "usage": {"generated_images": 1},
            })
            return
        if path == "/api/v3/contents/generations/tasks":
            self._send(200, {"id": "cgt-ui-1", "status": "queued", "model": body.get("model")})
            return
        self._send(404, {"error": {"message": "not found"}})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8790)
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"fake ark on http://127.0.0.1:{server.server_port}/api/v3", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()

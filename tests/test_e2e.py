"""End-to-end API test for Banzhuan Drama Studio, using a local fake Ark server.

Run:  python -m unittest discover -s tests -v
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import requests
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SAMPLE_KEY = "local-test-key-not-real"
PNG_BUFFER = io.BytesIO()
Image.new("RGB", (900, 1100), (48, 62, 63)).save(PNG_BUFFER, "PNG")
PNG_BYTES = PNG_BUFFER.getvalue()
def make_test_video() -> bytes:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 2048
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
    return result.stdout if result.returncode == 0 and result.stdout else b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 2048


VIDEO_BYTES = make_test_video()
VIDEO_IDS = 0
LAST_VIDEO_REQUEST = {}
LAST_CHAT_REQUEST = {}
LAST_IMAGE_REQUEST = {}
BEAT_PLAN = {
    "episodeTitle": "雨夜末班车",
    "summary": "雨夜站台上，顾青等一辆可能不会来的末班车。",
    "visualStyle": "写实电影感，低饱和雨夜，克制表演",
    "characters": [
        {
            "name": "顾青",
            "people": ["少女"],
            "appearance": "十七岁少女，齐肩黑发，瘦削，灰色外套",
            "outfit": "灰色连帽外套，旧帆布鞋",
            "personality": "克制、警觉",
            "tags": ["雨夜", "等待"],
        }
    ],
    "beats": [
        {
            "title": "站台等车",
            "summary": "顾青在雨夜站台等末班车，听见有人叫她。",
            "characters": ["顾青"],
            "sentenceStart": 1,
            "sentenceEnd": 2,
            "setting": "外景·雨夜·公交站台，冷蓝雨光",
            "estimatedShots": 1,
            "targetDuration": 5,
        },
        {
            "title": "没有回头",
            "summary": "她握紧书包肩带，车灯照亮侧脸，最后没有上车。",
            "characters": ["顾青"],
            "sentenceStart": 3,
            "sentenceEnd": 6,
            "setting": "外景·雨夜·公交站台，冷蓝雨光",
            "estimatedShots": 1,
            "targetDuration": 5,
        },
    ],
}
DIRECTOR_RESPONSE = {
    "purpose": "establishing",
    "audienceTakeaway": "雨夜站台空无一人，顾青在等末班车。",
    "visualThesis": "冷蓝雨光中的等待",
    "revealOrder": ["站台空间", "雨光", "顾青"],
    "focusObject": "站台灯牌",
    "mustShow": ["雨夜站台", "灯牌"],
    "mustNotDo": ["上车"],
    "coverage": [
        {
            "function": "establishing",
            "content": "远景建立雨夜站台，镜头缓慢推近灯牌",
            "actionKey": "establish_platform",
            "duration": 5,
            "sound": "雨声、远处车声",
            "transition": "车声先入，切人物",
        }
    ],
}
BREAKDOWN_RESPONSE = {
    "shots": [
        {
            "title": "站台雨光",
            "function": "establishing",
            "actionKey": "establish_platform",
            "characters": ["顾青"],
            "duration": 5,
            "readableText": ["逍遥"],
            "shotSize": "中景",
            "camera": "镜头从侧后方缓慢推近",
            "action": "顾青站在站台灯牌下，握紧书包肩带，侧头望向道路尽头。",
            "entryState": "雨夜站台，车声渐近",
            "exitState": "顾青望向道路尽头",
            "sound": "雨声、远处车声",
            "transition": "车灯切入下一镜",
            "prompt": "雨夜公交站台，顾青站在灯牌下，雨水沿棚顶落下，握紧书包肩带，侧头望向道路尽头，中景，镜头缓慢推近，冷蓝雨光，写实电影感。",
            "dialogue": [
                {"speaker": "顾青", "line": "你终于来了。", "delivery": "低声、克制"}
            ],
        }
    ]
}
CRITIC_RESPONSE = {"ok": True, "issues": [], "shots": BREAKDOWN_RESPONSE["shots"]}
SOURCE_SCAN_RESPONSE = {
    "beats": [
        {"index": 1, "sentenceStart": 1, "sentenceEnd": 2, "setting": "外景·雨夜·公交站台，冷蓝雨光"},
        {"index": 2, "sentenceStart": 3, "sentenceEnd": 6, "setting": "外景·雨夜·公交站台，冷蓝雨光"},
    ]
}
SCRIPTIFY_RESPONSE = {
    "scenes": [
        {
            "id": "s1",
            "script": "【场景】外景·雨夜·公交站台\n【动作】顾青站在灯牌下，雨水沿棚顶落下。\n【表演】她侧头望向道路尽头。\n【镜头】中景缓慢推近。",
            "videoPrompt": "雨夜公交站台，顾青站在灯牌下，侧头望向道路尽头，中景，镜头缓慢推近，冷蓝雨光。",
        },
        {
            "id": "s2",
            "script": "【场景】外景·雨夜·站台边缘\n【动作】顾青握紧书包肩带，向站台边缘走半步。\n【表演】她肩膀松了一下。\n【镜头】侧后方跟拍后停住。",
            "videoPrompt": "雨夜站台边缘，顾青握紧书包肩带走向边缘，侧后方跟拍半步后停住，冷蓝雨光。",
        },
    ]
}
def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class FakeArkHandler(BaseHTTPRequestHandler):
    server_version = "FakeArk/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # noqa: A003
        return

    @property
    def base(self):
        return f"http://127.0.0.1:{self.server.server_port}"

    def _send(self, status, data, content_type="application/json"):
        if not isinstance(data, bytes):
            data = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(length) or b"{}")

    def _auth_ok(self):
        return self.headers.get("Authorization") == f"Bearer {SAMPLE_KEY}"

    def do_GET(self):  # noqa: N802
        path = urllib.parse.urlsplit(self.path).path
        if path == "/api/v3/files/sample.png":
            self._send(200, PNG_BYTES, "image/png")
            return
        if path == "/api/v3/files/sample.mp4":
            self._send(200, VIDEO_BYTES, "video/mp4")
            return
        if path.startswith("/api/v3/contents/generations/tasks/"):
            if not self._auth_ok():
                self._send(401, {"error": {"message": "bad key", "code": "auth"}})
                return
            global VIDEO_IDS
            VIDEO_IDS += 1
            if VIDEO_IDS < 2:
                self._send(200, {"id": "cgt-local-1", "status": "running", "model": "test-video"})
            else:
                self._send(200, {
                    "id": "cgt-local-1",
                    "status": "succeeded",
                    "model": "test-video",
                    "content": {"video_url": f"{self.base}/api/v3/files/sample.mp4"},
                    "usage": {"completion_tokens": 10},
                })
            return
        self._send(404, {"error": {"message": "not found"}})

    def do_POST(self):  # noqa: N802
        path = urllib.parse.urlsplit(self.path).path
        if not self._auth_ok():
            self._send(401, {"error": {"message": "bad key", "code": "auth"}})
            return
        if path == "/api/v3/chat/completions":
            body = self._body()
            global LAST_CHAT_REQUEST
            LAST_CHAT_REQUEST = body
            text = json.dumps(body.get("messages", []), ensure_ascii=False)
            if "NARRATION_V" in text:
                # 分诊按原文句子编号回；把 prompt 里的 S12 这类编号抠出来
                indexes = sorted({int(match) for match in re.findall(r"S(\d+):", text)})
                payload = {
                    "lines": [
                        {"s": sid, "kind": "visual", "note": "测试：拍成画面"} for sid in indexes
                    ]
                }
            elif "SCRIPTIFY_V1" in text:
                payload = SCRIPTIFY_RESPONSE
            elif "SOURCE_SCAN_V1" in text:
                payload = SOURCE_SCAN_RESPONSE
            elif "DIRECTOR_V1" in text:
                payload = DIRECTOR_RESPONSE
            elif "CRITIC_V1" in text:
                payload = CRITIC_RESPONSE
            elif "BREAKDOWN_V1" in text:
                payload = BREAKDOWN_RESPONSE
            else:
                payload = BEAT_PLAN
            self._send(200, {
                "id": "chatcmpl-test",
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
            body = self._body()
            global LAST_IMAGE_REQUEST
            LAST_IMAGE_REQUEST = body
            if not body.get("prompt"):
                self._send(400, {"error": {"message": "prompt required"}})
                return
            self._send(200, {
                "model": body.get("model"),
                "created": int(time.time()),
                "data": [{"url": f"{self.base}/api/v3/files/sample.png", "size": body.get("size")}],
                "usage": {"generated_images": 1},
            })
            return
        if path == "/api/v3/contents/generations/tasks":
            body = self._body()
            global LAST_VIDEO_REQUEST
            LAST_VIDEO_REQUEST = body
            image_entries = [item for item in body.get("content", []) if item.get("type") == "image_url"]
            if not image_entries or not all(
                item.get("image_url", {}).get("url", "").startswith("data:image/") for item in image_entries
            ):
                self._send(400, {"error": {"message": "image input required"}})
                return
            self._send(200, {"id": "cgt-local-1", "status": "queued", "model": body.get("model")})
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


class TestBanzhuanStudio(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stub = FakeArk().start()
        cls.tmp = tempfile.TemporaryDirectory(prefix="darkroom-test-")
        cls.vault = Path(cls.tmp.name) / "vault"
        cls.port = free_port()
        env = os.environ.copy()
        env["ARK_API_KEY"] = SAMPLE_KEY
        env["DEEPSEEK_API_KEY"] = SAMPLE_KEY
        env["PYTHONIOENCODING"] = "utf-8"
        env["BANZHUAN_VAULT"] = str(cls.vault)
        # API tests poll explicitly; the persistent worker has its own tests.
        env["BANZHUAN_JOB_WORKER"] = "0"
        cls.proc = subprocess.Popen(
            [sys.executable, "server.py", "--no-browser", "--port", str(cls.port)],
            cwd=str(ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
        )
        cls.base = f"http://127.0.0.1:{cls.port}"
        for _ in range(80):
            try:
                response = requests.get(f"{cls.base}/api/health", timeout=1)
                if response.ok:
                    break
            except requests.RequestException:
                pass
            time.sleep(0.25)
        else:
            output = cls.proc.stdout.read() if cls.proc.stdout else ""
            raise RuntimeError(f"app did not start\n{output}")
        settings = requests.put(
            f"{cls.base}/api/settings",
            json={
                "baseUrl": cls.stub.base_url,
                "imageModel": "test-image",
                "videoModel": "test-video",
                "textProvider": "deepseek",
                "deepseekBaseUrl": cls.stub.base_url,
                "deepseekModel": "test-text",
                "defaultImageSize": "2048x2048",
                "requestTimeout": 60,
                # 这组用例断言的是完整长提示词里的素材/台词/场景卡片段，
                # 所以显式钉在 full；lean 另有用例覆盖。
                "promptMode": "full",
            },
            timeout=10,
        )
        assert settings.ok, settings.text

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        cls.stub.stop()
        cls.tmp.cleanup()

    def test_01_bootstrap_and_search(self):
        bootstrap = requests.get(f"{self.base}/api/bootstrap", timeout=10).json()
        self.assertEqual(bootstrap["stats"]["prompts"], 32)
        self.assertEqual(bootstrap["stats"]["characters"], 5)
        self.assertEqual(bootstrap["stats"]["images"], 20)
        self.assertEqual(len(bootstrap["taxonomy"]["dimensions"]), 10)
        self.assertTrue(bootstrap["settings"]["hasApiKey"])
        self.assertNotIn(SAMPLE_KEY, json.dumps(bootstrap, ensure_ascii=False))
        result = requests.get(
            f"{self.base}/api/prompts",
            params={"q": "雨夜 霓虹 女性青年", "limit": 50},
            timeout=10,
        ).json()
        self.assertGreater(result["total"], 0)
        self.assertLess(result["total"], 32)
        self.assertEqual(result["mode"], "hybrid")
        self.assertEqual(result["items"][0]["categories"]["人群"], ["女性青年"])
        self.assertIn("score", result["items"][0])
        self.assertTrue(result["facets"])

    def test_02_prompt_crud_and_disk_format(self):
        created = requests.post(
            f"{self.base}/api/prompts",
            json={
                "title": "测试用提示词",
                "prompt": "雨后的玻璃温室里，一位园丁在整理苔藓。",
                "categories": {"人群": ["女性青年"], "画风": ["水彩绘本"]},
                "tags": ["测试", "温室"],
                "notes": "由自动测试创建",
            },
            timeout=10,
        )
        self.assertEqual(created.status_code, 201)
        prompt = created.json()["prompt"]
        prompt_id = prompt["id"]
        self.assertTrue(prompt_id.startswith("p"))
        files = list((self.vault / "prompts").glob("*.md"))
        self.assertTrue(any(prompt["title"] in path.name for path in files))
        raw = next(path for path in files if prompt["title"] in path.name).read_text(encoding="utf-8")
        self.assertIn("分类-人群: 女性青年", raw)
        self.assertIn("## 提示词", raw)
        updated = requests.put(
            f"{self.base}/api/prompts/{prompt_id}",
            json={"title": "测试用提示词 · 改名", "prompt": "新的正文内容。", "favorite": True},
            timeout=10,
        )
        self.assertTrue(updated.ok, updated.text)
        self.assertEqual(updated.json()["prompt"]["title"], "测试用提示词 · 改名")
        detail = requests.get(f"{self.base}/api/prompts/{prompt_id}", timeout=10).json()["prompt"]
        self.assertEqual(detail["prompt"], "新的正文内容。")
        self.assertTrue(detail["favorite"])
        related = requests.get(f"{self.base}/api/prompts/{prompt_id}/related?limit=3", timeout=10)
        self.assertTrue(related.ok)
        self.assertLessEqual(len(related.json()["items"]), 3)
        rag = requests.get(f"{self.base}/api/rag", params={"q": "雨夜 霓虹", "limit": 3}, timeout=10).json()
        self.assertIn("[1]", rag["context"])
        deleted = requests.delete(f"{self.base}/api/prompts/{prompt_id}", timeout=10)
        self.assertTrue(deleted.ok)
        self.assertEqual(requests.get(f"{self.base}/api/prompts/{prompt_id}", timeout=10).status_code, 404)

    def test_03_upload_and_search_image(self):
        data_url = "data:image/png;base64," + base64.b64encode(PNG_BYTES).decode("ascii")
        response = requests.post(
            f"{self.base}/api/images/upload",
            json={
                "dataUrl": data_url,
                "filename": "studio-test.png",
                "title": "测试温室影像",
                "categories": {"人群": ["女性青年"], "画风": ["水彩绘本"]},
                "tags": ["测试影像", "温室"],
            },
            timeout=20,
        )
        self.assertEqual(response.status_code, 201, response.text)
        image = response.json()["image"]
        self.assertEqual(image["width"], 900)
        self.assertEqual(image["height"], 1100)
        image_filename = urllib.parse.unquote(Path(image["imageUrl"]).name)
        self.assertTrue((self.vault / "images" / image_filename).exists())
        media = requests.get(f"{self.base}{image['imageUrl']}", timeout=10)
        self.assertTrue(media.ok)
        self.assertIn(media.headers["Content-Type"], {"image/png", "image/jpeg"})
        search = requests.get(f"{self.base}/api/images", params={"q": "温室 水彩"}, timeout=10).json()
        self.assertGreater(search["total"], 0)
        self.assertEqual(search["items"][0]["id"], image["id"])
        traversal = requests.get(f"{self.base}/media/images/..%2F..%2Fserver.py", timeout=10)
        self.assertEqual(traversal.status_code, 404)

    def test_04_seedream_and_seedance_end_to_end(self):
        prompt = requests.get(f"{self.base}/api/prompts?limit=1&sort=oldest", timeout=10).json()["items"][0]
        detail = requests.get(f"{self.base}/api/prompts/{prompt['id']}", timeout=10).json()["prompt"]
        generated = requests.post(
            f"{self.base}/api/generate/image",
            json={
                "promptId": prompt["id"],
                "prompt": detail["prompt"],
                "model": "test-image",
                "size": "2048x2048",
            },
            timeout=60,
        )
        self.assertTrue(generated.ok, generated.text)
        payload = generated.json()
        self.assertEqual(payload["count"], 1)
        image = payload["images"][0]
        self.assertEqual(image["source"], "seedream")
        self.assertEqual(image["promptId"], prompt["id"])
        image_filename = urllib.parse.unquote(Path(image["imageUrl"]).name)
        self.assertTrue((self.vault / "images" / image_filename).exists())
        after = requests.get(f"{self.base}/api/prompts/{prompt['id']}", timeout=10).json()["prompt"]
        self.assertIn(image["id"], [item["id"] for item in after["images"]])

        task_response = requests.post(
            f"{self.base}/api/generate/video",
            json={
                "imageId": image["id"],
                "prompt": "以首帧为准，镜头缓慢推近，雨丝落下。",
                "model": "test-video",
                "resolution": "720p",
                "duration": 5,
                "ratio": "adaptive",
                "generateAudio": True,
            },
            timeout=30,
        )
        self.assertEqual(task_response.status_code, 202, task_response.text)
        task_id = task_response.json()["task"]["id"]
        task = None
        for _ in range(12):
            response = requests.get(f"{self.base}/api/video/tasks/{task_id}", timeout=30)
            self.assertTrue(response.ok, response.text)
            task = response.json()["task"]
            if task["status"] in {"succeeded", "failed", "expired"}:
                break
            time.sleep(0.3)
        self.assertIsNotNone(task)
        self.assertEqual(task["status"], "succeeded", task)
        self.assertTrue(task["video"]["videoUrl"].startswith("/media/videos/"))
        video_path = self.vault / "videos" / urllib.parse.unquote(Path(task["video"]["videoUrl"]).name)
        self.assertTrue(video_path.exists())
        self.assertEqual(video_path.read_bytes(), VIDEO_BYTES)
        image_detail = requests.get(f"{self.base}/api/images/{image['id']}", timeout=10).json()["image"]
        self.assertEqual(len(image_detail["videos"]), 1)
        video_response = requests.get(
            f"{self.base}{task['video']['videoUrl']}",
            headers={"Range": "bytes=0-99"},
            timeout=10,
        )
        self.assertEqual(video_response.status_code, 206)
        self.assertEqual(len(video_response.content), 100)
        self.assertIn("Content-Range", video_response.headers)

    def test_06_character_cards(self):
        listing = requests.get(f"{self.base}/api/characters", timeout=10)
        self.assertTrue(listing.ok, listing.text)
        payload = listing.json()
        self.assertEqual(payload["total"], 5)
        self.assertTrue(any(item["name"] == "林见夏" for item in payload["items"]))
        sample = next(item for item in payload["items"] if item["name"] == "林见夏")
        self.assertTrue(sample["coverImage"])
        detail = requests.get(f"{self.base}/api/characters/{sample['id']}", timeout=10).json()["character"]
        self.assertIn("青灰色齐肩短发", detail["appearance"])
        self.assertGreaterEqual(len(detail["prompts"]), 1)
        filtered = requests.get(
            f"{self.base}/api/characters",
            params={"q": "短发", "people": "少女"},
            timeout=10,
        ).json()
        self.assertGreaterEqual(filtered["total"], 1)
        self.assertTrue(all("少女" in item["people"] for item in filtered["items"]))
        created = requests.post(
            f"{self.base}/api/characters",
            json={
                "name": "测试人物",
                "people": ["少年"],
                "tags": ["测试", "黑发"],
                "oneLiner": "一个只存在于接口测试里的少年。",
                "appearance": "黑色短发，眉骨有痣。",
                "outfit": "灰色卫衣。",
                "personality": "沉默，行动快。",
                "background": "夜班公交站的常客。",
                "imageIds": [detail["images"][0]["id"]] if detail["images"] else [],
                "promptIds": [detail["prompts"][0]["id"]],
            },
            timeout=10,
        )
        self.assertEqual(created.status_code, 201, created.text)
        character = created.json()["character"]
        self.assertEqual(character["name"], "测试人物")
        self.assertEqual(character["people"], ["少年"])
        self.assertEqual(character["promptCount"], 1)
        updated = requests.put(
            f"{self.base}/api/characters/{character['id']}",
            json={"name": "测试人物 · 改", "favorite": True, "appearance": "黑色短发，眉眼很直。"},
            timeout=10,
        )
        self.assertTrue(updated.ok, updated.text)
        self.assertEqual(updated.json()["character"]["name"], "测试人物 · 改")
        self.assertTrue(updated.json()["character"]["favorite"])
        fetched = requests.get(f"{self.base}/api/characters/{character['id']}", timeout=10).json()["character"]
        self.assertEqual(fetched["appearance"], "黑色短发，眉眼很直。")
        self.assertEqual(fetched["promptCount"], 1)
        linked_prompt = requests.get(
            f"{self.base}/api/prompts/{fetched['prompts'][0]['id']}", timeout=10
        ).json()["prompt"]
        self.assertTrue(any(item["id"] == character["id"] for item in linked_prompt["characters"]))
        images_before = fetched["imageCount"]
        generated = requests.post(
            f"{self.base}/api/generate/image",
            json={
                "characterId": character["id"],
                "prompt": "角色设定图，测试人物，黑色短发，灰色卫衣，干净背景。",
                "model": "test-image",
                "size": "2048x2048",
            },
            timeout=60,
        )
        self.assertTrue(generated.ok, generated.text)
        generated_payload = generated.json()
        self.assertEqual(generated_payload["count"], 1)
        self.assertEqual(generated_payload["character"]["imageCount"], images_before + 1)
        self.assertTrue(generated_payload["images"][0]["id"] in generated_payload["character"]["imageIds"])
        # 手改/前端拼的提示词也要补齐年龄与性别守卫（服务端唯一 owner，2026-12-03）
        self.assertIn("年龄与体型按卡片", generated_payload["prompt"])
        reference_generated = requests.post(
            f"{self.base}/api/generate/image",
            json={
                "characterId": character["id"],
                "referenceMode": True,
                "referenceImageIds": [generated_payload["images"][0]["id"]],
                "styleKey": "original",
                "prompt": "",
                "model": "test-image",
                "size": "2048x2048",
            },
            timeout=60,
        )
        self.assertTrue(reference_generated.ok, reference_generated.text)
        reference_payload = reference_generated.json()
        self.assertTrue(reference_payload["referenceMode"])
        self.assertIn("完全跟随参考图", reference_payload["prompt"])
        self.assertNotIn("半身像", reference_payload["prompt"])
        self.assertNotIn("柔和棚拍光", reference_payload["prompt"])
        # "原图画风" is a one-shot img2img mode, not a card style lock.
        self.assertNotEqual(reference_payload["character"]["styleKey"], "original")
        reference_edited = requests.post(
            f"{self.base}/api/generate/image",
            json={
                "characterId": character["id"],
                "referenceMode": True,
                "referenceImageIds": [reference_payload["images"][0]["id"]],
                "styleKey": "semi",
                "prompt": "图生图角色卡：以参考图为唯一锚点。只生成这一个角色。",
                "model": "test-image",
                "size": "2048x2048",
            },
            timeout=60,
        )
        self.assertTrue(reference_edited.ok, reference_edited.text)
        edited_prompt = reference_edited.json()["prompt"]
        self.assertIn("图生图角色卡", edited_prompt)
        self.assertNotIn("半身像", edited_prompt)
        self.assertNotIn("画风锁定", edited_prompt)
        deleted = requests.delete(f"{self.base}/api/characters/{character['id']}", timeout=10)
        self.assertTrue(deleted.ok)
        self.assertEqual(requests.get(f"{self.base}/api/characters/{character['id']}", timeout=10).status_code, 404)

    def test_07_character_reference_video(self):
        character = requests.get(f"{self.base}/api/characters/c0001", timeout=10).json()["character"]
        reference_ids = [image["id"] for image in character["images"][:2]]
        self.assertGreaterEqual(len(reference_ids), 1)
        before_videos = character.get("videoCount", 0)
        response = requests.post(
            f"{self.base}/api/generate/character-video",
            json={
                "characterId": "c0001",
                "referenceImageIds": reference_ids,
                "prompt": "身份参考图只锁定角色，新场景：傍晚的走廊，她向前走并回头。",
                "model": "test-video",
                "resolution": "720p",
                "duration": 5,
                "ratio": "16:9",
                "generateAudio": False,
            },
            timeout=30,
        )
        self.assertEqual(response.status_code, 202, response.text)
        task = response.json()["task"]
        self.assertEqual(task["mode"], "character_reference")
        self.assertIsNone(task["imageId"])
        self.assertEqual(task["characterId"], "c0001")
        self.assertEqual(task["referenceImageIds"], reference_ids)
        self.assertIn("reference_image", [
            item.get("role") for item in LAST_VIDEO_REQUEST.get("content", []) if item.get("type") == "image_url"
        ])
        self.assertNotIn("first_frame", [
            item.get("role") for item in LAST_VIDEO_REQUEST.get("content", []) if item.get("type") == "image_url"
        ])
        self.assertEqual(LAST_VIDEO_REQUEST.get("ratio"), "16:9")
        for _ in range(12):
            latest = requests.get(f"{self.base}/api/video/tasks/{task['id']}", timeout=30).json()["task"]
            if latest["status"] in {"succeeded", "failed", "expired"}:
                break
            time.sleep(0.3)
        self.assertEqual(latest["status"], "succeeded", latest)
        self.assertEqual(latest["video"]["characterId"], "c0001")
        self.assertEqual(latest["video"]["referenceImageIds"], reference_ids)
        character_after = requests.get(f"{self.base}/api/characters/c0001", timeout=10).json()["character"]
        self.assertEqual(character_after["videoCount"], before_videos + 1)
        self.assertEqual(character_after["videos"][-1]["mode"], "character_reference")

    def test_08_chapter_to_episode_pipeline(self):
        chapter = (
            "雨下了一整晚，末班车的灯从道路尽头慢慢靠近。顾青站在站台边，"
            "雨水沿着棚顶落下来，她把书包抱在胸前，听见身后有人叫她的名字。"
            "她没有立刻回头，只是握紧了书包肩带。车灯照亮她的侧脸，她终于转身，"
            "看见一个不该出现在这里的人。两个人在雨声里沉默了很久，末班车停稳，"
            "车门打开又合上。顾青没有上车，她留在了站台上。"
        ) * 3
        response = requests.post(
            f"{self.base}/api/episodes/analyze",
            json={
                "title": "雨夜末班车",
                "chapter": chapter,
                "targetSeconds": 90,
                "duration": 5,
                "ratio": "16:9",
                "style": "写实电影感，低饱和雨夜",
            },
            timeout=30,
        )
        self.assertEqual(response.status_code, 201, response.text)
        episode = response.json()["episode"]
        self.assertEqual(episode["cast"][0]["name"], "顾青")
        self.assertEqual(len(episode["beats"]), 2)
        self.assertEqual(len(episode["scenes"]), 0)
        self.assertEqual(episode["status"], "plan")
        self.assertEqual(episode["targetSeconds"], 90)
        self.assertIn("顾青", LAST_CHAT_REQUEST.get("messages", [{}])[-1].get("content", ""))
        self.assertEqual(len(episode["sentences"]) > 1, True)
        self.assertEqual(episode["beats"][0]["sentenceStart"], 1)
        self.assertEqual(episode["beats"][0]["sentenceEnd"], 2)
        self.assertTrue(episode["beats"][0]["sourceText"])
        self.assertIn("雨", episode["beats"][0]["sourceText"])
        self.assertTrue(episode["beats"][0]["setting"])
        beat_edit = requests.put(
            f"{self.base}/api/episodes/{episode['id']}/beats/1",
            json={"title": "站台等车（人工）", "estimatedShots": 2, "sourceText": episode["beats"][0]["sourceText"]},
            timeout=10,
        )
        self.assertEqual(beat_edit.status_code, 200, beat_edit.text)
        self.assertEqual(beat_edit.json()["episode"]["beats"][0]["title"], "站台等车（人工）")
        self.assertEqual(beat_edit.json()["episode"]["beats"][0]["estimatedShots"], 2)
        source_scan = requests.post(
            f"{self.base}/api/episodes/{episode['id']}/scan-sources",
            json={},
            timeout=30,
        )
        self.assertEqual(source_scan.status_code, 200, source_scan.text)
        self.assertTrue(source_scan.json()["episode"]["beats"][0]["sourceText"])
        self.assertTrue(source_scan.json()["episode"]["sentenceScannedAt"])

        response = requests.post(
            f"{self.base}/api/episodes/{episode['id']}/cast/0/prepare",
            json={},
            timeout=60,
        )
        self.assertEqual(response.status_code, 200, response.text)
        prepared = response.json()["episode"]
        self.assertEqual(prepared["cast"][0]["status"], "ready")
        self.assertTrue(prepared["cast"][0]["referenceImageId"])
        self.assertTrue(prepared["cast"][0]["referenceThumbUrl"])
        self.assertTrue(prepared["cast"][0]["characterId"].startswith("c"))

        directed = None
        for beat in episode["beats"]:
            response = requests.post(
                f"{self.base}/api/episodes/{episode['id']}/beats/{beat['index']}/direct",
                json={},
                timeout=30,
            )
            self.assertEqual(response.status_code, 200, response.text)
            directed = response.json()["episode"]
        self.assertIsNotNone(directed)
        self.assertTrue(all(beat.get("director") for beat in directed["beats"]))
        self.assertEqual(directed["beats"][0]["director"]["coverage"][0]["function"], "establishing")

        expanded = None
        for beat in directed["beats"]:
            response = requests.post(
                f"{self.base}/api/episodes/{episode['id']}/beats/{beat['index']}/breakdown",
                json={},
                timeout=30,
            )
            self.assertEqual(response.status_code, 200, response.text)
            expanded = response.json()["episode"]
        self.assertIsNotNone(expanded)
        self.assertEqual(len(expanded["scenes"]), 2)
        self.assertIn(expanded["status"], {"storyboard", "cast_ready"})
        self.assertTrue(all(scene["beatId"] for scene in expanded["scenes"]))
        self.assertEqual(expanded["scenes"][0]["dialogue"][0]["speaker"], "顾青")
        self.assertEqual(expanded["scenes"][0]["dialogue"][0]["line"], "你终于来了。")

        audio = requests.put(
            f"{self.base}/api/episodes/{episode['id']}",
            json={"audio": True},
            timeout=10,
        )
        self.assertEqual(audio.status_code, 200, audio.text)
        self.assertTrue(audio.json()["episode"]["audio"])
        scene_ids = [scene["id"] for scene in expanded["scenes"]]
        response = requests.post(
            f"{self.base}/api/episodes/{episode['id']}/scenes/generate",
            # 主线已改为「首帧未锁就拦」；这个用例专门验证参考图直出，显式跳过首帧闸门。
            json={"sceneIds": scene_ids, "allowMissingFrames": True},
            timeout=60,
        )
        self.assertEqual(response.status_code, 200, response.text)
        generating = response.json()["episode"]
        self.assertEqual(generating["status"], "generating")
        self.assertTrue(all(scene["status"] == "queued" for scene in generating["scenes"]))
        roles = [
            item.get("role")
            for item in LAST_VIDEO_REQUEST.get("content", [])
            if item.get("type") == "image_url"
        ]
        self.assertEqual(roles, ["reference_image"])
        self.assertIn("图片1", LAST_VIDEO_REQUEST.get("content", [])[0].get("text", ""))
        self.assertIn("你终于来了。", LAST_VIDEO_REQUEST.get("content", [])[0].get("text", ""))
        self.assertIn("逍遥", LAST_VIDEO_REQUEST.get("content", [])[0].get("text", ""))
        self.assertTrue(LAST_VIDEO_REQUEST.get("generate_audio"))

        latest = None
        for _ in range(12):
            latest = requests.post(
                f"{self.base}/api/episodes/{episode['id']}/scenes/poll",
                json={},
                timeout=30,
            ).json()["episode"]
            if all(scene["status"] == "succeeded" for scene in latest["scenes"]):
                break
            time.sleep(0.35)
        self.assertIsNotNone(latest)
        self.assertTrue(all(scene["status"] == "succeeded" for scene in latest["scenes"]), latest)
        self.assertEqual(latest["status"], "scenes_ready")
        self.assertTrue(all(scene["videoUrl"] for scene in latest["scenes"]))
        # Keep-alive regression: ignored POST bodies must not poison the next request.
        session = requests.Session()
        self.assertEqual(
            session.post(f"{self.base}/api/episodes/{episode['id']}/scenes/poll", json={}, timeout=30).status_code,
            200,
        )
        self.assertEqual(session.get(f"{self.base}/api/episodes", timeout=10).status_code, 200)
        session.close()

        response = requests.post(
            f"{self.base}/api/episodes/{episode['id']}/compose",
            json={},
            timeout=120,
        )
        self.assertEqual(response.status_code, 200, response.text)
        final = response.json()["episode"]
        self.assertEqual(final["status"], "composed")
        self.assertTrue(final["finalVideoUrl"])
        media = requests.get(f"{self.base}{final['finalVideoUrl']}", timeout=20)
        self.assertEqual(media.status_code, 200)
        self.assertEqual(media.headers.get("Content-Type"), "video/mp4")
        self.assertGreater(len(media.content), 1024)
        ffprobe = shutil.which("ffprobe")
        if ffprobe:
            probe = subprocess.run(
                [ffprobe, "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0",
                 str(self.vault / "episodes" / episode["id"] / "final.mp4")],
                capture_output=True, text=True, timeout=30,
            )
            self.assertIn("audio", probe.stdout)

    def test_10_character_identity_and_look_variant(self):
        character = requests.get(f"{self.base}/api/characters/c0001", timeout=10).json()["character"]
        self.assertTrue(character["identityCode"].startswith("CHR-"))
        reference_id = character["images"][0]["id"]
        before_count = character["imageCount"]
        response = requests.post(
            f"{self.base}/api/characters/c0001/looks",
            json={
                "name": "雨夜风衣",
                "outfit": "深灰长风衣，黑色高领，旧牛皮书包",
                "accessories": "银色发夹",
                "referenceImageIds": [reference_id],
                "model": "test-image",
                "size": "1728x2304",
            },
            timeout=60,
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["character"]["identityCode"], character["identityCode"])
        self.assertEqual(payload["character"]["imageCount"], before_count + 1)
        self.assertIn("雨夜风衣", payload["images"][0]["title"])
        self.assertIn("image", LAST_IMAGE_REQUEST)
        self.assertTrue(LAST_IMAGE_REQUEST["image"][0].startswith("data:image/"))
        self.assertEqual(len(LAST_IMAGE_REQUEST["image"]), 1)

    def test_11a_narration_triage_endpoint(self):
        episodes = requests.get(f"{self.base}/api/episodes", timeout=10).json()["episodes"]
        episode = requests.get(f"{self.base}/api/episodes/{episodes[0]['id']}", timeout=10).json()["episode"]
        beat = episode["beats"][0]
        response = requests.post(
            f"{self.base}/api/episodes/{episode['id']}/beats/{beat['index']}/triage",
            json={},
            timeout=30,
        )
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()["episode"]
        updated = next(item for item in result["beats"] if item["index"] == beat["index"])
        narration = updated["narration"]
        self.assertTrue(narration["lines"], "分诊应该落到 beat.narration")
        self.assertEqual(sum(narration["counts"].values()), len(narration["lines"]))
        self.assertIn(narration["lines"][0]["kind"], {"visual", "dialogue", "text", "graphic", "voiceover", "cut"})

    def test_11_scriptify_preserves_visual_prompt(self):
        episodes = requests.get(f"{self.base}/api/episodes", timeout=10).json()["episodes"]
        self.assertGreaterEqual(len(episodes), 1)
        episode = requests.get(f"{self.base}/api/episodes/{episodes[0]['id']}", timeout=10).json()["episode"]
        scene_ids = [scene["id"] for scene in episode["scenes"][:2]]
        original_prompts = {scene["id"]: scene["prompt"] for scene in episode["scenes"][:2]}
        response = requests.post(
            f"{self.base}/api/episodes/{episode['id']}/scriptify",
            json={"sceneIds": scene_ids},
            timeout=30,
        )
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()["episode"]
        by_id = {scene["id"]: scene for scene in result["scenes"]}
        for scene_id in scene_ids:
            self.assertEqual(by_id[scene_id]["prompt"], original_prompts[scene_id])
            self.assertIn("【场景】", by_id[scene_id]["script"])
            self.assertTrue(by_id[scene_id]["videoPrompt"])
            self.assertEqual(by_id[scene_id]["sourcePrompt"], original_prompts[scene_id])
        self.assertTrue(result["scriptifiedAt"])

    def test_12_shot_language_edit(self):
        episodes = requests.get(f"{self.base}/api/episodes", timeout=10).json()["episodes"]
        episode = requests.get(f"{self.base}/api/episodes/{episodes[0]['id']}", timeout=10).json()["episode"]
        scene = episode["scenes"][0]
        response = requests.put(
            f"{self.base}/api/episodes/{episode['id']}",
            json={
                "scenes": [{
                    "id": scene["id"],
                    "function": "establishing",
                    "shotSize": "大远景",
                    "camera": "缓慢下压",
                    "sound": "风声",
                    "transition": "声音先入",
                    "readableText": ["逍遥"],
                    "dialogue": [{"speaker": "顾青", "line": "你终于来了。", "delivery": "低声"}],
                }]
            },
            timeout=10,
        )
        self.assertEqual(response.status_code, 200, response.text)
        updated = {item["id"]: item for item in response.json()["episode"]["scenes"]}[scene["id"]]
        self.assertEqual(updated["function"], "establishing")
        self.assertEqual(updated["shotSize"], "大远景")
        self.assertEqual(updated["readableText"], ["逍遥"])
        self.assertEqual(updated["dialogue"][0]["line"], "你终于来了。")

    def test_13_take_mapping_and_trash(self):
        episodes = requests.get(f"{self.base}/api/episodes", timeout=10).json()["episodes"]
        episode = requests.get(f"{self.base}/api/episodes/{episodes[0]['id']}", timeout=10).json()["episode"]
        takes = [take for take in episode["takes"] if take["status"] == "active"]
        self.assertGreaterEqual(len(takes), 2)
        first, second = takes[0], takes[1]
        source_id, target_id = first["id"], second["id"]
        target_scene = next(scene for scene in episode["scenes"] if scene["id"] == second["sceneId"])
        response = requests.post(
            f"{self.base}/api/episodes/{episode['id']}/takes/{source_id}/map",
            json={"sceneId": target_scene["id"]},
            timeout=10,
        )
        self.assertEqual(response.status_code, 200, response.text)
        updated = response.json()["episode"]
        by_take = {str(take["id"]): take for take in updated["takes"]}
        by_scene = {scene["id"]: scene for scene in updated["scenes"]}
        self.assertEqual(str(by_take[str(source_id)]["sceneId"]), target_scene["id"])
        self.assertEqual(by_take[str(second["id"])]["status"], "trash")
        self.assertEqual(by_scene[target_scene["id"]]["primaryTakeId"], str(source_id))
        self.assertTrue(by_take[str(source_id)]["id"] >= 100000000000)
        self.assertTrue(by_scene[target_scene["id"]]["serial"] >= 100000000000)

    def test_14_rebreak_beat_moves_old_shot_to_trash(self):
        episodes = requests.get(f"{self.base}/api/episodes", timeout=10).json()["episodes"]
        episode = requests.get(f"{self.base}/api/episodes/{episodes[0]['id']}", timeout=10).json()["episode"]
        old_ids = list(episode["beats"][0].get("sceneIds") or [])
        response = requests.post(
            f"{self.base}/api/episodes/{episode['id']}/beats/1/breakdown",
            json={"force": True},
            timeout=30,
        )
        self.assertEqual(response.status_code, 200, response.text)
        updated = response.json()["episode"]
        beat = updated["beats"][0]
        for old_id in old_ids:
            old = next(scene for scene in updated["scenes"] if scene["id"] == old_id)
            self.assertTrue(old["trashed"])
        new_scene = next(scene for scene in updated["scenes"] if scene["id"] in beat["sceneIds"])
        self.assertEqual(new_scene["function"], "establishing")
        self.assertFalse(new_scene["trashed"])

    def test_15_multi_chapter_and_split(self):
        chapter = (
            "雨下了一整晚，末班车的灯从道路尽头慢慢靠近。顾青站在站台边，"
            "雨水沿着棚顶落下来，她把书包抱在胸前。身后有人叫她的名字，"
            "她没有回头，只是握紧了肩带。车灯照亮侧脸，她终于转身。"
        )
        chapters = [
            {"title": "第一章 雨夜", "text": chapter},
            {"title": "第二章 末班车", "text": chapter},
        ]
        response = requests.post(
            f"{self.base}/api/episodes/analyze",
            json={
                "title": "两章一集",
                "chapter": "\n\n".join(item["text"] for item in chapters),
                "chapters": chapters,
                "targetSeconds": 90,
                "duration": 5,
                "ratio": "16:9",
            },
            timeout=30,
        )
        self.assertEqual(response.status_code, 201, response.text)
        episode = response.json()["episode"]
        self.assertEqual(
            [item["title"] for item in episode["chapters"]],
            ["第一章 雨夜", "第二章 末班车"],
        )
        self.assertEqual(episode["chapters"][1]["startSentence"], 5)
        self.assertEqual(episode["sentences"][0]["chapter"], 1)
        self.assertTrue(all(beat["chapter"] in (1, 2) for beat in episode["beats"]))
        split = requests.post(
            f"{self.base}/api/episodes/{episode['id']}/split",
            json={"episodes": 2, "seriesTitle": "两章测试系列"},
            timeout=20,
        )
        self.assertEqual(split.status_code, 201, split.text)
        data = split.json()
        self.assertEqual(len(data["episodes"]), 2)
        self.assertEqual(data["source"]["seriesMaster"], True)
        self.assertEqual(data["source"]["episodeNo"], 0)
        self.assertEqual([item["episodeNo"] for item in data["episodes"]], [1, 2])
        self.assertTrue(all(item["seriesId"] == data["seriesId"] for item in data["episodes"]))
        covered = []
        for item in data["episodes"]:
            covered.extend(item["slice"]["beatStart"] + offset for offset in range(item["slice"]["beatEnd"] - item["slice"]["beatStart"] + 1))
            self.assertTrue((self.vault / "chapters" / f"{item['id']}.md").exists())
            self.assertEqual(item["status"], "plan")
            self.assertEqual(item["scenes"], [])
        self.assertEqual(covered, [beat["index"] for beat in episode["beats"]])
        first = requests.get(
            f"{self.base}/api/episodes/{data['episodes'][0]['id']}", timeout=10
        ).json()["episode"]
        self.assertEqual(first["slice"]["sourceEpisodeId"], episode["id"])
        self.assertEqual(first["seriesTitle"], "两章测试系列")
        self.assertEqual(first["episodeNo"], 1)
        self.assertEqual(
            len(first["beats"]),
            first["slice"]["beatEnd"] - first["slice"]["beatStart"] + 1,
        )
        master = requests.get(
            f"{self.base}/api/episodes/{episode['id']}", timeout=10
        ).json()["episode"]
        self.assertEqual(len(master["beats"]), len(episode["beats"]))

    def test_09_drop_in_manuscript_formats(self):
        text = "第一章 雨夜\n\n顾青站在站台边，雨水沿着棚顶落下。"
        response = requests.post(
            f"{self.base}/api/documents/extract",
            json={"filename": "雨夜.txt", "data": base64.b64encode(text.encode("utf-8")).decode("ascii")},
            timeout=20,
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["text"], text)
        self.assertEqual(response.json()["title"], "雨夜")
        self.assertEqual(response.json()["format"], "text")

        document_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
            '<w:p><w:r><w:t>第一章</w:t></w:r></w:p>'
            '<w:p><w:r><w:t>顾青站在站台边。</w:t></w:r><w:r><w:tab/><w:t>车还没来。</w:t></w:r></w:p>'
            '</w:body></w:document>'
        )
        docx_buffer = io.BytesIO()
        with zipfile.ZipFile(docx_buffer, "w") as archive:
            archive.writestr("word/document.xml", document_xml)
        response = requests.post(
            f"{self.base}/api/documents/extract",
            json={"filename": "第一章.docx", "data": base64.b64encode(docx_buffer.getvalue()).decode("ascii")},
            timeout=20,
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["format"], "docx")
        self.assertIn("顾青站在站台边。", response.json()["text"])

        response = requests.post(
            f"{self.base}/api/documents/extract",
            json={"filename": "旧稿.doc", "data": base64.b64encode(b"\xd0\xcf\x11\xe0").decode("ascii")},
            timeout=20,
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("另存为", response.json()["error"])

    def test_09b_chapter_source_repository(self):
        source = self.vault / "source-repo"
        source.mkdir(parents=True, exist_ok=True)
        (source / "第01章.md").write_text(
            "第一章 入室抢劫般的招生\n\n星瑕正在填志愿，门被敲响。",
            encoding="utf-8",
        )
        (source / "第02章.md").write_text(
            "第二章 万米高空\n\n红发老师把星瑕夹在腋下带走。",
            encoding="utf-8",
        )
        saved = requests.put(
            f"{self.base}/api/settings",
            json={"chapterSourceDir": str(source)},
            timeout=10,
        )
        self.assertTrue(saved.ok, saved.text)
        self.assertEqual(Path(saved.json()["settings"]["chapterSourceDir"]), source.resolve())

        listing = requests.get(f"{self.base}/api/sources", timeout=10)
        self.assertTrue(listing.ok, listing.text)
        payload = listing.json()
        self.assertEqual(Path(payload["root"]).resolve(), source.resolve())
        names = [entry["name"] for entry in payload["entries"]]
        self.assertIn("第01章.md", names)
        self.assertIn("第02章.md", names)

        imported = requests.post(
            f"{self.base}/api/sources/import",
            json={"paths": ["第01章.md", "第02章.md"]},
            timeout=20,
        )
        self.assertEqual(imported.status_code, 201, imported.text)
        documents = imported.json()["documents"]
        self.assertEqual(len(documents), 2)
        self.assertIn("入室抢劫", documents[0]["text"])
        self.assertIn("万米高空", documents[1]["text"])

        traversal = requests.post(
            f"{self.base}/api/sources/import",
            json={"paths": ["../servers.py"]},
            timeout=10,
        )
        self.assertEqual(traversal.status_code, 400)

    def test_09c_asset_registry(self):
        stats = requests.get(f"{self.base}/api/registry/stats", timeout=10)
        self.assertTrue(stats.ok, stats.text)
        self.assertGreaterEqual(stats.json()["total"], 0)
        imported = requests.post(f"{self.base}/api/registry/import", timeout=60)
        self.assertEqual(imported.status_code, 201, imported.text)
        self.assertGreater(imported.json()["stats"]["total"], 0)
        characters = requests.get(
            f"{self.base}/api/registry/assets",
            params={"type": "character", "limit": 5},
            timeout=10,
        )
        self.assertTrue(characters.ok, characters.text)
        self.assertGreater(characters.json()["total"], 0)
        item = characters.json()["items"][0]
        detail = requests.get(f"{self.base}/api/registry/assets/{item['id']}", timeout=10)
        self.assertTrue(detail.ok, detail.text)
        self.assertTrue(detail.json()["asset"]["files"])
        exported = requests.get(f"{self.base}/api/registry/export", timeout=60)
        self.assertTrue(exported.ok, exported.text)
        self.assertTrue(Path(exported.json()["path"]).exists())

    def test_09d_character_bible(self):
        character = requests.get(f"{self.base}/api/characters/c0001", timeout=10).json()["character"]
        image_id = character["images"][0]["id"]
        bible = requests.get(f"{self.base}/api/characters/c0001/bible", timeout=10)
        self.assertTrue(bible.ok, bible.text)
        self.assertIn("viewSlots", bible.json()["bible"])
        preview = requests.post(
            f"{self.base}/api/characters/c0001/bible/generate",
            json={"kind": "view", "role": "front", "label": "正面", "dryRun": True},
            timeout=30,
        )
        self.assertTrue(preview.ok, preview.text)
        self.assertIn("正面视图", preview.json()["prompt"])
        generated = requests.post(
            f"{self.base}/api/characters/c0001/bible/generate",
            json={"kind": "view", "role": "side", "label": "侧面", "size": "1024x1024"},
            timeout=60,
        )
        self.assertEqual(generated.status_code, 201, generated.text)
        generated_id = generated.json()["image"]["id"]
        self.assertGreaterEqual(generated.json()["bible"]["counts"].get("view", 0), 1)
        canonical = requests.post(
            f"{self.base}/api/characters/c0001/bible/canonical",
            json={"imageId": generated_id},
            timeout=10,
        )
        self.assertTrue(canonical.ok, canonical.text)
        self.assertEqual(canonical.json()["bible"]["canonicalImageId"], generated_id)
        exported = requests.post(f"{self.base}/api/characters/c0001/bible/export", json={}, timeout=30)
        self.assertEqual(exported.status_code, 201, exported.text)
        self.assertTrue(Path(exported.json()["export"]["zip"]).exists())

    def test_09e_style_bible(self):
        initial = requests.get(f"{self.base}/api/style-bible", timeout=10)
        self.assertTrue(initial.ok, initial.text)
        saved = requests.put(
            f"{self.base}/api/style-bible",
            json={
                "projectId": "test-project",
                "name": "测试暖调",
                "palette": ["#F4E9E4", "#D8A7B0"],
                "promptSuffix": "低饱和、柔和棚拍",
                "negativeTerms": ["高饱和"],
            },
            timeout=10,
        )
        self.assertTrue(saved.ok, saved.text)
        self.assertEqual(saved.json()["bible"]["name"], "测试暖调")
        cube = (
            'TITLE "Test"\nLUT_3D_SIZE 2\n'
            "0.0 0.0 0.0\n1.0 0.0 0.0\n0.0 1.0 0.0\n1.0 1.0 0.0\n"
            "0.0 0.0 1.0\n1.0 0.0 1.0\n0.0 1.0 1.0\n1.0 1.0 1.0\n"
        )
        uploaded = requests.post(
            f"{self.base}/api/style-bible/upload-lut",
            json={
                "projectId": "test-project",
                "filename": "test.cube",
                "dataUrl": "data:text/plain;base64," + base64.b64encode(cube.encode("utf-8")).decode("ascii"),
            },
            timeout=10,
        )
        self.assertEqual(uploaded.status_code, 201, uploaded.text)
        self.assertTrue(uploaded.json()["bible"]["lutReady"])
        loaded = requests.get(
            f"{self.base}/api/style-bible", params={"projectId": "test-project"}, timeout=10
        )
        self.assertTrue(loaded.json()["bible"]["lutReady"])

    def test_09f_episode_asset_manifest(self):
        episodes = requests.get(f"{self.base}/api/episodes", timeout=10).json()["episodes"]
        self.assertTrue(episodes)
        episode_id = episodes[0]["id"]
        manifest = requests.get(f"{self.base}/api/episodes/{episode_id}/assets", timeout=10)
        self.assertTrue(manifest.ok, manifest.text)
        payload = manifest.json()
        self.assertIn("cast", payload)
        self.assertIn("locations", payload)
        self.assertIn("props", payload)
        self.assertIn("scenes", payload)
        self.assertTrue(payload["scenes"])
        scene = payload["scenes"][0]
        self.assertIn("sceneAssetId", scene)
        self.assertIn("castRefs", scene)
        self.assertIn("styleId", scene)

    def test_09g_keyframe_candidates(self):
        episodes = requests.get(f"{self.base}/api/episodes", timeout=10).json()["episodes"]
        episode = None
        for item in episodes:
            detail = requests.get(f"{self.base}/api/episodes/{item['id']}", timeout=10).json()["episode"]
            if detail.get("scenes"):
                episode = detail
                break
        self.assertIsNotNone(episode)
        scene = episode["scenes"][0]
        generated = requests.post(
            f"{self.base}/api/episodes/{episode['id']}/keyframes/generate",
            json={"sceneIds": [scene["id"]], "count": 2, "size": "512x512"},
            timeout=60,
        )
        self.assertEqual(generated.status_code, 201, generated.text)
        self.assertEqual(generated.json()["generated"], 2)
        candidate = generated.json()["episode"]["scenes"][0]["keyframeCandidates"][0]
        self.assertIn("score", candidate)
        selected = requests.post(
            f"{self.base}/api/episodes/{episode['id']}/scenes/{scene['id']}/keyframe",
            json={"imageId": candidate["imageId"], "role": "first"},
            timeout=10,
        )
        self.assertTrue(selected.ok, selected.text)
        chosen = next(item for item in selected.json()["episode"]["scenes"] if item["id"] == scene["id"])
        self.assertEqual(chosen["firstFrameImageId"], candidate["imageId"])
        self.assertEqual(chosen["firstFrameKind"], "keyframe")
        listed = requests.get(f"{self.base}/api/episodes/{episode['id']}/keyframes", timeout=10)
        self.assertTrue(listed.ok, listed.text)
        self.assertTrue(listed.json()["scenes"])

    def test_09h_quality_and_costs(self):
        episodes = requests.get(f"{self.base}/api/episodes", timeout=10).json()["episodes"]
        episode_id = episodes[0]["id"]
        audit = requests.post(
            f"{self.base}/api/episodes/{episode_id}/quality",
            json={"mode": "preflight"},
            timeout=20,
        )
        self.assertIn(audit.status_code, {200, 422}, audit.text)
        report = audit.json()["report"]
        self.assertIn("gates", report)
        self.assertIn("ready", report)
        costs = requests.get(f"{self.base}/api/costs", timeout=10)
        self.assertTrue(costs.ok, costs.text)
        self.assertIn("totals", costs.json())
        episode_costs = requests.get(f"{self.base}/api/episodes/{episode_id}/costs", timeout=10)
        self.assertTrue(episode_costs.ok, episode_costs.text)
        episode_report = episode_costs.json()
        self.assertIn("usableSeconds", episode_report)
        self.assertIn("yuanPerUsableSecond", episode_report)
        self.assertIn("reworkRate", episode_report.get("video") or {})
        delivery = requests.post(f"{self.base}/api/episodes/{episode_id}/delivery", json={}, timeout=20)
        self.assertEqual(delivery.status_code, 400)
        self.assertIn("门禁未通过", delivery.json().get("error", ""))

    def test_09i_profile_onboarding(self):
        profile = requests.get(f"{self.base}/api/profile", timeout=10)
        self.assertTrue(profile.ok, profile.text)
        self.assertIn(profile.json()["id"], {"local", "private", "delivery"})
        onboarding = requests.get(f"{self.base}/api/onboarding", timeout=10)
        self.assertTrue(onboarding.ok, onboarding.text)
        self.assertIn("steps", onboarding.json())
        done = requests.post(f"{self.base}/api/onboarding", json={}, timeout=10)
        self.assertTrue(done.ok, done.text)
        self.assertFalse(done.json()["needed"])

    def test_09j_director_knowledge(self):
        kb = requests.get(f"{self.base}/api/director-kb", timeout=10)
        self.assertTrue(kb.ok, kb.text)
        self.assertTrue(kb.json()["rules"])
        episodes = requests.get(f"{self.base}/api/episodes", timeout=10).json()["episodes"]
        episode = None
        for item in episodes:
            detail = requests.get(f"{self.base}/api/episodes/{item['id']}", timeout=10).json()["episode"]
            if detail.get("beats"):
                episode = detail
                break
        self.assertIsNotNone(episode)
        beat = episode["beats"][0]
        plan = requests.get(
            f"{self.base}/api/episodes/{episode['id']}/beats/{beat['index']}/action-plan",
            timeout=10,
        )
        self.assertTrue(plan.ok, plan.text)
        self.assertIn("rules", plan.json())

    def test_09k_narrative_plan(self):
        episodes = requests.get(f"{self.base}/api/episodes", timeout=10).json()["episodes"]
        episode = None
        for item in episodes:
            detail = requests.get(f"{self.base}/api/episodes/{item['id']}", timeout=10).json()["episode"]
            if detail.get("beats"):
                episode = detail
                break
        self.assertIsNotNone(episode)
        plan = requests.post(
            f"{self.base}/api/episodes/{episode['id']}/narrative-plan",
            json={"strategy": "heuristic"},
            timeout=20,
        )
        self.assertTrue(plan.ok, plan.text)
        payload = plan.json()["plan"]
        self.assertEqual(len(payload["order"]), len(episode["beats"]))
        kb = requests.get(f"{self.base}/api/narrative-kb", timeout=10)
        self.assertTrue(kb.ok, kb.text)
        self.assertTrue(kb.json()["strategies"])

    def test_09l_automation_quality_stage(self):
        episodes = requests.get(f"{self.base}/api/episodes", timeout=10).json()["episodes"]
        episode_id = episodes[0]["id"]
        result = requests.post(
            f"{self.base}/api/automation/run",
            json={"episodeId": episode_id, "stages": ["quality"]},
            timeout=30,
        )
        self.assertIn(result.status_code, {200, 422}, result.text)
        self.assertIn("stages", result.json())

    def test_05_taxonomy_and_settings_privacy(self):
        public = requests.get(f"{self.base}/api/settings", timeout=10).json()
        self.assertNotIn("apiKey", public)
        self.assertNotIn("deepseekApiKey", public)
        self.assertNotIn(SAMPLE_KEY, json.dumps(public))
        self.assertTrue(public["hasApiKey"])
        self.assertTrue(public["hasDeepseekKey"])
        self.assertEqual(public["textProvider"], "deepseek")
        self.assertEqual(public["activeTextModel"], "test-text")
        added = requests.post(
            f"{self.base}/api/taxonomy/values",
            json={"dimension": "画风", "name": "测试风格"},
            timeout=10,
        )
        self.assertTrue(added.ok, added.text)
        taxonomy = requests.get(f"{self.base}/api/taxonomy", timeout=10).json()
        style = next(item for item in taxonomy["dimensions"] if item["name"] == "画风")
        self.assertIn("测试风格", [value["name"] for value in style["values"]])
        new_dimension = requests.post(
            f"{self.base}/api/taxonomy/dimensions",
            json={"name": "测试维度", "hint": "仅测试"},
            timeout=10,
        )
        self.assertTrue(new_dimension.ok, new_dimension.text)
        stats = requests.get(f"{self.base}/api/stats", timeout=10).json()
        self.assertGreaterEqual(stats["dimensions"], 11)


if __name__ == "__main__":
    unittest.main(verbosity=2)

# -*- coding: utf-8 -*-
"""原文世界白模视频导出：字幕工具、舞台导出协议、字幕叠加、编码与编排。"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from darkroom import previs, previs_video
from darkroom.routes import drama

ROOT = Path(__file__).resolve().parent.parent
GOLDEN_FIXTURE = ROOT / "tests" / "golden" / "fixture"
DEMO_FILE = ROOT / "docs" / "beat_test_60.json"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

try:
    from PIL import Image  # noqa: F401
    from PIL import ImageChops  # noqa: F401

    HAS_PIL = True
except Exception:  # pragma: no cover - 取决于环境
    HAS_PIL = False


def write_png(path: Path, width: int = 16, height: int = 9, color: tuple[int, int, int] = (30, 60, 90)) -> Path:
    """生成一张纯色 RGB PNG（不依赖 Pillow）。"""
    row = b"\x00" + bytes(color) * width
    raw = row * height

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(PNG_MAGIC + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    return path


def make_png_bytes() -> bytes:
    with tempfile.TemporaryDirectory() as td:
        path = write_png(Path(td) / "a.png")
        return path.read_bytes()


def write_world_files(
    world_dir: Path,
    *,
    shot_durations: list[float] | None = None,
    scenes: list[dict] | None = None,
    title: str = "测试标题",
    chapter_title: str = "第1章 测试",
) -> None:
    durations = shot_durations if shot_durations is not None else [0.5, 0.5]
    world_dir.mkdir(parents=True, exist_ok=True)
    project = {
        "id": "previs-world-test",
        "activePlanId": "plan-world",
        "plans": [
            {
                "id": "plan-world",
                "shots": [{"id": f"shot-{index + 1:02d}", "durationSec": d} for index, d in enumerate(durations)],
            }
        ],
    }
    if scenes is None:
        total = sum(durations)
        scenes = [
            {
                "sceneId": "shot-01",
                "title": "测试镜头",
                "caption": "测试字幕",
                "shotSize": "全景",
                "cameraMove": "push_in",
                "engineCameraMove": "push",
                "startSec": 0.0,
                "durationSec": total,
            }
        ]
    meta = {
        "mode": "chapter-world",
        "title": title,
        "chapterTitle": chapter_title,
        "scenes": scenes,
        "world": {"passerCount": 8, "passersby": [{"id": f"passer-{i:02d}"} for i in range(8)]},
    }
    (world_dir / "project.json").write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
    (world_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")


class UtilityTests(unittest.TestCase):
    def test_target_size(self) -> None:
        self.assertEqual(previs_video.target_size("16:9"), (1920, 1080))
        self.assertEqual(previs_video.target_size("9:16"), (1080, 1920))
        self.assertEqual(previs_video.target_size("4:3"), (1440, 1080))
        self.assertEqual(previs_video.target_size("1:1"), (1080, 1080))
        self.assertEqual(previs_video.target_size(None), (1920, 1080))
        self.assertEqual(previs_video.target_size("weird"), (1920, 1080))

    def test_camera_move_label(self) -> None:
        self.assertEqual(previs_video.camera_move_label("push_in"), "推镜")
        self.assertEqual(previs_video.camera_move_label("", "crane-up"), "升镜")
        self.assertEqual(previs_video.camera_move_label("unknown", "orbit"), "环绕")
        self.assertEqual(previs_video.camera_move_label("custom"), "custom")
        self.assertEqual(previs_video.camera_move_label(None, None), "")

    def test_progress_percent_weights_phases(self) -> None:
        self.assertEqual(previs_video._progress_percent("starting", 0, 0), 0)
        self.assertEqual(previs_video._progress_percent("capture", 1, 2), 40)
        self.assertEqual(previs_video._progress_percent("capture", 2, 2), 80)
        self.assertEqual(previs_video._progress_percent("overlay", 1, 2), 86)
        self.assertEqual(previs_video._progress_percent("overlay", 1, 1), 92)
        self.assertEqual(previs_video._progress_percent("encode", 0, 1), 92)
        self.assertEqual(previs_video._progress_percent("encode", 1, 1), 100)
        self.assertEqual(previs_video._progress_percent("done", 1, 1), 100)
        self.assertEqual(previs_video._progress_percent("weird", 0, 0), 0)

    def test_wrap_caption(self) -> None:
        self.assertEqual(previs_video.wrap_caption(""), [])
        self.assertEqual(previs_video.wrap_caption("   \n "), [])
        self.assertEqual(previs_video.wrap_caption("短句"), ["短句"])
        self.assertEqual(previs_video.wrap_caption("  多余   空白\n换行  "), ["多余 空白 换行"])

        text = "“咚！”一摞硬如板砖的面包被摔在木板摊上，扬起一阵面粉与灰尘。长街拥挤，商户的叫卖声与牲口嘶鸣交织，烈日下少女抬起头。"
        lines = previs_video.wrap_caption(text, max_chars=20, max_lines=2)
        self.assertEqual(len(lines), 2)
        self.assertTrue(all(len(line) <= 20 for line in lines))
        self.assertTrue(lines[-1].endswith("…"))

        plain = previs_video.wrap_caption("啊" * 50, max_chars=10, max_lines=2)
        self.assertEqual(plain, ["啊" * 10, "啊" * 9 + "…"])
        single = previs_video.wrap_caption("一" * 30, max_chars=8, max_lines=1)
        self.assertEqual(len(single), 1)
        self.assertTrue(single[0].endswith("…"))
        self.assertLessEqual(len(single[0]), 8)

    def test_parse_export_range(self) -> None:
        self.assertEqual(previs_video.parse_export_range("I  0f  →  O  1439f"), (0, 1439))
        self.assertEqual(previs_video.parse_export_range("I\xa00f\xa0→\xa0O\xa01439f"), (0, 1439))
        self.assertEqual(previs_video.parse_export_range("范围 I 12f → O 47f 结束"), (12, 47))
        self.assertIsNone(previs_video.parse_export_range(""))
        self.assertIsNone(previs_video.parse_export_range("0f → 1439f"))
        self.assertIsNone(None)

    def test_scene_at_boundaries(self) -> None:
        scenes = [
            {"sceneId": "a", "startSec": 0.0, "durationSec": 1.0},
            {"sceneId": "b", "startSec": 1.2, "durationSec": 0.8},
        ]
        self.assertIsNone(previs_video.scene_at([], 0.0))
        self.assertEqual(previs_video.scene_at(scenes, -3.0)[0], 0)
        self.assertEqual(previs_video.scene_at(scenes, 0.0)[0], 0)
        self.assertEqual(previs_video.scene_at(scenes, 0.999)[0], 0)
        self.assertEqual(previs_video.scene_at(scenes, 1.1)[0], 0)  # 缝隙归前一镜
        self.assertEqual(previs_video.scene_at(scenes, 1.2)[0], 1)
        self.assertEqual(previs_video.scene_at(scenes, 99.0)[0], 1)  # 末尾归最后一镜
        gap_first = [{"sceneId": "late", "startSec": 5.0, "durationSec": 1.0}]
        self.assertEqual(previs_video.scene_at(gap_first, 0.0)[0], 0)

    def test_frame_files_and_png_size(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            write_png(folder / "frame-00010.png", 32, 18)
            write_png(folder / "frame-00002.png", 16, 9)
            (folder / "notes.txt").write_text("x", encoding="utf-8")
            (folder / "plain.png").write_bytes(PNG_MAGIC)
            (folder / "frame-00003.png").mkdir()
            items = previs_video.frame_files(folder)
            self.assertEqual([num for num, _ in items], [2, 10])
            self.assertEqual(previs_video.png_size(items[0][1]), (16, 9))
            self.assertEqual(previs_video.png_size(items[1][1]), (32, 18))
            self.assertEqual(previs_video.png_size(folder / "notes.txt"), (0, 0))
            self.assertEqual(previs_video.png_size(folder / "plain.png"), (0, 0))
            self.assertEqual(previs_video.png_size(folder / "missing.png"), (0, 0))
            self.assertEqual(previs_video.frame_files(folder / "missing"), [])

    def test_find_cjk_font_env_override(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            font = Path(td) / "fake.ttf"
            font.write_bytes(b"font")
            with mock.patch.dict(os.environ, {"BANZHUAN_CJK_FONT": str(font)}):
                self.assertEqual(previs_video.find_cjk_font(), str(font))
            with mock.patch.dict(os.environ, {"BANZHUAN_CJK_FONT": str(font) + ".missing"}):
                with mock.patch.object(previs_video, "FONT_CANDIDATES", ()):
                    self.assertEqual(previs_video.find_cjk_font(), "")

    def test_find_browser_env_and_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            browser = Path(td) / "chrome"
            browser.write_bytes(b"#!/bin/sh\n")
            self.assertEqual(previs_video.find_browser({"BANZHUAN_CHROME": str(browser)}), str(browser))
            self.assertEqual(previs_video.find_browser({"BANZHUAN_PREVIS_BROWSER": str(browser)}), str(browser))
            env = {"BANZHUAN_CHROME": str(browser) + ".missing"}
            with mock.patch.object(previs_video.platform, "system", return_value="Plan9"):
                with mock.patch.object(previs_video.shutil, "which", return_value=None):
                    self.assertEqual(previs_video.find_browser(env), "")
                    self.assertEqual(previs_video.find_browser({}), "")
            with mock.patch.object(previs_video.platform, "system", return_value="Linux"):
                with mock.patch.object(previs_video.shutil, "which", return_value="/custom/chrome"):
                    self.assertEqual(previs_video.find_browser({}), "/custom/chrome")

    def test_project_total_seconds(self) -> None:
        project = {
            "activePlanId": "plan-b",
            "plans": [
                {"id": "plan-a", "shots": [{"durationSec": 2.0}]},
                {"id": "plan-b", "shots": [{"durationSec": 1.5}, {"durationSec": "0.5"}, {"durationSec": "bad"}, {"durationSec": -4}]},
            ],
        }
        self.assertEqual(previs_video.project_total_seconds(project), 2.0)
        fallback = {"activePlanId": "missing", "plans": [{"id": "plan-a", "shots": [{"durationSec": 3}]}]}
        self.assertEqual(previs_video.project_total_seconds(fallback), 3.0)
        self.assertEqual(previs_video.project_total_seconds({}), 0.0)
        self.assertEqual(previs_video.project_total_seconds(None), 0.0)
        self.assertEqual(previs_video.project_total_seconds({"plans": "bad"}), 0.0)


class RenderRequestHandlerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="previs-render-handler-")
        self.frames = Path(self.tmp.name) / "frames"
        self.state = {
            "frames_dir": str(self.frames),
            "max_frames": 0,
            "result_path": str(self.frames),
            "job": {},
            "job_id": "",
            "frames_received": 0,
            "last_frame": None,
            "finished": False,
            "limit_reached": False,
            "deleted": False,
            "finish_path": "",
        }

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _create_job(self, body: dict | None = None) -> tuple[int, dict]:
        payload = body if body is not None else {"fps": 24, "width": 1920, "height": 1080, "start_frame": 0, "end_frame": 47, "file_name": "a.mp4"}
        data = json.dumps(payload).encode("utf-8")
        return previs_video._handle_render_request("POST", "http://127.0.0.1:1/api/render/jobs", data, self.state)

    def test_job_create_frame_finish_delete(self) -> None:
        status, payload = self._create_job()
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["result"]["id"], "previs-export-1")
        self.assertEqual(self.state["job"]["fps"], 24)
        self.assertEqual(self.state["job_id"], "previs-export-1")

        png = make_png_bytes()
        status, payload = previs_video._handle_render_request(
            "POST", "http://127.0.0.1:1/api/render/jobs/previs-export-1/frames/0", png, self.state
        )
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual((self.frames / "frame-00000.png").read_bytes(), png)
        self.assertEqual(self.state["frames_received"], 1)
        self.assertEqual(self.state["last_frame"], 0)

        status, _ = previs_video._handle_render_request(
            "POST", "http://127.0.0.1:1/api/render/jobs/previs-export-1/frames/1", png, self.state
        )
        self.assertEqual(status, 200)
        self.assertTrue((self.frames / "frame-00001.png").is_file())

        status, payload = previs_video._handle_render_request(
            "POST", "http://127.0.0.1:1/api/render/jobs/previs-export-1/finish", b"{}", self.state
        )
        self.assertEqual(status, 200)
        self.assertTrue(self.state["finished"])
        self.assertEqual(payload["result"]["path"], str(self.frames))

        status, payload = previs_video._handle_render_request(
            "DELETE", "http://127.0.0.1:1/api/render/jobs/previs-export-1", None, self.state
        )
        self.assertEqual(status, 200)
        self.assertTrue(self.state["deleted"])

    def test_max_frames_limit_returns_409(self) -> None:
        self.state["max_frames"] = 2
        self._create_job()
        png = make_png_bytes()
        for n in (0, 1):
            status, _ = previs_video._handle_render_request(
                "POST", f"http://127.0.0.1:1/api/render/jobs/previs-export-1/frames/{n}", png, self.state
            )
            self.assertEqual(status, 200)
        status, payload = previs_video._handle_render_request(
            "POST", "http://127.0.0.1:1/api/render/jobs/previs-export-1/frames/2", png, self.state
        )
        self.assertEqual(status, 409)
        self.assertFalse(payload["ok"])
        self.assertTrue(self.state["limit_reached"])
        self.assertEqual(self.state["frames_received"], 2)
        self.assertFalse((self.frames / "frame-00002.png").exists())

    def test_invalid_requests(self) -> None:
        status, _ = previs_video._handle_render_request("POST", "http://x/api/render/jobs", b"not json", self.state)
        self.assertEqual(status, 400)
        status, _ = previs_video._handle_render_request("POST", "http://x/api/render/jobs", b"[]", self.state)
        self.assertEqual(status, 400)
        status, _ = previs_video._handle_render_request("GET", "http://x/api/render/jobs", None, self.state)
        self.assertEqual(status, 404)
        status, _ = previs_video._handle_render_request("GET", "http://x/api/project", None, self.state)
        self.assertEqual(status, 404)
        self._create_job()
        status, _ = previs_video._handle_render_request(
            "POST", "http://x/api/render/jobs/other-job/frames/0", make_png_bytes(), self.state
        )
        self.assertEqual(status, 404)
        status, _ = previs_video._handle_render_request(
            "POST", "http://x/api/render/jobs/previs-export-1/frames/abc", make_png_bytes(), self.state
        )
        self.assertEqual(status, 400)
        status, _ = previs_video._handle_render_request(
            "POST", "http://x/api/render/jobs/previs-export-1/frames/0", b"GIF89a", self.state
        )
        self.assertEqual(status, 400)
        self.assertEqual(self.state["frames_received"], 0)
        status, _ = previs_video._handle_render_request(
            "GET", "http://x/api/render/jobs/previs-export-1/unknown", None, self.state
        )
        self.assertEqual(status, 404)


@unittest.skipUnless(HAS_PIL, "需要 Pillow")
class OverlayTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="previs-overlay-")
        self.dir = Path(self.tmp.name) / "frames"
        self.dir.mkdir()
        self.font = previs_video.find_cjk_font()
        self.meta = {
            "title": "未被选中的标题",
            "chapterTitle": "第1章 未熄的余火",
            "world": {"passerCount": 8},
            "scenes": [
                {
                    "sceneId": "shot-01",
                    "title": "硬面包与铜鹿 · 集市建立镜头",
                    "shotSize": "大远景",
                    "cameraMove": "push_in",
                    "engineCameraMove": "push",
                    "caption": "“咚！”一摞硬如板砖的面包被摔在木板摊上，扬起一阵面粉与灰尘。",
                    "startSec": 0.0,
                    "durationSec": 1.5,
                },
                {
                    "sceneId": "shot-02",
                    "title": "摊前对话",
                    "shotSize": "中景",
                    "cameraMove": "static",
                    "engineCameraMove": "static",
                    "caption": "莉娜盯着黑面包，攥紧了铜鹿。",
                    "startSec": 1.5,
                    "durationSec": 1.5,
                },
            ],
        }

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _write_frames(self, sizes: list[tuple[int, int]] | None = None) -> None:
        sizes = sizes or [(320, 180), (320, 180), (320, 180)]
        for index, (width, height) in enumerate(sizes):
            write_png(self.dir / f"frame-{index:05d}.png", width, height, color=(30, 60, 90))

    def test_build_overlay_layer_draws_header_badge_and_caption(self) -> None:
        if not self.font:
            self.skipTest("本机没有可用中文字体")
        layer = previs_video.build_overlay_layer(
            (640, 360), self.meta["scenes"][0], 0, 2, self.meta, self.font, badge_text="原文世界白模 · 路人 8 人"
        )
        self.assertEqual(layer.size, (640, 360))
        self.assertEqual(layer.mode, "RGBA")
        bbox = layer.getbbox()
        self.assertIsNotNone(bbox)
        alpha = layer.getchannel("A")
        # 左上标题框、右上角标、底部字幕条都应不透明
        self.assertGreater(alpha.getpixel((610, 30)), 40)
        self.assertGreater(alpha.getpixel((30, 30)), 40)
        self.assertGreater(alpha.getpixel((320, 330)), 40)
        self.assertEqual(alpha.getpixel((320, 5)), 0)
        portrait = previs_video.build_overlay_layer(
            (360, 640), self.meta["scenes"][1], 1, 2, self.meta, self.font, badge_text="原文世界白模"
        )
        self.assertEqual(portrait.size, (360, 640))
        self.assertIsNotNone(portrait.getbbox())

    def test_apply_overlays_composites_all_frames_and_switches_scene(self) -> None:
        if not self.font:
            self.skipTest("本机没有可用中文字体")
        self._write_frames()
        before = [(self.dir / f"frame-{i:05d}.png").read_bytes() for i in range(3)]
        seen: list[tuple[int, int]] = []
        result = previs_video.apply_overlays(
            self.dir, self.meta, font_path=self.font, fps=1, progress=lambda done, total: seen.append((done, total))
        )
        self.assertEqual(result, {"overlaid": 3, "skipped": False, "warnings": []})
        self.assertEqual(seen, [(1, 3), (2, 3), (3, 3)])
        for index in range(3):
            with Image.open(self.dir / f"frame-{index:05d}.png") as image:
                self.assertEqual(image.mode, "RGB")
                self.assertEqual(image.size, (320, 180))
        after_bytes = [(self.dir / f"frame-{i:05d}.png").read_bytes() for i in range(3)]
        self.assertTrue(all(a != b for a, b in zip(after_bytes, before)))
        # 0、1 帧处于同一镜头（同样底图 + 同样叠加层），2 帧切到下一镜头
        self.assertEqual(after_bytes[0], after_bytes[1])
        with Image.open(self.dir / "frame-00001.png") as first_image, Image.open(self.dir / "frame-00002.png") as second_image:
            diff = ImageChops.difference(first_image, second_image)
            self.assertIsNotNone(diff.getbbox())

    def test_apply_overlays_badge_text_uses_world_passers(self) -> None:
        if not self.font:
            self.skipTest("本机没有可用中文字体")
        self._write_frames([(320, 180)])
        calls: list[str] = []
        original = previs_video.build_overlay_layer

        def spy(size, scene, index, total, meta, font_path, *, badge_text=""):
            calls.append(badge_text)
            return original(size, scene, index, total, meta, font_path, badge_text=badge_text)

        with mock.patch.object(previs_video, "build_overlay_layer", side_effect=spy):
            previs_video.apply_overlays(self.dir, self.meta, font_path=self.font, fps=1)
        self.assertEqual(calls, ["原文世界白模 · 路人 8 人"])

        self._write_frames([(320, 180)])
        calls.clear()
        no_passers = dict(self.meta)
        no_passers["world"] = {"passerCount": 0, "passersby": []}
        with mock.patch.object(previs_video, "build_overlay_layer", side_effect=spy):
            previs_video.apply_overlays(self.dir, no_passers, font_path=self.font, fps=1)
        self.assertEqual(calls, ["原文世界白模"])

        with_lead = dict(self.meta)
        with_lead["world"] = {"passerCount": 8, "passersby": [], "lead": {"name": "莉娜"}}
        self._write_frames([(320, 180)])
        calls.clear()
        with mock.patch.object(previs_video, "build_overlay_layer", side_effect=spy):
            previs_video.apply_overlays(self.dir, with_lead, font_path=self.font, fps=1)
        self.assertEqual(calls, ["原文世界白模 · 主演 莉娜 · 路人 8 人"])

        only_lead = dict(self.meta)
        only_lead["world"] = {"passerCount": 0, "passersby": [], "lead": {"name": "莉娜"}}
        self._write_frames([(320, 180)])
        calls.clear()
        with mock.patch.object(previs_video, "build_overlay_layer", side_effect=spy):
            previs_video.apply_overlays(self.dir, only_lead, font_path=self.font, fps=1)
        self.assertEqual(calls, ["原文世界白模 · 主演 莉娜"])

        blank_lead = dict(self.meta)
        blank_lead["world"] = {"passerCount": 0, "passersby": [], "lead": {"name": "  "}}
        self._write_frames([(320, 180)])
        calls.clear()
        with mock.patch.object(previs_video, "build_overlay_layer", side_effect=spy):
            previs_video.apply_overlays(self.dir, blank_lead, font_path=self.font, fps=1)
        self.assertEqual(calls, ["原文世界白模"])

    def test_apply_overlays_handles_missing_font_scenes_and_bad_frames(self) -> None:
        self._write_frames()
        original = (self.dir / "frame-00000.png").read_bytes()
        with mock.patch.object(previs_video, "find_cjk_font", return_value=""):
            missing_font = previs_video.apply_overlays(self.dir, self.meta)
        self.assertTrue(missing_font["skipped"])
        self.assertEqual(missing_font["overlaid"], 0)
        self.assertIn("中文字体", missing_font["warnings"][0])
        self.assertEqual((self.dir / "frame-00000.png").read_bytes(), original)

        no_scenes = dict(self.meta)
        no_scenes["scenes"] = []
        result = previs_video.apply_overlays(self.dir, no_scenes, font_path=self.font)
        self.assertTrue(result["skipped"])
        self.assertIn("镜头", result["warnings"][0])
        self.assertEqual(result["overlaid"], 0)

        if not self.font:
            self.skipTest("本机没有可用中文字体")
        (self.dir / "frame-00002.png").write_bytes(b"broken")
        partial = previs_video.apply_overlays(self.dir, self.meta, font_path=self.font, fps=1)
        self.assertEqual(partial["overlaid"], 2)
        self.assertTrue(any("无法读取帧" in item for item in partial["warnings"]))

        empty = Path(self.tmp.name) / "empty"
        empty.mkdir()
        with self.assertRaises(previs_video.PrevisVideoError) as ctx:
            previs_video.apply_overlays(empty, self.meta, font_path=self.font)
        self.assertIn("没有可叠加字幕", str(ctx.exception))

    def test_apply_overlays_requires_pillow(self) -> None:
        self._write_frames()
        with mock.patch.dict(sys.modules, {"PIL": None, "PIL.Image": None}):
            with self.assertRaises(previs_video.PrevisVideoError) as ctx:
                previs_video.apply_overlays(self.dir, self.meta)
        self.assertIn("Pillow", str(ctx.exception))

    def test_fit_text(self) -> None:
        if not self.font:
            self.skipTest("本机没有可用中文字体")
        from PIL import ImageDraw, ImageFont

        image = Image.new("RGB", (400, 100))
        draw = ImageDraw.Draw(image)
        font = ImageFont.truetype(self.font, 20)
        self.assertEqual(previs_video._fit_text(draw, "", font, 100), "")
        self.assertEqual(previs_video._fit_text(draw, "短文本", font, 0), "短文本")
        self.assertEqual(previs_video._fit_text(draw, "短文本", font, 400), "短文本")
        long_text = "非常非常非常非常非常非常非常长的章节标题文字内容"
        fitted = previs_video._fit_text(draw, long_text, font, 120)
        self.assertTrue(fitted.endswith("…"))
        self.assertLess(len(fitted), len(long_text))
        self.assertLessEqual(draw.textlength(fitted, font=font), 120)


class EncodingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="previs-encode-")
        self.root = Path(self.tmp.name)
        self.frames = self.root / "frames"
        write_png(self.frames / "frame-00000.png", 16, 9)
        write_png(self.frames / "frame-00001.png", 16, 9)
        self.out = self.root / "out.mp4"
        self.mp4_bytes = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_command_builders(self) -> None:
        cmd = previs_video.ffmpeg_command("/bin/ffmpeg", self.frames, self.out, 24, start_number=5)
        self.assertEqual(cmd[0], "/bin/ffmpeg")
        self.assertIn("-framerate", cmd)
        self.assertEqual(cmd[cmd.index("-framerate") + 1], "24")
        self.assertEqual(cmd[cmd.index("-start_number") + 1], "5")
        self.assertIn(str(self.frames / "frame-%05d.png"), cmd)
        self.assertIn("libx264", cmd)
        self.assertIn("yuv420p", cmd)
        self.assertEqual(cmd[-1], str(self.out))
        self.assertEqual(previs_video.swift_compile_command("swiftc", "a.swift", "bin"), ["swiftc", "-O", "a.swift", "-o", "bin"])
        self.assertEqual(previs_video.swift_encode_command("bin", self.frames, 24, self.out), ["bin", str(self.frames), "24", str(self.out)])

    def test_is_mp4_file(self) -> None:
        self.out.write_bytes(self.mp4_bytes)
        self.assertTrue(previs_video.is_mp4_file(self.out))
        self.out.write_bytes(b"not a video")
        self.assertFalse(previs_video.is_mp4_file(self.out))
        self.assertFalse(previs_video.is_mp4_file(self.root / "missing.mp4"))

    def test_encode_frames_uses_ffmpeg_when_available(self) -> None:
        calls: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            calls.append(list(cmd))
            Path(cmd[-1]).write_bytes(self.mp4_bytes)
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        which = lambda name: "/usr/local/bin/ffmpeg" if name == "ffmpeg" else None  # noqa: E731
        info = previs_video.encode_frames(self.frames, self.out, 24, run=fake_run, which=which, platform_name="Linux", tmp_dir=self.root)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "/usr/local/bin/ffmpeg")
        self.assertEqual(info["encoder"], "ffmpeg")
        self.assertEqual(info["frames"], 2)
        self.assertEqual((info["width"], info["height"], info["fps"]), (16, 9, 24))
        self.assertEqual(info["outPath"], str(self.out))
        self.assertGreater(info["bytes"], 0)

    def test_encode_frames_falls_back_to_swift_and_caches_binary(self) -> None:
        calls: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            calls.append(list(cmd))
            if "-o" in cmd:
                binary = Path(cmd[cmd.index("-o") + 1])
                binary.write_bytes(b"#!/bin/sh\n")
                stamp = time.time() + 20
                os.utime(binary, (stamp, stamp))
            else:
                Path(cmd[-1]).write_bytes(self.mp4_bytes)
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        which = lambda name: "/usr/bin/swiftc" if name == "swiftc" else None  # noqa: E731
        info = previs_video.encode_frames(
            self.frames, self.out, 24, run=fake_run, which=which, platform_name="Darwin", tmp_dir=self.root / "cache"
        )
        self.assertEqual(info["encoder"], "swift")
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][:2], ["/usr/bin/swiftc", "-O"])
        self.assertTrue(calls[0][2].endswith("tools/previs_encode.swift"))
        binary = self.root / "cache" / "banzhuan-previs-encode"
        self.assertTrue(binary.is_file())
        self.assertEqual(calls[1], [str(binary), str(self.frames), "24", str(self.out)])

        # 第二次二进制比源码新，只执行编码，不再编译
        self.out.unlink()
        calls.clear()
        again = previs_video.encode_frames(
            self.frames, self.out, 24, run=fake_run, which=which, platform_name="Darwin", tmp_dir=self.root / "cache"
        )
        self.assertEqual(again["encoder"], "swift")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], str(binary))

    def test_encode_frames_reports_missing_encoder_and_failures(self) -> None:
        with self.assertRaises(previs_video.PrevisVideoError) as ctx:
            previs_video.encode_frames(self.frames, self.out, 24, which=lambda name: None, platform_name="Linux")
        self.assertIn("未找到 ffmpeg", str(ctx.exception))
        with self.assertRaises(previs_video.PrevisVideoError) as ctx:
            previs_video.encode_frames(self.frames, self.out, 24, which=lambda name: None, platform_name="Darwin")
        self.assertIn("未找到 ffmpeg", str(ctx.exception))

        empty = self.root / "empty"
        empty.mkdir()
        with self.assertRaises(previs_video.PrevisVideoError) as ctx:
            previs_video.encode_frames(empty, self.out, 24, run=lambda cmd, **kw: None, which=lambda n: "ffmpeg")
        self.assertIn("没有可编码", str(ctx.exception))

        def failing(cmd, **kwargs):
            return SimpleNamespace(returncode=2, stdout="out", stderr="bad things")

        with self.assertRaises(previs_video.PrevisVideoError) as ctx:
            previs_video.encode_frames(self.frames, self.out, 24, run=failing, which=lambda n: "ffmpeg", platform_name="Linux")
        self.assertIn("编码命令失败", str(ctx.exception))
        self.assertIn("bad things", str(ctx.exception))

        def raises(cmd, **kwargs):
            raise OSError("cannot exec")

        with self.assertRaises(previs_video.PrevisVideoError) as ctx:
            previs_video.encode_frames(self.frames, self.out, 24, run=raises, which=lambda n: "ffmpeg", platform_name="Linux")
        self.assertIn("执行编码命令失败", str(ctx.exception))

        with self.assertRaises(previs_video.PrevisVideoError) as ctx:
            previs_video.encode_frames(
                self.frames, self.out, 24, run=lambda cmd, **kw: SimpleNamespace(returncode=0, stdout="", stderr=""), which=lambda n: "ffmpeg", platform_name="Linux"
            )
        self.assertIn("没有生成有效文件", str(ctx.exception))

        def writes_garbage(cmd, **kwargs):
            Path(cmd[-1]).write_bytes(b"garbage")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with self.assertRaises(previs_video.PrevisVideoError) as ctx:
            previs_video.encode_frames(self.frames, self.out, 24, run=writes_garbage, which=lambda n: "ffmpeg", platform_name="Linux")
        self.assertIn("不是有效的 MP4", str(ctx.exception))

    def test_encode_frames_swift_compile_not_creating_binary(self) -> None:
        def fake_run(cmd, **kwargs):
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        which = lambda name: "/usr/bin/swiftc" if name == "swiftc" else None  # noqa: E731
        with self.assertRaises(previs_video.PrevisVideoError) as ctx:
            previs_video.encode_frames(
                self.frames, self.out, 24, run=fake_run, which=which, platform_name="Darwin", tmp_dir=self.root / "cache2"
            )
        self.assertIn("编译后未生成", str(ctx.exception))


class CliAndOrchestrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="previs-video-orch-")
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_build_parser_defaults_and_help(self) -> None:
        parser = previs_video.build_parser()
        args = parser.parse_args(["--episode", "ep0001", "--out", "out.mp4"])
        self.assertEqual(args.episode, "ep0001")
        self.assertEqual(args.out, "out.mp4")
        self.assertEqual(args.fps, 24)
        self.assertFalse(args.no_captions)
        self.assertFalse(args.labels)
        self.assertFalse(args.keep_frames)
        self.assertEqual(args.max_seconds, 0.0)
        self.assertEqual(args.workdir, "")
        full = parser.parse_args(
            ["--episode", "ep1", "--out", "x.mp4", "--fps", "24", "--no-captions", "--labels", "--max-seconds", "2.5", "--workdir", "w", "--keep-frames", "--quiet", "--timeout", "30"]
        )
        self.assertTrue(full.no_captions and full.labels and full.keep_frames and full.quiet)
        self.assertEqual((full.max_seconds, full.workdir, full.timeout), (2.5, "w", 30.0))
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                parser.parse_args(["--episode", "ep1"])
        self.assertEqual(ctx.exception.code, 2)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                parser.parse_args(["--help"])
        self.assertEqual(ctx.exception.code, 0)

    def test_cli_progress_throttles(self) -> None:
        state: dict[str, int] = {}
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            previs_video._cli_progress("capture", 0, 120, state)
            previs_video._cli_progress("capture", 1, 120, state)
            previs_video._cli_progress("capture", 5, 120, state)
            previs_video._cli_progress("capture", 10, 120, state)
            previs_video._cli_progress("capture", 15, 120, state)
            previs_video._cli_progress("capture", 120, 120, state)
            previs_video._cli_progress("encode", 0, 1, state)
            previs_video._cli_progress("encode", 1, 1, state)
        lines = err.getvalue().strip().splitlines()
        self.assertEqual(
            lines,
            [
                "[previs-video] 捕获帧 0/120",
                "[previs-video] 捕获帧 10/120",
                "[previs-video] 捕获帧 120/120",
                "[previs-video] 编码 0/1",
                "[previs-video] 编码 1/1",
            ],
        )

    def test_main_success_and_error_paths(self) -> None:
        sample = {
            "ok": True,
            "outPath": "/tmp/x.mp4",
            "width": 1920,
            "height": 1080,
            "fps": 24,
            "frames": 24,
            "durationSec": 1.0,
            "encoder": "swift",
            "warnings": [],
        }
        with mock.patch.object(previs_video, "render_video", return_value=sample) as render:
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = previs_video.main(["--vault", "/v", "--episode", "ep0001", "--out", "/tmp/x.mp4"])
            self.assertEqual(code, 0)
            kwargs = render.call_args.kwargs
            self.assertEqual(render.call_args.args[:3], ("/v", "ep0001", "/tmp/x.mp4"))
            self.assertTrue(kwargs["captions"])
            self.assertFalse(kwargs["labels"])
            self.assertEqual(kwargs["workdir"], None)
            self.assertIn("白模原文视频已导出：/tmp/x.mp4", out.getvalue())
            self.assertIn("1920x1080", out.getvalue())
            self.assertEqual(json.loads(out.getvalue().strip().splitlines()[-1]), sample)
            self.assertEqual(err.getvalue(), "")

            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                code = previs_video.main(["--episode", "ep", "--out", "o.mp4", "--no-captions", "--labels", "--max-seconds", "3", "--workdir", "/w", "--quiet"])
            self.assertEqual(code, 0)
            self.assertFalse(render.call_args.kwargs["captions"])
            self.assertTrue(render.call_args.kwargs["labels"])
            self.assertEqual(render.call_args.kwargs["max_seconds"], 3.0)
            self.assertEqual(render.call_args.kwargs["workdir"], "/w")
            self.assertEqual(out.getvalue().strip(), json.dumps(sample, ensure_ascii=False))

        for exc, code, fragment in (
            (previs_video.PrevisVideoError("坏了"), 1, "导出失败：坏了"),
            (ValueError("参数错"), 1, "导出失败：参数错"),
            (OSError("磁盘满"), 1, "导出失败：磁盘满"),
            (KeyboardInterrupt(), 130, "已取消导出"),
        ):
            err = io.StringIO()
            with mock.patch.object(previs_video, "render_video", side_effect=exc):
                with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                    code_out = previs_video.main(["--episode", "ep", "--out", "o.mp4"])
            self.assertEqual(code_out, code)
            self.assertIn(fragment, err.getvalue())

    def test_load_world_meta_errors(self) -> None:
        empty = self.root / "empty-world"
        empty.mkdir()
        with self.assertRaises(previs_video.PrevisVideoError) as ctx:
            previs_video._load_world_meta(empty)
        self.assertIn("缺失", str(ctx.exception))
        (empty / "meta.json").write_text("{bad", encoding="utf-8")
        (empty / "project.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(previs_video.PrevisVideoError) as ctx:
            previs_video._load_world_meta(empty)
        self.assertIn("读取", str(ctx.exception))
        (empty / "meta.json").write_text("[]", encoding="utf-8")
        with self.assertRaises(previs_video.PrevisVideoError) as ctx:
            previs_video._load_world_meta(empty)
        self.assertIn("格式", str(ctx.exception))

    def _fake_render_env(self, *, shot_durations: list[float] | None = None, open_result: dict | None = None):
        world_dir = self.root / "world"
        write_world_files(world_dir, shot_durations=shot_durations)
        state: dict = {"world_dir": world_dir, "calls": []}

        def fake_capture(stage_url, frames_dir, **kwargs):
            state["calls"].append(("capture", stage_url, frames_dir, kwargs))
            frames = Path(frames_dir)
            count = kwargs.get("expected_frames") or 1
            limit = kwargs.get("max_frames") or 0
            want = min(count, limit) if limit else count
            for index in range(want):
                write_png(frames / f"frame-{index:05d}.png", 16, 9)
            progress = kwargs.get("progress")
            if progress:
                progress(want, count)
            return {
                "frames": want,
                "finished": not bool(limit),
                "limit_reached": bool(limit),
                "job": {},
                "labels": kwargs.get("labels"),
                "max_frames": limit,
                "pageErrors": [],
            }

        def fake_overlay(frames_dir, meta, *, font_path=None, fps=24, progress=None):
            state["calls"].append(("overlay", frames_dir, meta, font_path, fps))
            done = len(previs_video.frame_files(frames_dir))
            if progress:
                progress(done, done)
            return {"overlaid": done, "skipped": not done, "warnings": []}

        def fake_encode(frames_dir, out_file, fps, **kwargs):
            state["calls"].append(("encode", frames_dir, out_file, fps))
            Path(out_file).write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom")
            return {"encoder": "swift", "outPath": str(out_file)}

        service = mock.MagicMock()
        service.world_dir_for.return_value = world_dir
        if open_result is None:
            open_result = {"world": {"stage": {"url": "http://127.0.0.1:4567/"}}}
        service.open_stage.side_effect = open_result if isinstance(open_result, BaseException) else None
        if not isinstance(open_result, BaseException):
            service.open_stage.return_value = open_result
        patchers = [
            mock.patch("darkroom.config.Config", return_value=object()),
            mock.patch("darkroom.store.Library", return_value=object()),
            mock.patch("darkroom.pipeline.EpisodeService", return_value=object()),
            mock.patch("darkroom.previs.PrevisService", return_value=service),
            mock.patch.object(previs_video, "capture_frames", side_effect=fake_capture),
            mock.patch.object(previs_video, "apply_overlays", side_effect=fake_overlay),
            mock.patch.object(previs_video, "encode_frames", side_effect=fake_encode),
        ]
        return state, service, patchers

    def test_render_video_orchestration_with_workdir_preview(self) -> None:
        state, service, patchers = self._fake_render_env()
        work = self.root / "work"
        out = self.root / "out" / "clip.mp4"
        events: list[tuple[str, int, int]] = []
        with contextlib.ExitStack() as stack:
            for patcher in patchers:
                stack.enter_context(patcher)
            result = previs_video.render_video(
                "/vault",
                "ep0001",
                out,
                labels=True,
                max_seconds=0.5,
                workdir=work,
                timeout=12.5,
                progress=lambda phase, done, total: events.append((phase, done, total)),
            )
        service.open_stage.assert_called_once_with("ep0001", force=True, mode="chapter-world")
        service.stop_stage.assert_called_once_with("ep0001", mode="chapter-world")
        capture_call = next(call for call in state["calls"] if call[0] == "capture")
        self.assertEqual(capture_call[1], "http://127.0.0.1:4567/")
        self.assertEqual(Path(capture_call[2]), (work / "frames").resolve())
        capture_kwargs = capture_call[3]
        self.assertEqual(capture_kwargs["fps"], 24)
        self.assertTrue(capture_kwargs["labels"])
        self.assertEqual(capture_kwargs["max_frames"], 12)
        self.assertEqual(capture_kwargs["expected_frames"], 24)
        self.assertEqual(capture_kwargs["timeout"], 12.5)
        overlay_call = next(call for call in state["calls"] if call[0] == "overlay")
        self.assertEqual(overlay_call[3], None)
        self.assertEqual(overlay_call[4], 24)
        encode_call = next(call for call in state["calls"] if call[0] == "encode")
        self.assertEqual(Path(encode_call[2]), out.resolve())
        self.assertEqual(encode_call[3], 24)
        self.assertEqual(result["ok"], True)
        self.assertEqual(result["episodeId"], "ep0001")
        self.assertEqual(result["outPath"], str(out.resolve()))
        self.assertEqual((result["width"], result["height"], result["fps"]), (16, 9, 24))
        self.assertEqual(result["frames"], 12)
        self.assertEqual(result["durationSec"], 0.5)
        self.assertTrue(result["captions"])
        self.assertTrue(result["labels"])
        self.assertEqual(result["encoder"], "swift")
        self.assertEqual(result["sceneCount"], 1)
        self.assertEqual(result["title"], "测试标题")
        self.assertEqual(result["chapterTitle"], "第1章 测试")
        self.assertEqual(result["capture"], {"frames": 12, "finished": False, "limitReached": True})
        self.assertEqual(result["warnings"], [])
        self.assertEqual(result["workDir"], str(work.resolve()))
        self.assertTrue((work / "frames" / "frame-00000.png").is_file())
        self.assertIn(("capture", 12, 24), events)
        self.assertIn(("overlay", 12, 12), events)
        self.assertEqual(events[-1], ("encode", 1, 1))

    def test_render_video_no_captions_full_length_and_stage_url(self) -> None:
        state, service, patchers = self._fake_render_env(shot_durations=[0.5, 0.5])
        out = self.root / "full.mp4"
        with contextlib.ExitStack() as stack:
            for patcher in patchers:
                stack.enter_context(patcher)
            result = previs_video.render_video("/vault", "ep0001", out, captions=False, stage_url="http://127.0.0.1:9999/")
        service.open_stage.assert_not_called()
        service.stop_stage.assert_not_called()
        capture_call = next(call for call in state["calls"] if call[0] == "capture")
        self.assertEqual(capture_call[1], "http://127.0.0.1:9999/")
        self.assertEqual(capture_call[3]["max_frames"], 0)
        self.assertEqual(capture_call[3]["expected_frames"], 24)
        self.assertFalse(any(call[0] == "overlay" for call in state["calls"]))
        self.assertFalse(result["captions"])
        self.assertEqual(result["frames"], 24)
        self.assertEqual(result["durationSec"], 1.0)
        self.assertEqual(result["workDir"], "")
        self.assertFalse(Path(capture_call[2]).exists())  # 临时帧目录已清理

    def test_render_video_keeps_temporary_frames_when_requested(self) -> None:
        state, _, patchers = self._fake_render_env(shot_durations=[0.5])
        with contextlib.ExitStack() as stack:
            for patcher in patchers:
                stack.enter_context(patcher)
            result = previs_video.render_video(
                "/vault", "ep0001", self.root / "k.mp4", keep_frames=True, max_seconds=99.0
            )
        capture_call = next(call for call in state["calls"] if call[0] == "capture")
        self.assertEqual(capture_call[3]["max_frames"], 12)  # 秒数超过成片总长时截到总帧数
        work_dir = Path(result["workDir"])
        self.assertTrue(work_dir.is_dir())
        self.assertTrue((work_dir / "frames").is_dir())
        shutil.rmtree(work_dir, ignore_errors=True)

    def test_render_video_error_paths_cleanup_stage_and_frames(self) -> None:
        with self.assertRaises(previs_video.PrevisVideoError) as ctx:
            previs_video.render_video("/vault", "ep0001", self.root / "x.mp4", fps=12)
        self.assertIn("24fps", str(ctx.exception))
        with self.assertRaises(previs_video.PrevisVideoError) as ctx:
            previs_video.render_video("/vault", " ", self.root / "x.mp4")
        self.assertIn("缺少漫剧编号", str(ctx.exception))

        # 舞台不可用
        state, service, patchers = self._fake_render_env(open_result=previs.PrevisUnavailable("缺少 Node.js"))
        with contextlib.ExitStack() as stack:
            for patcher in patchers:
                stack.enter_context(patcher)
            with self.assertRaises(previs_video.PrevisVideoError) as ctx:
                previs_video.render_video("/vault", "ep0001", self.root / "x.mp4")
        self.assertIn("3D 世界舞台不可用", str(ctx.exception))
        self.assertIn("缺少 Node.js", str(ctx.exception))

        # 舞台没有返回地址
        state, service, patchers = self._fake_render_env(open_result={"world": {"stage": {"url": ""}}})
        with contextlib.ExitStack() as stack:
            for patcher in patchers:
                stack.enter_context(patcher)
            with self.assertRaises(previs_video.PrevisVideoError) as ctx:
                previs_video.render_video("/vault", "ep0001", self.root / "x.mp4")
        self.assertIn("没有返回地址", str(ctx.exception))
        service.stop_stage.assert_called_once_with("ep0001", mode="chapter-world")

        # 工程文件缺失
        state, service, patchers = self._fake_render_env()
        state["world_dir"] = self.root / "nowhere"
        service.world_dir_for.return_value = state["world_dir"]
        with contextlib.ExitStack() as stack:
            for patcher in patchers:
                stack.enter_context(patcher)
            with self.assertRaises(previs_video.PrevisVideoError) as ctx:
                previs_video.render_video("/vault", "ep0001", self.root / "x.mp4")
        self.assertIn("缺失", str(ctx.exception))
        service.stop_stage.assert_called_once_with("ep0001", mode="chapter-world")

        # 没有镜头时长
        state, service, patchers = self._fake_render_env(shot_durations=[])
        with contextlib.ExitStack() as stack:
            for patcher in patchers:
                stack.enter_context(patcher)
            with self.assertRaises(previs_video.PrevisVideoError) as ctx:
                previs_video.render_video("/vault", "ep0001", self.root / "x.mp4")
        self.assertIn("没有可导出的镜头时长", str(ctx.exception))

        # 中途失败：仍停止舞台并清理临时帧目录
        state, service, patchers = self._fake_render_env()
        recorded: list[str] = []

        def boom(stage_url, frames_dir, **kwargs):
            recorded.append(frames_dir)
            raise RuntimeError("浏览器崩溃")

        patchers[-3] = mock.patch.object(previs_video, "capture_frames", side_effect=boom)
        with contextlib.ExitStack() as stack:
            for patcher in patchers:
                stack.enter_context(patcher)
            with self.assertRaises(RuntimeError):
                previs_video.render_video("/vault", "ep0001", self.root / "x.mp4")
        service.stop_stage.assert_called_once_with("ep0001", mode="chapter-world")
        self.assertFalse(Path(recorded[0]).exists())


@unittest.skipUnless(HAS_PIL, "需要 Pillow")
class LivePlaywrightTests(unittest.TestCase):
    def test_capture_frames_removes_stale_frames_before_import(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            write_png(folder / "frame-00000.png")
            with mock.patch.dict(sys.modules, {"playwright": None, "playwright.sync_api": None}):
                with self.assertRaises(previs_video.PrevisVideoError) as ctx:
                    previs_video.capture_frames("http://127.0.0.1:1/", folder, fps=24)
            self.assertIn("Playwright", str(ctx.exception))
            self.assertEqual(list(folder.glob("frame-*.png")), [])

    def test_capture_frames_rejects_non_stage_fps(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(previs_video.PrevisVideoError) as ctx:
                previs_video.capture_frames("http://127.0.0.1:1/", td, fps=30)
            self.assertIn("24fps", str(ctx.exception))


@unittest.skipUnless(
    os.environ.get("BANZHUAN_TEST_BROWSER_EXPORT") == "1",
    "设置 BANZHUAN_TEST_BROWSER_EXPORT=1 才运行真实舞台+浏览器导出",
)
class BrowserExportIntegrationTests(unittest.TestCase):
    def test_real_stage_export_short_clip(self) -> None:
        try:
            import playwright.sync_api  # noqa: F401
        except Exception:
            self.skipTest("未安装 Playwright")
        if not shutil.which("node") and not os.environ.get("BANZHUAN_PREVIS_NODE"):
            self.skipTest("未安装 Node.js 20+")
        if not previs_video.find_browser():
            self.skipTest("没有本机 Chrome/Chromium")
        with tempfile.TemporaryDirectory(prefix="previs-live-export-") as td:
            root = Path(td)
            vault = root / "vault"
            shutil.copytree(GOLDEN_FIXTURE, vault, ignore=shutil.ignore_patterns(".DS_Store"))
            (vault / "episodes").mkdir(parents=True, exist_ok=True)
            (vault / "chapters").mkdir(parents=True, exist_ok=True)
            episode = json.loads(DEMO_FILE.read_text(encoding="utf-8"))
            episode["id"] = "ep0001"
            (vault / "episodes" / "ep0001.json").write_text(json.dumps(episode, ensure_ascii=False), encoding="utf-8")
            (vault / "chapters" / "ep0001.md").write_text(episode["chapter"], encoding="utf-8")
            out = root / "clip.mp4"
            old_env = dict(os.environ)
            os.environ.update(
                {
                    "ARK_API_KEY": "local-test-key-not-real",
                    "DEEPSEEK_API_KEY": "local-test-key-not-real",
                    "BANZHUAN_JOB_WORKER": "0",
                }
            )
            try:
                result = previs_video.render_video(
                    vault, "ep0001", out, max_seconds=0.5, workdir=root / "work", timeout=180
                )
            finally:
                os.environ.clear()
                os.environ.update(old_env)
            self.assertTrue(result["ok"])
            self.assertEqual(result["frames"], 12)
            self.assertAlmostEqual(result["durationSec"], 0.5, places=3)
            self.assertEqual((result["width"], result["height"], result["fps"]), (1920, 1080, 24))
            self.assertIn(result["encoder"], ("swift", "ffmpeg"))
            self.assertEqual(result["sceneCount"], 10)
            self.assertTrue(result["capture"]["limitReached"])
            self.assertTrue(result["captions"])
            self.assertEqual(result["overlay"]["overlaid"], 12)
            self.assertTrue(previs_video.is_mp4_file(out))
            self.assertGreater(out.stat().st_size, 1000)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _wait_until(predicate, timeout: float = 5.0, interval: float = 0.02):
    deadline = time.time() + timeout
    value = False
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    return predicate()


class WorldVideoFrontendMarkupTests(unittest.TestCase):
    def test_08_video_card_contains_world_video_controls_and_api_docs(self) -> None:
        index_html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        film_js = (ROOT / "web" / "assets" / "modules" / "film.js").read_text(encoding="utf-8")
        events_js = (ROOT / "web" / "assets" / "modules" / "events.js").read_text(encoding="utf-8")
        store_js = (ROOT / "web" / "assets" / "modules" / "store.js").read_text(encoding="utf-8")
        styles_css = (ROOT / "web" / "assets" / "styles.css").read_text(encoding="utf-8")
        api_docs = (ROOT / "docs" / "API.md").read_text(encoding="utf-8")
        for marker in (
            "film-world-video",
            "film-world-video-generate",
            "film-world-video-stop",
            "film-world-video-download",
            "film-world-video-progress",
            "film-world-video-bar",
            "film-world-video-progress-label",
            "film-world-video-summary",
            "film-world-video-player",
            "原文世界白模视频",
            "生成白模视频",
            "下载 MP4",
        ):
            self.assertIn(marker, index_html)
        for marker in (
            "FILM_WORLD_VIDEO_PHASES",
            "filmWorldVideoSizeLabel",
            "stopFilmWorldVideoPolling",
            "scheduleFilmWorldVideoPoll",
            "syncFilmWorldVideoState",
            "renderFilmWorldVideo",
            "generateFilmWorldVideo",
            "stopFilmWorldVideo",
            "/previs/world/video",
            "/previs/world/video/stop",
            "film-world-video-player",
            "停止生成",
        ):
            self.assertIn(marker, film_js)
        for marker in (
            "generateFilmWorldVideo",
            "stopFilmWorldVideo",
            "#film-world-video-generate",
            "#film-world-video-stop",
        ):
            self.assertIn(marker, events_js)
        for marker in ("worldVideo:", "worldVideoBusy:", "worldVideoTimer:"):
            self.assertIn(marker, store_js)
        for marker in (
            ".film-world-video",
            ".film-world-video-actions",
            ".film-world-video-summary",
            ".film-world-video-progress",
            ".film-world-video-bar",
            ".film-world-video-stage",
            ".film-world-video-player",
            ".film-world-video-meta",
        ):
            self.assertIn(marker, styles_css)
        self.assertIn("/api/episodes/{id}/previs/world/video", api_docs)
        self.assertIn("/api/episodes/{id}/previs/world/video/stop", api_docs)
        manifest_py = (ROOT / "darkroom" / "routes" / "manifest.py").read_text(encoding="utf-8")
        self.assertIn("/api/episodes/{id}/previs/world/video", manifest_py)
        self.assertIn("/api/episodes/{id}/previs/world/video/stop", manifest_py)


class WorldVideoServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="world-video-svc-")
        self.root = Path(self.tmp.name)
        self.vault = self.root / "vault"
        self.config = SimpleNamespace(vault_dir=self.vault, previs_dir=self.vault / "previs")
        self.service = previs_video.WorldVideoService(self.config)
        self.world_dir = self.service.world_dir("ep0001")

    def tearDown(self) -> None:
        self.service.stop_all()
        self.tmp.cleanup()

    def _wait_status(self, statuses, timeout: float = 5.0) -> dict:
        if isinstance(statuses, str):
            statuses = {statuses}
        result = _wait_until(
            lambda: (
                self.service.state("ep0001")
                if self.service.state("ep0001")["status"] in statuses
                else None
            ),
            timeout,
        )
        self.assertIsNotNone(result, f"状态未进入 {statuses}: {self.service.state('ep0001')}")
        return result

    def test_state_defaults_paths_and_validation(self) -> None:
        state = self.service.state("ep0001")
        self.assertEqual(state["episodeId"], "ep0001")
        self.assertEqual(state["status"], "none")
        self.assertEqual(state["url"], "")
        self.assertEqual(state["progress"], {"phase": "", "done": 0, "total": 0, "percent": 0})
        self.assertEqual(self.service.world_dir("ep0001"), self.vault / "previs" / "ep0001" / "world")
        hashed = self.service.world_dir("../evil")
        self.assertEqual(hashed.parent.parent, self.vault / "previs")
        self.assertTrue(hashed.parent.name.startswith("ep-"))

        with self.assertRaises(ValueError):
            self.service.state("  ")
        with self.assertRaises(ValueError):
            self.service.start("", captions=True)
        for kwargs in (
            {"max_seconds": -1},
            {"max_seconds": float("nan")},
            {"max_seconds": float("inf")},
            {"max_seconds": 601},
            {"timeout": 0},
            {"timeout": -5},
            {"timeout": float("nan")},
        ):
            with self.assertRaises(ValueError) as ctx:
                self.service.start("ep0001", **kwargs)
            self.assertTrue(ctx.exception)
        self.assertEqual(self.service._running, {})
        self.assertEqual(self.service.state("ep0001")["status"], "none")

    def test_start_success_persists_url_and_deduplicates(self) -> None:
        started = threading.Event()
        gate = threading.Event()
        calls: list[tuple] = []

        def fake_render(vault, episode_id, out_path, **kwargs):
            calls.append((vault, episode_id, Path(out_path), kwargs))
            started.set()
            gate.wait(5)
            progress = kwargs["progress"]
            for phase, done, total in (
                ("capture", 1, 2),
                ("capture", 2, 2),
                ("overlay", 1, 1),
                ("encode", 0, 1),
                ("encode", 1, 1),
            ):
                progress(phase, done, total)
            target = Path(out_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 64)
            return {
                "ok": True,
                "outPath": str(target),
                "width": 1920,
                "height": 1080,
                "fps": 24,
                "frames": 24,
                "durationSec": 1.0,
                "captions": True,
                "encoder": "swift",
                "sceneCount": 10,
                "title": "未熄的余火",
                "chapterTitle": "第1章 未熄的余火",
                "warnings": ["测试提示"],
            }

        with mock.patch.object(previs_video, "render_video", side_effect=fake_render):
            first, started_flag = self.service.start(
                "ep0001", captions=True, max_seconds=1.5, timeout=30
            )
            self.assertTrue(started_flag)
            self.assertEqual(first["status"], "running")
            self.assertTrue(first["jobId"].startswith("world-video-"))
            self.assertTrue(first["captions"])
            self.assertEqual(first["maxSeconds"], 1.5)
            self.assertEqual(first["progress"]["percent"], 0)
            self.assertTrue(started.wait(2))
            duplicate, second_started = self.service.start("ep0001")
            self.assertFalse(second_started)
            self.assertEqual(duplicate["jobId"], first["jobId"])
            self.assertEqual(duplicate["status"], "running")
            gate.set()
            done = self._wait_status({"succeeded", "failed", "cancelled"})

        self.assertEqual(done["status"], "succeeded", done)
        self.assertEqual(len(calls), 1)
        vault, episode_id, out_path, kwargs = calls[0]
        self.assertEqual(vault, self.vault)
        self.assertEqual(episode_id, "ep0001")
        self.assertEqual(out_path, self.world_dir / "video.tmp.mp4")
        self.assertTrue(kwargs["captions"])
        self.assertEqual(kwargs["max_seconds"], 1.5)
        self.assertEqual(kwargs["timeout"], 30.0)
        self.assertTrue(callable(kwargs["progress"]))
        self.assertEqual(done["jobId"], first["jobId"])
        self.assertEqual(done["width"], 1920)
        self.assertEqual(done["height"], 1080)
        self.assertEqual(done["fps"], 24)
        self.assertEqual(done["frames"], 24)
        self.assertEqual(done["durationSec"], 1.0)
        self.assertEqual(done["sceneCount"], 10)
        self.assertEqual(done["encoder"], "swift")
        self.assertEqual(done["title"], "未熄的余火")
        self.assertEqual(done["chapterTitle"], "第1章 未熄的余火")
        self.assertEqual(done["warnings"], ["测试提示"])
        self.assertEqual(done["error"], "")
        self.assertFalse(done["cancelling"])
        self.assertTrue(done["startedAt"])
        self.assertTrue(done["finishedAt"])
        self.assertEqual(
            done["progress"], {"phase": "done", "done": 1, "total": 1, "percent": 100}
        )
        mp4 = self.world_dir / "video.mp4"
        self.assertTrue(mp4.is_file())
        self.assertFalse((self.world_dir / "video.tmp.mp4").exists())
        self.assertEqual(done["sizeBytes"], mp4.stat().st_size)
        self.assertTrue(done["url"].startswith("/previs-media/ep0001/video.mp4?v="))
        saved = json.loads((self.world_dir / "video.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["status"], "succeeded")
        self.assertEqual(saved["jobId"], first["jobId"])
        self.assertEqual(saved["url"], done["url"])
        self.assertEqual(saved["sizeBytes"], mp4.stat().st_size)
        fresh = previs_video.WorldVideoService(self.config).state("ep0001")
        self.assertEqual(fresh["status"], "succeeded")
        self.assertEqual(fresh["url"], done["url"])
        self.assertEqual(fresh["sizeBytes"], mp4.stat().st_size)

    def test_progress_is_mapped_persisted_and_errors_are_reported(self) -> None:
        reached = threading.Event()
        release = threading.Event()

        def fake_render(vault, episode_id, out_path, **kwargs):
            progress = kwargs["progress"]
            progress("capture", 12, 24)
            progress("overlay", 24, 24)
            reached.set()
            release.wait(5)
            raise previs_video.PrevisVideoError("舞台不可用")

        with mock.patch.object(previs_video, "render_video", side_effect=fake_render):
            _, started = self.service.start("ep0001")
            self.assertTrue(started)
            self.assertTrue(reached.wait(2))
            live = self.service.state("ep0001")
            self.assertEqual(live["status"], "running")
            self.assertEqual(
                live["progress"], {"phase": "overlay", "done": 24, "total": 24, "percent": 92}
            )
            saved = json.loads((self.world_dir / "video.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["status"], "running")
            self.assertEqual(saved["progress"]["percent"], 92)
            self.assertEqual(saved["progress"]["phase"], "overlay")
            release.set()
            failed = self._wait_status("failed")
        self.assertEqual(failed["error"], "舞台不可用")
        self.assertEqual(failed["url"], "")
        self.assertEqual(failed["sizeBytes"], 0)
        self.assertFalse((self.world_dir / "video.tmp.mp4").exists())
        self.assertFalse((self.world_dir / "video.mp4").exists())

        # 普通异常被包装成可读错误；再次失败不会覆盖已有成片。
        self.world_dir.mkdir(parents=True, exist_ok=True)
        old = self.world_dir / "video.mp4"
        old.write_bytes(b"old-mp4")
        with mock.patch.object(previs_video, "render_video", side_effect=RuntimeError("爆炸")):
            _, started = self.service.start("ep0001")
            self.assertTrue(started)
            failed = self._wait_status("failed")
        self.assertIn("白模视频生成失败", failed["error"])
        self.assertIn("爆炸", failed["error"])
        self.assertEqual(old.read_bytes(), b"old-mp4")
        self.assertEqual(failed["sizeBytes"], len(b"old-mp4"))
        self.assertTrue(failed["url"].startswith("/previs-media/ep0001/video.mp4?v="))
        self.assertFalse((self.world_dir / "video.tmp.mp4").exists())

        def missing_output(vault, episode_id, out_path, **kwargs):
            return {"ok": True, "width": 1920, "height": 1080, "fps": 24}

        with mock.patch.object(previs_video, "render_video", side_effect=missing_output):
            _, started = self.service.start("ep0001")
            self.assertTrue(started)
            failed = self._wait_status("failed")
        self.assertIn("没有生成白模视频文件", failed["error"])
        self.assertEqual(old.read_bytes(), b"old-mp4")

    def test_cancel_cleans_temp_file_and_idle_cancel_is_noop(self) -> None:
        entered = threading.Event()

        def fake_render(vault, episode_id, out_path, **kwargs):
            Path(out_path).write_bytes(b"partial")
            entered.set()
            for index in range(1, 500):
                time.sleep(0.01)
                kwargs["progress"]("capture", index, 500)
            return {"ok": True}

        with mock.patch.object(previs_video, "render_video", side_effect=fake_render):
            first, started = self.service.start("ep0001")
            self.assertTrue(started)
            self.assertTrue(entered.wait(2))
            cancelling = self.service.cancel("ep0001")
            self.assertTrue(cancelling["cancelling"])
            self.assertEqual(cancelling["jobId"], first["jobId"])
            cancelled = self._wait_status({"cancelled", "failed", "succeeded"}, timeout=5)
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertFalse(cancelled["cancelling"])
        self.assertTrue(cancelled["finishedAt"])
        self.assertEqual(cancelled["url"], "")
        self.assertFalse((self.world_dir / "video.mp4").exists())
        self.assertFalse((self.world_dir / "video.tmp.mp4").exists())
        saved = json.loads((self.world_dir / "video.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["status"], "cancelled")
        idle = self.service.cancel("ep0001")
        self.assertEqual(idle["status"], "cancelled")

    def test_stale_running_missing_file_and_corrupt_state_recovery(self) -> None:
        self.world_dir.mkdir(parents=True, exist_ok=True)
        (self.world_dir / "video.json").write_text(
            json.dumps({"status": "running", "jobId": "old-job", "startedAt": "2026-01-01T00:00:00+08:00"}),
            encoding="utf-8",
        )
        recovered = self.service.state("ep0001")
        self.assertEqual(recovered["status"], "failed")
        self.assertEqual(recovered["jobId"], "old-job")
        self.assertIn("中断", recovered["error"])
        self.assertTrue(recovered["finishedAt"])
        saved = json.loads((self.world_dir / "video.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["status"], "failed")
        self.assertIn("中断", saved["error"])

        (self.world_dir / "video.json").write_text(
            json.dumps({"status": "succeeded", "title": "旧片", "sizeBytes": 123}),
            encoding="utf-8",
        )
        missing = self.service.state("ep0001")
        self.assertEqual(missing["status"], "failed")
        self.assertIn("丢失", missing["error"])
        self.assertEqual(missing["url"], "")
        self.assertEqual(missing["sizeBytes"], 0)

        (self.world_dir / "video.json").write_text("{broken", encoding="utf-8")
        corrupt = self.service.state("ep0001")
        self.assertEqual(corrupt["status"], "none")
        self.assertEqual(corrupt["url"], "")

        (self.world_dir / "video.json").unlink()
        (self.world_dir / "video.mp4").write_bytes(b"manual-mp4")
        adopted = self.service.state("ep0001")
        self.assertEqual(adopted["status"], "succeeded")
        self.assertEqual(adopted["sizeBytes"], len(b"manual-mp4"))
        self.assertIn("/previs-media/ep0001/video.mp4?v=", adopted["url"])
        saved = json.loads((self.world_dir / "video.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["status"], "succeeded")

    def test_stop_all_cancels_running_worker(self) -> None:
        entered = threading.Event()

        def fake_render(vault, episode_id, out_path, **kwargs):
            entered.set()
            for index in range(1, 800):
                time.sleep(0.01)
                kwargs["progress"]("capture", index, 800)
            return {"ok": True}

        with mock.patch.object(previs_video, "render_video", side_effect=fake_render):
            _, started = self.service.start("ep0001")
            self.assertTrue(started)
            self.assertTrue(entered.wait(2))
            self.service.stop_all()
            final = _wait_until(
                lambda: (
                    self.service.state("ep0001")
                    if self.service.state("ep0001")["status"] == "cancelled"
                    else None
                ),
                3,
            )
            self.assertIsNotNone(final, self.service.state("ep0001"))
            self.assertEqual(self.service._running, {})


class _FakeEpisodeStore:
    def __init__(self, episode: dict) -> None:
        self.episode = episode

    def get(self, episode_id: str) -> dict:
        if episode_id != self.episode.get("id"):
            raise KeyError("漫剧项目不存在")
        return self.episode


class _FakePrevisState:
    def __init__(self, available: bool) -> None:
        self.available = available

    def state(self, episode_id: str) -> dict:
        if episode_id != "ep0001":
            raise KeyError("漫剧项目不存在")
        return {"world": {"available": self.available}}


class _FakeRouteHandler:
    def __init__(self, app, body: dict | None = None) -> None:
        self.app = app
        self.body = body or {}
        self.responses: list[tuple[int, dict]] = []

    def _json(self, data, status: int = 200) -> None:
        self.responses.append((status, data))

    def _read_json(self) -> dict:
        return dict(self.body)


class WorldVideoRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="world-video-route-")
        self.root = Path(self.tmp.name)
        self.vault = self.root / "vault"
        config = SimpleNamespace(vault_dir=self.vault, previs_dir=self.vault / "previs")
        self.service = previs_video.WorldVideoService(config)
        self.episode = {"id": "ep0001", "title": "测试"}
        self.app = SimpleNamespace(
            episodes=_FakeEpisodeStore(self.episode),
            previs=_FakePrevisState(True),
            world_video=self.service,
        )

    def tearDown(self) -> None:
        self.service.stop_all()
        self.tmp.cleanup()

    def _call(self, method: str, segments: list[str], body: dict | None = None):
        handler = _FakeRouteHandler(self.app, body)
        handled = drama.handle(handler, method, list(segments), {})
        self.assertTrue(handled)
        self.assertEqual(len(handler.responses), 1)
        return handler.responses[0]

    def test_get_start_duplicate_and_stop_routes(self) -> None:
        status, data = self._call("GET", ["episodes", "ep0001", "previs", "world", "video"])
        self.assertEqual(status, 200)
        self.assertEqual(data["video"]["status"], "none")

        with self.assertRaises(KeyError):
            self._call("GET", ["episodes", "nope", "previs", "world", "video"])
        with self.assertRaises(KeyError):
            self._call("POST", ["episodes", "nope", "previs", "world", "video"], {})
        with self.assertRaises(KeyError):
            self._call("POST", ["episodes", "nope", "previs", "world", "video", "stop"], {})

        self.app.previs = _FakePrevisState(False)
        with self.assertRaises(ValueError) as ctx:
            self._call("POST", ["episodes", "ep0001", "previs", "world", "video"], {})
        self.assertIn("章节原文", str(ctx.exception))
        self.assertEqual(self.service.state("ep0001")["status"], "none")
        self.app.previs = _FakePrevisState(True)

        for body in ({"maxSeconds": "abc"}, {"maxSeconds": -1}, {"maxSeconds": 700}, {"timeout": 0}):
            with self.assertRaises(ValueError):
                self._call("POST", ["episodes", "ep0001", "previs", "world", "video"], body)
        self.assertEqual(self.service._running, {})

        gate = threading.Event()

        def fake_render(vault, episode_id, out_path, **kwargs):
            kwargs["progress"]("capture", 1, 2)
            gate.wait(5)
            Path(out_path).write_bytes(b"mp4-bytes")
            return {"ok": True, "width": 1920, "height": 1080, "fps": 24, "durationSec": 1.0, "frames": 24, "sceneCount": 10, "title": "测试集"}

        with mock.patch.object(previs_video, "render_video", side_effect=fake_render):
            status, data = self._call(
                "POST",
                ["episodes", "ep0001", "previs", "world", "video"],
                {"captions": False, "maxSeconds": 2, "timeout": 15},
            )
            self.assertEqual(status, 202)
            self.assertTrue(data["started"])
            first = data["video"]
            self.assertEqual(first["status"], "running")
            self.assertFalse(first["captions"])
            self.assertEqual(first["maxSeconds"], 2.0)
            job_id = first["jobId"]

            status, again = self._call(
                "POST", ["episodes", "ep0001", "previs", "world", "video"], {}
            )
            self.assertEqual(status, 200)
            self.assertFalse(again["started"])
            self.assertEqual(again["video"]["jobId"], job_id)

            status, listed = self._call(
                "GET", ["episodes", "ep0001", "previs", "world", "video"]
            )
            self.assertEqual(status, 200)
            self.assertEqual(listed["video"]["status"], "running")
            self.assertEqual(listed["video"]["jobId"], job_id)

            status, stopped = self._call(
                "POST", ["episodes", "ep0001", "previs", "world", "video", "stop"], {}
            )
            self.assertEqual(status, 200)
            self.assertTrue(stopped["video"]["cancelling"])
            gate.set()
            final = _wait_until(
                lambda: (
                    self.service.state("ep0001")
                    if self.service.state("ep0001")["status"] == "cancelled"
                    else None
                ),
                3,
            )
            self.assertIsNotNone(final, self.service.state("ep0001"))

            status, idle = self._call(
                "POST", ["episodes", "ep0001", "previs", "world", "video", "stop"], {}
            )
            self.assertEqual(status, 200)
            self.assertEqual(idle["video"]["status"], "cancelled")


class WorldVideoApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix="world-video-api-")
        cls.vault = Path(cls.tmp.name) / "vault"
        shutil.copytree(GOLDEN_FIXTURE, cls.vault, ignore=shutil.ignore_patterns(".DS_Store"))
        (cls.vault / "episodes").mkdir(parents=True, exist_ok=True)
        (cls.vault / "chapters").mkdir(parents=True, exist_ok=True)
        episode = json.loads(DEMO_FILE.read_text(encoding="utf-8"))
        episode["id"] = "ep0001"
        (cls.vault / "episodes" / "ep0001.json").write_text(
            json.dumps(episode, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (cls.vault / "chapters" / "ep0001.md").write_text(episode["chapter"], encoding="utf-8")
        cls.world_dir = cls.vault / "previs" / "ep0001" / "world"
        cls.port = _free_port()
        env = os.environ.copy()
        env.update(
            {
                "ARK_API_KEY": "local-test-key-not-real",
                "DEEPSEEK_API_KEY": "local-test-key-not-real",
                "BANZHUAN_JOB_WORKER": "0",
                "BANZHUAN_VAULT": str(cls.vault),
            }
        )
        cls.proc = subprocess.Popen(
            [sys.executable, "server.py", "--no-browser", "--no-seed", "--port", str(cls.port)],
            cwd=ROOT,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
        )
        cls.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        cls.base = f"http://127.0.0.1:{cls.port}"
        deadline = time.time() + 15
        while time.time() < deadline:
            if cls.proc.poll() is not None:
                raise RuntimeError("测试服务提前退出")
            try:
                with cls.opener.open(cls.base + "/api/health", timeout=1) as response:
                    if response.status == 200:
                        break
            except Exception:
                time.sleep(0.1)
        else:
            cls.tearDownClass()
            raise RuntimeError("测试服务启动超时")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
            cls.proc.wait(timeout=3)
        cls.tmp.cleanup()

    @classmethod
    def request(cls, method: str, path: str, body: dict | None = None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            cls.base + path,
            data=data,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        try:
            with cls.opener.open(req, timeout=30) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_01_state_validation_and_missing_media(self) -> None:
        status, data = self.request("GET", "/api/episodes/ep0001/previs/world/video")
        self.assertEqual(status, 200)
        self.assertEqual(data["video"]["status"], "none")
        self.assertEqual(data["video"]["url"], "")
        self.assertEqual(data["video"]["progress"]["percent"], 0)

        status, data = self.request("GET", "/api/episodes/no-such/previs/world/video")
        self.assertEqual(status, 404)
        status, data = self.request(
            "POST", "/api/episodes/no-such/previs/world/video", {}
        )
        self.assertEqual(status, 404)
        status, data = self.request(
            "POST", "/api/episodes/no-such/previs/world/video/stop", {}
        )
        self.assertEqual(status, 404)

        for body, fragment in (
            ({"maxSeconds": -1}, "maxSeconds"),
            ({"maxSeconds": 9999}, "maxSeconds"),
            ({"maxSeconds": "abc"}, "maxSeconds"),
            ({"timeout": 0}, "timeout"),
        ):
            status, data = self.request(
                "POST", "/api/episodes/ep0001/previs/world/video", body
            )
            self.assertEqual(status, 400, data)
            self.assertIn(fragment, data["error"])
        status, data = self.request("GET", "/api/episodes/ep0001/previs/world/video")
        self.assertEqual(data["video"]["status"], "none")

        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.opener.open(self.base + "/previs-media/ep0001/video.mp4", timeout=5)
        self.assertEqual(ctx.exception.code, 404)
        ctx.exception.close()

        status, data = self.request("POST", "/previs-media/ep0001/video.mp4", {})
        self.assertEqual(status, 405)

    def test_02_persisted_video_serves_with_range_and_blocks_traversal(self) -> None:
        self.world_dir.mkdir(parents=True, exist_ok=True)
        mp4 = self.world_dir / "video.mp4"
        payload = b"\x00\x00\x00\x18ftypmp42" + bytes(range(64))
        mp4.write_bytes(payload)
        (self.world_dir / "video.json").write_text(
            json.dumps(
                {
                    "episodeId": "ep0001",
                    "status": "succeeded",
                    "title": "未熄的余火·集市日",
                    "width": 1920,
                    "height": 1080,
                    "fps": 24,
                    "durationSec": 60.0,
                    "frames": 1440,
                    "sceneCount": 10,
                    "encoder": "swift",
                    "sizeBytes": len(payload),
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        status, data = self.request("GET", "/api/episodes/ep0001/previs/world/video")
        self.assertEqual(status, 200)
        video = data["video"]
        self.assertEqual(video["status"], "succeeded")
        self.assertEqual(video["sizeBytes"], len(payload))
        self.assertEqual(video["title"], "未熄的余火·集市日")
        self.assertTrue(video["url"].startswith("/previs-media/ep0001/video.mp4?v="))

        with self.opener.open(self.base + video["url"], timeout=5) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers.get("Content-Type"), "video/mp4")
            self.assertEqual(response.headers.get("Accept-Ranges"), "bytes")
            self.assertEqual(response.read(), payload)

        req = urllib.request.Request(
            self.base + video["url"], headers={"Range": "bytes=0-3"}
        )
        with self.opener.open(req, timeout=5) as response:
            self.assertEqual(response.status, 206)
            self.assertEqual(response.headers.get("Content-Range"), f"bytes 0-3/{len(payload)}")
            self.assertEqual(response.read(), payload[:4])

        req = urllib.request.Request(self.base + video["url"], method="HEAD")
        with self.opener.open(req, timeout=5) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers.get("Content-Length"), str(len(payload)))
            self.assertEqual(response.read(), b"")

        for bad in (
            "/previs-media/ep0001/other.mp4",
            "/previs-media/ep0001/video.json",
            "/previs-media/ep0001/world/video.mp4",
            "/previs-media/..%2Fep0001%2Fworld/video.mp4",
            "/previs-media/%2e%2e/video.mp4",
            "/previs-media/ep0001/video.mp4/extra",
        ):
            with self.assertRaises(urllib.error.HTTPError, msg=bad) as ctx:
                self.opener.open(self.base + bad, timeout=5)
            self.assertEqual(ctx.exception.code, 404, bad)
            ctx.exception.close()

        mp4.unlink()
        status, data = self.request("GET", "/api/episodes/ep0001/previs/world/video")
        self.assertEqual(status, 200)
        self.assertEqual(data["video"]["status"], "failed")
        self.assertIn("丢失", data["video"]["error"])
        self.assertEqual(data["video"]["url"], "")


if __name__ == "__main__":
    unittest.main()

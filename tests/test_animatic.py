# -*- coding: utf-8 -*-
"""零成本 Animatic 预演：分镜卡、整集预览、HTML 回退与 CLI。"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from darkroom import animatic
from darkroom.config import Config
from darkroom.pipeline import EpisodeService
from darkroom.store import Library

ROOT = Path(__file__).resolve().parent.parent
GOLDEN_FIXTURE = ROOT / "tests" / "golden" / "fixture"
REAL_FFMPEG = animatic._resolve_ffmpeg(None)


class AnimaticGoldenFixtureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-animatic-")
        self.vault = Path(self.tmp.name) / "vault"
        shutil.copytree(
            GOLDEN_FIXTURE,
            self.vault,
            ignore=shutil.ignore_patterns(".DS_Store"),
        )
        self.config = Config(self.vault)
        self.library = Library(self.config)
        self.service = EpisodeService(self.config, self.library)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_html_fallback_with_golden_fixture(self) -> None:
        ledger = self.vault / "costs" / "ledger.jsonl"
        ledger_before = ledger.read_bytes()
        result = self.service.animatic("ep-golden", use_ffmpeg=False)
        self.assertEqual(ledger.read_bytes(), ledger_before)

        out = Path(result["outputDir"])
        self.assertEqual(result["episodeId"], "ep-golden")
        self.assertEqual(result["title"], "黄金集：雨夜面包店")
        self.assertEqual(result["cardCount"], 2)
        self.assertEqual(result["totalSeconds"], 3.5)
        preview = result["preview"]
        self.assertEqual(preview["mode"], "html")
        self.assertEqual(preview["video"], "")
        self.assertEqual(preview["html"], "preview.html")
        self.assertIn("HTML 幻灯片回退", preview["fallbackReason"])
        self.assertTrue((out / "preview.html").is_file())
        self.assertFalse((out / "preview.mp4").exists())
        self.assertTrue((out / "animatic.json").is_file())

        first, second = result["cards"]
        self.assertEqual(first["id"], "s1")
        self.assertEqual(first["duration"], 1.5)
        self.assertEqual(first["start"], 0.0)
        self.assertEqual(first["end"], 1.5)
        self.assertEqual(first["plannedSeconds"], 5.0)
        self.assertEqual(first["useWindow"], {"start": 1.0, "end": 2.5})
        self.assertIn("剪窗 1.00→2.50", first["timingLabel"])
        self.assertEqual(first["shotSize"], "中景")
        self.assertEqual(first["camera"], "缓慢推近")
        self.assertEqual(first["cast"], ["织雪"])
        self.assertEqual(first["location"], "面包店")
        self.assertEqual(first["action"], "推门抬头")
        self.assertEqual(
            first["dialogue"],
            [{"speaker": "", "line": "还有面包吗？", "delivery": ""}],
        )
        self.assertEqual(first["previewSource"], "首帧")
        self.assertEqual(first["previewImageId"], "i0002")
        self.assertEqual(first["segments"], [])
        self.assertEqual(first["card"], "cards/01-s1.png")

        self.assertEqual(second["id"], "s2")
        self.assertEqual(second["duration"], 2.0)
        self.assertEqual(second["start"], 1.5)
        self.assertEqual(second["end"], 3.5)
        self.assertIsNone(second["useWindow"])
        self.assertIn("一镜多段 ×2", second["timingLabel"])
        self.assertEqual(len(second["segments"]), 2)
        self.assertEqual([item["cutSeconds"] for item in second["segments"]], [1.0, 1.0])
        self.assertEqual(second["cast"], ["织雪"])
        self.assertEqual(second["location"], "面包店")
        self.assertEqual(second["card"], "cards/02-s2.png")

        for card in result["cards"]:
            path = out / card["card"]
            self.assertTrue(path.is_file(), path)
            with Image.open(path) as image:
                self.assertEqual(image.size, (animatic.CARD_WIDTH, animatic.CARD_HEIGHT))
                self.assertEqual(image.mode, "RGB")

        html_text = (out / "preview.html").read_text(encoding="utf-8")
        self.assertIn('<img src="cards/01-s1.png"', html_text)
        self.assertIn('<img src="cards/02-s2.png"', html_text)
        self.assertIn('data-duration="1.5"', html_text)
        self.assertIn('data-duration="2"', html_text)
        self.assertIn("requestAnimationFrame", html_text)
        self.assertNotIn("http://", html_text)
        self.assertNotIn("https://", html_text)

        disk_manifest = json.loads((out / "animatic.json").read_text(encoding="utf-8"))
        self.assertNotIn("outputDir", disk_manifest)
        self.assertEqual(
            disk_manifest,
            {key: value for key, value in result.items() if key != "outputDir"},
        )

    def test_manifest_and_cards_are_deterministic(self) -> None:
        first = self.service.animatic(
            "ep-golden", out_dir=Path(self.tmp.name) / "out-a", use_ffmpeg=False
        )
        second = self.service.animatic(
            "ep-golden", out_dir=Path(self.tmp.name) / "out-b", use_ffmpeg=False
        )
        out_a, out_b = Path(first["outputDir"]), Path(second["outputDir"])
        for relative in (
            "animatic.json",
            "preview.html",
            "cards/01-s1.png",
            "cards/02-s2.png",
        ):
            self.assertEqual(
                (out_a / relative).read_bytes(),
                (out_b / relative).read_bytes(),
                relative,
            )

    def test_ffmpeg_missing_falls_back_to_html(self) -> None:
        with mock.patch("darkroom.animatic._resolve_ffmpeg", return_value=None):
            result = self.service.animatic("ep-golden", use_ffmpeg=True)
        out = Path(result["outputDir"])
        self.assertEqual(result["preview"]["mode"], "html")
        self.assertEqual(result["preview"]["video"], "")
        self.assertIn("未找到 ffmpeg", result["preview"]["fallbackReason"])
        self.assertTrue((out / "preview.html").is_file())
        self.assertFalse((out / "preview.mp4").exists())
        self.assertIn(result["preview"]["fallbackReason"], result["warnings"])

    def test_ffmpeg_command_builds_2_5d_video(self) -> None:
        captured: dict[str, object] = {}

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            video_path = Path(cmd[-1])
            video_path.write_bytes(b"fake-mp4")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch("darkroom.animatic._resolve_ffmpeg", return_value="/fake/ffmpeg"), mock.patch(
            "darkroom.animatic.subprocess.run", side_effect=fake_run
        ):
            result = self.service.animatic("ep-golden", use_ffmpeg=True)

        out = Path(result["outputDir"])
        self.assertEqual(result["preview"]["mode"], "video")
        self.assertEqual(result["preview"]["video"], "preview.mp4")
        self.assertEqual(result["preview"]["fallbackReason"], "")
        self.assertEqual(result["warnings"], [])
        self.assertTrue((out / "preview.mp4").is_file())
        self.assertTrue((out / "preview.html").is_file())
        self.assertFalse((out / ".cards.ffconcat").exists())

        cmd = captured["cmd"]
        self.assertEqual(cmd[0], "/fake/ffmpeg")
        self.assertNotIn("concat", [str(part) for part in cmd if part == "concat"])
        self.assertNotIn("-f", cmd)
        self.assertNotIn("-vf", cmd)
        self.assertEqual(cmd.count("-loop"), 2)
        inputs = [cmd[index + 1] for index, part in enumerate(cmd) if part == "-i"]
        self.assertEqual(len(inputs), 2)
        self.assertTrue(str(inputs[0]).endswith("01-s1.png"))
        self.assertTrue(str(inputs[1]).endswith("02-s2.png"))

        graph = cmd[cmd.index("-filter_complex") + 1]
        self.assertIn("[0:v]scale=2560:1440,zoompan=", graph)
        self.assertIn("z='1+0.08*on/36'", graph)
        self.assertIn("s=1280x720:fps=24", graph)
        self.assertIn("[1:v]scale=2560:1440,zoompan=", graph)
        self.assertIn("setsar=1,format=yuv420p", graph)
        self.assertIn("[v0][v1]concat=n=2:v=1:a=0[vout]", graph)
        self.assertEqual(cmd[cmd.index("-map") + 1], "[vout]")
        self.assertEqual(cmd[cmd.index("-c:v") + 1], "libx264")
        self.assertEqual(cmd[cmd.index("-pix_fmt") + 1], "yuv420p")
        self.assertEqual(cmd[cmd.index("-t") + 1], "1.500")
        self.assertEqual(cmd[-1], str(out / "preview.mp4"))
        self.assertNotIn("-c:a", cmd)

    def test_ffmpeg_failure_falls_back_and_cleans_stale_video(self) -> None:
        out_dir = Path(self.tmp.name) / "out-fail"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "preview.mp4").write_bytes(b"stale")

        def fake_run(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 1, "", "boom\n")

        with mock.patch("darkroom.animatic._resolve_ffmpeg", return_value="/fake/ffmpeg"), mock.patch(
            "darkroom.animatic.subprocess.run", side_effect=fake_run
        ):
            result = self.service.animatic(
                "ep-golden", out_dir=out_dir, use_ffmpeg=True
            )
        self.assertEqual(result["preview"]["mode"], "html")
        self.assertEqual(result["preview"]["video"], "")
        self.assertIn("ffmpeg 生成失败", result["preview"]["fallbackReason"])
        self.assertIn("boom", result["preview"]["fallbackReason"])
        self.assertTrue((out_dir / "preview.html").is_file())
        self.assertFalse((out_dir / "preview.mp4").exists())
        self.assertFalse((out_dir / ".cards.ffconcat").exists())

    @unittest.skipUnless(REAL_FFMPEG, "ffmpeg 未安装，跳过真实视频预览测试")
    def test_real_ffmpeg_video_preview(self) -> None:
        result = self.service.animatic(
            "ep-golden", ffmpeg=REAL_FFMPEG, use_ffmpeg=True
        )
        out = Path(result["outputDir"])
        video = out / "preview.mp4"
        self.assertEqual(result["preview"]["mode"], "video")
        self.assertEqual(result["preview"]["fallbackReason"], "")
        self.assertTrue(video.is_file())
        self.assertGreater(video.stat().st_size, 1000)
        self.assertTrue((out / "preview.html").is_file())

    def test_cli_json_human_and_missing_episode(self) -> None:
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = animatic.main(
                [
                    "--vault",
                    str(self.vault),
                    "--episode",
                    "ep-golden",
                    "--no-video",
                    "--json",
                ]
            )
        self.assertEqual(code, 0)
        data = json.loads(stdout.getvalue())
        self.assertEqual(data["cardCount"], 2)
        self.assertEqual(data["totalSeconds"], 3.5)
        self.assertEqual(data["preview"]["mode"], "html")
        self.assertTrue(Path(data["outputDir"]).name == "ep-golden")
        self.assertTrue((Path(data["outputDir"]) / "animatic.json").is_file())

        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = animatic.main(
                ["--vault", str(self.vault), "--episode", "ep-golden", "--no-video"]
            )
        self.assertEqual(code, 0)
        text = stdout.getvalue()
        self.assertIn("Animatic 预演", text)
        self.assertIn("2 镜", text)
        self.assertIn("全片 3.50s", text)
        self.assertIn("HTML 回退", text)
        self.assertIn("零付费 API 调用", text)

        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = animatic.main(
                ["--vault", str(self.vault), "--episode", "missing", "--no-video"]
            )
        self.assertEqual(code, 2)
        self.assertIn("漫剧项目不存在", stderr.getvalue())

        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = animatic.main(
                ["--vault", str(self.vault), "--episode", "missing", "--json"]
            )
        self.assertEqual(code, 2)
        self.assertIn("漫剧项目不存在", json.loads(stdout.getvalue())["error"])

    def test_tools_cli_wrapper(self) -> None:
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tools" / "animatic.py"),
                "--vault",
                str(self.vault),
                "--episode",
                "ep-golden",
                "--no-video",
                "--json",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=ROOT,
            env=env,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["cardCount"], 2)
        self.assertTrue((Path(data["outputDir"]) / "preview.html").is_file())


class AnimaticMetadataTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-animatic-meta-")
        self.config = Config(Path(self.tmp.name) / "vault")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_placeholder_cards_and_metadata_normalization(self) -> None:
        episode = {
            "id": "ep-meta",
            "title": '<雨夜 & "面包店">',
            "locations": [{"id": "SCN-1", "name": "面包店"}],
            "scenes": [
                {"id": "h1", "title": "隐藏镜头", "selected": False, "duration": 5},
                {"id": "t1", "title": "回收站镜头", "trashed": True, "duration": 5},
                {
                    "id": "s1",
                    "title": "雨夜店门",
                    "duration": 4,
                    "sceneAssetId": "SCN-1",
                    "castRefs": [{"name": "织雪"}, {"name": "店主"}],
                    "characters": ["织雪", "旁白"],
                    "shotSize": "近景",
                    "camera": "固定机位，缓慢横移",
                    "staging": {
                        "angle": "three_quarter",
                        "distance": 1.5,
                        "separation": 1.2,
                        "between": "柜台",
                    },
                    "transition": "硬切",
                    "sound": "雨声",
                    "action": "推门",
                    "visualDetail": "暖灯映在玻璃上",
                    "readableText": ["营业中"],
                    "dialogue": [
                        {"speaker": "织雪", "line": "还有面包吗？", "delivery": "轻声"},
                        "画外：风铃响",
                    ],
                    "useWindow": [0.5, 1.5],
                },
                {
                    "id": "s2",
                    "title": "空镜",
                    "duration": 6,
                    "shotSize": "远景",
                    "dialogue": [],
                },
            ],
        }
        result = animatic.generate_animatic(
            self.config,
            episode,
            library=Library(self.config),
            out_dir=Path(self.tmp.name) / "out",
            use_ffmpeg=False,
        )
        self.assertEqual(result["title"], '<雨夜 & "面包店">')
        self.assertEqual(result["cardCount"], 2)
        self.assertEqual(result["totalSeconds"], 7.0)
        first, second = result["cards"]
        self.assertEqual([first["id"], second["id"]], ["s1", "s2"])
        self.assertEqual(first["duration"], 1.0)
        self.assertEqual(first["plannedSeconds"], 4.0)
        self.assertEqual(first["useWindow"], {"start": 0.5, "end": 1.5})
        self.assertIn("剪窗 0.50→1.50", first["timingLabel"])
        self.assertEqual(first["cast"], ["织雪", "店主", "旁白"])
        self.assertEqual(first["location"], "面包店")
        self.assertEqual(first["staging"], "四分之三侧 · 距离 1.5 · 间距 1.2 · 隔 柜台")
        self.assertEqual(first["transition"], "硬切")
        self.assertEqual(first["sound"], "雨声")
        self.assertEqual(first["readableText"], ["营业中"])
        self.assertEqual(
            first["dialogue"],
            [
                {"speaker": "织雪", "line": "还有面包吗？", "delivery": "轻声"},
                {"speaker": "", "line": "画外：风铃响", "delivery": ""},
            ],
        )
        self.assertEqual(first["previewSource"], "")
        self.assertEqual(first["previewImageId"], "")
        self.assertEqual(second["duration"], 6.0)
        self.assertIn("计划", second["timingLabel"])
        self.assertTrue(
            any("所有镜头都没有可用的首帧/关键帧图片" in item for item in result["warnings"])
        )
        self.assertTrue(any("镜头 s2 没有动作/画面描述" in item for item in result["warnings"]))

        out = Path(result["outputDir"])
        for card in result["cards"]:
            with Image.open(out / card["card"]) as image:
                self.assertEqual(image.size, (animatic.CARD_WIDTH, animatic.CARD_HEIGHT))
        html_text = (out / "preview.html").read_text(encoding="utf-8")
        self.assertIn("&lt;雨夜 &amp; &quot;面包店&quot;&gt;", html_text)
        self.assertNotIn('<雨夜 & "面包店">', html_text)
        self.assertNotIn("s1", [item["id"] for item in result["cards"] if item["id"] in {"h1", "t1"}])

    def test_empty_episode_produces_html_without_video(self) -> None:
        result = animatic.generate_animatic(
            self.config,
            {"id": "ep-empty", "title": "空集", "scenes": []},
            library=Library(self.config),
            out_dir=Path(self.tmp.name) / "empty",
            use_ffmpeg=False,
        )
        self.assertEqual(result["cardCount"], 0)
        self.assertEqual(result["totalSeconds"], 0.0)
        self.assertEqual(result["preview"]["mode"], "html")
        self.assertTrue((Path(result["outputDir"]) / "preview.html").is_file())
        self.assertIn("没有可预演的分镜", result["preview"]["fallbackReason"])


if __name__ == "__main__":
    unittest.main()

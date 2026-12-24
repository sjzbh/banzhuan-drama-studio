# -*- coding: utf-8 -*-
"""Animatic 2.0：时间线手调、音轨、评论审看、NLE 导出与 HTTP 路由。"""

from __future__ import annotations

import array
import csv
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import wave
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

import requests

from darkroom import animatic
from darkroom.config import Config
from darkroom.pipeline import EpisodeService
from darkroom.store import Library

ROOT = Path(__file__).resolve().parent.parent
GOLDEN_FIXTURE = ROOT / "tests" / "golden" / "fixture"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def write_tone_wav(path: Path, seconds: float = 0.6, rate: int = 24000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = int(round(seconds * rate))
    samples = array.array("h", [1200] * frames)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(samples.tobytes())


class Animatic2ServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-animatic2-")
        self.vault = Path(self.tmp.name) / "vault"
        shutil.copytree(GOLDEN_FIXTURE, self.vault, ignore=shutil.ignore_patterns(".DS_Store"))
        self.config = Config(self.vault)
        self.library = Library(self.config)
        self.service = EpisodeService(self.config, self.library)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_motion_and_transition_inference(self) -> None:
        self.assertEqual(animatic.motion_from_camera("缓慢推近"), "push_in")
        self.assertEqual(animatic.motion_from_camera("镜头向左平移"), "pan_left")
        self.assertEqual(animatic.motion_from_camera("crane down"), "tilt_down")
        self.assertEqual(animatic.motion_from_camera("固定机位"), "none")
        self.assertEqual(animatic.motion_from_camera(""), "none")
        self.assertEqual(animatic.transition_effect_from_text("叠化过渡"), "dissolve")
        self.assertEqual(animatic.transition_effect_from_text("fade"), "fade")
        self.assertEqual(animatic.transition_effect_from_text("硬切"), "cut")
        self.assertEqual(animatic.transition_effect_from_text(None), "cut")

    def test_timeline_edits_validate_and_invalidate_confirmation(self) -> None:
        initial = self.service.animatic_state("ep-golden")
        self.assertEqual(initial["plannedTotalSeconds"], 3.5)
        self.assertEqual([row["id"] for row in initial["timeline"]], ["s1", "s2"])
        s1 = initial["timeline"][0]
        self.assertEqual(s1["motion"], "push_in")
        self.assertEqual(s1["motionSource"], "camera")
        self.assertEqual(s1["transitionEffect"], "cut")
        self.assertEqual(s1["plannedSeconds"], 5.0)
        self.assertEqual(s1["duration"], 1.5)
        self.assertIsNone(s1["durationOverride"])

        edited = self.service.update_animatic_timeline(
            "ep-golden",
            durations={"s1": 2.5},
            moves={"s1": "pan_right"},
            transitions={"s1": "fade"},
        )
        self.assertEqual(edited["plannedTotalSeconds"], 4.5)
        self.assertNotEqual(edited["currentDigest"], initial["currentDigest"])
        row = edited["timeline"][0]
        self.assertEqual(row["duration"], 2.5)
        self.assertEqual(row["durationOverride"], 2.5)
        self.assertEqual(row["motion"], "pan_right")
        self.assertEqual(row["motionOverride"], "pan_right")
        self.assertEqual(row["motionSource"], "override")
        self.assertEqual(row["transitionEffect"], "fade")
        self.assertEqual(row["transitionOverride"], "fade")
        self.assertEqual(row["transitionSource"], "override")
        self.assertIn("预演手调", row["timingLabel"])
        saved = self.service._load("ep-golden")
        self.assertEqual(saved["animaticEdits"]["durations"]["s1"], 2.5)
        self.assertEqual(saved["animaticEdits"]["moves"]["s1"], "pan_right")
        self.assertEqual(saved["animaticEdits"]["transitions"]["s1"], "fade")

        # 越界/非法值被拒绝，且不破坏已保存的时间线
        with self.assertRaises(ValueError):
            self.service.update_animatic_timeline("ep-golden", durations={"s1": 0})
        with self.assertRaises(ValueError):
            self.service.update_animatic_timeline("ep-golden", durations={"s1": 601})
        with self.assertRaises(ValueError):
            self.service.update_animatic_timeline("ep-golden", moves={"s1": "spin"})
        with self.assertRaises(ValueError):
            self.service.update_animatic_timeline("ep-golden", transitions={"s1": "wipe"})
        with self.assertRaises(ValueError):
            self.service.update_animatic_timeline("ep-golden")
        still = self.service.animatic_state("ep-golden")
        self.assertEqual(still["plannedTotalSeconds"], 4.5)
        self.assertEqual(still["timeline"][0]["motion"], "pan_right")

        # 清空覆盖恢复原计划
        cleared = self.service.update_animatic_timeline(
            "ep-golden",
            durations={"s1": ""},
            moves={"s1": "auto"},
            transitions={"s1": None},
        )
        self.assertEqual(cleared["plannedTotalSeconds"], 3.5)
        self.assertEqual(cleared["currentDigest"], initial["currentDigest"])
        self.assertEqual(cleared["edits"], {"durations": {}, "moves": {}, "transitions": {}})
        self.assertNotIn("animaticEdits", self.service._load("ep-golden"))

        # 生成后确认，再改时间线 → 旧预演/确认失效
        result = self.service.animatic("ep-golden", use_ffmpeg=False)
        confirmed = self.service.confirm_animatic("ep-golden", digest=result["contentDigest"])
        self.assertEqual(confirmed["status"], "confirmed")
        approved = self.service.review_animatic(
            "ep-golden", "approved", note="节奏可以", reviewer="导演"
        )
        self.assertEqual(approved["review"]["decision"], "approved")
        self.assertTrue(approved["review"]["current"])
        stale = self.service.update_animatic_timeline("ep-golden", durations={"s1": 2.0})
        self.assertEqual(stale["status"], "stale")
        self.assertFalse(stale["confirmed"])
        self.assertTrue(stale["review"])
        self.assertFalse(stale["review"]["current"])
        with self.assertRaises(ValueError):
            self.service.export_animatic("ep-golden")

    def test_comments_and_review_lifecycle(self) -> None:
        with self.assertRaises(ValueError):
            self.service.review_animatic("ep-golden", "approved")
        with self.assertRaises(ValueError):
            self.service.add_animatic_comment("ep-golden", text="  ")
        with self.assertRaises(ValueError):
            self.service.add_animatic_comment("ep-golden", scene_id="missing", text="x")
        with self.assertRaises(ValueError):
            self.service.add_animatic_comment("ep-golden", time=-1, text="x")

        added = self.service.add_animatic_comment(
            "ep-golden",
            scene_id="s1",
            time=1.25,
            text="  把机位再压低一点  ",
            author="导演",
        )
        comment = added["comment"]
        self.assertTrue(comment["id"].startswith("c-"))
        self.assertEqual(comment["text"], "把机位再压低一点")
        self.assertEqual(comment["sceneId"], "s1")
        self.assertEqual(comment["time"], 1.25)
        self.assertEqual(added["animatic"]["comments"], [comment])
        second = self.service.add_animatic_comment("ep-golden", text="整集节奏偏慢")
        self.assertEqual(len(second["animatic"]["comments"]), 2)

        deleted = self.service.delete_animatic_comment("ep-golden", comment["id"])
        self.assertEqual([item["text"] for item in deleted["comments"]], ["整集节奏偏慢"])
        with self.assertRaises(ValueError):
            self.service.delete_animatic_comment("ep-golden", "c-missing")

        result = self.service.animatic("ep-golden", use_ffmpeg=False)
        self.assertEqual(result["contentDigest"], self.service.animatic_state("ep-golden")["digest"])
        reviewed = self.service.review_animatic(
            "ep-golden", "revise", note=" 第二镜再短一点 ", reviewer="导演"
        )
        self.assertEqual(reviewed["review"]["decision"], "changes_requested")
        self.assertEqual(reviewed["review"]["note"], "第二镜再短一点")
        self.assertEqual(reviewed["review"]["digest"], result["contentDigest"])
        self.assertTrue(reviewed["review"]["current"])
        with self.assertRaises(ValueError):
            self.service.review_animatic("ep-golden", "maybe")
        approved = self.service.review_animatic("ep-golden", "pass", reviewer="制片")
        self.assertEqual(approved["review"]["decision"], "approved")
        self.assertTrue(approved["review"]["current"])

    def test_manifest_html_and_nle_exports(self) -> None:
        added = self.service.add_animatic_comment(
            "ep-golden", scene_id="s1", time=0.5, text="第一镜换近景", author="导演"
        )
        self.service.animatic("ep-golden", use_ffmpeg=False)
        self.service.update_animatic_timeline(
            "ep-golden",
            durations={"s1": 2.5},
            moves={"s1": "pan_right"},
            transitions={"s1": "fade"},
        )
        result = self.service.animatic("ep-golden", use_ffmpeg=False)
        out = Path(result["outputDir"])
        self.assertEqual(result["schemaVersion"], 2)
        self.assertEqual(result["totalSeconds"], 4.5)
        card = result["cards"][0]
        self.assertEqual(card["duration"], 2.5)
        self.assertEqual(card["motion"], "pan_right")
        self.assertEqual(card["motionSource"], "override")
        self.assertEqual(card["transitionEffect"], "fade")
        self.assertEqual(card["transitionSource"], "override")
        self.assertEqual(card["durationSource"], "override")
        self.assertEqual(result["audio"]["mode"], "silent")
        self.assertEqual(result["exports"], animatic.EXPORT_FILES)
        for name in animatic.EXPORT_FILES.values():
            self.assertTrue((out / name).is_file(), name)

        html_text = (out / "preview.html").read_text(encoding="utf-8")
        self.assertIn("motion-pan_right", html_text)
        self.assertIn("trans-fade", html_text)
        self.assertIn("--dur:2.5s", html_text)
        self.assertIn("静音预演", html_text)
        self.assertNotIn("http://", html_text)
        self.assertNotIn("https://", html_text)

        otio = json.loads((out / "timeline.otio").read_text(encoding="utf-8"))
        self.assertEqual(otio["OTIO_SCHEMA"], "Timeline.1")
        track = otio["tracks"]["children"][0]
        self.assertEqual(track["OTIO_SCHEMA"], "Track.1")
        self.assertEqual(len(track["children"]), 2)
        self.assertEqual(track["children"][0]["media_reference"]["metadata"]["banzhuan"]["motion"], "pan_right")
        self.assertEqual(track["children"][0]["metadata"]["banzhuan"]["startSeconds"], 0)
        self.assertEqual(len(track["markers"]), 1)
        self.assertIn("第一镜换近景", track["markers"][0]["metadata"]["banzhuan"]["text"])

        fcpxml = (out / "timeline.fcpxml").read_text(encoding="utf-8")
        root = ET.fromstring(fcpxml)
        self.assertEqual(root.tag, "fcpxml")
        self.assertEqual(root.attrib.get("version"), "1.9")
        self.assertEqual(len(root.findall(".//asset-clip")), 2)
        self.assertEqual(len(root.findall(".//marker")), 1)

        edl = (out / "timeline.edl").read_text(encoding="utf-8")
        self.assertIn("FCM: NON-DROP FRAME", edl)
        self.assertIn("00:00:00:00 00:00:02:12", edl)
        self.assertIn("* NOTE: 第一镜换近景", edl)

        rows = list(csv.DictReader(io.StringIO((out / "shotlist.csv").read_text(encoding="utf-8"))))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["sceneId"], "s1")
        self.assertEqual(rows[0]["durationSec"], "2.500")
        self.assertEqual(rows[0]["motion"], "pan_right")
        self.assertEqual(rows[0]["transition"], "fade")
        self.assertEqual(rows[0]["comments"], "1")
        self.assertEqual(rows[0]["dialogue"], "还有面包吗？")

        # 追加评论后重新导出，导出物同步更新，digest/确认状态保持不变
        state_before = self.service.animatic_state("ep-golden")
        self.service.add_animatic_comment("ep-golden", scene_id="s2", time=3.0, text="第二镜别太暗")
        exported = self.service.export_animatic("ep-golden")
        self.assertEqual(set(exported["exports"]), set(animatic.EXPORT_FILES))
        self.assertEqual(
            exported["urls"]["otio"], "/animatic-media/ep-golden/timeline.otio"
        )
        self.assertEqual(exported["animatic"]["digest"], state_before["digest"])
        otio_after = json.loads((out / "timeline.otio").read_text(encoding="utf-8"))
        markers = otio_after["tracks"]["children"][0]["markers"]
        self.assertEqual(len(markers), 2)
        rows_after = list(csv.DictReader(io.StringIO((out / "shotlist.csv").read_text(encoding="utf-8"))))
        self.assertEqual(rows_after[1]["comments"], "1")
        manifest = json.loads((out / "animatic.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["exports"], animatic.EXPORT_FILES)

        self.service.delete_animatic_comment("ep-golden", added["comment"]["id"])
        remaining = self.service._load("ep-golden")["animaticComments"]
        self.assertEqual([item["text"] for item in remaining], ["第二镜别太暗"])
        self.service.delete_animatic_comment("ep-golden", remaining[0]["id"])
        self.assertNotIn("animaticComments", self.service._load("ep-golden") or {})

    def test_export_requires_fresh_manifest(self) -> None:
        with self.assertRaises(ValueError):
            self.service.export_animatic("ep-golden")
        self.service.animatic("ep-golden", use_ffmpeg=False)
        self.assertTrue(self.service.export_animatic("ep-golden")["exports"])
        episode = self.service._load("ep-golden")
        episode["scenes"][0]["shotSize"] = "特写"
        self.service._save(episode)
        with self.assertRaises(ValueError):
            self.service.export_animatic("ep-golden")

    def test_audio_track_from_voice_plan_and_html(self) -> None:
        wav = self.vault / "audio" / "ep-golden" / "s1.wav"
        write_tone_wav(wav, 0.6)
        episode = self.service._load("ep-golden")
        episode["voicePlan"] = {
            "lines": [
                {
                    "id": "line-1",
                    "sceneId": "s1",
                    "speaker": "织雪",
                    "text": "还有面包吗？",
                    "wav": "audio/ep-golden/s1.wav",
                    "duration": 0.6,
                    "status": "ready",
                }
            ]
        }
        self.service._save(episode)
        result = self.service.animatic("ep-golden", use_ffmpeg=False)
        out = Path(result["outputDir"])
        audio = result["audio"]
        self.assertEqual(audio["mode"], "voice")
        self.assertEqual(audio["track"], "audio.wav")
        self.assertEqual(audio["lines"], 1)
        self.assertEqual(audio["duration"], 3.5)
        self.assertEqual(audio["reason"], "")
        self.assertEqual(len(audio["cues"]), 1)
        cue = audio["cues"][0]
        self.assertEqual(cue["sceneId"], "s1")
        self.assertEqual(cue["speaker"], "织雪")
        self.assertEqual(cue["text"], "还有面包吗？")
        self.assertAlmostEqual(cue["start"], 0.12, places=3)
        self.assertAlmostEqual(cue["end"], 0.72, places=3)
        self.assertEqual(cue["source"], "audio/ep-golden/s1.wav")
        self.assertNotIn("_path", cue)
        track_path = out / "audio.wav"
        self.assertTrue(track_path.is_file())
        with wave.open(str(track_path), "rb") as handle:
            self.assertEqual(handle.getnchannels(), 1)
            self.assertEqual(handle.getsampwidth(), 2)
            self.assertEqual(handle.getframerate(), animatic.AUDIO_RATE)
            self.assertEqual(handle.getnframes(), int(round(3.5 * animatic.AUDIO_RATE)))
        html_text = (out / "preview.html").read_text(encoding="utf-8")
        self.assertIn('<audio id="voice-track"', html_text)
        self.assertIn('src="audio.wav"', html_text)
        self.assertIn("motion-push_in", html_text)
        state = self.service.animatic_state("ep-golden")
        self.assertEqual(state["urls"]["audio"], "/animatic-media/ep-golden/audio.wav")
        self.assertEqual(state["audio"]["mode"], "voice")

        # 有音轨时 ffmpeg 命令多一路输入并映射为 AAC
        captured: dict[str, list[str]] = {}

        def fake_run(cmd, **kwargs):
            captured["cmd"] = list(cmd)
            Path(cmd[-1]).write_bytes(b"fake-mp4")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch("darkroom.animatic._resolve_ffmpeg", return_value="/fake/ffmpeg"), mock.patch(
            "darkroom.animatic.subprocess.run", side_effect=fake_run
        ):
            video_result = self.service.animatic("ep-golden", use_ffmpeg=True)
        self.assertEqual(video_result["preview"]["mode"], "video")
        cmd = captured["cmd"]
        self.assertEqual(cmd.count("-i"), 3)
        maps = [cmd[index + 1] for index, part in enumerate(cmd) if part == "-map"]
        self.assertEqual(maps, ["[vout]", "2:a"])
        self.assertEqual(cmd[cmd.index("-c:a") + 1], "aac")
        self.assertEqual(cmd[cmd.index("-b:a") + 1], "128k")

    def test_missing_voice_audio_is_reported_as_silent(self) -> None:
        episode = self.service._load("ep-golden")
        episode["voicePlan"] = {
            "lines": [
                {
                    "id": "line-missing",
                    "sceneId": "s1",
                    "speaker": "织雪",
                    "text": "听不见的台词",
                    "wav": "audio/ep-golden/missing.wav",
                    "duration": 0.6,
                    "status": "ready",
                }
            ]
        }
        self.service._save(episode)
        result = self.service.animatic("ep-golden", use_ffmpeg=False)
        out = Path(result["outputDir"])
        self.assertEqual(result["audio"]["mode"], "silent")
        self.assertEqual(result["audio"]["track"], "")
        self.assertFalse((out / "audio.wav").exists())
        self.assertTrue(any("音频不存在" in item for item in result["warnings"]))
        self.assertIn("静音预演", (out / "preview.html").read_text(encoding="utf-8"))
        state = self.service.animatic_state("ep-golden")
        self.assertNotIn("audio", state["urls"])


class Animatic2ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix="darkroom-animatic2-api-")
        cls.vault = Path(cls.tmp.name) / "vault"
        shutil.copytree(GOLDEN_FIXTURE, cls.vault, ignore=shutil.ignore_patterns(".DS_Store"))
        cls.port = free_port()
        env = os.environ.copy()
        env["ARK_API_KEY"] = "local-test-key-not-real"
        env["DEEPSEEK_API_KEY"] = "local-test-key-not-real"
        env["PYTHONIOENCODING"] = "utf-8"
        env["BANZHUAN_VAULT"] = str(cls.vault)
        env["BANZHUAN_JOB_WORKER"] = "0"
        cls.proc = subprocess.Popen(
            [sys.executable, "server.py", "--no-browser", "--no-seed", "--port", str(cls.port)],
            cwd=str(ROOT),
            env=env,
            stdout=subprocess.DEVNULL,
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
            if cls.proc.poll() is not None:
                raise AssertionError(f"server exited early with {cls.proc.returncode}")
            time.sleep(0.2)
        else:
            raise AssertionError("server did not start")

    @classmethod
    def tearDownClass(cls) -> None:
        proc = cls.proc
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        cls.tmp.cleanup()

    def test_animatic2_api_timeline_comments_review_exports(self) -> None:
        base = self.base
        ledger = self.vault / "costs" / "ledger.jsonl"
        ledger_before = ledger.read_bytes()

        response = requests.get(f"{base}/api/episodes/ep-golden/animatic", timeout=10)
        self.assertEqual(response.status_code, 200, response.text)
        state = response.json()["animatic"]
        self.assertEqual(state["status"], "none")
        self.assertEqual(state["plannedTotalSeconds"], 3.5)
        self.assertEqual(len(state["timeline"]), 2)
        self.assertEqual(state["timeline"][0]["motion"], "push_in")

        # 时间线保存 + 校验错误
        response = requests.put(
            f"{base}/api/episodes/ep-golden/animatic/timeline",
            json={
                "durations": {"s1": 2.0},
                "moves": {"s2": "tilt_up"},
                "transitions": {"s1": "dissolve"},
            },
            timeout=10,
        )
        self.assertEqual(response.status_code, 200, response.text)
        state = response.json()["animatic"]
        self.assertEqual(state["plannedTotalSeconds"], 4.0)
        self.assertEqual(state["timeline"][0]["durationOverride"], 2.0)
        self.assertEqual(state["timeline"][0]["transitionOverride"], "dissolve")
        self.assertEqual(state["timeline"][1]["motionOverride"], "tilt_up")

        response = requests.put(
            f"{base}/api/episodes/ep-golden/animatic/timeline",
            json={"durations": {"s1": 0}},
            timeout=10,
        )
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("0.1–600", response.json()["error"])
        response = requests.put(
            f"{base}/api/episodes/ep-golden/animatic/timeline",
            json={"moves": {"s1": "spin"}},
            timeout=10,
        )
        self.assertEqual(response.status_code, 400, response.text)

        # 生成预演（跳过 ffmpeg）
        response = requests.post(
            f"{base}/api/episodes/ep-golden/animatic", json={"noVideo": True}, timeout=60
        )
        self.assertEqual(response.status_code, 201, response.text)
        payload = response.json()
        result = payload["result"]
        state = payload["animatic"]
        self.assertEqual(state["status"], "ready")
        self.assertEqual(result["schemaVersion"], 2)
        self.assertEqual(result["totalSeconds"], 4.0)
        self.assertEqual(set(state["exports"]), set(animatic.EXPORT_FILES))
        for key in ("otio", "fcpxml", "edl", "shotlist", "html"):
            self.assertIn(key, state["urls"], key)
        out = Path(result["outputDir"])
        for name in animatic.EXPORT_FILES.values():
            self.assertTrue((out / name).is_file(), name)

        # 离线 HTML 含 2.5D 动画与媒体 CSP
        response = requests.get(f"{base}{state['urls']['html']}", timeout=10)
        self.assertEqual(response.status_code, 200)
        csp = response.headers.get("Content-Security-Policy", "")
        self.assertIn("media-src 'self'", csp)
        self.assertIn("motion-push_in", response.text)
        self.assertIn("trans-dissolve", response.text)
        self.assertIn("motion-tilt_up", response.text)
        self.assertIn("--dur:2s", response.text)

        # 导出文件通过静态媒体路由下发
        expected_types = {
            "otio": ("application/json", "Timeline.1"),
            "fcpxml": ("application/xml", "<fcpxml"),
            "edl": ("text/plain", "FCM: NON-DROP FRAME"),
            "shotlist": ("text/csv", "sceneId"),
        }
        for key, (media_type, needle) in expected_types.items():
            response = requests.get(f"{base}{state['urls'][key]}", timeout=10)
            self.assertEqual(response.status_code, 200, key)
            self.assertIn(media_type, response.headers.get("Content-Type", ""), key)
            self.assertIn(needle, response.text, key)
        self.assertEqual(
            requests.get(f"{base}/animatic-media/ep-golden/audio.wav", timeout=10).status_code, 404
        )

        # 批注
        response = requests.post(
            f"{base}/api/episodes/ep-golden/animatic/comments",
            json={"sceneId": "s1", "time": 1.2, "text": "镜头再近点", "author": "导演"},
            timeout=10,
        )
        self.assertEqual(response.status_code, 201, response.text)
        comment = response.json()["comment"]
        self.assertEqual(len(response.json()["animatic"]["comments"]), 1)
        response = requests.post(
            f"{base}/api/episodes/ep-golden/animatic/comments",
            json={"sceneId": "missing", "text": "坏镜头"},
            timeout=10,
        )
        self.assertEqual(response.status_code, 400, response.text)
        response = requests.post(
            f"{base}/api/episodes/ep-golden/animatic/comments",
            json={"text": "   "},
            timeout=10,
        )
        self.assertEqual(response.status_code, 400, response.text)

        # 审看通过
        response = requests.post(
            f"{base}/api/episodes/ep-golden/animatic/review",
            json={"decision": "approved", "note": "节奏 OK", "reviewer": "导演"},
            timeout=10,
        )
        self.assertEqual(response.status_code, 200, response.text)
        review = response.json()["animatic"]["review"]
        self.assertEqual(review["decision"], "approved")
        self.assertEqual(review["note"], "节奏 OK")
        self.assertTrue(review["current"])
        response = requests.post(
            f"{base}/api/episodes/ep-golden/animatic/review",
            json={"decision": "maybe"},
            timeout=10,
        )
        self.assertEqual(response.status_code, 400, response.text)

        # 修改时间线 → stale；导出/审看拒绝，评论仍可删除
        response = requests.put(
            f"{base}/api/episodes/ep-golden/animatic/timeline",
            json={"durations": {"s2": 3.0}},
            timeout=10,
        )
        self.assertEqual(response.status_code, 200, response.text)
        stale = response.json()["animatic"]
        self.assertEqual(stale["status"], "stale")
        self.assertFalse(stale["review"]["current"])
        response = requests.post(f"{base}/api/episodes/ep-golden/animatic/export", json={}, timeout=10)
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("已过期", response.json()["error"])
        response = requests.post(
            f"{base}/api/episodes/ep-golden/animatic/review",
            json={"decision": "approved"},
            timeout=10,
        )
        self.assertEqual(response.status_code, 400, response.text)
        response = requests.delete(
            f"{base}/api/episodes/ep-golden/animatic/comments/{comment['id']}", timeout=10
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["animatic"]["comments"], [])
        response = requests.delete(
            f"{base}/api/episodes/ep-golden/animatic/comments/c-missing", timeout=10
        )
        self.assertEqual(response.status_code, 400, response.text)

        # 全程零付费调用
        self.assertEqual(ledger.read_bytes(), ledger_before)


if __name__ == "__main__":
    unittest.main()

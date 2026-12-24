# -*- coding: utf-8 -*-
"""Animatic 接入流程：状态机、确认、付费前闸门、质量门、自动化与 HTTP 路由。"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import requests

from darkroom import animatic
from darkroom.automation import AutomationService
from darkroom.config import Config
from darkroom.pipeline import EpisodeService
from darkroom.quality import QualityGateService
from darkroom.store import Library

ROOT = Path(__file__).resolve().parent.parent
GOLDEN_FIXTURE = ROOT / "tests" / "golden" / "fixture"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def issue_codes(report: dict) -> dict[str, str]:
    return {str(item.get("code")): str(item.get("level")) for item in report.get("issues") or []}


class AnimaticFlowServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-animatic-flow-")
        self.vault = Path(self.tmp.name) / "vault"
        shutil.copytree(GOLDEN_FIXTURE, self.vault, ignore=shutil.ignore_patterns(".DS_Store"))
        self.config = Config(self.vault)
        self.library = Library(self.config)
        self.service = EpisodeService(self.config, self.library)
        self.ledger = self.vault / "costs" / "ledger.jsonl"
        self.ledger_before = self.ledger.read_bytes()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _mutate_scene(self, scene_id: str, **patch) -> None:
        episode = self.service._load("ep-golden")
        for scene in episode.get("scenes") or []:
            if str(scene.get("id")) == scene_id:
                scene.update(patch)
        self.service._save(episode)

    def test_content_digest_ignores_visual_only_fields(self) -> None:
        cards = [
            {
                "id": "s1",
                "duration": 2.0,
                "shotSize": "中景",
                "card": "cards/01-s1.png",
                "previewSource": "首帧",
                "previewImageId": "i0001",
                "_private": 1,
            }
        ]
        base = animatic.content_digest(cards)
        same = [{**cards[0], "card": "cards/other.png", "previewSource": "", "previewImageId": "", "_private": 2}]
        self.assertEqual(animatic.content_digest(same), base)
        changed = [{**cards[0], "shotSize": "近景"}]
        self.assertNotEqual(animatic.content_digest(changed), base)

    def test_state_confirmation_and_stale_lifecycle(self) -> None:
        current = self.service.animatic_state("ep-golden")
        self.assertEqual(current["status"], "none")
        self.assertFalse(current["required"])
        self.assertFalse(current["blocked"])
        self.assertFalse(current["confirmed"])
        self.assertEqual(current["plannedCardCount"], 2)
        self.assertEqual(current["plannedTotalSeconds"], 3.5)
        self.assertEqual(current["urls"], {})
        self.assertIsNone(current["preview"])
        self.assertTrue(current["outputDir"].endswith("ep-golden"))

        result = self.service.animatic("ep-golden", use_ffmpeg=False)
        self.assertEqual(result["cardCount"], 2)
        self.assertEqual(result["totalSeconds"], 3.5)
        self.assertTrue(result["contentDigest"])

        ready = self.service.animatic_state("ep-golden")
        self.assertEqual(ready["status"], "ready")
        self.assertEqual(ready["digest"], result["contentDigest"])
        self.assertEqual(ready["cardCount"], 2)
        self.assertEqual(ready["totalSeconds"], 3.5)
        self.assertEqual(ready["urls"]["html"], "/animatic-media/ep-golden/preview.html")
        self.assertNotIn("video", ready["urls"])
        self.assertEqual(ready["preview"]["mode"], "html")
        self.assertFalse(ready["blocked"])

        with self.assertRaises(ValueError) as mismatch:
            self.service.confirm_animatic("ep-golden", digest="deadbeef")
        self.assertIn("digest 不一致", str(mismatch.exception))

        confirmed = self.service.confirm_animatic("ep-golden", digest=ready["digest"])
        self.assertEqual(confirmed["status"], "confirmed")
        self.assertTrue(confirmed["confirmed"])
        self.assertFalse(confirmed["blocked"])
        self.assertEqual(confirmed["confirmedDigest"], ready["digest"])
        self.assertTrue(confirmed["confirmedAt"])
        saved = self.service._load("ep-golden")
        self.assertEqual(saved["animatic"]["digest"], ready["digest"])
        self.assertEqual(saved["animatic"]["cardCount"], 2)
        self.assertEqual(saved["animatic"]["totalSeconds"], 3.5)

        # 改分镜镜头语言 → 预演过期，旧确认自动失效
        self._mutate_scene("s1", shotSize="近景")
        stale = self.service.animatic_state("ep-golden")
        self.assertEqual(stale["status"], "stale")
        self.assertFalse(stale["confirmed"])
        self.assertEqual(stale["confirmedDigest"], ready["digest"])
        self.assertNotEqual(stale["digest"], stale["currentDigest"])
        with self.assertRaises(ValueError) as stale_confirm:
            self.service.confirm_animatic("ep-golden")
        self.assertIn("已过期", str(stale_confirm.exception))

        # 重新生成后回到 ready，旧确认不会自动生效
        regenerated = self.service.animatic("ep-golden", use_ffmpeg=False)
        self.assertNotEqual(regenerated["contentDigest"], ready["digest"])
        reready = self.service.animatic_state("ep-golden")
        self.assertEqual(reready["status"], "ready")
        self.assertFalse(reready["confirmed"])
        self.assertTrue(self.service.confirm_animatic("ep-golden")["confirmed"])

        cleared = self.service.clear_animatic_confirm("ep-golden")
        self.assertEqual(cleared["status"], "ready")
        self.assertFalse(cleared["confirmed"])
        self.assertNotIn("animatic", self.service._load("ep-golden"))

        self.assertEqual(self.ledger.read_bytes(), self.ledger_before)

    def test_confirm_requires_manifest_digest_and_nonempty_cards(self) -> None:
        with self.assertRaises(ValueError) as missing:
            self.service.confirm_animatic("ep-golden")
        self.assertIn("还没有 Animatic 预演", str(missing.exception))

        self.service.animatic("ep-golden", use_ffmpeg=False)
        # 所有镜头隐藏后，预演没有可确认的分镜
        episode = self.service._load("ep-golden")
        for scene in episode.get("scenes") or []:
            scene["selected"] = False
        self.service._save(episode)
        self.service.animatic("ep-golden", use_ffmpeg=False)
        state = self.service.animatic_state("ep-golden")
        self.assertEqual(state["status"], "ready")
        self.assertEqual(state["cardCount"], 0)
        with self.assertRaises(ValueError) as empty:
            self.service.confirm_animatic("ep-golden")
        self.assertIn("没有可确认的分镜", str(empty.exception))
        self.assertEqual(self.ledger.read_bytes(), self.ledger_before)

    def test_global_setting_and_episode_override(self) -> None:
        self.assertFalse(self.config.load_settings()["requireAnimaticConfirm"])
        self.assertFalse(self.config.public_settings()["requireAnimaticConfirm"])
        self.config.save_settings({"requireAnimaticConfirm": True})
        self.assertTrue(self.config.load_settings()["requireAnimaticConfirm"])
        self.assertTrue(self.config.public_settings()["requireAnimaticConfirm"])
        global_state = self.service.animatic_state("ep-golden")
        self.assertTrue(global_state["required"])
        self.assertTrue(global_state["blocked"])

        self.service.update("ep-golden", {"requireAnimaticConfirm": False})
        self.assertFalse(self.service.get("ep-golden")["requireAnimaticConfirm"])
        override_state = self.service.animatic_state("ep-golden")
        self.assertFalse(override_state["required"])
        self.assertFalse(override_state["blocked"])

        self.config.save_settings({"requireAnimaticConfirm": False})
        self.service.update("ep-golden", {"requireAnimaticConfirm": True})
        self.assertTrue(self.service.animatic_state("ep-golden")["required"])

    def test_require_confirmed_gate(self) -> None:
        episode = self.service.get("ep-golden")
        # 未开启强制时不拦截
        self.assertEqual(self.service.guard_animatic(episode)["status"], "none")

        self.service.update("ep-golden", {"requireAnimaticConfirm": True})
        episode = self.service.get("ep-golden")
        with self.assertRaises(ValueError) as missing:
            self.service.guard_animatic(episode, action="生成视频")
        self.assertIn("生成前需要已确认的 Animatic 预演", str(missing.exception))
        self.assertIn("还没有生成 Animatic 预演", str(missing.exception))
        self.assertIn("06 预演", str(missing.exception))

        self.service.animatic("ep-golden", use_ffmpeg=False)
        with self.assertRaises(ValueError) as unconfirmed:
            self.service.guard_animatic(episode, action="生成视频")
        self.assertIn("还没有确认", str(unconfirmed.exception))

        self.service.confirm_animatic("ep-golden")
        passed = self.service.guard_animatic(self.service.get("ep-golden"), action="生成视频")
        self.assertEqual(passed["status"], "confirmed")
        self.assertTrue(passed["confirmed"])
        self.assertFalse(passed["blocked"])

        self._mutate_scene("s2", camera="固定机位")
        with self.assertRaises(ValueError) as stale:
            self.service.guard_animatic(self.service.get("ep-golden"), action="生成视频")
        self.assertIn("已过期", str(stale.exception))

    def test_generation_entry_points_are_blocked_before_jobs(self) -> None:
        self.service.update("ep-golden", {"requireAnimaticConfirm": True})
        tasks_before = sorted(path.name for path in self.config.tasks_dir.glob("*.json"))
        calls = [
            lambda: self.service.generate_scenes("ep-golden"),
            lambda: self.service.generate_keyframes("ep-golden"),
            lambda: self.service.generate_chain("ep-golden", "chain-1"),
            lambda: self.service.generate_scene_segments("ep-golden", "s1"),
            lambda: self.service.generate_keyframe_asset("ep-golden", "kf-s1-1"),
        ]
        for call in calls:
            with self.assertRaises(ValueError) as blocked:
                call()
            self.assertIn("生成前需要已确认的 Animatic 预演", str(blocked.exception))
        tasks_after = sorted(path.name for path in self.config.tasks_dir.glob("*.json"))
        self.assertEqual(tasks_after, tasks_before)

        self.service.animatic("ep-golden", use_ffmpeg=False)
        self.service.confirm_animatic("ep-golden")
        self.assertEqual(
            self.service.guard_animatic(self.service.get("ep-golden"), action="生成视频")["status"],
            "confirmed",
        )

    def test_quality_gate_animatic_states(self) -> None:
        quality = QualityGateService(self.config, self.library, self.service)
        self.service.update("ep-golden", {"requireAnimaticConfirm": True})

        missing = quality.audit("ep-golden", mode="preflight")
        self.assertEqual(issue_codes(missing).get("animatic_missing"), "error")
        self.assertFalse(missing["ready"])

        self.service.animatic("ep-golden", use_ffmpeg=False)
        unconfirmed = quality.audit("ep-golden", mode="preflight")
        self.assertEqual(issue_codes(unconfirmed).get("animatic_unconfirmed"), "error")
        self.assertFalse(unconfirmed["ready"])

        self.service.confirm_animatic("ep-golden")
        passed = quality.audit("ep-golden", mode="preflight")
        self.assertTrue(passed["ready"], passed)
        self.assertFalse([code for code in issue_codes(passed) if code.startswith("animatic_")])

        self._mutate_scene("s1", shotSize="特写")
        stale = quality.audit("ep-golden", mode="preflight")
        self.assertEqual(issue_codes(stale).get("animatic_stale"), "error")
        self.assertFalse(stale["ready"])

        # 关闭单集强制后，过期/未确认只算可见警告，不阻断
        self.service.update("ep-golden", {"requireAnimaticConfirm": False})
        warned = quality.audit("ep-golden", mode="preflight")
        self.assertEqual(issue_codes(warned).get("animatic_stale"), "warning")
        self.assertTrue(warned["ready"])

        self.service.animatic("ep-golden", use_ffmpeg=False)
        ready_warn = quality.audit("ep-golden", mode="preflight")
        self.assertEqual(issue_codes(ready_warn).get("animatic_unconfirmed"), "warning")
        self.assertTrue(ready_warn["ready"])

    def test_automation_paid_stages_are_gated(self) -> None:
        self.service.update("ep-golden", {"requireAnimaticConfirm": True})
        automation = AutomationService(self.config, self.service, None, None, None)
        for stage in ("keyframes", "video"):
            with self.assertRaises(ValueError) as blocked:
                automation.run("ep-golden", stages=[stage], allow_paid=True)
            self.assertIn("生成前需要已确认的 Animatic 预演", str(blocked.exception))
            self.assertIn(f"自动化阶段 {stage}", str(blocked.exception))
        # 确认预演后自动化阶段放行（不真的调用远程关键帧生成）
        self.service.animatic("ep-golden", use_ffmpeg=False)
        self.service.confirm_animatic("ep-golden")
        with mock.patch.object(self.service, "generate_keyframes") as fake_keyframes:
            report = automation.run("ep-golden", stages=["keyframes"], allow_paid=True)
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["errors"], [])
        episode = self.service.get("ep-golden")
        expected_calls = [
            str(scene.get("id"))
            for scene in episode.get("scenes") or []
            if not scene.get("keyframeImageIds")
        ]
        self.assertEqual(fake_keyframes.call_count, len(expected_calls))


class AnimaticFlowApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix="darkroom-animatic-api-")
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

    def test_animatic_api_confirmation_gate_and_media(self) -> None:
        base = self.base
        ledger = self.vault / "costs" / "ledger.jsonl"
        ledger_before = ledger.read_bytes()

        response = requests.get(f"{base}/api/episodes/ep-golden/animatic", timeout=10)
        self.assertEqual(response.status_code, 200, response.text)
        state = response.json()["animatic"]
        self.assertEqual(state["status"], "none")
        self.assertFalse(state["required"])
        self.assertEqual(state["plannedCardCount"], 2)
        self.assertEqual(state["plannedTotalSeconds"], 3.5)

        response = requests.put(
            f"{base}/api/settings", json={"requireAnimaticConfirm": True}, timeout=10
        )
        self.assertEqual(response.status_code, 200, response.text)
        response = requests.get(f"{base}/api/settings", timeout=10)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["requireAnimaticConfirm"])

        response = requests.get(f"{base}/api/episodes/ep-golden/animatic", timeout=10)
        self.assertTrue(response.json()["animatic"]["required"])
        self.assertTrue(response.json()["animatic"]["blocked"])

        # 未确认预演时，生成视频入口被闸门拦住
        response = requests.post(
            f"{base}/api/episodes/ep-golden/scenes/generate", json={}, timeout=10
        )
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("生成前需要已确认的 Animatic 预演", response.json()["error"])

        response = requests.post(
            f"{base}/api/episodes/ep-golden/animatic", json={"noVideo": True}, timeout=60
        )
        self.assertEqual(response.status_code, 201, response.text)
        payload = response.json()
        result = payload["result"]
        state = payload["animatic"]
        self.assertEqual(state["status"], "ready")
        self.assertTrue(state["required"])
        self.assertTrue(state["blocked"])
        self.assertEqual(state["cardCount"], 2)
        self.assertEqual(state["totalSeconds"], 3.5)
        self.assertEqual(state["digest"], result["contentDigest"])
        self.assertEqual(state["preview"]["mode"], "html")
        self.assertEqual(state["urls"]["html"], "/animatic-media/ep-golden/preview.html")
        self.assertTrue(Path(result["outputDir"]).is_dir())

        # 离线 HTML 预览：单独的最小 CSP，允许内联脚本且可在同源 iframe 展示
        response = requests.get(f"{base}{state['urls']['html']}", timeout=10)
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/html", response.headers.get("Content-Type", ""))
        self.assertEqual(response.headers.get("Cache-Control"), "no-store, max-age=0")
        csp = response.headers.get("Content-Security-Policy", "")
        self.assertIn("script-src 'unsafe-inline'", csp)
        self.assertIn("frame-ancestors 'self'", csp)
        self.assertIn("cards/01-s1.png", response.text)

        response = requests.get(
            f"{base}/animatic-media/ep-golden/cards/01-s1.png", timeout=10
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("Content-Type"), "image/png")
        self.assertTrue(response.content.startswith(b"\x89PNG"))

        response = requests.get(f"{base}/animatic-media/ep-golden/animatic.json", timeout=10)
        self.assertEqual(response.status_code, 200)
        manifest = response.json()
        self.assertEqual(manifest["contentDigest"], state["digest"])

        for bad_path in (
            "/animatic-media/ep-golden/settings.json",
            "/animatic-media/ep-golden/..%2Fsettings.json",
            "/animatic-media/ep-golden/cards/..%2F..%2Fsettings.json",
            "/animatic-media/bad%2Fslug/animatic.json",
            "/animatic-media/ep-golden/preview.txt",
        ):
            response = requests.get(f"{base}{bad_path}", timeout=10)
            self.assertEqual(response.status_code, 404, bad_path)

        # 错误 digest 与空/缺 digest 校验
        response = requests.post(
            f"{base}/api/episodes/ep-golden/animatic/confirm",
            json={"digest": "deadbeef"},
            timeout=10,
        )
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("digest 不一致", response.json()["error"])

        response = requests.post(
            f"{base}/api/episodes/ep-golden/animatic/confirm",
            json={"digest": state["digest"]},
            timeout=10,
        )
        self.assertEqual(response.status_code, 200, response.text)
        confirmed = response.json()["animatic"]
        self.assertEqual(confirmed["status"], "confirmed")
        self.assertTrue(confirmed["confirmed"])
        self.assertFalse(confirmed["blocked"])
        self.assertTrue(confirmed["confirmedAt"])

        episode_payload = requests.get(f"{base}/api/episodes/ep-golden", timeout=10).json()["episode"]
        self.assertEqual(episode_payload["animatic"]["digest"], state["digest"])
        self.assertEqual(ledger.read_bytes(), ledger_before)

        # 撤销确认后重新被拦
        response = requests.delete(
            f"{base}/api/episodes/ep-golden/animatic/confirm", json={}, timeout=10
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["animatic"]["status"], "ready")
        response = requests.post(
            f"{base}/api/episodes/ep-golden/scenes/generate", json={}, timeout=10
        )
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("Animatic 预演还没有确认", response.json()["error"])

        # 单集覆盖全局设置
        response = requests.put(
            f"{base}/api/episodes/ep-golden",
            json={"requireAnimaticConfirm": False},
            timeout=10,
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(response.json()["episode"]["requireAnimaticConfirm"])
        state = requests.get(f"{base}/api/episodes/ep-golden/animatic", timeout=10).json()["animatic"]
        self.assertFalse(state["required"])
        self.assertFalse(state["blocked"])


if __name__ == "__main__":
    unittest.main()

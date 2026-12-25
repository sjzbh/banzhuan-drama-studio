# -*- coding: utf-8 -*-
"""3D 白模片场（Previs）：适配器、工程校验、备份保护、sidecar 生命周期与 HTTP 路由。"""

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
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from darkroom import previs
from darkroom.config import Config
from darkroom.pipeline import EpisodeService
from darkroom.store import Library

ROOT = Path(__file__).resolve().parent.parent
GOLDEN_FIXTURE = ROOT / "tests" / "golden" / "fixture"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def golden_episode() -> dict:
    return json.loads(
        (GOLDEN_FIXTURE / "episodes" / "ep-golden.json").read_text(encoding="utf-8")
    )


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


class PrevisAdapterTests(unittest.TestCase):
    def test_golden_adapter_builds_clean_project(self) -> None:
        episode = golden_episode()
        payload = previs.build_payload(episode, now_ms=0)
        project, meta = payload["project"], payload["meta"]
        self.assertEqual(previs.validate_project(project), [])

        self.assertEqual(project["version"], 1)
        self.assertEqual(project["id"], "previs-ep-golden")
        self.assertIn("3D 白模预演", project["name"])
        self.assertEqual(project["aspect"], "16:9")
        self.assertEqual(project["activePlanId"], "plan-main")
        self.assertEqual(project["activeShotId"], "s1")

        elements = {item["id"]: item for item in project["elements"]}
        cast = elements["cast-c0001"]
        self.assertEqual(cast["kind"], "mannequin")
        self.assertEqual(cast["name"], "织雪")
        self.assertEqual(cast["identitySource"], "workshop")
        self.assertEqual(cast["characterId"], "c0001")
        self.assertEqual(cast["poseId"], "stand")
        self.assertAlmostEqual(cast["heightM"], 1.68, places=2)
        env_names = [item["name"] for item in project["elements"] if item["id"].startswith("env-")]
        self.assertEqual(env_names, ["门", "玻璃"])

        shots = project["plans"][0]["shots"]
        self.assertEqual([shot["id"] for shot in shots], ["s1", "s2"])
        s1, s2 = shots
        self.assertEqual((s1["startSec"], s1["durationSec"]), (0.0, 5.0))
        self.assertEqual((s2["startSec"], s2["durationSec"]), (5.0, 10.0))
        self.assertEqual(s1["cameraMove"], "push")
        self.assertEqual(s2["cameraMove"], "push")
        self.assertEqual((s1["shotScale"], s2["shotScale"]), ("medium", "medium-close"))
        self.assertEqual((s1["focalLengthMm"], s2["focalLengthMm"]), (35.0, 50.0))
        self.assertAlmostEqual(s1["fov"], 32.27, places=2)
        self.assertAlmostEqual(s2["fov"], 22.9, places=2)
        self.assertEqual(s1["primaryElementId"], "cast-c0001")
        self.assertEqual([action["action"] for action in s1["actions"]], ["open-door"])
        self.assertEqual([action["action"] for action in s2["actions"]], ["receive"])
        for shot in shots:
            self.assertGreaterEqual(shot["position"]["y"], 0.05)
            self.assertEqual(shot["cameraEnd"]["position"], shot["cameraKeyframes"][-1]["position"])
            self.assertEqual(shot["cameraEnd"]["target"], shot["cameraKeyframes"][-1]["target"])
            self.assertEqual(len(shot["cameraKeyframes"]), 2)
            self.assertTrue(shot["elementStates"]["cast-c0001"]["visible"])
            for action in shot["actions"]:
                self.assertLessEqual(action["startSec"] + action["durationSec"], shot["durationSec"] + 0.01)
                self.assertEqual(action["source"], "agent")
        self.assertAlmostEqual(sum(shot["durationSec"] for shot in shots), 15.0)

        self.assertEqual(meta["schemaVersion"], previs.SCHEMA_VERSION)
        self.assertEqual(meta["generator"], previs.GENERATOR)
        self.assertEqual(meta["engine"], {
            "name": "kunpeng-director",
            "version": "0.2.0",
            "commit": "1c629c943f533271ba64a9c13437b23ab65ce6c9",
            "license": "MIT",
        })
        self.assertEqual(meta["episodeId"], "ep-golden")
        self.assertEqual(meta["sceneCount"], 2)
        self.assertEqual(meta["totalSeconds"], 15.0)
        self.assertEqual(len(meta["sourceDigest"]), 32)
        self.assertEqual(meta["warnings"], [])
        self.assertEqual([item["action"] for item in meta["scenes"]], ["open-door", "receive"])
        self.assertEqual([item["cameraMove"] for item in meta["scenes"]], ["push_in", "push_in"])
        self.assertEqual(meta["scenes"][0]["actionLabel"], "推门抬头")
        self.assertEqual(meta["scenes"][1]["cast"], ["织雪"])

    def test_contract_drives_camera_action_and_filters_unselected_scenes(self) -> None:
        episode = {
            "id": "ep-contract",
            "title": "契约测试",
            "aspect": "16:9",
            "cast": [{"name": "甲", "characterId": "c0002"}],
            "locations": [{"id": "L1", "name": "走廊"}],
            "props": [],
            "scenes": [
                {
                    "id": "shot-a",
                    "title": "回头",
                    "duration": 4,
                    "castRefs": [{"name": "甲", "characterId": "c0002"}],
                    "sceneAnchors": ["门", "窗"],
                    "camera": "向左摇镜",
                    "action": "回头",
                    "contract": {
                        "cameraAngle": "low_angle",
                        "shotSize": "特写",
                        "cameraMove": "pan_left",
                        "focalLengthMm": 85,
                    },
                },
                {"id": "hidden", "title": "不选", "duration": 3, "selected": False, "prompt": "无关"},
                {"id": "trashed", "title": "回收站", "duration": 3, "trashed": True, "prompt": "无关"},
            ],
        }
        payload = previs.build_payload(episode, now_ms=0)
        project, meta = payload["project"], payload["meta"]
        self.assertEqual(previs.validate_project(project), [])
        shots = project["plans"][0]["shots"]
        self.assertEqual([shot["id"] for shot in shots], ["shot-a"])
        shot = shots[0]
        self.assertEqual(shot["cameraMove"], "pan-left")
        self.assertEqual(shot["shotScale"], "extreme-close-up")
        self.assertEqual(shot["focalLengthMm"], 85.0)
        self.assertEqual(shot["position"]["y"], 0.9)
        self.assertEqual([action["action"] for action in shot["actions"]], ["look-back"])
        self.assertAlmostEqual(shot["actions"][0]["durationSec"], 1.1)
        low, high = 10.0, 80.0
        self.assertGreater(shot["fov"], low)
        self.assertLess(shot["fov"], high)
        self.assertEqual(len(shot["cameraKeyframes"]), 2)
        self.assertNotEqual(shot["cameraKeyframes"][0]["target"], shot["cameraKeyframes"][1]["target"])
        self.assertEqual(meta["sceneCount"], 1)

    def test_warnings_empty_and_missing_anchors(self) -> None:
        episode = {
            "id": "ep-empty",
            "title": "空舞台",
            "cast": [],
            "locations": [{"id": "L1", "name": "空房"}],
            "props": [],
            "scenes": [
                {
                    "id": "quiet",
                    "title": "静物",
                    "duration": 0,
                    "prompt": "安静的室内，没有人物",
                    "sceneAssetId": "L1",
                    "sceneAnchors": [],
                    "selected": True,
                }
            ],
        }
        payload = previs.build_payload(episode, now_ms=0)
        project, meta = payload["project"], payload["meta"]
        self.assertEqual(previs.validate_project(project), [])
        shot = project["plans"][0]["shots"][0]
        self.assertEqual(shot["durationSec"], 3.0)
        self.assertEqual(shot["actions"], [])
        self.assertNotIn("primaryElementId", shot)
        self.assertEqual(meta["warnings"][0], "quiet「静物」缺少时长，3D 预演按 3.0 秒处理")
        joined = "；".join(meta["warnings"])
        self.assertIn("未识别到出场人物", joined)
        self.assertIn("默认背景墙", joined)
        env_walls = [item for item in project["elements"] if item["id"].startswith("env-")]
        self.assertEqual(len(env_walls), 1)
        self.assertIn("背景墙", env_walls[0]["name"])

        empty = {"id": "ep-none", "title": "无镜头", "scenes": [{"id": "x", "selected": False}]}
        with self.assertRaises(ValueError) as ctx:
            previs.build_payload(empty)
        self.assertIn("没有可用于 3D 预演的镜头", str(ctx.exception))
        self.assertEqual(previs.state(empty, Path("/tmp/previs-none-not-used"))["status"], "empty")

    def test_stable_ids_and_digest(self) -> None:
        episode = golden_episode()
        first = previs.build_payload(episode, now_ms=0)
        later = previs.build_payload(episode, now_ms=987654321)
        self.assertEqual(first["meta"]["sourceDigest"], later["meta"]["sourceDigest"])
        self.assertEqual(
            [item["id"] for item in first["project"]["elements"]],
            [item["id"] for item in later["project"]["elements"]],
        )

        changed = json.loads(json.dumps(episode))
        changed["scenes"][0]["duration"] = 7
        self.assertNotEqual(
            previs.build_payload(changed, now_ms=0)["meta"]["sourceDigest"],
            first["meta"]["sourceDigest"],
        )
        changed_action = json.loads(json.dumps(episode))
        changed_action["scenes"][0]["action"] = "低头"
        self.assertNotEqual(
            previs.build_payload(changed_action, now_ms=0)["meta"]["sourceDigest"],
            first["meta"]["sourceDigest"],
        )

    def test_validate_project_catches_structural_issues(self) -> None:
        project = previs.build_payload(golden_episode(), now_ms=0)["project"]
        project["elements"].append(dict(project["elements"][0]))
        project["plans"][0]["shots"][0]["cameraMove"] = "warp"
        project["plans"][0]["shots"][0]["position"]["y"] = 0.0
        project["plans"][0]["shots"][0]["actions"][0]["elementId"] = "ghost"
        project["plans"][0]["shots"][0]["actions"][0]["durationSec"] = 99
        issues = "；".join(previs.validate_project(project))
        self.assertIn("重复的元素 id", issues)
        self.assertIn("运镜无效", issues)
        self.assertIn("摄影机进入地面", issues)
        self.assertIn("动作引用不存在的元素", issues)
        self.assertIn("动作超出镜头时长", issues)

        moved = previs.build_payload(golden_episode(), now_ms=0)["project"]
        shot = moved["plans"][0]["shots"][0]
        shot["position"] = {"x": 0.0, "y": 0.1, "z": 0.25}
        moved["elements"].append({
            "id": "cast-extra", "kind": "mannequin", "name": "贴脸",
            "position": {"x": 0.1, "y": 0.0, "z": 0.0},
            "rotationDeg": {"x": 0.0, "y": 0.0, "z": 0.0},
            "scale": {"x": 1.0, "y": 1.0, "z": 1.0},
            "color": "#ffffff", "visible": True, "groupId": None,
            "poseId": "stand", "joints": {}, "heightM": 1.68, "identitySource": "temporary",
        })
        shot["elementStates"]["cast-extra"] = {
            "position": {"x": 0.1, "y": 0.0, "z": 0.0},
            "rotationDeg": {"x": 0.0, "y": 0.0, "z": 0.0},
            "scale": {"x": 1.0, "y": 1.0, "z": 1.0},
            "visible": True,
        }
        issues = "；".join(previs.validate_project(moved))
        self.assertIn("摄影机与「织雪」碰撞", issues)
        self.assertIn("位置重叠", issues)

    def test_more_than_eight_anchors_use_distinct_overflow_slots(self) -> None:
        episode = {
            "id": "ep-many-anchors",
            "title": "多锚点世界",
            "cast": [],
            "locations": [
                {"id": "SCN-0001", "name": "集市街"},
                {"id": "SCN-0002", "name": "主街"},
            ],
            "props": [],
            "scenes": [
                {
                    "id": "market",
                    "title": "集市",
                    "duration": 3,
                    "sceneAssetId": "SCN-0001",
                    "sceneAnchors": ["木板摊", "布棚", "麻袋木箱", "驮兽", "布告牌", "门"],
                    "contract": {
                        "location": {"sceneAssetId": "SCN-0001", "anchors": ["木板摊", "布棚", "麻袋木箱", "驮兽", "布告牌", "门"]},
                    },
                },
                {
                    "id": "street",
                    "title": "主街",
                    "duration": 3,
                    "sceneAssetId": "SCN-0002",
                    "sceneAnchors": ["魔导步行机通道", "圆形协会塔", "拉丁招牌", "高炉", "铜环", "北部工业园"],
                    "contract": {
                        "location": {"sceneAssetId": "SCN-0002", "anchors": ["魔导步行机通道", "圆形协会塔", "拉丁招牌", "高炉", "铜环", "北部工业园"]},
                    },
                },
            ],
        }
        payload = previs.build_payload(episode, now_ms=0)
        self.assertEqual(previs.validate_project(payload["project"]), [])
        envs = [item for item in payload["project"]["elements"] if item["id"].startswith("env-")]
        self.assertEqual(len(envs), 12)
        positions = [
            (round(item["position"]["x"], 3), round(item["position"]["z"], 3))
            for item in envs
        ]
        self.assertEqual(len(set(positions)), 12)

    def test_multi_actor_and_props_layout_stays_clean(self) -> None:
        cast = [{"name": f"角色{i}", "characterId": f"c{i:04d}"} for i in range(10)]
        props = [{"id": f"p{i}", "name": f"道具{i}"} for i in range(8)]
        episode = {
            "id": "ep-crowd",
            "title": "多人舞台",
            "cast": cast,
            "locations": [{"id": "L1", "name": "厅"}],
            "props": props,
            "scenes": [{
                "id": "crowd",
                "title": "众人",
                "duration": 6,
                "castRefs": [{"name": cast[i]["name"], "characterId": cast[i]["characterId"]} for i in range(10)],
                "propAssetIds": [p["id"] for p in props],
                "sceneAnchors": ["门", "窗", "柜台", "桌", "墙", "招牌", "灯", "柱子"],
                "contract": {"cameraAngle": "back", "shotSize": "全景", "cameraMove": "track"},
            }],
        }
        payload = previs.build_payload(episode, now_ms=0)
        self.assertEqual(previs.validate_project(payload["project"]), [])
        self.assertEqual(payload["meta"]["sceneCount"], 1)
        self.assertEqual(len([e for e in payload["project"]["elements"] if e["kind"] == "mannequin"]), 10)


class PrevisWriteAndStateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-previs-")
        self.out = Path(self.tmp.name) / "ep-golden"
        self.episode = golden_episode()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_write_protects_user_edits_and_backups(self) -> None:
        before = previs.state(self.episode, self.out)
        self.assertEqual(before["status"], "none")
        self.assertEqual(before["plannedSceneCount"], 2)
        self.assertEqual(before["plannedTotalSeconds"], 15.0)

        created = previs.write_project(self.out, self.episode)
        self.assertTrue(created["written"])
        self.assertEqual(created["reason"], "created")
        self.assertEqual(created["backup"], "")
        ready = previs.state(self.episode, self.out)
        self.assertEqual(ready["status"], "ready")
        self.assertFalse(ready["stale"])
        self.assertEqual(ready["sceneCount"], 2)
        self.assertEqual(ready["totalSeconds"], 15.0)
        self.assertEqual(ready["digest"], created["digest"])

        project_path = self.out / "project.json"
        saved = json.loads(project_path.read_text(encoding="utf-8"))
        saved["name"] = "用户手改的舞台"
        project_path.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")

        skipped = previs.write_project(self.out, self.episode)
        self.assertFalse(skipped["written"])
        self.assertTrue(skipped["skipped"])
        self.assertEqual(skipped["reason"], "unchanged")
        self.assertEqual(previs.list_backups(self.out), [])
        self.assertEqual(json.loads(project_path.read_text(encoding="utf-8"))["name"], "用户手改的舞台")

        changed = json.loads(json.dumps(self.episode))
        changed["scenes"][0]["duration"] = 7
        rebuilt = previs.write_project(self.out, changed)
        self.assertTrue(rebuilt["written"])
        self.assertEqual(rebuilt["reason"], "rebuilt")
        self.assertTrue(rebuilt["backup"].startswith("backups/"))
        backup_project = self.out / rebuilt["backup"] / "project.json"
        self.assertEqual(json.loads(backup_project.read_text(encoding="utf-8"))["name"], "用户手改的舞台")
        self.assertEqual(previs.state(self.episode, self.out)["status"], "stale")
        self.assertTrue(previs.state(self.episode, self.out)["stale"])
        self.assertEqual(previs.state(changed, self.out)["status"], "ready")

        for _ in range(12):
            previs.write_project(self.out, changed, force=True)
        backups = previs.list_backups(self.out)
        self.assertEqual(len(backups), 10)
        latest = self.out / "backups" / backups[-1] / "project.json"
        self.assertTrue(latest.is_file())

    def test_state_handles_partial_corrupt_and_empty_files(self) -> None:
        previs.write_project(self.out, self.episode)
        (self.out / "project.json").write_text("{broken json", encoding="utf-8")
        broken = previs.state(self.episode, self.out)
        self.assertEqual(broken["status"], "stale")
        (self.out / "project.json").unlink()
        partial = previs.state(self.episode, self.out)
        self.assertEqual(partial["status"], "stale")
        (self.out / "meta.json").unlink()
        self.assertEqual(previs.state(self.episode, self.out)["status"], "none")
        empty = {"id": "ep-empty", "title": "空", "scenes": []}
        self.assertEqual(previs.state(empty, self.out)["status"], "empty")


class PrevisServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-previs-svc-")
        self.root = Path(self.tmp.name)
        self.engine_dir = self.root / "engine" / "dist"
        (self.engine_dir / "web").mkdir(parents=True)
        (self.engine_dir / "mcp-server.js").write_text("// fake\n", encoding="utf-8")
        (self.engine_dir / "web" / "index.html").write_text("<html></html>", encoding="utf-8")
        self.config = SimpleNamespace(project_root=self.root, previs_dir=self.root / "vault-previs")
        self.episode = golden_episode()
        self.episodes = SimpleNamespace(get=lambda episode_id: self.episode if episode_id == "ep-golden" else (_ for _ in ()).throw(KeyError("漫剧项目不存在")))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _service(self, **kwargs) -> previs.PrevisService:
        kwargs.setdefault("engine_path", self.engine_dir / "mcp-server.js")
        return previs.PrevisService(self.config, self.episodes, **kwargs)

    def test_node_and_engine_probe(self) -> None:
        fake_node = self.root / "node"
        fake_node.write_text("#!/bin/sh\n", encoding="utf-8")
        service = self._service(node_bin=str(fake_node))

        with mock.patch("darkroom.previs.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout="v18.20.0\n", stderr="")):
            info = service.engine_info()
        self.assertFalse(info["available"])
        self.assertIn("Node.js 20+", info["reason"])

        with mock.patch("darkroom.previs.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout="v22.22.2\n", stderr="")):
            info = service.engine_info()
        self.assertTrue(info["available"])
        self.assertEqual(info["node"]["version"], "v22.22.2")
        self.assertEqual(info["version"], "0.2.0")
        self.assertEqual(info["license"], "MIT")

        missing = self._service(node_bin=str(self.root / "no-node"))
        self.assertFalse(missing.engine_info()["available"])
        self.assertIn("Node.js 不存在", missing.engine_info()["reason"])

        no_engine = self._service(engine_path=self.root / "missing" / "mcp-server.js")
        with mock.patch("darkroom.previs.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout="v22.0.0\n", stderr="")):
            info = no_engine.engine_info()
        self.assertFalse(info["available"])
        self.assertIn("未找到内置 Kunpeng 3D 引擎", info["reason"])
        with mock.patch("darkroom.previs.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout="v22.0.0\n", stderr="")):
            with self.assertRaises(previs.PrevisUnavailable):
                no_engine.open_stage("ep-golden")

        real_config = SimpleNamespace(project_root=ROOT, previs_dir=self.root / "vault-previs")
        real_engine = previs.default_engine_path(real_config)
        self.assertTrue(real_engine.is_file())
        self.assertTrue((real_engine.parent / "web" / "index.html").is_file())

    def test_dir_for_safe_episode_ids(self) -> None:
        service = self._service()
        self.assertEqual(service.dir_for("ep-golden"), self.root / "vault-previs" / "ep-golden")
        weird = service.dir_for("../evil/id")
        self.assertEqual(weird.parent, self.root / "vault-previs")
        self.assertTrue(weird.name.startswith("ep-"))
        self.assertNotIn("..", weird.name)

    def test_sidecar_lifecycle_reuses_and_stops(self) -> None:
        service = self._service(node_bin=str(self.root / "node"))
        spawned = []

        class FakeProc:
            def __init__(self, exit_code=None):
                self.pid = 4000 + len(spawned)
                self.exit_code = exit_code
                self.terminated = False
                self.killed = False

            def poll(self):
                return self.exit_code

            def terminate(self):
                self.terminated = True
                self.exit_code = 0

            def wait(self, timeout=None):
                return self.exit_code or 0

            def kill(self):
                self.killed = True
                self.exit_code = -9

        def fake_popen(cmd, **kwargs):
            proc = FakeProc()
            spawned.append((cmd, kwargs, proc))
            return proc

        with mock.patch.object(service, "_probe_node", return_value={"available": True, "path": str(self.root / "node"), "version": "v22.0.0", "reason": ""}):
            with mock.patch("darkroom.previs.subprocess.Popen", side_effect=fake_popen):
                with mock.patch.object(service, "_health_ok", return_value=True):
                    first = service.open_stage("ep-golden")
                    self.assertEqual(first["status"], "ready")
                    self.assertTrue(first["stage"]["running"])
                    self.assertTrue(first["stage"]["url"].startswith("http://127.0.0.1:"))
                    self.assertTrue(first["build"]["written"])
                    self.assertEqual(first["build"]["reason"], "created")
                    self.assertEqual(len(spawned), 1)
                    cmd, kwargs, proc = spawned[0]
                    self.assertEqual(cmd[0], str(self.root / "node"))
                    self.assertEqual(cmd[1], str(self.engine_dir / "mcp-server.js"))
                    self.assertEqual(cmd[2:4], ["--http", str(first["stage"]["port"])])
                    self.assertEqual(kwargs["env"]["KUNPENG_DIRECTOR_HOME"], str(service.dir_for("ep-golden")))
                    self.assertTrue(Path(service.dir_for("ep-golden") / "stage.log").is_file())

                    second = service.open_stage("ep-golden")
                    self.assertEqual(len(spawned), 1)
                    self.assertTrue(second["build"]["skipped"])
                    self.assertTrue(second["stage"]["running"])

                    stopped = service.stop_stage("ep-golden")
                    self.assertFalse(stopped["stage"]["running"])
                    self.assertTrue(proc.terminated)
                    self.assertIsNone(service._live_entry("ep-golden"))

                    started = service.open_stage("ep-golden")
                    self.assertEqual(len(spawned), 2)
                    self.assertTrue(started["build"]["skipped"])
                    service.stop_all()
                    self.assertFalse(spawned[1][2].terminated is False)

    def test_spawn_failure_and_timeout(self) -> None:
        service = self._service(node_bin=str(self.root / "node"), start_timeout=1.0)

        class DeadProc:
            pid = 9999
            def __init__(self, code):
                self.code = code
                self.returncode = code
                self.terminated = False
            def poll(self):
                return self.code
            def terminate(self):
                self.terminated = True
                self.code = 0
                self.returncode = 0
            def wait(self, timeout=None):
                return self.code
            def kill(self):
                self.code = -9
                self.returncode = -9

        with mock.patch.object(service, "_probe_node", return_value={"available": True, "path": str(self.root / "node"), "version": "v22.0.0", "reason": ""}):
            with mock.patch("darkroom.previs.subprocess.Popen", return_value=DeadProc(1)):
                with self.assertRaises(previs.PrevisUnavailable) as ctx:
                    service.open_stage("ep-golden")
            self.assertIn("提前退出", str(ctx.exception))
            self.assertIsNone(service._live_entry("ep-golden"))

            hanging = DeadProc(None)
            with mock.patch("darkroom.previs.subprocess.Popen", return_value=hanging):
                with mock.patch.object(service, "_health_ok", return_value=False):
                    with self.assertRaises(previs.PrevisUnavailable) as ctx:
                        service.open_stage("ep-golden")
            self.assertIn("超时", str(ctx.exception))
            self.assertTrue(hanging.terminated)
            self.assertIsNone(service._live_entry("ep-golden"))


class PrevisApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix="darkroom-previs-api-")
        cls.vault = Path(cls.tmp.name) / "vault"
        shutil.copytree(GOLDEN_FIXTURE, cls.vault, ignore=shutil.ignore_patterns(".DS_Store"))
        cls.port = free_port()
        env = os.environ.copy()
        env.update({
            "ARK_API_KEY": "local-test-key-not-real",
            "DEEPSEEK_API_KEY": "local-test-key-not-real",
            "BANZHUAN_JOB_WORKER": "0",
            "BANZHUAN_VAULT": str(cls.vault),
        })
        cls.proc = subprocess.Popen(
            [sys.executable, "server.py", "--no-browser", "--no-seed", "--port", str(cls.port)],
            cwd=ROOT,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
        )
        cls.opener = _opener()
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
        try:
            cls.request("POST", "/api/episodes/ep-golden/previs/stop", {})
        except Exception:
            pass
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
            with cls.opener.open(req, timeout=25) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_01_state_csp_and_unknown_episode(self) -> None:
        status, data = self.request("GET", "/api/episodes/ep-golden/previs")
        self.assertEqual(status, 200)
        current = data["previs"]
        self.assertEqual(current["status"], "none")
        self.assertEqual(current["plannedSceneCount"], 2)
        self.assertEqual(current["plannedTotalSeconds"], 15.0)
        self.assertEqual(current["engine"]["name"], "kunpeng-director")
        self.assertEqual(current["engine"]["version"], "0.2.0")
        self.assertEqual(current["engine"]["license"], "MIT")
        self.assertFalse(current["stage"]["running"])

        with self.opener.open(self.base + "/", timeout=5) as response:
            csp = response.headers.get("Content-Security-Policy", "")
            html = response.read().decode("utf-8")
        self.assertIn("frame-src http://127.0.0.1:*", csp)
        self.assertIn("film-previs-open", html)
        self.assertIn("film-previs-stage", html)

        status, data = self.request("GET", "/api/episodes/no-such-episode/previs")
        self.assertEqual(status, 404)
        self.assertIn("error", data)

        status, data = self.request("POST", "/api/episodes/ep-golden/previs/stop", {})
        self.assertEqual(status, 200)
        self.assertFalse(data["previs"]["stage"]["running"])

    def test_02_real_sidecar_lifecycle_if_node_available(self) -> None:
        status, data = self.request("GET", "/api/episodes/ep-golden/previs")
        self.assertEqual(status, 200)
        engine = data["previs"]["engine"]
        if not engine.get("available"):
            self.skipTest(f"本机没有 Node.js 20+，跳过真实 sidecar 集成：{engine.get('reason')}")

        try:
            status, data = self.request("POST", "/api/episodes/ep-golden/previs", {})
            self.assertEqual(status, 201)
            current = data["previs"]
            self.assertEqual(current["status"], "ready")
            self.assertTrue(current["stage"]["running"])
            self.assertTrue(current["stage"]["url"].startswith("http://127.0.0.1:"))
            self.assertTrue(current["build"]["written"])
            self.assertEqual(current["build"]["reason"], "created")

            stage_url = current["stage"]["url"]
            with self.opener.open(stage_url + "api/health", timeout=5) as response:
                health = json.loads(response.read().decode("utf-8"))
            self.assertTrue(health["ok"])
            with self.opener.open(stage_url + "api/project", timeout=5) as response:
                remote = json.loads(response.read().decode("utf-8"))
            self.assertEqual(remote["project"]["id"], "previs-ep-golden")
            self.assertEqual(remote["health"]["project_issues"], [])
            self.assertEqual(remote["health"]["plan_issues"], [])

            status, again = self.request("POST", "/api/episodes/ep-golden/previs", {})
            self.assertEqual(status, 201)
            self.assertTrue(again["build"]["skipped"])
            self.assertEqual(again["previs"]["stage"]["port"], current["stage"]["port"])

            status, rebuilt = self.request("POST", "/api/episodes/ep-golden/previs/rebuild", {})
            self.assertEqual(status, 200)
            self.assertTrue(rebuilt["build"]["written"])
            self.assertTrue(rebuilt["build"]["backup"].startswith("backups/"))
            self.assertTrue(rebuilt["previs"]["stage"]["running"])

            status, stopped = self.request("POST", "/api/episodes/ep-golden/previs/stop", {})
            self.assertEqual(status, 200)
            self.assertFalse(stopped["previs"]["stage"]["running"])
        finally:
            self.request("POST", "/api/episodes/ep-golden/previs/stop", {})


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""原文世界白模：原文推断、场景/路人/机位布局、状态生命周期、服务与 HTTP 路由。"""

from __future__ import annotations

import json
import math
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

from darkroom import previs, previs_video, previs_world
from darkroom.config import Config
from darkroom.pipeline import EpisodeService
from darkroom.store import Library

ROOT = Path(__file__).resolve().parent.parent
GOLDEN_FIXTURE = ROOT / "tests" / "golden" / "fixture"
DEMO_FILE = ROOT / "docs" / "beat_test_60.json"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def demo_episode() -> dict:
    episode = json.loads(DEMO_FILE.read_text(encoding="utf-8"))
    episode["id"] = "ep0001"
    return episode


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


class WorldInferenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.episode = demo_episode()
        cls.chapter = cls.episode.get("chapter", "")
        cls.payload = previs_world.build_world_payload(cls.episode, cls.chapter, now_ms=0)
        cls.project = cls.payload["project"]
        cls.meta = cls.payload["meta"]
        cls.plan = cls.project["plans"][0]

    def test_demo_chapter_builds_valid_world(self) -> None:
        self.assertTrue(previs_world.world_available(self.episode, self.chapter))
        self.assertEqual(previs.validate_project(self.project), [])

        self.assertTrue(str(self.project["id"]).startswith("previs-world-"))
        self.assertIn("原文世界白模", self.project["name"])
        self.assertEqual(self.project["aspect"], "16:9")
        self.assertEqual(self.project["activePlanId"], "plan-world")
        self.assertEqual(len(self.plan["shots"]), 10)

        self.assertEqual(self.meta["mode"], "chapter-world")
        self.assertEqual(self.meta["adapter"], "darkroom.previs.world/1")
        self.assertEqual(self.meta["engine"]["name"], "kunpeng-director")
        self.assertEqual(self.meta["engine"]["version"], "0.2.0")
        self.assertEqual(self.meta["engine"]["license"], "MIT")
        self.assertEqual(self.meta["episodeId"], "ep0001")
        self.assertEqual(self.meta["title"], "未熄的余火·集市日")
        self.assertEqual(self.meta["chapterTitle"], "第1章 未熄的余火")
        self.assertEqual(self.meta["sceneCount"], 10)
        self.assertEqual(self.meta["totalSeconds"], 60.0)
        self.assertEqual(len(self.meta["sourceDigest"]), 32)
        self.assertEqual(self.meta["warnings"], [])

        world = self.meta["world"]
        self.assertEqual([z["key"] for z in world["zones"]], ["market", "street", "association", "industrial"])
        self.assertEqual(world["cast"], ["莉娜", "面包商贩", "报童"])
        self.assertEqual(world["props"], ["黑面包", "铜鹿", "显示面板", "报纸", "魔导步行机"])
        self.assertEqual(world["passerCount"], 8)
        self.assertEqual(len(world["passersby"]), 8)
        for passer in world["passersby"]:
            self.assertTrue(passer["id"].startswith("passer-"))
            self.assertTrue(passer["name"])
            self.assertTrue(passer["lane"])
            self.assertGreater(passer["speed"], 0.0)
            self.assertLessEqual(passer["speed"], 2.0)
        self.assertEqual(len(world["beats"]), 5)
        self.assertEqual(sum(beat["shotCount"] for beat in world["beats"]), 10)

        scenes = self.meta["scenes"]
        self.assertEqual(len(scenes), 10)
        cursor = 0.0
        for index, scene in enumerate(scenes):
            self.assertEqual(scene["shotId"], f"shot-{index + 1:02d}")
            self.assertEqual(scene["contractSource"], "chapter-world")
            self.assertAlmostEqual(scene["startSec"], cursor, places=3)
            cursor += scene["durationSec"]
            self.assertTrue(str(scene["caption"]).strip())
            self.assertNotIn("第1章", scene["caption"])
            self.assertTrue(scene["shotSize"])
            self.assertIn(scene["cameraMove"], previs_video.CAMERA_MOVE_LABELS)
            self.assertIn(scene["engineCameraMove"], previs.CAMERA_MOVES)
            self.assertTrue(scene["title"])
        self.assertAlmostEqual(cursor, 60.0, places=3)
        self.assertEqual(
            [scene["title"].split(" · ")[-1] for scene in scenes],
            [
                "集市建立镜头",
                "摊前对话",
                "离开集市",
                "长街行走",
                "步行机走过",
                "召唤显示面板",
                "报童卖报",
                "读报前行",
                "走向协会",
                "协会远景",
            ],
        )

    def test_camera_moves_and_passers_walk_in_shots(self) -> None:
        shots = self.plan["shots"]
        elements = {item["id"]: item for item in self.project["elements"]}
        self.assertEqual(elements["cast-5a4a821f"]["name"], "莉娜")
        self.assertEqual(elements["cast-5a4a821f"]["kind"], "mannequin")
        self.assertEqual(elements["cast-5a4a821f"]["identitySource"], "temporary")
        kinds_by_name = {item["name"]: item["kind"] for item in self.project["elements"]}
        self.assertEqual(kinds_by_name["黑面包"], "box")
        self.assertEqual(kinds_by_name["铜鹿"], "box")
        self.assertEqual(kinds_by_name["显示面板"], "wall")
        self.assertEqual(kinds_by_name["报纸"], "wall")
        self.assertEqual(kinds_by_name["魔导步行机"], "cylinder")
        for passer in self.meta["world"]["passersby"]:
            self.assertIn(passer["id"], elements)
            self.assertEqual(elements[passer["id"]]["kind"], "mannequin")

        moving_shots = 0
        for shot in shots:
            keyframes = shot["cameraKeyframes"]
            self.assertGreaterEqual(len(keyframes), 2)
            first, last = keyframes[0], keyframes[-1]
            self.assertAlmostEqual(first["timeSec"], 0.0, places=3)
            self.assertAlmostEqual(last["timeSec"], shot["durationSec"], places=3)
            self.assertEqual(shot["cameraEnd"]["position"], last["position"])
            self.assertEqual(shot["cameraEnd"]["target"], last["target"])
            self.assertEqual(shot["position"], {"x": first["position"]["x"], "y": first["position"]["y"], "z": first["position"]["z"]})
            if (
                abs(first["position"]["x"] - last["position"]["x"]) > 0.05
                or abs(first["position"]["y"] - last["position"]["y"]) > 0.05
                or abs(first["position"]["z"] - last["position"]["z"]) > 0.05
            ):
                moving_shots += 1
            passer_actions = [action for action in shot["actions"] if action["elementId"].startswith("passer-")]
            self.assertGreaterEqual(len(passer_actions), 4)
            for action in passer_actions:
                self.assertEqual(action["action"], "walk")
                self.assertGreaterEqual(action["from"]["y"], 0.0)
                self.assertGreaterEqual(action["to"]["y"], 0.0)
                distance = (
                    (action["to"]["x"] - action["from"]["x"]) ** 2
                    + (action["to"]["z"] - action["from"]["z"]) ** 2
                ) ** 0.5
                self.assertGreaterEqual(distance, 0.15)
                self.assertLessEqual(distance / max(0.01, action["durationSec"]), 6.0)
            visible_passers = [
                key
                for key, state in shot["elementStates"].items()
                if key.startswith("passer-") and state.get("visible")
            ]
            self.assertEqual(len(visible_passers), 8)
        self.assertGreaterEqual(moving_shots, 8)
        # 长街行走镜头使用多关键帧，绕行弧线
        self.assertGreaterEqual(len(shots[3]["cameraKeyframes"]), 3)
        self.assertGreaterEqual(len(shots[9]["cameraKeyframes"]), 3)

        by_shot = {shot["id"]: shot for shot in shots}
        self.assertEqual(
            [(a["elementId"], a["action"]) for a in by_shot["shot-02"]["actions"] if a["elementId"].startswith("cast-")][:1],
            [("cast-5a4a821f", "speak")],
        )
        shot_05_prop_actions = [
            a for a in by_shot["shot-05"]["actions"] if a["elementId"] == "prop-mech"
        ]
        self.assertEqual(shot_05_prop_actions[0]["action"], "walk")
        self.assertTrue(by_shot["shot-06"]["elementStates"]["prop-panel"]["visible"])
        shot_07_actions = [
            (a["elementId"], a["action"]) for a in by_shot["shot-07"]["actions"]
        ]
        self.assertIn(("cast-46c4d312", "speak"), shot_07_actions)
        self.assertIn(("cast-5a4a821f", "read"), shot_07_actions)

    def test_news_paper_sits_on_stand_and_clears_newsboy_shot_sightline(self) -> None:
        elements = {item["id"]: item for item in self.project["elements"]}
        paper = elements["prop-paper"]["position"]
        stand = elements["world-street-newsstand"]["position"]
        self.assertAlmostEqual(paper["x"], 4.3)
        self.assertAlmostEqual(paper["y"], 1.48)
        self.assertAlmostEqual(paper["z"], -20.9)
        self.assertLess(math.hypot(paper["x"] - stand["x"], paper["z"] - stand["z"]), 1.5)

        shot = next(item for item in self.plan["shots"] if item["id"] == "shot-07")
        frames = shot["cameraKeyframes"] + [
            {"position": shot["cameraEnd"]["position"], "target": shot["cameraEnd"]["target"]}
        ]

        def segment_distance(px: float, pz: float, ax: float, az: float, bx: float, bz: float) -> float:
            dx, dz = bx - ax, bz - az
            if dx == 0 and dz == 0:
                return math.hypot(px - ax, pz - az)
            t = max(0.0, min(1.0, ((px - ax) * dx + (pz - az) * dz) / (dx * dx + dz * dz)))
            return math.hypot(px - (ax + t * dx), pz - (az + t * dz))

        for frame in frames:
            position, target = frame["position"], frame["target"]
            distance = segment_distance(
                paper["x"], paper["z"],
                position["x"], position["z"], target["x"], target["z"],
            )
            self.assertGreater(distance, 0.9, f"报纸道具遮挡机位视线: {frame}")

    def test_first_market_beat_captions_and_exchange_actions_follow_source(self) -> None:
        scenes = {scene["shotId"]: scene for scene in self.meta["scenes"]}
        self.assertIn("摔在木板摊上", scenes["shot-01"]["caption"])
        self.assertNotIn("转身离开了集市", scenes["shot-01"]["caption"])
        self.assertIn("商贩冷冷开口", scenes["shot-02"]["caption"])
        self.assertIn("两个铜鹿", scenes["shot-02"]["caption"])
        self.assertNotIn("转身离开了集市", scenes["shot-02"]["caption"])
        self.assertIn("转身离开了集市", scenes["shot-03"]["caption"])
        self.assertNotIn("两个铜鹿", scenes["shot-03"]["caption"])
        self.assertNotIn("围观", scenes["shot-03"]["caption"])

        by_shot = {shot["id"]: shot for shot in self.plan["shots"]}
        names = {item["id"]: item["name"] for item in self.project["elements"]}
        leave_actions = [
            (names[action["elementId"]], action["action"], action["startSec"], action["durationSec"], action)
            for action in by_shot["shot-03"]["actions"]
            if action["elementId"].startswith("cast-")
        ]
        lead_actions = [item for item in leave_actions if item[0] == "莉娜"]
        self.assertEqual([item[1] for item in lead_actions[:2]], ["receive", "walk"])
        receive = lead_actions[0]
        walk = lead_actions[1]
        self.assertGreaterEqual(walk[2], receive[2] + receive[3] - 0.001)
        self.assertGreater(walk[2], 0.5)
        self.assertGreater(walk[3], 1.0)
        self.assertLess(walk[4]["to"]["z"], walk[4]["from"]["z"])
        vendor_actions = [(item[1], item[2], item[3]) for item in leave_actions if item[0] == "面包商贩"]
        self.assertIn("hand-over", [item[0] for item in vendor_actions])
        self.assertAlmostEqual(vendor_actions[0][1], receive[2], places=3)

        world = self.meta["world"]
        lead = world["lead"]
        self.assertEqual(lead["name"], "莉娜")
        self.assertEqual(lead["elementId"], "cast-5a4a821f")
        self.assertEqual(lead["role"], "lead")
        self.assertEqual(
            {item["name"]: item["role"] for item in world["castRoles"]},
            {"莉娜": "lead", "面包商贩": "vendor", "报童": "newsboy"},
        )
        self.assertEqual(self.meta["controlSource"], "chapter-text")
        self.assertEqual(self.meta["storyboardSceneCount"], 0)

    def test_deterministic_layout_and_digest(self) -> None:
        other = previs_world.build_world_payload(self.episode, self.chapter, now_ms=0)
        self.assertEqual(previs.project_digest(self.project), previs.project_digest(other["project"]))
        self.assertEqual(self.meta["sourceDigest"], other["meta"]["sourceDigest"])
        self.assertEqual(self.meta["scenes"], other["meta"]["scenes"])
        self.assertEqual(self.meta["world"], other["meta"]["world"])

    def test_chapter_only_input_infers_zones_cast_props_and_beats(self) -> None:
        chapter = (
            "第3章 测试的清晨\n\n"
            "奥斯尔洛集市上人声鼎沸，面包摊前挤满了赶集的妇人。莉娜攥着两枚铜鹿，盯着木板上的黑面包，"
            "摊主冷冷地看了她一眼。\n\n"
            "她转身走进长街，石板路两侧的房屋投下长长的影子。一名报童挥舞着报纸从身边跑过："
            "“号外！魔女协会发布新的考试通告！”\n\n"
            "街尾尽头，魔女协会塔高耸入云。莉娜抬头望向塔顶，握紧了拳头，决心在天黑之前赶到那里。\n"
        )
        episode = {"id": "ep-plain", "title": "无结构测试", "ratio": "16:9", "targetSeconds": 24, "chapter": chapter}
        self.assertTrue(previs_world.world_available(episode))
        plan = previs_world.infer_world(episode, chapter)
        self.assertEqual([zone["key"] for zone in plan["zones"]], ["market", "street", "association"])
        self.assertTrue(any(item["role"] == "lead" and item["name"] == "莉娜" for item in plan["cast"]))
        self.assertEqual({item["name"] for item in plan["props"]}, {"报纸", "黑面包", "铜鹿"})
        self.assertEqual([beat["zone_key"] for beat in plan["beats"]], ["market", "street", "association"])
        self.assertIn("news", [spec["template"] for spec in plan["shotSpecs"]])
        self.assertIn("wide_assoc", [spec["template"] for spec in plan["shotSpecs"]])

        payload = previs_world.build_world_payload(episode, chapter, now_ms=0)
        self.assertEqual(previs.validate_project(payload["project"]), [])
        meta = payload["meta"]
        self.assertEqual(meta["title"], "无结构测试")
        self.assertEqual(meta["chapterTitle"], "第3章 测试的清晨")
        self.assertEqual(meta["totalSeconds"], 24.0)
        self.assertEqual(meta["sceneCount"], len(meta["scenes"]))
        self.assertGreaterEqual(meta["sceneCount"], 5)
        self.assertEqual({scene["zone"] for scene in meta["scenes"]}, {"market", "street", "association"})
        self.assertEqual(meta["warnings"], [])

    def test_missing_source_is_unavailable(self) -> None:
        episode = {"id": "ep-empty", "title": "空集"}
        self.assertFalse(previs_world.world_available(episode))
        self.assertFalse(previs_world.world_available({"id": "ep-empty", "chapter": "   ", "beats": []}))
        with self.assertRaises(ValueError):
            previs_world.build_world_payload(episode, "")
        with tempfile.TemporaryDirectory() as td:
            empty = previs_world.world_state(episode, "", td)
            self.assertFalse(empty["available"])
            self.assertEqual(empty["status"], "unavailable")
            self.assertTrue(empty["warnings"])
            self.assertEqual(empty["sceneCount"], 0)


def storyboard_episode(extra_scenes: list[dict] | None = None) -> dict:
    episode = demo_episode()
    episode["props"] = [
        {"id": "prop-panel", "name": "显示面板"},
        {"id": "prop-bread", "name": "黑面包"},
    ]
    episode["scenes"] = [
        {
            "id": "sc1",
            "title": "摊前争执",
            "selected": True,
            "duration": 4.0,
            "location": "集市摊位",
            "action": "莉娜指着黑面包与商贩争执",
            "dialogue": [
                {"speaker": "莉娜", "line": "两个铜鹿？太贵了！"},
                {"speaker": "面包商贩", "line": "不买就走。"},
            ],
            "contract": {
                "source": "explicit",
                "shotSize": "中景",
                "cameraAngle": "eye_level",
                "focalLengthMm": 50,
                "cameraMove": "push_in",
                "location": {"name": "集市摊位"},
                "cast": [{"name": "莉娜"}, {"name": "面包商贩"}],
                "props": ["黑面包"],
                "action": {
                    "entry": "莉娜走到摊前",
                    "main": "莉娜指着黑面包与商贩争执",
                    "exit": "商贩抱起手臂",
                },
            },
        },
        {
            "id": "sc2",
            "title": "召唤显示面板",
            "selected": True,
            "duration": 5.0,
            "location": "长街",
            "action": "莉娜抬手召唤显示面板",
            "propAssetIds": ["prop-panel"],
            "contract": {
                "source": "explicit",
                "shotSize": "近景",
                "cameraAngle": "low_angle",
                "focalLengthMm": 85,
                "cameraMove": "tilt_up",
                "location": {"name": "长街"},
                "cast": [{"name": "莉娜"}],
                "props": ["显示面板"],
                "action": {"main": "莉娜抬手召唤显示面板"},
            },
        },
        {
            "id": "sc3",
            "title": "接过面包离开集市",
            "selected": True,
            "duration": 3.5,
            "location": "集市",
            "action": "莉娜接过面包转身离开集市",
            "contract": {
                "source": "explicit",
                "shotSize": "中全景",
                "cameraAngle": "side",
                "focalLengthMm": 35,
                "cameraMove": "track",
                "location": {"name": "集市"},
                "cast": [{"name": "莉娜"}, {"name": "面包商贩"}],
                "props": ["黑面包"],
                "action": {"main": "莉娜接过面包转身离开集市"},
            },
        },
    ]
    if extra_scenes:
        episode["scenes"].extend(extra_scenes)
    return episode


class WorldStoryboardControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.episode = storyboard_episode()
        cls.chapter = cls.episode.get("chapter", "")
        cls.payload = previs_world.build_world_payload(cls.episode, cls.chapter, now_ms=0)
        cls.project = cls.payload["project"]
        cls.meta = cls.payload["meta"]
        cls.plan = cls.project["plans"][0]

    def test_storyboard_contracts_drive_duration_caption_action_and_camera(self) -> None:
        self.assertEqual(previs.validate_project(self.project), [])
        self.assertEqual(self.meta["controlSource"], "storyboard")
        self.assertEqual(self.meta["storyboardSceneCount"], 3)
        self.assertEqual(self.meta["sceneCount"], 3)
        self.assertEqual(self.meta["totalSeconds"], 12.5)
        self.assertEqual(self.meta["warnings"], [])
        self.assertEqual(self.meta["world"]["controlSource"], "storyboard")
        self.assertEqual(self.meta["world"]["lead"]["name"], "莉娜")

        scenes = self.meta["scenes"]
        self.assertEqual([scene["shotId"] for scene in scenes], ["shot-01", "shot-02", "shot-03"])
        self.assertEqual([scene["sourceSceneId"] for scene in scenes], ["sc1", "sc2", "sc3"])
        self.assertEqual([scene["durationSec"] for scene in scenes], [4.0, 5.0, 3.5])
        self.assertEqual([scene["startSec"] for scene in scenes], [0.0, 4.0, 9.0])
        self.assertEqual([scene["shotSize"] for scene in scenes], ["中景", "近景", "中全景"])
        self.assertEqual([scene["cameraAngle"] for scene in scenes], ["eye_level", "low_angle", "side"])
        self.assertEqual([scene["cameraMove"] for scene in scenes], ["push_in", "tilt_up", "track"])
        self.assertEqual([scene["engineCameraMove"] for scene in scenes], ["push", "tilt-up", "tracking"])
        self.assertEqual([scene["focalLengthMm"] for scene in scenes], [50.0, 85.0, 35.0])
        self.assertEqual([scene["contractSource"] for scene in scenes], ["explicit", "explicit", "explicit"])
        self.assertEqual([scene["controlSource"] for scene in scenes], ["storyboard"] * 3)
        self.assertEqual([scene["action"] for scene in scenes], ["point", "raise-hand", "receive"])
        self.assertEqual([scene["title"] for scene in scenes], ["摊前争执", "召唤显示面板", "接过面包离开集市"])
        self.assertIn("莉娜：两个铜鹿？太贵了！", scenes[0]["caption"])
        self.assertIn("不买就走", scenes[0]["caption"])
        self.assertIn("抬手召唤显示面板", scenes[1]["caption"])
        self.assertIn("转身离开集市", scenes[2]["caption"])
        self.assertEqual([scene["cast"] for scene in scenes], [["莉娜", "面包商贩"], ["莉娜"], ["莉娜", "面包商贩"]])
        self.assertIn("显示面板", scenes[1]["props"])
        self.assertTrue(all(scene["primaryName"] == "莉娜" for scene in scenes))

        shots = self.plan["shots"]
        self.assertEqual([shot["cameraMove"] for shot in shots], ["push", "tilt-up", "tracking"])
        self.assertEqual([shot["shotScale"] for shot in shots], ["medium", "close-up", "medium"])
        self.assertEqual([shot["durationSec"] for shot in shots], [4.0, 5.0, 3.5])
        self.assertTrue(all(shot["primaryElementId"] == "cast-5a4a821f" for shot in shots))
        self.assertTrue(all(str(shot["notes"]).startswith("分镜契约 sc") for shot in shots))

        names = {item["id"]: item["name"] for item in self.project["elements"]}
        shot_01_lead = [
            action["action"] for action in shots[0]["actions"] if action["elementId"] == "cast-5a4a821f"
        ]
        self.assertEqual(shot_01_lead, ["point"])
        self.assertNotIn(
            "hand-over",
            [action["action"] for action in shots[0]["actions"] if action["elementId"] == "cast-21a7994b"],
        )
        shot_02_lead = [
            action["action"] for action in shots[1]["actions"] if action["elementId"] == "cast-5a4a821f"
        ]
        self.assertEqual(shot_02_lead, ["raise-hand"])
        shot_03_lead = [
            (action["action"], action["startSec"], action["durationSec"])
            for action in shots[2]["actions"]
            if action["elementId"] == "cast-5a4a821f"
        ]
        self.assertEqual([item[0] for item in shot_03_lead[:2]], ["receive", "walk"])
        self.assertGreater(shot_03_lead[1][1], 0.2)
        self.assertTrue(
            any(
                action["elementId"] == "cast-21a7994b" and action["action"] == "hand-over"
                for action in shots[2]["actions"]
            )
        )

        visible = [
            sorted(names[key] for key, state in shot["elementStates"].items() if key.startswith("cast-") and state.get("visible"))
            for shot in shots
        ]
        self.assertEqual(visible, [["莉娜", "面包商贩"], ["莉娜"], ["莉娜", "面包商贩"]])

    def test_hidden_trashed_scenes_keep_digest_and_scene_changes_mark_stale(self) -> None:
        hidden = storyboard_episode(
            extra_scenes=[
                {
                    "id": "sc-hidden",
                    "title": "未勾选镜头",
                    "selected": False,
                    "duration": 9.0,
                    "location": "长街",
                    "action": "莉娜挥手",
                },
                {
                    "id": "sc-trashed",
                    "title": "回收站镜头",
                    "selected": True,
                    "trashed": True,
                    "duration": 8.0,
                    "location": "长街",
                    "action": "莉娜奔跑",
                },
            ]
        )
        payload = previs_world.build_world_payload(hidden, hidden["chapter"], now_ms=0)
        self.assertEqual(previs.validate_project(payload["project"]), [])
        self.assertEqual(payload["meta"]["sceneCount"], 3)
        self.assertEqual(payload["meta"]["storyboardSceneCount"], 3)
        self.assertEqual(payload["meta"]["totalSeconds"], 12.5)
        self.assertEqual(payload["meta"]["sourceDigest"], self.meta["sourceDigest"])
        self.assertNotIn("sc-hidden", [scene["sourceSceneId"] for scene in payload["meta"]["scenes"]])
        self.assertNotIn("sc-trashed", [scene["sourceSceneId"] for scene in payload["meta"]["scenes"]])

        with tempfile.TemporaryDirectory(prefix="darkroom-world-storyboard-") as td:
            out = Path(td) / "world"
            created = previs_world.write_world_project(out, hidden, hidden["chapter"], force=True, now_ms=0)
            self.assertTrue(created["written"])
            ready = previs_world.world_state(hidden, hidden["chapter"], out)
            self.assertEqual(ready["status"], "ready")
            self.assertFalse(ready["stale"])

            edited = json.loads(json.dumps(self.episode))
            edited["scenes"][0]["duration"] = 6.0
            edited["scenes"][0]["dialogue"] = [{"speaker": "莉娜", "line": "一个铜鹿，卖不卖？"}]
            stale = previs_world.world_state(edited, edited["chapter"], out)
            self.assertEqual(stale["status"], "stale")
            self.assertTrue(stale["stale"])
            self.assertNotEqual(stale["digest"], stale["currentDigest"])
            planned = previs_world.build_world_payload(edited, edited["chapter"], now_ms=0)["meta"]
            self.assertEqual(planned["totalSeconds"], 14.5)
            self.assertIn("一个铜鹿", planned["scenes"][0]["caption"])

            rebuilt = previs_world.write_world_project(out, edited, edited["chapter"], force=True, now_ms=0)
            self.assertTrue(rebuilt["written"])
            refreshed = previs_world.world_state(edited, edited["chapter"], out)
            self.assertEqual(refreshed["status"], "ready")
            self.assertEqual(refreshed["totalSeconds"], 14.5)

    def test_storyboard_scene_without_contract_or_duration_falls_back(self) -> None:
        episode = {
            "id": "ep-sb-plain",
            "title": "分镜回退",
            "ratio": "16:9",
            "chapter": self.chapter,
            "scenes": [
                {
                    "id": "s1",
                    "title": "无契约镜头",
                    "selected": True,
                    "location": "长街",
                    "action": "莉娜走向长街",
                }
            ],
        }
        payload = previs_world.build_world_payload(episode, self.chapter, now_ms=0)
        self.assertEqual(previs.validate_project(payload["project"]), [])
        meta = payload["meta"]
        self.assertEqual(meta["controlSource"], "storyboard")
        self.assertEqual(meta["storyboardSceneCount"], 1)
        self.assertEqual(meta["sceneCount"], 1)
        self.assertEqual(meta["totalSeconds"], 3.0)
        self.assertTrue(any("缺少时长" in warning for warning in meta["warnings"]))
        scene = meta["scenes"][0]
        self.assertEqual(scene["durationSec"], 3.0)
        self.assertEqual(scene["contractSource"], "inferred")
        self.assertEqual(scene["controlSource"], "storyboard")
        self.assertEqual(scene["action"], "walk")
        self.assertTrue(scene["shotSize"])
        self.assertTrue(scene["engineCameraMove"])


class PrevisOverrideNormalizeTests(unittest.TestCase):
    def test_valid_override_normalizes_and_rounds(self) -> None:
        raw = {
            "blocking": {"莉娜": {"start": [1.23456, -2.34567], "end": [3, 4], "facing": [0, -1]}},
            "camera": {
                "position": [0.5, 1.8, 8.0],
                "target": [0.0, 1.4, 0.0],
                "endPosition": [0.5, 1.8, 5.0],
                "endTarget": [0.0, 1.4, 0.0],
                "fov": 42,
                "focalLengthMm": 50,
                "cameraMove": "push_in",
                "shotSize": "近景",
                "cameraAngle": "side",
            },
            "actions": [
                {
                    "actor": "莉娜",
                    "action": "receive",
                    "startSec": 0.2,
                    "durationSec": 0.8,
                    "from": [1, 2],
                    "to": [3, 4],
                }
            ],
            "props": {"黑面包": {"visible": True, "position": [0.0, 1.0, 0.0], "rotationY": 30}},
            "passers": {"visible": True, "count": 4, "speedScale": 1.2},
        }
        normalized = previs_world.normalize_previs_override(raw)
        self.assertEqual(normalized["blocking"]["莉娜"]["start"], [1.235, -2.346])
        self.assertEqual(normalized["blocking"]["莉娜"]["end"], [3.0, 4.0])
        self.assertEqual(normalized["camera"]["fov"], 42.0)
        self.assertEqual(normalized["camera"]["cameraMove"], "push_in")
        self.assertEqual(normalized["camera"]["shotSize"], "近景")
        self.assertEqual(normalized["camera"]["cameraAngle"], "side")
        self.assertEqual(normalized["actions"][0]["action"], "receive")
        self.assertEqual(normalized["actions"][0]["startSec"], 0.2)
        self.assertEqual(normalized["props"]["黑面包"]["visible"], True)
        self.assertEqual(normalized["props"]["黑面包"]["rotationY"], 30.0)
        self.assertEqual(normalized["passers"], {"visible": True, "count": 4, "speedScale": 1.2})
        self.assertEqual(previs_world.normalize_previs_override({}), {})

    def test_rejects_invalid_overrides(self) -> None:
        cases = [
            {"unknown": {}},
            {"blocking": {"": {"start": [0, 0]}}},
            {"blocking": {"莉娜": {}}},
            {"blocking": {"莉娜": {"start": [1]}}},
            {"blocking": {"莉娜": {"start": [1, "x"]}}},
            {"blocking": {"莉娜": {"start": [True, 0]}}},
            {"blocking": {"莉娜": {"jump": [0, 0]}}},
            {"camera": {"position": [0, 0.1, 0]}},
            {"camera": {"fov": True}},
            {"camera": {"fov": 9}},
            {"camera": {"focalLengthMm": 301}},
            {"camera": {"cameraMove": "zoom"}},
            {"camera": {"shotSize": "不存在"}},
            {"camera": {"cameraAngle": "sideways"}},
            {"camera": {}},
            {"actions": "x"},
            {"actions": [{"actor": "", "action": "walk"}]},
            {"actions": [{"actor": "莉娜", "action": "fly"}]},
            {"actions": [{"actor": "莉娜", "action": "walk", "startSec": -0.1}]},
            {"actions": [{"actor": "莉娜", "action": "walk", "durationSec": 0.01}]},
            {"actions": [{"actor": "莉娜", "action": "walk", "extra": 1}]},
            {"actions": [{"actor": "莉娜", "action": "walk"}] * 25},
            {"props": {"黑面包": {}}},
            {"props": {"": {"visible": True}}},
            {"props": {"黑面包": {"visible": "yes"}}},
            {"props": {"黑面包": {"position": [0, 31, 0]}}},
            {"props": {"黑面包": {"rotationY": 721}}},
            {"props": {"黑面包": {"scale": 2}}},
            {"passers": {}},
            {"passers": {"count": 25}},
            {"passers": {"count": 2.5}},
            {"passers": {"count": True}},
            {"passers": {"speedScale": 0.05}},
            {"passers": {"visible": 1}},
            {"passers": {"foo": 1}},
        ]
        for raw in cases:
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    previs_world.normalize_previs_override(raw)
        for raw in (None, [], "x", 3):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    previs_world.normalize_previs_override(raw)


class WorldPrevisOverrideTests(unittest.TestCase):
    def _override_episode(self) -> dict:
        episode = storyboard_episode()
        episode["scenes"][0]["previs"] = {
            "blocking": {
                "莉娜": {"start": [2.0, -4.0], "end": [4.0, -6.0], "facing": [0.0, -1.0]},
                "面包商贩": {"start": [-2.0, -3.0], "facing": [2.0, -4.0]},
            },
            "camera": {
                "position": [1.0, 2.0, -1.0],
                "target": [0.0, 1.4, 0.0],
                "endPosition": [1.5, 2.2, -2.0],
                "endTarget": [0.0, 1.4, 0.0],
                "fov": 40,
                "cameraMove": "pull_out",
                "shotSize": "特写",
                "cameraAngle": "low_angle",
            },
            "actions": [
                {"actor": "莉娜", "action": "receive", "startSec": 0.3, "durationSec": 1.0},
                {
                    "actor": "莉娜",
                    "action": "walk",
                    "startSec": 1.5,
                    "durationSec": 2.0,
                    "from": [2.0, -4.0],
                    "to": [4.0, -6.0],
                },
            ],
            "props": {
                "黑面包": {"visible": False, "position": [1.0, 1.2, 2.0], "rotationY": 45},
                "显示面板": {"visible": True, "position": [2.0, 1.5, 3.0], "rotationY": -30},
            },
            "passers": {"visible": False},
        }
        episode["scenes"][1]["previs"] = {
            "blocking": {
                "莉娜": {"start": [0.0, 0.0], "end": [2.0, 0.0]},
                "面包商贩": {"start": [1.0, 1.0]},
            },
            "camera": {"focalLengthMm": 24},
            "passers": {"count": 2, "speedScale": 0.5},
        }
        return episode

    @classmethod
    def setUpClass(cls) -> None:
        cls.episode = cls("test_override_beats_storyboard_contract_for_all_five_fields")._override_episode()
        cls.chapter = cls.episode.get("chapter", "")
        cls.payload = previs_world.build_world_payload(cls.episode, cls.chapter, now_ms=0)
        cls.project = cls.payload["project"]
        cls.meta = cls.payload["meta"]
        cls.plan = cls.project["plans"][0]
        cls.names = {item["id"]: item["name"] for item in cls.project["elements"]}

    def _element_id(self, name: str) -> str:
        return next(key for key, value in self.names.items() if value == name)

    def test_override_beats_storyboard_contract_for_all_five_fields(self) -> None:
        self.assertEqual(previs.validate_project(self.project), [])
        self.assertEqual(self.meta["previsOverrideCount"], 2)
        self.assertEqual(self.payload["plan"]["previsOverrideCount"], 2)
        self.assertIn("白模控制覆盖 2 镜", self.plan["summary"])
        self.assertEqual(self.meta["world"]["previsOverrideCount"], 2)
        self.assertEqual(self.meta["warnings"], [])

        scenes = self.meta["scenes"]
        shots = self.plan["shots"]
        self.assertEqual([scene["previsControlled"] for scene in scenes], [True, True, False])
        self.assertEqual(
            scenes[0]["previsFields"],
            ["blocking", "camera", "actions", "props", "passers"],
        )
        self.assertEqual(scenes[1]["previsFields"], ["blocking", "camera", "passers"])
        self.assertEqual(scenes[0]["passerCount"], 0)
        self.assertEqual(scenes[1]["passerCount"], 2)
        self.assertIn("白模控制覆盖", shots[0]["notes"])
        self.assertIn("白模控制覆盖", shots[1]["notes"])
        self.assertNotIn("白模控制覆盖", shots[2]["notes"])

        lead_id = self._element_id("莉娜")
        vendor_id = self._element_id("面包商贩")
        states0 = shots[0]["elementStates"]
        self.assertEqual(states0[lead_id]["position"], {"x": 2.0, "y": 0.0, "z": -4.0})
        self.assertEqual(states0[vendor_id]["position"], {"x": -2.0, "y": 0.0, "z": -3.0})
        self.assertEqual(
            states0[lead_id]["rotationDeg"]["y"],
            previs_world._yaw_between((2.0, -4.0), (0.0, -1.0)),
        )
        self.assertEqual(
            states0[vendor_id]["rotationDeg"]["y"],
            previs_world._yaw_between((-2.0, -3.0), (2.0, -4.0)),
        )
        passer_ids = [key for key in self.names if key.startswith("passer-")]
        self.assertTrue(all(states0[key]["visible"] is False for key in passer_ids))
        self.assertEqual(
            sum(1 for key in passer_ids if shots[1]["elementStates"][key]["visible"]),
            2,
        )

        lead_actions = [clip["action"] for clip in shots[0]["actions"] if clip["elementId"] == lead_id]
        self.assertEqual(lead_actions, ["receive", "walk"])
        first_clip = next(
            clip for clip in shots[0]["actions"]
            if clip["elementId"] == lead_id and clip["action"] == "receive"
        )
        self.assertEqual(first_clip["startSec"], 0.3)
        self.assertEqual(first_clip["durationSec"], 1.0)
        walk_clip = next(
            clip for clip in shots[0]["actions"]
            if clip["elementId"] == lead_id and clip["action"] == "walk"
        )
        self.assertEqual((walk_clip["startSec"], walk_clip["durationSec"]), (1.5, 2.0))
        self.assertEqual((walk_clip["from"]["x"], walk_clip["from"]["z"]), (2.0, -4.0))
        self.assertEqual((walk_clip["to"]["x"], walk_clip["to"]["z"]), (4.0, -6.0))
        self.assertEqual(scenes[0]["action"], "receive")

        bread_id = self._element_id("黑面包")
        panel_id = self._element_id("显示面板")
        self.assertFalse(states0[bread_id]["visible"])
        self.assertEqual(states0[bread_id]["position"], {"x": 1.0, "y": 1.2, "z": 2.0})
        self.assertEqual(states0[bread_id]["rotationDeg"]["y"], 45.0)
        self.assertTrue(states0[panel_id]["visible"])
        self.assertEqual(states0[panel_id]["position"], {"x": 2.0, "y": 1.5, "z": 3.0})
        self.assertEqual(states0[panel_id]["rotationDeg"]["y"], -30.0)
        self.assertIn("显示面板", scenes[0]["props"])

        card_shot = shots[0]
        self.assertEqual(card_shot["position"], {"x": 1.0, "y": 2.0, "z": -1.0})
        self.assertEqual(card_shot["target"], {"x": 0.0, "y": 1.4, "z": 0.0})
        self.assertEqual(card_shot["cameraMove"], "pull")
        self.assertEqual(card_shot["shotScale"], previs.SHOT_SCALES["特写"])
        self.assertEqual(len(card_shot["cameraKeyframes"]), 2)
        self.assertTrue(all(frame["source"] == "previs" for frame in card_shot["cameraKeyframes"]))
        self.assertEqual(card_shot["cameraKeyframes"][-1]["position"], {"x": 1.5, "y": 2.2, "z": -2.0})
        self.assertEqual(card_shot["cameraKeyframes"][0]["fov"], 40.0)
        self.assertEqual(scenes[0]["shotSize"], "特写")
        self.assertEqual(scenes[0]["cameraAngle"], "low_angle")
        self.assertEqual(scenes[0]["cameraMove"], "pull_out")
        self.assertEqual(scenes[0]["engineCameraMove"], "pull")
        self.assertEqual(scenes[0]["fov"], 40.0)
        self.assertEqual(scenes[0]["focalLengthMm"], previs_world._focal_from_fov(40.0, "16:9"))

        # 第二镜：只改焦距也会按新的光学参数和自动走位重建；override 新增角色强制可见
        states1 = shots[1]["elementStates"]
        self.assertTrue(states1[vendor_id]["visible"])
        self.assertEqual(states1[vendor_id]["position"], {"x": 1.0, "y": 0.0, "z": 1.0})
        self.assertIn("面包商贩", scenes[1]["cast"])
        lead_actions1 = [clip["action"] for clip in shots[1]["actions"] if clip["elementId"] == lead_id]
        self.assertEqual(lead_actions1, ["raise-hand", "walk"])
        auto_walk = next(
            clip for clip in shots[1]["actions"]
            if clip["elementId"] == lead_id and clip["action"] == "walk"
        )
        self.assertEqual(auto_walk["action"], "walk")
        self.assertEqual(auto_walk["startSec"], 0.0)
        self.assertAlmostEqual(auto_walk["durationSec"], 5.0)
        self.assertEqual((auto_walk["from"]["x"], auto_walk["from"]["z"]), (0.0, 0.0))
        self.assertEqual((auto_walk["to"]["x"], auto_walk["to"]["z"]), (2.0, 0.0))
        self.assertEqual(scenes[1]["action"], "walk")
        self.assertEqual(shots[1]["cameraMove"], "static")
        self.assertEqual(scenes[1]["cameraMove"], "fixed")
        self.assertEqual(scenes[1]["engineCameraMove"], "static")
        self.assertEqual(scenes[1]["focalLengthMm"], 24.0)
        self.assertEqual(shots[1]["cameraKeyframes"][0]["fov"], previs._fov_from_focal(24.0, "16:9"))
        self.assertEqual(scenes[1]["fov"], previs._fov_from_focal(24.0, "16:9"))

    def test_invalid_stored_override_is_ignored_with_warning(self) -> None:
        episode = storyboard_episode()
        episode["scenes"][0]["previs"] = {"camera": {"fov": 999}}
        payload = previs_world.build_world_payload(episode, episode["chapter"], now_ms=0)
        self.assertEqual(previs.validate_project(payload["project"]), [])
        self.assertEqual(payload["meta"]["previsOverrideCount"], 0)
        self.assertEqual(payload["meta"]["world"]["previsOverrideCount"], 0)
        self.assertTrue(any("白模控制已忽略" in warning for warning in payload["meta"]["warnings"]))
        scene = payload["meta"]["scenes"][0]
        self.assertFalse(scene["previsControlled"])
        self.assertEqual(scene["previs"], {})
        self.assertEqual(scene["previsFields"], [])
        self.assertNotIn("白模控制覆盖", payload["project"]["plans"][0]["shots"][0]["notes"])

    def test_blocking_end_replaces_contract_moving_action(self) -> None:
        episode = storyboard_episode()
        scene = episode["scenes"][0]
        scene["action"] = "莉娜走向长街"
        scene["contract"]["action"]["main"] = "莉娜走向长街"
        scene["previs"] = {"blocking": {"莉娜": {"start": [2.0, -4.0], "end": [4.0, -6.0]}}}
        payload = previs_world.build_world_payload(episode, episode["chapter"], now_ms=0)
        self.assertEqual(previs.validate_project(payload["project"]), [])
        lead_id = next(
            item["id"] for item in payload["project"]["elements"] if item["name"] == "莉娜"
        )
        lead_actions = [
            clip for clip in payload["project"]["plans"][0]["shots"][0]["actions"]
            if clip["elementId"] == lead_id
        ]
        self.assertEqual([clip["action"] for clip in lead_actions], ["walk"])
        self.assertEqual(
            (lead_actions[0]["from"]["x"], lead_actions[0]["from"]["z"]), (2.0, -4.0)
        )
        self.assertEqual(
            (lead_actions[0]["to"]["x"], lead_actions[0]["to"]["z"]), (4.0, -6.0)
        )

    def test_override_digest_stale_and_hidden_scenes(self) -> None:
        base_digest = previs_world.build_world_payload(
            storyboard_episode(), storyboard_episode()["chapter"], now_ms=0
        )["meta"]["sourceDigest"]
        hidden = storyboard_episode(
            extra_scenes=[
                {
                    "id": "sc-hidden",
                    "title": "未勾选镜头",
                    "selected": False,
                    "duration": 6.0,
                    "location": "长街",
                    "action": "莉娜挥手",
                    "previs": {"passers": {"count": 0}},
                },
                {
                    "id": "sc-trashed",
                    "title": "回收站镜头",
                    "selected": True,
                    "trashed": True,
                    "duration": 6.0,
                    "location": "长街",
                    "action": "莉娜奔跑",
                    "previs": {"camera": {"fov": 30}},
                },
            ]
        )
        hidden_payload = previs_world.build_world_payload(hidden, hidden["chapter"], now_ms=0)
        self.assertEqual(hidden_payload["meta"]["sourceDigest"], base_digest)
        self.assertEqual(hidden_payload["meta"]["previsOverrideCount"], 0)

        episode = self._override_episode()
        with tempfile.TemporaryDirectory(prefix="darkroom-world-override-") as td:
            out = Path(td) / "world"
            created = previs_world.write_world_project(out, episode, self.chapter, now_ms=0)
            self.assertTrue(created["written"])
            ready = previs_world.world_state(episode, self.chapter, out)
            self.assertEqual(ready["status"], "ready")
            self.assertFalse(ready["stale"])
            self.assertEqual(ready["previsOverrideCount"], 2)
            self.assertEqual(ready["world"]["previsOverrideCount"], 2)

            changed = json.loads(json.dumps(episode))
            changed["scenes"][0]["previs"]["passers"] = {"visible": True, "count": 3}
            changed_meta = previs_world.build_world_payload(
                changed, changed["chapter"], now_ms=0
            )["meta"]
            self.assertNotEqual(changed_meta["sourceDigest"], self.meta["sourceDigest"])
            stale = previs_world.world_state(changed, self.chapter, out)
            self.assertEqual(stale["status"], "stale")
            self.assertTrue(stale["stale"])
            self.assertEqual(stale["digest"], self.meta["sourceDigest"])
            self.assertEqual(stale["currentDigest"], changed_meta["sourceDigest"])
            self.assertEqual(stale["previsOverrideCount"], 2)

            rebuilt = previs_world.write_world_project(out, changed, self.chapter, now_ms=0)
            self.assertTrue(rebuilt["written"])
            self.assertTrue(rebuilt["backup"].startswith("backups/"))
            refreshed = previs_world.world_state(changed, self.chapter, out)
            self.assertEqual(refreshed["status"], "ready")
            self.assertEqual(refreshed["previsOverrideCount"], 2)


class WorldPrevisSceneServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-world-scene-svc-")
        self.vault = Path(self.tmp.name) / "vault"
        shutil.copytree(GOLDEN_FIXTURE, self.vault, ignore=shutil.ignore_patterns(".DS_Store"))
        self.config = Config(self.vault)
        self.library = Library(self.config)
        self.service = EpisodeService(self.config, self.library)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_scene_previs_roundtrip_clear_and_reject(self) -> None:
        initial = self.service.scene_previs("ep-golden", "s1")
        self.assertEqual(initial["episodeId"], "ep-golden")
        self.assertEqual(initial["sceneId"], "s1")
        self.assertEqual(initial["previs"], {})
        self.assertFalse(initial["hasOverride"])

        payload = {
            "camera": {"fov": 42, "cameraMove": "push_in"},
            "blocking": {"织雪": {"start": [1, 2], "end": [3, 4]}},
            "passers": {"count": 1},
        }
        saved = self.service.update_scene_previs("ep-golden", "s1", {"previs": payload})
        self.assertTrue(saved["hasOverride"])
        scene = next(item for item in saved["episode"]["scenes"] if item["id"] == "s1")
        self.assertEqual(scene["previs"]["camera"]["fov"], 42.0)
        self.assertEqual(scene["previs"]["camera"]["cameraMove"], "push_in")
        self.assertEqual(scene["previs"]["blocking"]["织雪"]["start"], [1.0, 2.0])
        self.assertEqual(scene["previs"]["passers"], {"count": 1})
        self.assertTrue(scene.get("updated"))
        stored = self.service._load("ep-golden")
        stored_scene = next(item for item in stored["scenes"] if item["id"] == "s1")
        self.assertEqual(stored_scene["previs"]["camera"]["fov"], 42.0)
        fetched = self.service.scene_previs("ep-golden", "s1")
        self.assertTrue(fetched["hasOverride"])
        self.assertEqual(fetched["previs"]["camera"]["fov"], 42.0)

        with self.assertRaises(ValueError) as bad:
            self.service.update_scene_previs("ep-golden", "s1", {"camera": {"fov": 999}})
        self.assertIn("camera.fov", str(bad.exception))
        with self.assertRaises(ValueError) as not_object:
            self.service.update_scene_previs("ep-golden", "s1", "不是对象")
        self.assertIn("必须是 JSON 对象", str(not_object.exception))
        unchanged = self.service.scene_previs("ep-golden", "s1")
        self.assertEqual(unchanged["previs"]["camera"]["fov"], 42.0)
        with self.assertRaises(KeyError):
            self.service.scene_previs("ep-golden", "missing")
        with self.assertRaises(KeyError):
            self.service.update_scene_previs("ep-golden", "missing", {"passers": {"count": 0}})

        for empty in (None, "", {}):
            with self.subTest(empty=empty):
                cleared = self.service.update_scene_previs("ep-golden", "s1", empty)
                self.assertFalse(cleared["hasOverride"])
                scene_cleared = next(item for item in cleared["episode"]["scenes"] if item["id"] == "s1")
                self.assertIn(scene_cleared.get("previs"), (None, {}))
                stored = self.service._load("ep-golden")
                stored_scene = next(item for item in stored["scenes"] if item["id"] == "s1")
                self.assertIn(stored_scene.get("previs"), (None, {}))
                if empty != {}:
                    updated = self.service.update_scene_previs(
                        "ep-golden", "s1", {"previs": payload}
                    )
                    self.assertTrue(updated["hasOverride"])


class WorldStateLifecycleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-world-state-")
        self.out = Path(self.tmp.name) / "world"
        self.episode = demo_episode()
        self.chapter = self.episode.get("chapter", "")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_state_write_backup_unchanged_and_stale(self) -> None:
        initial = previs_world.world_state(self.episode, self.chapter, self.out)
        self.assertTrue(initial["available"])
        self.assertEqual(initial["status"], "none")
        self.assertTrue(initial["stale"] is False or initial["status"] == "none")
        self.assertEqual(initial["plannedSceneCount"], 10)
        self.assertEqual(initial["plannedTotalSeconds"], 60.0)
        self.assertEqual(initial["sceneCount"], 10)
        self.assertEqual(initial["scenes"], [])
        self.assertEqual(initial["world"]["passerCount"], 8)

        created = previs_world.write_world_project(self.out, self.episode, self.chapter, now_ms=0)
        self.assertTrue(created["written"])
        self.assertFalse(created["skipped"])
        self.assertEqual(created["reason"], "created")
        self.assertEqual(created["backup"], "")
        self.assertEqual(len(created["digest"]), 32)
        self.assertTrue((self.out / "project.json").is_file())
        self.assertTrue((self.out / "meta.json").is_file())
        saved_meta = json.loads((self.out / "meta.json").read_text(encoding="utf-8"))
        self.assertEqual(saved_meta["mode"], "chapter-world")
        self.assertEqual(saved_meta["adapter"], "darkroom.previs.world/1")

        ready = previs_world.world_state(self.episode, self.chapter, self.out)
        self.assertEqual(ready["status"], "ready")
        self.assertFalse(ready["stale"])
        self.assertEqual(ready["sceneCount"], 10)
        self.assertEqual(ready["totalSeconds"], 60.0)
        self.assertEqual(len(ready["scenes"]), 10)
        self.assertEqual(ready["digest"], ready["currentDigest"])
        self.assertEqual(ready["world"]["zones"][0]["key"], "market")

        skipped = previs_world.write_world_project(self.out, self.episode, self.chapter, now_ms=0)
        self.assertFalse(skipped["written"])
        self.assertTrue(skipped["skipped"])
        self.assertEqual(skipped["reason"], "unchanged")
        self.assertEqual(skipped["backup"], "")

        rebuilt = previs_world.write_world_project(self.out, self.episode, self.chapter, force=True, now_ms=0)
        self.assertTrue(rebuilt["written"])
        self.assertFalse(rebuilt["skipped"])
        self.assertEqual(rebuilt["reason"], "rebuilt")
        self.assertTrue(rebuilt["backup"].startswith("backups/"))
        backup_dir = self.out / rebuilt["backup"]
        self.assertTrue((backup_dir / "project.json").is_file())
        self.assertTrue((backup_dir / "meta.json").is_file())
        after_rebuild = previs_world.world_state(self.episode, self.chapter, self.out)
        self.assertEqual(after_rebuild["status"], "ready")
        self.assertEqual(after_rebuild["backups"], 1)
        self.assertEqual(after_rebuild["latestBackup"], rebuilt["backup"].split("/")[-1])

        changed_chapter = self.chapter + "\n\n尾声：莉娜把黑面包揣进怀里，走向魔女协会塔的石阶。"
        stale = previs_world.world_state(self.episode, changed_chapter, self.out)
        self.assertEqual(stale["status"], "stale")
        self.assertTrue(stale["stale"])
        self.assertNotEqual(stale["digest"], stale["currentDigest"])
        self.assertEqual(stale["sceneCount"], 10)  # 仍展示磁盘上已保存的工程统计

        updated = previs_world.write_world_project(self.out, self.episode, changed_chapter, now_ms=0)
        self.assertTrue(updated["written"])
        self.assertEqual(updated["reason"], "rebuilt")
        self.assertTrue(updated["backup"].startswith("backups/"))
        refreshed = previs_world.world_state(self.episode, changed_chapter, self.out)
        self.assertEqual(refreshed["status"], "ready")
        self.assertEqual(refreshed["backups"], 2)

    def test_partial_and_corrupt_files_are_stale(self) -> None:
        previs_world.write_world_project(self.out, self.episode, self.chapter, now_ms=0)
        (self.out / "project.json").write_text("{broken", encoding="utf-8")
        broken = previs_world.world_state(self.episode, self.chapter, self.out)
        self.assertEqual(broken["status"], "stale")
        self.assertTrue(broken["stale"])
        (self.out / "meta.json").unlink()
        missing_meta = previs_world.world_state(self.episode, self.chapter, self.out)
        self.assertEqual(missing_meta["status"], "stale")


class _FakeEpisodes:
    def __init__(self, episode: dict, chapter: str) -> None:
        self.episode = episode
        self.chapter = chapter

    def get(self, episode_id: str) -> dict:
        if episode_id != self.episode.get("id"):
            raise KeyError("漫剧项目不存在")
        return self.episode

    def chapter_text(self, episode_id: str) -> str:
        return self.chapter


class _FakeProc:
    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.returncode = None
        self.terminated = False
        self.killed = False

    def poll(self):
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = 0

    def wait(self, timeout=None):
        return self.returncode or 0

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9


class WorldPrevisServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-world-svc-")
        self.root = Path(self.tmp.name)
        self.engine_dir = self.root / "engine" / "dist"
        (self.engine_dir / "web").mkdir(parents=True)
        (self.engine_dir / "mcp-server.js").write_text("// fake\n", encoding="utf-8")
        (self.engine_dir / "web" / "index.html").write_text("<html></html>", encoding="utf-8")
        self.config = SimpleNamespace(project_root=self.root, previs_dir=self.root / "vault-previs")
        self.episode = demo_episode()
        self.episodes = _FakeEpisodes(self.episode, self.episode["chapter"])
        self.spawned: list[tuple] = []
        self.procs: list[_FakeProc] = []

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _service(self) -> previs.PrevisService:
        return previs.PrevisService(
            self.config,
            self.episodes,
            node_bin=str(self.root / "node"),
            engine_path=self.engine_dir / "mcp-server.js",
        )

    def _fake_popen(self, cmd, **kwargs):
        proc = _FakeProc(5000 + len(self.procs))
        self.procs.append(proc)
        self.spawned.append((cmd, kwargs, proc))
        return proc

    def test_world_stage_uses_separate_dir_and_reuses_process(self) -> None:
        service = self._service()
        try:
            with mock.patch.object(
                service,
                "_probe_node",
                return_value={"available": True, "path": str(self.root / "node"), "version": "v22.22.2", "reason": ""},
            ):
                with mock.patch("darkroom.previs.subprocess.Popen", side_effect=self._fake_popen):
                    with mock.patch.object(service, "_health_ok", return_value=True):
                        current = service.open_stage("ep0001", mode="chapter-world")
                        world = current["world"]
                        self.assertEqual(world["status"], "ready")
                        self.assertTrue(world["stage"]["running"])
                        self.assertTrue(world["stage"]["url"].startswith("http://127.0.0.1:"))
                        self.assertEqual(world["sceneCount"], 10)
                        self.assertEqual(world["totalSeconds"], 60.0)
                        self.assertEqual(world["world"]["passerCount"], 8)
                        self.assertEqual(len(world["scenes"]), 10)
                        self.assertTrue(current["build"]["written"])
                        self.assertEqual(current["build"]["reason"], "created")
                        self.assertTrue(world["build"]["written"])
                        self.assertEqual(current["mode"], "chapter-world")
                        self.assertFalse(current["stage"]["running"])
                        self.assertEqual(len(self.spawned), 1)

                        cmd, kwargs, proc = self.spawned[0]
                        self.assertEqual(cmd[0], str(self.root / "node"))
                        self.assertEqual(cmd[1], str(self.engine_dir / "mcp-server.js"))
                        self.assertEqual(cmd[2:4], ["--http", str(world["stage"]["port"])])
                        world_dir = service.world_dir_for("ep0001")
                        self.assertEqual(kwargs["env"]["KUNPENG_DIRECTOR_HOME"], str(world_dir))
                        self.assertEqual(world_dir, service.dir_for("ep0001") / "world")
                        self.assertTrue((world_dir / "project.json").is_file())
                        self.assertTrue((world_dir / "meta.json").is_file())
                        self.assertFalse((service.dir_for("ep0001") / "project.json").exists())
                        self.assertIn("ep0001::world", service._stages)

                        again = service.open_stage("ep0001", mode="chapter-world")
                        self.assertTrue(again["world"]["build"]["skipped"])
                        self.assertEqual(again["world"]["stage"]["port"], world["stage"]["port"])
                        self.assertEqual(len(self.spawned), 1)

                        state = service.state("ep0001")
                        self.assertEqual(state["mode"], "chapter-world")
                        self.assertTrue(state["world"]["stage"]["running"])
                        self.assertFalse(state["stage"]["running"])

                        rebuilt = service.open_stage("ep0001", force=True, mode="chapter-world")
                        self.assertTrue(rebuilt["build"]["written"])
                        self.assertTrue(rebuilt["build"]["backup"].startswith("backups/"))
                        self.assertTrue(rebuilt["world"]["stage"]["running"])
                        self.assertEqual(len(self.spawned), 1)

                        # 再挂一个独立舞台条目，stop_all 应清理所有 key
                        other_proc = _FakeProc(5999)
                        service._stages["ep0001"] = {
                            "proc": other_proc,
                            "port": 1,
                            "url": "http://127.0.0.1:1/",
                            "home": str(service.dir_for("ep0001")),
                            "logPath": "",
                            "log": None,
                            "startedAt": time.time(),
                        }
                        service.stop_all()
                        self.assertTrue(proc.terminated)
                        self.assertTrue(other_proc.terminated)
                        self.assertEqual(service._stages, {})
                        stopped = service.state("ep0001")
                        self.assertFalse(stopped["world"]["stage"]["running"])
                        self.assertFalse(stopped["stage"]["running"])
        finally:
            service.stop_all()

    def test_stop_stage_world_only(self) -> None:
        service = self._service()
        try:
            with mock.patch.object(
                service,
                "_probe_node",
                return_value={"available": True, "path": str(self.root / "node"), "version": "v22.22.2", "reason": ""},
            ):
                with mock.patch("darkroom.previs.subprocess.Popen", side_effect=self._fake_popen):
                    with mock.patch.object(service, "_health_ok", return_value=True):
                        service.open_stage("ep0001", mode="chapter-world")
                        stopped = service.stop_stage("ep0001", mode="chapter-world")
                        self.assertFalse(stopped["world"]["stage"]["running"])
                        self.assertTrue(self.procs[0].terminated)
                        self.assertIsNone(service._live_entry("ep0001::world"))
        finally:
            service.stop_all()

    def test_chapter_text_falls_back_to_inline_chapter(self) -> None:
        class BrokenEpisodes:
            def get(self, episode_id):
                return {"id": "ep0001", "chapter": "内联原文"}

            def chapter_text(self, episode_id):
                raise OSError("no chapter file")

        service = previs.PrevisService(
            self.config, BrokenEpisodes(), node_bin=str(self.root / "node"), engine_path=self.engine_dir / "mcp-server.js"
        )
        self.assertEqual(service._chapter_text_for({"chapter": "内联原文"}, "ep0001"), "内联原文")
        self.assertTrue(hasattr(service, "world_dir_for"))
        self.assertNotEqual(service.world_dir_for("ep0001"), service.dir_for("ep0001"))


class WorldFrontendMarkupTests(unittest.TestCase):
    def test_frontend_contains_world_previs_entry(self) -> None:
        index_html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        film_js = (ROOT / "web" / "assets" / "modules" / "film.js").read_text(encoding="utf-8")
        events_js = (ROOT / "web" / "assets" / "modules" / "events.js").read_text(encoding="utf-8")
        styles_css = (ROOT / "web" / "assets" / "styles.css").read_text(encoding="utf-8")
        for marker in (
            "film-previs-world-open",
            "film-previs-world-rebuild",
            "film-previs-world-stop",
            "film-previs-world-summary",
            "film-previs-world-stage",
            "film-previs-world-new-window",
            "原文世界白模",
            "film-previs-control",
            "film-previs-control-scene",
            "film-previs-control-save",
            "film-previs-control-clear",
            "film-previs-control-fields",
            "白模控制",
        ):
            self.assertIn(marker, index_html)
        for marker in (
            "renderFilmWorldPrevis",
            "openFilmWorldPrevis",
            "stopFilmWorldPrevis",
            "renderFilmPrevisControl",
            "saveFilmScenePrevis",
            "clearFilmScenePrevis",
            "addFilmPrevisControlRow",
            "filmPrevisCollectPayload",
            "/previs/world",
            "/rebuild",
            "/previs/world/stop",
            "/scenes/${encodeURIComponent(sceneId)}/previs",
            "filmPrevisControl",
        ):
            self.assertIn(marker, film_js)
        for marker in (
            "openFilmWorldPrevis",
            "stopFilmWorldPrevis",
            "saveFilmScenePrevis",
            "clearFilmScenePrevis",
            "addFilmPrevisControlRow",
            "#film-previs-world-open",
            "#film-previs-world-rebuild",
            "#film-previs-world-stop",
            "#film-previs-control-scene",
            "#film-previs-control-save",
            "#film-previs-control-clear",
            "#film-previs-control-fields",
            "data-previs-add",
            "data-previs-remove",
        ):
            self.assertIn(marker, events_js)
        self.assertIn(".film-previs-world", styles_css)
        self.assertIn(".film-previs-control", styles_css)
        store_js = (ROOT / "web" / "assets" / "modules" / "store.js").read_text(encoding="utf-8")
        self.assertIn("previsControl", store_js)
        self.assertIn("filmPrevisControl", film_js)


class WorldPrevisApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix="darkroom-world-api-")
        cls.vault = Path(cls.tmp.name) / "vault"
        shutil.copytree(GOLDEN_FIXTURE, cls.vault, ignore=shutil.ignore_patterns(".DS_Store"))
        (cls.vault / "episodes").mkdir(parents=True, exist_ok=True)
        (cls.vault / "chapters").mkdir(parents=True, exist_ok=True)
        episode = demo_episode()
        (cls.vault / "episodes" / "ep0001.json").write_text(
            json.dumps(episode, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (cls.vault / "chapters" / "ep0001.md").write_text(episode["chapter"], encoding="utf-8")
        story = storyboard_episode()
        story["id"] = "ep-story"
        (cls.vault / "episodes" / "ep-story.json").write_text(
            json.dumps(story, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        cls.port = free_port()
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
            cls.request("POST", "/api/episodes/ep0001/previs/world/stop", {})
        except Exception:
            pass
        try:
            cls.request("POST", "/api/episodes/ep0001/previs/stop", {})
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
            with cls.opener.open(req, timeout=30) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_01_state_and_page_expose_world_previs(self) -> None:
        status, data = self.request("GET", "/api/episodes/ep0001/previs")
        self.assertEqual(status, 200)
        current = data["previs"]
        self.assertEqual(current["engine"]["name"], "kunpeng-director")
        world = current["world"]
        self.assertTrue(world["available"])
        self.assertEqual(world["plannedSceneCount"], 10)
        self.assertEqual(world["plannedTotalSeconds"], 60.0)
        self.assertEqual(world["status"], "none")
        self.assertEqual(len(world["world"]["zones"]), 4)
        self.assertEqual(world["world"]["passerCount"], 8)
        self.assertFalse(world["stage"]["running"])

        with self.opener.open(self.base + "/", timeout=5) as response:
            html = response.read().decode("utf-8")
        self.assertIn("film-previs-world-open", html)
        self.assertIn("film-previs-world-stage", html)
        self.assertIn("原文世界白模", html)

        status, data = self.request("POST", "/api/episodes/no-such-episode/previs/world", {})
        self.assertEqual(status, 404)
        self.assertIn("error", data)

        status, data = self.request("POST", "/api/episodes/ep0001/previs/world/stop", {})
        self.assertEqual(status, 200)
        self.assertFalse(data["previs"]["world"]["stage"]["running"])

    def test_02_real_world_sidecar_lifecycle_if_node_available(self) -> None:
        status, data = self.request("GET", "/api/episodes/ep0001/previs")
        self.assertEqual(status, 200)
        engine = data["previs"]["engine"]
        if not engine.get("available"):
            self.skipTest(f"本机没有 Node.js 20+，跳过真实 sidecar 集成：{engine.get('reason')}")
        try:
            status, data = self.request("POST", "/api/episodes/ep0001/previs/world", {})
            self.assertEqual(status, 201)
            current = data["previs"]
            world = current["world"]
            self.assertEqual(world["status"], "ready")
            self.assertTrue(world["stage"]["running"])
            self.assertTrue(world["stage"]["url"].startswith("http://127.0.0.1:"))
            self.assertTrue(data["build"]["written"])
            self.assertEqual(data["build"]["reason"], "created")
            self.assertEqual(current["mode"], "chapter-world")

            stage_url = world["stage"]["url"]
            with self.opener.open(stage_url, timeout=5) as response:
                page_html = response.read().decode("utf-8")
            self.assertIn("鲲鹏导演台", page_html)
            with self.opener.open(stage_url + "api/project", timeout=5) as response:
                remote = json.loads(response.read().decode("utf-8"))
            project = remote["project"]
            self.assertTrue(str(project["id"]).startswith("previs-world-"))
            self.assertIn("原文世界白模", project["name"])
            self.assertEqual(len(project["plans"][0]["shots"]), 10)
            self.assertEqual(len(project["elements"]), 58)
            self.assertEqual(remote["health"]["project_issues"], [])
            self.assertEqual(remote["health"]["plan_issues"], [])

            status, again = self.request("POST", "/api/episodes/ep0001/previs/world", {})
            self.assertEqual(status, 201)
            self.assertTrue(again["build"]["skipped"])
            self.assertEqual(again["previs"]["world"]["stage"]["port"], world["stage"]["port"])

            status, rebuilt = self.request("POST", "/api/episodes/ep0001/previs/world/rebuild", {})
            self.assertEqual(status, 200)
            self.assertTrue(rebuilt["build"]["written"])
            self.assertTrue(rebuilt["build"]["backup"].startswith("backups/"))
            self.assertTrue(rebuilt["previs"]["world"]["stage"]["running"])

            # 分镜白模目录与世界白模目录互相独立
            self.assertTrue((self.vault / "previs" / "ep0001" / "world" / "project.json").is_file())
            self.assertFalse((self.vault / "previs" / "ep0001" / "project.json").exists())

            status, stopped = self.request("POST", "/api/episodes/ep0001/previs/world/stop", {})
            self.assertEqual(status, 200)
            self.assertFalse(stopped["previs"]["world"]["stage"]["running"])
        finally:
            self.request("POST", "/api/episodes/ep0001/previs/world/stop", {})

    def test_03_scene_previs_override_api_roundtrip(self) -> None:
        status, initial = self.request("GET", "/api/episodes/ep-story/scenes/sc1/previs")
        self.assertEqual(status, 200)
        self.assertEqual(initial["episodeId"], "ep-story")
        self.assertEqual(initial["sceneId"], "sc1")
        self.assertEqual(initial["previs"], {})
        self.assertFalse(initial["hasOverride"])

        payload = {
            "camera": {
                "position": [1.0, 2.0, -1.0],
                "target": [0.0, 1.4, 0.0],
                "fov": 42,
                "cameraMove": "push_in",
                "shotSize": "近景",
            },
            "blocking": {"莉娜": {"start": [2.0, -4.0], "end": [4.0, -6.0]}},
            "props": {"黑面包": {"visible": False}},
            "passers": {"count": 3, "speedScale": 0.8},
        }
        status, saved = self.request(
            "PUT", "/api/episodes/ep-story/scenes/sc1/previs", {"previs": payload}
        )
        self.assertEqual(status, 200, saved)
        self.assertTrue(saved["hasOverride"])
        scene = next(item for item in saved["episode"]["scenes"] if item["id"] == "sc1")
        self.assertEqual(scene["previs"]["camera"]["fov"], 42.0)
        self.assertEqual(scene["previs"]["blocking"]["莉娜"]["end"], [4.0, -6.0])
        self.assertEqual(scene["previs"]["passers"], {"count": 3, "speedScale": 0.8})
        self.assertTrue(scene["contract"]["source"] == "explicit")

        status, fetched = self.request("GET", "/api/episodes/ep-story/scenes/sc1/previs")
        self.assertEqual(status, 200)
        self.assertTrue(fetched["hasOverride"])
        self.assertEqual(fetched["previs"]["camera"]["shotSize"], "近景")

        status, state = self.request("GET", "/api/episodes/ep-story/previs")
        self.assertEqual(status, 200)
        self.assertEqual(state["previs"]["world"]["previsOverrideCount"], 1)
        self.assertEqual(state["previs"]["world"]["world"]["previsOverrideCount"], 1)
        self.assertEqual(state["previs"]["world"]["status"], "none")

        status, bad = self.request(
            "PUT", "/api/episodes/ep-story/scenes/sc1/previs", {"previs": {"camera": {"fov": 5}}}
        )
        self.assertEqual(status, 400)
        self.assertIn("camera.fov", bad["error"])
        status, bad = self.request(
            "PUT", "/api/episodes/ep-story/scenes/sc1/previs", {"previs": "bad"}
        )
        self.assertEqual(status, 400)
        self.assertIn("白模控制必须是 JSON 对象", bad["error"])
        status, unchanged = self.request("GET", "/api/episodes/ep-story/scenes/sc1/previs")
        self.assertEqual(status, 200)
        self.assertEqual(unchanged["previs"]["camera"]["fov"], 42.0)

        status, cleared = self.request("DELETE", "/api/episodes/ep-story/scenes/sc1/previs")
        self.assertEqual(status, 200)
        self.assertFalse(cleared["hasOverride"])
        status, after_clear = self.request("GET", "/api/episodes/ep-story/previs")
        self.assertEqual(status, 200)
        self.assertEqual(after_clear["previs"]["world"]["previsOverrideCount"], 0)

        status, posted = self.request(
            "POST", "/api/episodes/ep-story/scenes/sc2/previs", {"passers": {"visible": False}}
        )
        self.assertEqual(status, 200)
        self.assertTrue(posted["hasOverride"])
        self.assertEqual(posted["previs"], {"passers": {"visible": False}})
        status, _ = self.request("DELETE", "/api/episodes/ep-story/scenes/sc2/previs")
        self.assertEqual(status, 200)

        status, _ = self.request("PUT", "/api/episodes/ep-story/scenes/missing/previs", {})
        self.assertEqual(status, 404)
        status, _ = self.request("DELETE", "/api/episodes/ep-story/scenes/missing/previs")
        self.assertEqual(status, 404)
        status, _ = self.request("GET", "/api/episodes/no-such-episode/scenes/sc1/previs")
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()

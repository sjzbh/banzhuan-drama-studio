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
        ):
            self.assertIn(marker, index_html)
        for marker in (
            "renderFilmWorldPrevis",
            "openFilmWorldPrevis",
            "stopFilmWorldPrevis",
            "/previs/world",
            "/rebuild",
            "/previs/world/stop",
        ):
            self.assertIn(marker, film_js)
        for marker in (
            "openFilmWorldPrevis",
            "stopFilmWorldPrevis",
            "#film-previs-world-open",
            "#film-previs-world-rebuild",
            "#film-previs-world-stop",
        ):
            self.assertIn(marker, events_js)
        self.assertIn(".film-previs-world", styles_css)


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


if __name__ == "__main__":
    unittest.main()

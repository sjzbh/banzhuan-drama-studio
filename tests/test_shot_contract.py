# -*- coding: utf-8 -*-
"""镜头契约（Shot Contract）+ 连续性账本：推导、校验、连续性、首尾帧/参数漂移、
服务方法、质量门与 HTTP 路由。

Run:  python -m unittest tests.test_shot_contract -v
"""

from __future__ import annotations

import copy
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
from pathlib import Path

import requests
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom import shot_contract as sc  # noqa: E402
from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import EpisodeService  # noqa: E402
from darkroom.quality import GATE_LABELS, QualityGateService  # noqa: E402
from darkroom.store import Library  # noqa: E402

GOLDEN_FIXTURE = ROOT / "tests" / "golden" / "fixture"


def png_bytes(color=(240, 240, 240), size=(64, 64)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format="PNG")
    return buffer.getvalue()


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def base_episode() -> dict:
    return {
        "id": "ep-contract",
        "ratio": "16:9",
        "locations": [{"id": "SCN-0001", "name": "面包店"}],
        "props": [{"id": "p1", "name": "戒指"}],
        "cast": [{"name": "织雪", "referenceImageId": "i0001"}],
        "scenes": [],
    }


def base_scene(**overrides) -> dict:
    scene = {
        "id": "s1",
        "title": "递面包",
        "beatId": "b1",
        "sceneAssetId": "SCN-0001",
        "characters": ["织雪"],
        "castRefs": [{"name": "织雪", "lookId": "i0001"}],
        "setting": "雨夜的面包店，玻璃窗外雨丝斜落，柜台上有暖灯",
        "prompt": "中景，织雪站在画面左侧看向右侧，手里拿着黑面包，缓慢推近，逆光",
        "props": [{"name": "黑面包"}],
        "dialogue": [{"speaker": "织雪", "line": "快走！", "delivery": "急切地喊"}],
        "duration": 4,
        "entryState": "站在柜台前",
        "exitState": "转身离开",
        "action": "把黑面包递出去",
        "index": 1,
    }
    scene.update(overrides)
    return scene


def declared(contract: dict, **overrides) -> dict:
    scene = base_scene(**overrides)
    scene["contract"] = contract
    return scene


def issue_codes(result: dict, level: str | None = None) -> set[str]:
    return {
        str(item.get("code"))
        for item in result.get("issues") or []
        if level is None or item.get("level") == level
    }


class ContractInferenceTests(unittest.TestCase):
    def test_infer_contract_from_legacy_fields(self):
        episode = base_episode()
        scene = base_scene()
        contract = sc.infer_contract(scene, episode)
        self.assertEqual(contract["source"], "inferred")
        self.assertEqual(contract["schemaVersion"], sc.SCHEMA_VERSION)
        self.assertEqual(set(contract["inferredFields"]), set(sc._FIELD_KEYS))
        self.assertEqual(contract["shotSize"], "中景")
        self.assertEqual(contract["cameraAngle"], "eye_level")
        self.assertEqual(contract["focalLengthMm"], 35)
        self.assertEqual(contract["cameraMove"], "push_in")
        self.assertEqual(contract["axis"]["line"], ["织雪"])
        self.assertEqual(contract["axis"]["eyeline"], "screen_left")
        self.assertEqual(contract["lighting"]["timeOfDay"], "night")
        self.assertIn("暖灯", contract["lighting"]["sources"])
        self.assertEqual(contract["lighting"]["direction"], "back")
        self.assertEqual(contract["location"]["sceneAssetId"], "SCN-0001")
        self.assertEqual(contract["location"]["name"], "面包店")
        self.assertIn("玻璃窗", contract["location"]["anchors"])
        self.assertIn("柜台", contract["location"]["anchors"])
        self.assertEqual(len(contract["cast"]), 1)
        cast = contract["cast"][0]
        self.assertEqual(cast["name"], "织雪")
        self.assertEqual(cast["wardrobe"], "固定造型 · i0001")
        self.assertEqual(cast["lookId"], "i0001")
        self.assertEqual(cast["screenSide"], "left")
        self.assertEqual(cast["facing"], "right")
        self.assertEqual(contract["props"], [{"name": "黑面包", "state": "held", "holder": "织雪"}])
        self.assertEqual(contract["action"]["entry"], "站在柜台前")
        self.assertEqual(contract["action"]["exit"], "转身离开")
        self.assertEqual(contract["action"]["main"], "把黑面包递出去")
        self.assertEqual(contract["dialogue"][0]["emotion"], "急切")
        self.assertEqual(contract["durationSec"], 4.0)
        # 旧镜头没有契约也能无损推导，不应报任何问题
        preflight = sc.preflight_scene(scene, episode)
        self.assertTrue(preflight["ok"])
        self.assertEqual(preflight["issues"], [])
        self.assertEqual(preflight["contract"]["source"], "inferred")

    def test_cast_refs_without_characters_and_episode_prop_lookup(self):
        scene = base_scene(characters=None, castRefs=[{"name": "织雪", "lookId": "i0001"}])
        scene.pop("characters")
        scene["props"] = []
        scene["propAssetIds"] = ["p1"]
        scene["prompt"] = "近景，织雪手里拿着戒指，缓慢拉远"
        episode = base_episode()
        contract = sc.infer_contract(scene, episode)
        self.assertEqual([item["name"] for item in contract["cast"]], ["织雪"])
        self.assertEqual(contract["cast"][0]["wardrobe"], "固定造型 · i0001")
        self.assertEqual(contract["props"], [{"name": "戒指", "state": "held", "holder": "织雪"}])
        # 没有 shotSize 时从文字里认景别，焦段跟着景别走
        self.assertEqual(contract["shotSize"], "近景")
        self.assertEqual(contract["focalLengthMm"], 50)
        self.assertEqual(contract["cameraMove"], "pull_out")
        self.assertEqual(contract["location"]["name"], "面包店")

    def test_prop_state_on_table_has_no_holder(self):
        scene = base_scene(prompt="中景，黑面包放在桌上", props=[{"name": "黑面包"}])
        contract = sc.infer_contract(scene, base_episode())
        self.assertEqual(contract["props"][0]["state"], "on_table")
        self.assertEqual(contract["props"][0]["holder"], "")

    def test_infer_camera_move_and_shot_size_aliases(self):
        self.assertEqual(sc.infer_camera_move("镜头缓慢推进"), "push_in")
        self.assertEqual(sc.infer_camera_move("手持晃动跟随"), "handheld")
        self.assertEqual(sc.infer_camera_move("固定机位"), "fixed")
        self.assertEqual(sc.infer_camera_move(""), "fixed")
        self.assertEqual(sc.infer_camera_move("向右横移跟拍"), "pan_right")
        self.assertEqual(sc.normalize_shot_size("中近景"), "中近景")
        self.assertEqual(sc.normalize_shot_size("不存在的景别"), "")


class ContractNormalizeTests(unittest.TestCase):
    def test_normalize_merges_explicit_fields_and_tracks_inferred(self):
        scene = base_scene()
        episode = base_episode()
        raw = {
            "shotSize": "近景",
            "cameraMove": "pull_out",
            "axis": {"screenDirection": "由左向右", "line": ["织雪"]},
            "lighting": {"timeOfDay": "dusk", "sources": ["烛光"]},
            "location": {"anchors": ["门", "长桌"]},
            "cast": [{"name": "织雪", "wardrobe": "新雨衣", "screenSide": "right", "facing": "toward"}],
            "props": [{"name": "黑面包", "state": "on_table", "holder": ""}],
            "action": {"entry": "新起幅", "exit": "新落幅"},
            "dialogue": [{"speaker": "织雪", "delivery": "轻声"}],
        }
        contract = sc.normalize_contract(raw, scene, episode, source="explicit")
        self.assertEqual(contract["source"], "explicit")
        self.assertEqual(contract["shotSize"], "近景")
        # 没给焦段时默认焦段跟着景别变
        self.assertEqual(contract["focalLengthMm"], 50)
        self.assertEqual(contract["cameraAngle"], "eye_level")
        self.assertEqual(contract["cameraMove"], "pull_out")
        self.assertEqual(contract["axis"]["screenDirection"], "left_to_right")
        self.assertEqual(contract["lighting"]["timeOfDay"], "dusk")
        self.assertEqual(contract["lighting"]["sources"], ["烛光"])
        self.assertEqual(contract["location"]["anchors"], ["门", "长桌"])
        self.assertEqual(contract["location"]["name"], "面包店")
        self.assertEqual(contract["cast"][0]["wardrobe"], "新雨衣")
        self.assertEqual(contract["cast"][0]["screenSide"], "right")
        self.assertEqual(contract["cast"][0]["facing"], "toward")
        self.assertEqual(contract["props"], [{"name": "黑面包", "state": "on_table", "holder": ""}])
        self.assertEqual(contract["action"]["entry"], "新起幅")
        self.assertEqual(contract["action"]["exit"], "新落幅")
        self.assertEqual(contract["dialogue"][0]["emotion"], "克制")
        for key in ("shotSize", "cameraMove", "axis", "lighting", "location", "cast", "props", "action", "dialogue"):
            self.assertNotIn(key, contract["inferredFields"])
        for key in ("cameraAngle", "focalLengthMm", "durationSec"):
            self.assertIn(key, contract["inferredFields"])

    def test_normalize_preserves_stored_inferred_fields(self):
        scene = base_scene()
        raw = {
            "source": "explicit",
            "inferredFields": ["shotSize", "cast"],
            "shotSize": "特写",
            "location": {"anchors": ["柜台"]},
        }
        contract = sc.normalize_contract(raw, scene, base_episode(), source="explicit")
        self.assertEqual(contract["inferredFields"], ["shotSize", "cast"])
        # 通过 contract_of 读回时仍然保留来源与推导字段标记
        stored = declared(contract)
        again = sc.contract_of(stored, base_episode())
        self.assertEqual(again["source"], "explicit")
        self.assertEqual(again["inferredFields"], ["shotSize", "cast"])
        self.assertEqual(again["shotSize"], "特写")
        self.assertEqual(again["focalLengthMm"], 85)

    def test_build_contract_prefers_model_contract(self):
        scene = base_scene()
        shot = {"contract": {"cameraMove": "track", "lighting": {"timeOfDay": "dusk"}}}
        contract = sc.build_contract(scene, base_episode(), shot=shot)
        self.assertEqual(contract["source"], "generated")
        self.assertEqual(contract["cameraMove"], "track")
        self.assertEqual(contract["lighting"]["timeOfDay"], "dusk")
        self.assertEqual(contract["shotSize"], "中景")

    def test_normalize_empty_raw_keeps_source(self):
        contract = sc.normalize_contract({}, base_scene(), base_episode(), source="generated")
        self.assertEqual(contract["source"], "generated")
        inferred = sc.normalize_contract(None, base_scene(), base_episode(), source="inferred")
        self.assertEqual(inferred["source"], "inferred")


class ContractPreflightTests(unittest.TestCase):
    def test_non_object_contract_is_error(self):
        scene = base_scene(contract="不是对象")
        result = sc.preflight_scene(scene, base_episode())
        self.assertFalse(result["ok"])
        self.assertEqual(issue_codes(result, "error"), {"contract_not_object"})

    def test_invalid_contract_fields_are_errors(self):
        scene = base_scene(
            contract={
                "shotSize": "空中景",
                "cameraAngle": "鱼眼",
                "focalLengthMm": 999,
                "cameraMove": "甩镜",
                "axis": {"screenDirection": "绕圈"},
                "lighting": "强光",
                "location": "面包店",
                "cast": ["织雪", "路人", 123],
                "props": "面包",
                "action": 123,
                "dialogue": "快走",
            }
        )
        result = sc.preflight_scene(scene, base_episode())
        self.assertFalse(result["ok"])
        codes = issue_codes(result, "error")
        expected = {
            "contract_invalid_shot_size",
            "contract_invalid_camera_angle",
            "contract_bad_focal_length",
            "contract_invalid_camera_move",
            "contract_invalid_axis",
            "contract_invalid_lighting",
            "contract_invalid_location",
            "contract_invalid_cast",
            "contract_unknown_cast",
            "contract_invalid_prop",
            "contract_invalid_action",
            "contract_invalid_dialogue",
        }
        self.assertTrue(expected.issubset(codes), sorted(codes))
        self.assertTrue(sc.blocking_message(result["issues"], "生成视频").startswith("生成视频前镜头契约校验未通过："))

    def test_invalid_values_are_warnings_not_errors(self):
        scene = base_scene(
            contract={
                "focalLengthMm": 200,
                "lighting": {"timeOfDay": "night", "direction": "斜上方"},
                "props": [{"name": "黑面包", "state": "飞走了"}],
                "action": {"entry": "完全不同的起幅"},
                "cast": ["织雪"],
                "dialogue": [{"speaker": "路人", "emotion": "平静"}],
            }
        )
        result = sc.preflight_scene(scene, base_episode())
        self.assertTrue(result["ok"], result["errors"])
        codes = issue_codes(result, "warning")
        expected = {
            "contract_lens_mismatch",
            "contract_invalid_light_direction",
            "contract_invalid_prop_state",
            "contract_action_mismatch",
            "contract_dialogue_speaker_unknown",
        }
        self.assertTrue(expected.issubset(codes), sorted(codes))

    def test_raw_contract_errors_only_returns_errors(self):
        scene = base_scene()
        errors = sc.raw_contract_errors(scene, {"shotSize": "坏", "focalLengthMm": 5}, base_episode())
        self.assertEqual(
            {item["code"] for item in errors},
            {"contract_invalid_shot_size", "contract_bad_focal_length"},
        )
        warnings_only = sc.raw_contract_errors(
            scene, {"focalLengthMm": 200, "action": {"entry": "不一样"}}, base_episode()
        )
        self.assertEqual(warnings_only, [])

    def test_preflight_include_staging_adds_geometry_error(self):
        scene = {
            "id": "s1",
            "characters": ["星瑕", "老师"],
            "shotSize": "中近景",
            "staging": {"distance": 3.4, "separation": 4.0, "between": "table"},
            "prompt": "双人中近景，两人隔着长桌对坐。",
        }
        result = sc.preflight_scene(scene, {"ratio": "16:9"}, include_staging=True)
        self.assertFalse(result["ok"])
        self.assertIn("staging_no_two_shot", issue_codes(result, "error"))
        self.assertTrue(all(item["kind"] == "contract" for item in result["issues"]))

    def test_valid_explicit_contract_has_no_issues(self):
        scene = declared(
            sc.normalize_contract(
                {
                    "shotSize": "中景",
                    "cameraMove": "push_in",
                    "lighting": {"timeOfDay": "night", "sources": ["暖灯"]},
                    "cast": [{"name": "织雪", "wardrobe": "雨衣", "screenSide": "left"}],
                    "props": [{"name": "黑面包", "state": "held", "holder": "织雪"}],
                    "action": {"entry": "站在柜台前", "exit": "转身离开"},
                },
                base_scene(),
                base_episode(),
                source="explicit",
            )
        )
        result = sc.preflight_scene(scene, base_episode(), include_staging=True)
        self.assertTrue(result["ok"], result["issues"])


class PromptBlockTests(unittest.TestCase):
    def test_inferred_contract_is_not_injected_by_default(self):
        contract = sc.infer_contract(base_scene(), base_episode())
        self.assertEqual(sc.prompt_block(contract), "")
        forced = sc.prompt_block(contract, force=True)
        self.assertIn("镜头契约（必须遵守）", forced)
        self.assertIn("镜头：中景", forced)
        # 原始未规整 dict 没有 source，不注入
        self.assertEqual(sc.prompt_block({"shotSize": "特写"}), "")

    def test_explicit_contract_block_renders_all_sections(self):
        contract = sc.normalize_contract(
            {
                "shotSize": "中景",
                "cameraAngle": "over_shoulder",
                "focalLengthMm": 35,
                "cameraMove": "push_in",
                "axis": {"line": ["织雪"], "screenDirection": "left_to_right"},
                "lighting": {"timeOfDay": "night", "sources": ["暖灯"], "direction": "back"},
                "location": {"name": "面包店", "anchors": ["玻璃窗", "门"]},
                "cast": [{"name": "织雪", "wardrobe": "雨衣", "screenSide": "left", "facing": "right"}],
                "props": [{"name": "黑面包", "state": "held", "holder": "织雪"}],
                "action": {"entry": "起", "exit": "落"},
                "dialogue": [{"speaker": "织雪", "delivery": "急切地喊"}],
            },
            base_scene(),
            base_episode(),
            source="explicit",
        )
        block = sc.prompt_block(contract)
        self.assertIn("镜头：中景 / 过肩 / 35mm / 推近", block)
        self.assertIn("方向：轴线 织雪，由左向右", block)
        self.assertIn("光线：夜晚 / 暖灯 / 逆光/背光", block)
        self.assertIn("场景锚点：玻璃窗、门", block)
        self.assertIn("角色：织雪（画面左侧，朝右，雨衣）", block)
        self.assertIn("道具：黑面包（手持·织雪）", block)
        self.assertIn("动作：起幅：起；落幅：落", block)
        self.assertIn("对白情绪：织雪=急切", block)
        generated = dict(contract, source="generated")
        self.assertIn("镜头契约", sc.prompt_block(generated))


class ContinuityTests(unittest.TestCase):
    def previous_scene(self):
        return declared(
            sc.normalize_contract(
                {
                    "shotSize": "中景",
                    "cameraMove": "fixed",
                    "location": {
                        "sceneAssetId": "SCN-0001",
                        "name": "面包店",
                        "anchors": ["柜台", "玻璃窗"],
                    },
                    "lighting": {"timeOfDay": "night"},
                    "cast": [{"name": "织雪", "wardrobe": "雨衣", "screenSide": "left"}],
                    "props": [{"name": "黑面包", "state": "held", "holder": "织雪"}],
                },
                base_scene(),
                base_episode(),
                source="explicit",
            ),
            id="s1",
            beatId="b1",
            index=1,
            prompt="中景，织雪站在画面左侧，手里拿着黑面包",
            action="站着",
        )

    def changed_scene(self, **overrides):
        scene = declared(
            sc.normalize_contract(
                {
                    "shotSize": "中景",
                    "cameraMove": "fixed",
                    "location": {
                        "sceneAssetId": "SCN-0001",
                        "name": "面包店",
                        "anchors": ["门", "桌"],
                    },
                    "lighting": {"timeOfDay": "morning"},
                    "cast": [{"name": "织雪", "wardrobe": "睡衣", "screenSide": "right"}],
                    "props": [],
                },
                base_scene(),
                base_episode(),
                source="explicit",
            ),
            id="s2",
            beatId="b1",
            index=2,
            prompt="中景，织雪站在画面右侧，空着手",
            action="走向门口",
        )
        scene.update(overrides)
        return scene

    def audit_pair(self, previous: dict, current: dict) -> dict:
        episode = {"id": "ep-contract", "ratio": "16:9", "scenes": [previous, current]}
        return sc.audit_episode(episode)

    def test_detects_time_wardrobe_axis_prop_and_anchor_changes(self):
        report = self.audit_pair(self.previous_scene(), self.changed_scene())
        self.assertEqual(report["summary"]["errors"], 0)
        self.assertEqual(report["summary"]["continuityWarnings"], 5)
        self.assertEqual(
            issue_codes(report),
            {
                "continuity_time_jump",
                "continuity_wardrobe_change",
                "continuity_axis_flip",
                "continuity_prop_disappeared",
                "continuity_anchor_drift",
            },
        )
        self.assertEqual(report["summary"]["timeJumps"], 1)
        self.assertEqual(report["summary"]["wardrobeChanges"], 1)
        self.assertEqual(report["summary"]["propChanges"], 1)
        self.assertEqual(report["summary"]["axisFlips"], 1)
        self.assertEqual(report["summary"]["anchorDrifts"], 1)
        self.assertEqual(len(report["ledger"]), 2)
        self.assertEqual(report["ledger"][0]["cast"][0]["wardrobe"], "雨衣")
        self.assertEqual(report["ledger"][1]["timeOfDay"], "morning")

    def test_prop_holder_change_and_state_jump(self):
        previous = self.previous_scene()
        holder_scene = declared(
            sc.normalize_contract(
                {
                    "location": {"sceneAssetId": "SCN-0001", "name": "面包店", "anchors": ["柜台"]},
                    "lighting": {"timeOfDay": "night"},
                    "cast": [
                        {"name": "织雪", "wardrobe": "雨衣", "screenSide": "left"},
                        {"name": "星瑕", "wardrobe": "校服", "screenSide": "right"},
                    ],
                    "props": [{"name": "黑面包", "state": "held", "holder": "星瑕"}],
                },
                base_scene(characters=["织雪", "星瑕"], prompt="中景，两人站在面包店"),
                base_episode(),
                source="explicit",
            ),
            id="s2",
            beatId="b1",
            characters=["织雪", "星瑕"],
            prompt="中景，两人站在面包店",
            action="对峙",
        )
        # 两个角色都在场：上一镜星瑕尚未出场，但 holder 只在双方都有 holder 时比较；
        # 这里先让上一镜也有星瑕，专门测换手。
        previous["contract"] = sc.normalize_contract(
            {
                **previous["contract"],
                "cast": [
                    {"name": "织雪", "wardrobe": "雨衣", "screenSide": "left"},
                    {"name": "星瑕", "wardrobe": "校服", "screenSide": "right"},
                ],
                "props": [{"name": "黑面包", "state": "held", "holder": "织雪"}],
            },
            previous,
            base_episode(),
            source="explicit",
        )
        report = self.audit_pair(previous, holder_scene)
        codes = issue_codes(report)
        self.assertIn("continuity_prop_holder_change", codes)
        self.assertNotIn("continuity_prop_state_jump", codes)

        state_scene = declared(
            sc.normalize_contract(
                {
                    "location": {"sceneAssetId": "SCN-0001", "name": "面包店", "anchors": ["柜台"]},
                    "lighting": {"timeOfDay": "night"},
                    "cast": [{"name": "织雪", "wardrobe": "雨衣", "screenSide": "left"}],
                    "props": [{"name": "黑面包", "state": "on_table", "holder": ""}],
                },
                base_scene(prompt="中景，织雪站在面包店"),
                base_episode(),
                source="explicit",
            ),
            id="s2",
            beatId="b1",
            prompt="中景，织雪站在面包店",
            action="沉默",
        )
        report = self.audit_pair(self.previous_scene(), state_scene)
        self.assertIn("continuity_prop_state_jump", issue_codes(report))

    def test_transfer_cue_suppresses_prop_warnings(self):
        helper = base_episode()
        previous = self.previous_scene()
        previous["contract"] = sc.normalize_contract(
            {
                **previous["contract"],
                "cast": [
                    {"name": "织雪", "wardrobe": "雨衣", "screenSide": "left"},
                    {"name": "星瑕", "wardrobe": "校服", "screenSide": "right"},
                ],
            },
            previous,
            helper,
            source="explicit",
        )
        transferred = declared(
            sc.normalize_contract(
                {
                    "location": {"sceneAssetId": "SCN-0001", "name": "面包店", "anchors": ["柜台"]},
                    "lighting": {"timeOfDay": "night"},
                    "cast": [
                        {"name": "织雪", "wardrobe": "雨衣", "screenSide": "left"},
                        {"name": "星瑕", "wardrobe": "校服", "screenSide": "right"},
                    ],
                    "props": [{"name": "黑面包", "state": "on_table", "holder": ""}],
                },
                base_scene(characters=["织雪", "星瑕"]),
                helper,
                source="explicit",
            ),
            id="s2",
            beatId="b1",
            characters=["织雪", "星瑕"],
            prompt="中景，织雪把黑面包递给星瑕",
            action="递出面包",
        )
        report = self.audit_pair(previous, transferred)
        self.assertNotIn("continuity_prop_holder_change", issue_codes(report))
        self.assertNotIn("continuity_prop_state_jump", issue_codes(report))

        disappeared = declared(
            sc.normalize_contract(
                {
                    "location": {"sceneAssetId": "SCN-0001", "name": "面包店", "anchors": ["柜台"]},
                    "lighting": {"timeOfDay": "night"},
                    "cast": [{"name": "织雪", "wardrobe": "雨衣", "screenSide": "left"}],
                    "props": [],
                },
                base_scene(),
                helper,
                source="explicit",
            ),
            id="s2",
            beatId="b1",
            prompt="中景，织雪放下黑面包",
            action="放下",
        )
        report = self.audit_pair(self.previous_scene(), disappeared)
        self.assertNotIn("continuity_prop_disappeared", issue_codes(report))

    def test_explicit_bypass_cues_and_flags(self):
        previous = self.previous_scene()
        # 时间跳转交代：次日/清晨
        scene = self.changed_scene()
        scene["prompt"] = "次日清晨，中景，织雪站在画面右侧"
        scene["action"] = "次日清晨醒来"
        scene["contract"] = sc.normalize_contract(
            {**scene["contract"], "location": {"sceneAssetId": "SCN-0001", "name": "面包店", "anchors": ["柜台"]}},
            scene,
            base_episode(),
            source="explicit",
        )
        # 换装 + 越轴在本镜有明确交代
        scene["action"] = "次日清晨换上睡衣，反打走到画面右侧"
        report = self.audit_pair(previous, scene)
        codes = issue_codes(report)
        self.assertNotIn("continuity_time_jump", codes)
        self.assertNotIn("continuity_wardrobe_change", codes)
        self.assertNotIn("continuity_axis_flip", codes)

        # 标记字段绕过
        flagged = self.changed_scene(wardrobeChange=True, axisCross=True, timeJump=True)
        flagged["contract"] = sc.normalize_contract(
            {**flagged["contract"], "location": {"sceneAssetId": "SCN-0001", "name": "面包店", "anchors": ["门"]}},
            flagged,
            base_episode(),
            source="explicit",
        )
        flagged["prompt"] = "中景，织雪站在画面右侧，空着手"
        flagged["action"] = "走到门口"
        report = self.audit_pair(previous, flagged)
        codes = issue_codes(report)
        self.assertNotIn("continuity_time_jump", codes)
        self.assertNotIn("continuity_wardrobe_change", codes)
        self.assertNotIn("continuity_axis_flip", codes)

    def test_axis_flip_ignored_when_camera_moves(self):
        previous = self.previous_scene()
        moving = self.changed_scene()
        moving["contract"] = sc.normalize_contract(
            {
                **moving["contract"],
                "cameraMove": "track",
                "location": {"sceneAssetId": "SCN-0001", "name": "面包店", "anchors": ["柜台"]},
                "lighting": {"timeOfDay": "night"},
                "cast": [{"name": "织雪", "wardrobe": "雨衣", "screenSide": "right"}],
                "props": [{"name": "黑面包", "state": "held", "holder": "织雪"}],
            },
            moving,
            base_episode(),
            source="explicit",
        )
        report = self.audit_pair(previous, moving)
        self.assertNotIn("continuity_axis_flip", issue_codes(report))

    def test_location_jump_and_different_context(self):
        previous = self.previous_scene()
        moved = self.changed_scene()
        moved["contract"] = sc.normalize_contract(
            {
                "shotSize": "中景",
                "cameraMove": "fixed",
                "location": {"sceneAssetId": "SCN-0002", "name": "街道", "anchors": ["路灯"]},
                "lighting": {"timeOfDay": "night"},
                "cast": [{"name": "织雪", "wardrobe": "雨衣", "screenSide": "left"}],
                "props": [{"name": "黑面包", "state": "held", "holder": "织雪"}],
            },
            moved,
            base_episode(),
            source="explicit",
        )
        report = self.audit_pair(previous, moved)
        self.assertEqual(issue_codes(report), {"continuity_location_jump"})
        self.assertEqual(report["summary"]["locationJumps"], 1)

        # 不同拍、不同地点、时段和服装不同：连续性规则不跨场误报
        other = self.changed_scene(beatId="b2")
        other["contract"] = sc.normalize_contract(
            {
                **other["contract"],
                "location": {"sceneAssetId": "SCN-0002", "name": "街道", "anchors": ["路灯"]},
                "lighting": {"timeOfDay": "morning"},
                "cast": [{"name": "织雪", "wardrobe": "睡衣", "screenSide": "right"}],
                "props": [],
            },
            other,
            base_episode(),
            source="explicit",
        )
        report = self.audit_pair(previous, other)
        self.assertEqual(report["issues"], [])

    def test_inferred_anchors_do_not_trigger_anchor_drift(self):
        episode = base_episode()
        previous = base_scene(
            id="s1", index=1, prompt="中景，雨夜的面包店，柜台上有暖灯", setting="雨夜面包店"
        )
        current = base_scene(
            id="s2",
            index=2,
            prompt="中景，雨夜的面包店，门口有玻璃窗",
            setting="雨夜面包店",
            sceneAssetId="SCN-0001",
        )
        report = self.audit_pair(previous, current)
        previous_contract = sc.contract_of(previous, episode)
        current_contract = sc.contract_of(current, episode)
        self.assertIn("location", previous_contract["inferredFields"])
        self.assertIn("location", current_contract["inferredFields"])
        self.assertNotIn("continuity_anchor_drift", issue_codes(report))

    def test_ordering_trashed_and_read_only(self):
        previous = self.previous_scene()
        current = self.changed_scene()
        trashed = base_scene(id="s3", index=3, trashed=True)
        episode = {
            "id": "ep-contract",
            "ratio": "16:9",
            "scenes": [dict(current, index=2), dict(previous, index=1), trashed],
        }
        before = copy.deepcopy(episode)
        report = sc.audit_episode(episode, include_staging=True)
        self.assertEqual(episode, before)
        self.assertNotIn("continuityLedger", episode)
        self.assertEqual([row["sceneId"] for row in report["ledger"]], ["s1", "s2"])
        self.assertEqual([row["order"] for row in report["ledger"]], [1, 2])
        self.assertEqual([item["sceneId"] for item in report["scenes"]], ["s1", "s2"])

    def test_ledger_payload_shape(self):
        episode = {"id": "ep-contract", "ratio": "16:9", "scenes": [self.previous_scene()]}
        payload = sc.ledger_payload(episode)
        self.assertEqual(payload["schemaVersion"], sc.SCHEMA_VERSION)
        self.assertTrue(payload["updated"])
        self.assertEqual(len(payload["entries"]), 1)
        entry = payload["entries"][0]
        self.assertEqual(entry["sceneId"], "s1")
        self.assertEqual(entry["cast"][0]["name"], "织雪")
        self.assertEqual(entry["locationId"], "SCN-0001")
        self.assertEqual(entry["axis"]["screenDirection"], "unknown")


class PostflightTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-contract-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.library = Library(self.config)

    def tearDown(self):
        self.tmp.cleanup()

    def test_shot_size_staging_and_move_drift(self):
        scene = declared(
            sc.normalize_contract(
                {
                    "shotSize": "远景",
                    "cameraMove": "push_in",
                    "location": {"sceneAssetId": "SCN-0001", "name": "面包店", "anchors": ["柜台"]},
                    "lighting": {"timeOfDay": "night"},
                    "cast": [{"name": "织雪", "wardrobe": "雨衣"}],
                },
                base_scene(),
                base_episode(),
                source="explicit",
            ),
            shotSize="特写",
            videoPrompt="镜头缓慢拉远",
            staging={"distance": 1.2, "separation": 0, "between": "none", "subjectCount": 1},
        )
        result = sc.postflight_scene(scene, base_episode(), config=self.config, library=self.library)
        codes = issue_codes(result, "warning")
        self.assertIn("contract_shot_size_drift", codes)
        self.assertIn("contract_staging_drift", codes)
        self.assertIn("contract_move_conflict", codes)
        self.assertTrue(result["ok"], result["errors"])

    def test_feasible_staging_does_not_drift(self):
        scene = declared(
            sc.normalize_contract(
                {
                    "shotSize": "近景",
                    "cameraMove": "fixed",
                    "cast": [{"name": "织雪", "wardrobe": "雨衣"}],
                },
                base_scene(),
                base_episode(),
                source="explicit",
            ),
            shotSize="近景",
            staging={"distance": 1.2, "separation": 0, "between": "none", "subjectCount": 1},
        )
        result = sc.postflight_scene(scene, base_episode(), config=self.config, library=self.library)
        self.assertNotIn("contract_staging_drift", issue_codes(result))

    def test_inferred_scene_skips_parameter_drift_but_checks_frames(self):
        scene = base_scene(shotSize="特写", firstFrameImageId="i-missing")
        result = sc.postflight_scene(scene, base_episode(), config=self.config, library=self.library)
        self.assertNotIn("contract_shot_size_drift", issue_codes(result))
        self.assertIn("contract_frame_missing", issue_codes(result, "warning"))
        issue = next(item for item in result["issues"] if item["code"] == "contract_frame_missing")
        self.assertEqual(issue["kind"], "continuity")

    def test_frame_drift_between_first_and_last(self):
        def make_image(base, rect, noise=False):
            image = Image.new("RGB", (320, 180), base)
            draw = ImageDraw.Draw(image)
            draw.rectangle([110, 60, 210, 140], fill=rect)
            if noise:
                for index in range(0, 320, 7):
                    draw.line([(index, 0), (index, 180)], fill=(index % 255, 40, 200), width=3)
            buffer = io.BytesIO()
            image.save(buffer, format="PNG")
            return buffer.getvalue()

        first = self.library.add_image_bytes(
            make_image((120, 90, 60), (180, 120, 40)), title="首帧", source="seedream", style_key="semi"
        )
        last = self.library.add_image_bytes(
            make_image((30, 60, 160), (250, 250, 250), noise=True),
            title="尾帧",
            source="seedream",
            style_key="semi",
        )
        scene = declared(
            {"shotSize": "中景", "cameraMove": "fixed", "cast": [{"name": "织雪", "wardrobe": "雨衣"}]},
            shotSize="中景",
            firstFrameImageId=first["id"],
            lastFrameImageId=last["id"],
        )
        result = sc.postflight_scene(scene, base_episode(), config=self.config, library=self.library)
        self.assertIn("contract_frame_drift", issue_codes(result, "warning"))
        issue = next(item for item in result["issues"] if item["code"] == "contract_frame_drift")
        self.assertEqual(issue["kind"], "continuity")
        self.assertEqual(result["errors"], [])

        # 同一张图做首尾帧不应报漂移
        same = declared(
            {"shotSize": "中景", "cameraMove": "fixed", "cast": [{"name": "织雪", "wardrobe": "雨衣"}]},
            shotSize="中景",
            firstFrameImageId=first["id"],
            lastFrameImageId=first["id"],
        )
        result = sc.postflight_scene(same, base_episode(), config=self.config, library=self.library)
        self.assertNotIn("contract_frame_drift", issue_codes(result))

    def test_frame_check_skipped_without_library(self):
        scene = base_scene(firstFrameImageId="i-missing")
        result = sc.postflight_scene(scene, base_episode())
        self.assertEqual(result["issues"], [])

    def test_episode_state_counts_postflight_once(self):
        scene = declared(
            {"shotSize": "特写", "cameraMove": "fixed", "cast": [{"name": "织雪", "wardrobe": "雨衣"}]},
            shotSize="中景",
        )
        episode = {"id": "ep-contract", "ratio": "16:9", "scenes": [scene]}
        state = sc.episode_state(episode, stage="both")
        self.assertEqual(state["summary"]["warnings"], 1)
        self.assertEqual(len(state["issues"]), 1)
        self.assertEqual(state["summary"]["postflightWarnings"], 1)
        self.assertEqual(state["postflight"]["warnings"], 1)
        self.assertEqual(
            state["scenes"][0]["postflight"]["issues"][0]["code"],
            "contract_shot_size_drift",
        )
        # 非法 stage 回落到 preflight，不跑 postflight
        fallback = sc.episode_state(episode, stage="unknown")
        self.assertEqual(fallback["stage"], "preflight")
        self.assertIsNone(fallback["postflight"])


class ServiceContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-contract-svc-")
        self.vault = Path(self.tmp.name) / "vault"
        shutil.copytree(GOLDEN_FIXTURE, self.vault, ignore=shutil.ignore_patterns(".DS_Store"))
        self.config = Config(self.vault)
        self.library = Library(self.config)
        self.service = EpisodeService(self.config, self.library)

    def tearDown(self):
        self.tmp.cleanup()

    def test_state_update_ledger_and_clear_roundtrip(self):
        state = self.service.shot_contract_state("ep-golden")
        self.assertEqual(state["summary"]["sceneCount"], 2)
        self.assertEqual(state["summary"]["inferredContracts"], 2)
        self.assertEqual(state["summary"]["errors"], 0)
        self.assertEqual(state["summary"]["warnings"], 0)
        self.assertEqual(state["savedLedgerUpdatedAt"], "")
        self.assertEqual([row["sceneId"] for row in state["ledger"]], ["s1", "s2"])

        payload = {
            "shotSize": "特写",
            "cameraMove": "push_in",
            "cast": [{"name": "织雪", "wardrobe": "新雨衣", "screenSide": "left"}],
            "props": [{"name": "黑面包", "state": "held", "holder": "织雪"}],
            "lighting": {"timeOfDay": "night"},
            "dialogue": [{"speaker": "织雪", "delivery": "急切地喊", "emotion": "急切"}],
        }
        public = self.service.update_scene_contract("ep-golden", "s1", payload)
        scene = next(item for item in public["scenes"] if item["id"] == "s1")
        self.assertEqual(scene["contract"]["source"], "explicit")
        self.assertEqual(scene["contract"]["shotSize"], "特写")
        self.assertEqual(scene["contract"]["focalLengthMm"], 85)
        self.assertNotIn("shotSize", scene["contract"]["inferredFields"])
        self.assertIn("cameraAngle", scene["contract"]["inferredFields"])
        self.assertIn("axis", scene["contract"]["inferredFields"])
        saved = self.service._load("ep-golden")
        saved_scene = next(item for item in saved["scenes"] if item["id"] == "s1")
        self.assertEqual(saved_scene["contract"]["cast"][0]["wardrobe"], "新雨衣")
        self.assertIn("continuityLedger", saved)
        ledger = saved["continuityLedger"]
        self.assertEqual(ledger["schemaVersion"], sc.SCHEMA_VERSION)
        self.assertEqual(len(ledger["entries"]), 2)
        self.assertEqual(ledger["entries"][0]["cast"][0]["wardrobe"], "新雨衣")
        self.assertEqual(ledger["entries"][0]["props"], [{"name": "黑面包", "state": "held", "holder": "织雪"}])

        after = self.service.shot_contract_state("ep-golden", stage="both")
        self.assertEqual(after["summary"]["explicitContracts"], 1)
        self.assertEqual(after["summary"]["inferredContracts"], 1)
        self.assertTrue(after["savedLedgerUpdatedAt"])
        self.assertEqual(after["summary"]["errors"], 0)

        # 包装成 {"contract": ...} 也能更新；空对象清除契约回到推导模式
        wrapped = self.service.update_scene_contract(
            "ep-golden", "s2", {"contract": {"cameraMove": "fixed", "cast": [{"name": "织雪", "wardrobe": "校服"}]}}
        )
        scene2 = next(item for item in wrapped["scenes"] if item["id"] == "s2")
        self.assertEqual(scene2["contract"]["cameraMove"], "fixed")
        cleared = self.service.update_scene_contract("ep-golden", "s1", None)
        scene1 = next(item for item in cleared["scenes"] if item["id"] == "s1")
        self.assertTrue(scene1.get("contract") in (None, {}))
        state = self.service.shot_contract_state("ep-golden")
        self.assertEqual(state["summary"]["explicitContracts"], 1)
        self.assertEqual(state["summary"]["inferredContracts"], 1)

    def test_rejects_invalid_contract_without_mutating(self):
        before = self.service._load("ep-golden")
        with self.assertRaises(ValueError) as bad:
            self.service.update_scene_contract("ep-golden", "s1", {"shotSize": "不存在", "cameraMove": "甩"})
        self.assertIn("镜头契约校验未通过", str(bad.exception))
        self.assertIn("景别", str(bad.exception))
        with self.assertRaises(ValueError) as not_object:
            self.service.update_scene_contract("ep-golden", "s1", "不是对象")
        self.assertIn("必须是 JSON 对象", str(not_object.exception))
        with self.assertRaises(ValueError) as update_bad:
            self.service.update("ep-golden", {"scenes": [{"id": "s1", "contract": {"shotSize": "坏景别"}}]})
        self.assertIn("镜头契约校验未通过", str(update_bad.exception))
        with self.assertRaises(KeyError):
            self.service.update_scene_contract("ep-golden", "missing", {"cameraMove": "fixed"})
        after = self.service._load("ep-golden")
        for scene_before, scene_after in zip(before["scenes"], after["scenes"]):
            self.assertNotIn("contract", scene_after)
            self.assertEqual(scene_before, scene_after)

    def test_validate_refresh_ledger_and_public_contract_issues(self):
        episode = self.service._load("ep-golden")
        episode["scenes"][0]["contract"] = {"cameraMove": "不存在", "shotSize": "中景"}
        self.service._save(episode)
        public = self.service._public(self.service._load("ep-golden"))
        scene1 = next(item for item in public["scenes"] if item["id"] == "s1")
        self.assertIn("contract_invalid_camera_move", {item["code"] for item in scene1["contractIssues"]})
        scene2 = next(item for item in public["scenes"] if item["id"] == "s2")
        self.assertNotIn("contractIssues", scene2)

        state = self.service.validate_shot_contracts("ep-golden", stage="preflight", refresh_ledger=True)
        self.assertEqual(state["summary"]["errors"], 1)
        self.assertEqual(state["summary"]["contractErrors"], 1)
        self.assertTrue(state["savedLedgerUpdatedAt"])
        saved = self.service._load("ep-golden")
        self.assertEqual(len(saved["continuityLedger"]["entries"]), 2)
        self.assertEqual(saved["continuityLedger"]["updated"], state["savedLedgerUpdatedAt"])

        # refresh_continuity_ledger 是同一逻辑的便捷入口
        refreshed = self.service.refresh_continuity_ledger("ep-golden")
        self.assertTrue(refreshed["savedLedgerUpdatedAt"])

    def test_breakdown_generates_contract_and_prompts_keyframes_and_scriptify(self):
        episode = {
            "id": "ep-contract-breakdown",
            "title": "契约测试",
            "chapter": "雨夜的面包店里，织雪把黑面包递出去。",
            "visualStyle": "写实电影感",
            "ratio": "16:9",
            "targetSeconds": 10,
            "settings": {"styleKey": "semi", "duration": 5, "ratio": "16:9", "generateAudio": False},
            "cast": [
                {
                    "index": 0,
                    "name": "织雪",
                    "people": ["少女"],
                    "face": "清秀",
                    "hair": "黑色长发",
                    "body": "纤细",
                    "outfit": "米色雨衣",
                    "personality": "安静",
                    "status": "ready",
                    "referenceImageId": "i0001",
                }
            ],
            "locations": [{"id": "SCN-0001", "name": "面包店"}],
            "props": [{"id": "p1", "name": "黑面包"}],
            "beats": [
                {
                    "id": "b1",
                    "index": 1,
                    "title": "递面包",
                    "summary": "织雪把黑面包递出柜台。",
                    "intent": "雨夜里的善意交换。",
                    "dialogue": [{"speaker": "织雪", "line": "给你。", "delivery": "温柔"}],
                    "characters": ["织雪"],
                    "sentenceStart": 1,
                    "sentenceEnd": 1,
                    "sourceText": "雨夜的面包店里，织雪把黑面包递出去。",
                    "setting": "雨夜的面包店",
                    "targetDuration": 5,
                    "estimatedShots": 1,
                    "productionMode": "standard",
                    "modeTags": [],
                    "status": "planned",
                    "sceneIds": [],
                    "director": {
                        "purpose": "action",
                        "audienceTakeaway": "善意交换",
                        "visualThesis": "柜台两侧的递接",
                        "revealOrder": ["柜台", "黑面包", "两人的手"],
                        "focusObject": "黑面包",
                        "subtext": "雨夜里的善意",
                        "performanceNotes": "织雪动作轻，收着",
                        "mustShow": ["柜台", "黑面包"],
                        "mustNotDo": [],
                        "coverage": [
                            {
                                "function": "action",
                                "content": "中景，织雪在柜台前把黑面包递出。",
                                "actionKey": "give_bread",
                                "duration": 5,
                                "shotSize": "中景",
                                "camera": "缓慢推近",
                                "performance": "动作轻",
                                "lighting": "暖灯侧光",
                                "foreground": "",
                                "text": "",
                                "sound": "雨声",
                                "transition": "切",
                            }
                        ],
                    },
                }
            ],
            "scenes": [],
            "takes": [],
        }
        shots = {
            "shots": [
                {
                    "title": "递面包",
                    "function": "action",
                    "actionKey": "give_bread",
                    "characters": ["织雪"],
                    "duration": 5,
                    "shotSize": "中景",
                    "camera": "缓慢推近",
                    "action": "织雪把黑面包递出",
                    "performance": "动作轻",
                    "subtext": "善意",
                    "entryState": "织雪站在柜台前",
                    "exitState": "黑面包递到半空",
                    "sound": "雨声",
                    "transition": "切",
                    "prompt": "雨夜的面包店，中景，织雪站在画面左侧，手里拿着黑面包，缓慢推近。",
                    "dialogue": [{"speaker": "织雪", "line": "给你。", "delivery": "温柔"}],
                    "contract": {
                        "cameraMove": "push_in",
                        "lighting": {"timeOfDay": "night", "sources": ["暖灯"], "direction": "side"},
                        "location": {"anchors": ["柜台", "玻璃窗"]},
                        "cast": [
                            {"name": "织雪", "wardrobe": "米色雨衣", "screenSide": "left", "facing": "right"}
                        ],
                        "props": [{"name": "黑面包", "state": "held", "holder": "织雪"}],
                        "action": {"entry": "织雪站在柜台前", "exit": "黑面包递到半空", "main": "递面包"},
                    },
                }
            ]
        }

        class FakeChat:
            def __init__(self):
                self.calls = []

            def chat_json(self, messages, **kwargs):
                self.calls.append(messages)
                system = messages[0]["content"]
                if "BREAKDOWN_V1" in system:
                    return json.loads(json.dumps(shots, ensure_ascii=False))
                if "CRITIC_V1" in system:
                    return {"ok": True, "issues": []}
                return {"scenes": [{"id": "s1", "script": "【镜头】中景。", "videoPrompt": "中景，缓慢推近。"}]}

        chat = FakeChat()
        self.service._text_llm = lambda settings: (chat, "test-text", "deepseek")
        self.service._save(episode)
        self.service.breakdown_beat("ep-contract-breakdown", 1)

        saved = self.service._load("ep-contract-breakdown")
        self.assertEqual(len(saved["scenes"]), 1)
        scene = saved["scenes"][0]
        contract = scene["contract"]
        self.assertEqual(contract["source"], "generated")
        self.assertEqual(contract["shotSize"], "中景")
        self.assertEqual(contract["cameraAngle"], "eye_level")
        self.assertEqual(contract["focalLengthMm"], 35)
        self.assertEqual(contract["cameraMove"], "push_in")
        self.assertEqual(contract["lighting"]["timeOfDay"], "night")
        self.assertEqual(contract["lighting"]["sources"], ["暖灯"])
        self.assertEqual(contract["lighting"]["direction"], "side")
        self.assertEqual(contract["location"]["anchors"], ["柜台", "玻璃窗"])
        self.assertEqual(contract["cast"][0]["wardrobe"], "米色雨衣")
        self.assertEqual(contract["props"], [{"name": "黑面包", "state": "held", "holder": "织雪"}])
        self.assertEqual(contract["dialogue"][0]["emotion"], "温和")
        self.assertIn("continuityLedger", saved)
        self.assertEqual(len(saved["continuityLedger"]["entries"]), 1)
        self.assertNotIn("contractIssues", scene)
        instructions = "\n".join(
            message["content"]
            for call in chat.calls
            for message in call
            if message.get("role") == "user"
        )
        self.assertIn("镜头契约（可选）", instructions)

        # 关键帧提示词只对声明契约注入锁定块
        keyframe_prompt = self.service._keyframe_prompt(saved, scene, [])
        self.assertIn("镜头契约（必须遵守）", keyframe_prompt)
        self.assertIn("米色雨衣", keyframe_prompt)
        scene_prompt = self.service._scene_prompt(saved, scene, [])
        self.assertIn("镜头契约（必须遵守）", scene_prompt)

        # 剧本化把契约块作为硬约束喂给文本模型
        script_chat = FakeChat()
        self.service._text_llm = lambda settings: (script_chat, "test-text", "deepseek")
        self.service.scriptify("ep-contract-breakdown", ["s1"])
        script_user = "\n".join(
            message["content"]
            for call in script_chat.calls
            for message in call
            if message.get("role") == "user"
        )
        self.assertIn("镜头契约（必须遵守）", script_user)
        self.assertIn("米色雨衣", script_user)
        self.assertIn("每个镜头的 contract 是硬约束", script_user)

    def test_validate_scenes_and_keyframe_preflight_block_invalid_contract(self):
        episode = self.service._load("ep-golden")
        episode["scenes"][0]["contract"] = {"shotSize": "坏景别"}
        self.service._save(episode)
        report = self.service.validate_scenes(episode, ["s1"])
        self.assertFalse(report["ok"])
        self.assertIn("contract_invalid_shot_size", {item["code"] for item in report["issues"]})
        with self.assertRaises(ValueError) as blocked:
            self.service.generate_keyframes("ep-golden")
        self.assertIn("生成关键帧前镜头契约校验未通过", str(blocked.exception))
        with self.assertRaises(ValueError) as segment_blocked:
            self.service.generate_scene_segments("ep-golden", "s1")
        self.assertIn("生成分段视频前镜头契约校验未通过", str(segment_blocked.exception))


class QualityIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-contract-quality-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.library = Library(self.config)
        created = self.library.create_character({"name": "织雪", "people": ["少女"]})
        self.character_id = str(created["id"])
        image = self.library.add_image_bytes(png_bytes(), title="参考", source="seedream", style_key="semi")
        self.image_id = image["id"]
        self.library.update_character(
            self.character_id,
            {"imageIds": [self.image_id], "baseImageId": self.image_id},
        )

    def tearDown(self):
        self.tmp.cleanup()

    def make_scene(self, index: int, wardrobe: str) -> dict:
        scene = {
            "id": f"s{index}",
            "index": index,
            "beatId": "b1",
            "title": f"镜头 {index}",
            "duration": 5,
            "shotSize": "中景",
            "sceneAssetId": "SCN-0001",
            "propAssetIds": [],
            "castRefs": [
                {"name": "织雪", "characterId": self.character_id, "lookId": self.image_id}
            ],
            "styleId": "semi",
            "status": "draft",
            "prompt": "中景，织雪站在画面左侧，手里拿着黑面包",
            "setting": "夜晚的教室",
            "entryState": "起",
            "exitState": "落",
        }
        scene["contract"] = sc.normalize_contract(
            {
                "shotSize": "中景",
                "cameraMove": "fixed",
                "lighting": {"timeOfDay": "night", "sources": ["日光灯"]},
                "location": {
                    "sceneAssetId": "SCN-0001",
                    "name": "教室",
                    "anchors": ["讲台", "课桌"],
                },
                "cast": [{"name": "织雪", "wardrobe": wardrobe, "screenSide": "left"}],
                "props": [{"name": "黑面包", "state": "held", "holder": "织雪"}],
            },
            scene,
            {"locations": [{"id": "SCN-0001", "name": "教室"}], "props": []},
            source="explicit",
        )
        return scene

    def make_episode(self, scenes: list[dict]) -> dict:
        return {
            "id": "ep0001",
            "title": "契约质量测试",
            "profile": "delivery",
            "settings": {"styleKey": "semi"},
            "targetSeconds": 10,
            "cast": [
                {
                    "name": "织雪",
                    "characterId": self.character_id,
                    "referenceImageId": self.image_id,
                    "referenceImageIds": [self.image_id],
                }
            ],
            "locations": [{"id": "SCN-0001", "name": "教室"}],
            "props": [],
            "scenes": scenes,
        }

    def quality_for(self, episode: dict) -> QualityGateService:
        class StubEpisodes:
            def get(self, _episode_id):
                return episode

        return QualityGateService(self.config, self.library, StubEpisodes())

    def test_gate_labels_and_continuity_warning_routed_to_continuity_gate(self):
        self.assertEqual(len(GATE_LABELS), 11)
        self.assertEqual(GATE_LABELS["shot_contract"], "镜头契约 / SHOT CONTRACT")
        episode = self.make_episode([self.make_scene(1, "雨衣"), self.make_scene(2, "睡衣")])
        scenes_before = copy.deepcopy(episode["scenes"])
        report = self.quality_for(episode).audit("ep0001", mode="preflight")
        self.assertTrue(report["ready"], report["issues"])
        # 质量门只读：不写回连续性账本，也不改分镜/契约本身（许可标记会补在 cast 上）
        self.assertNotIn("continuityLedger", episode)
        self.assertEqual(episode["scenes"], scenes_before)
        gates = {gate["id"]: gate for gate in report["gates"]}
        self.assertEqual(gates["continuity"]["status"], "warn")
        self.assertEqual(gates["shot_contract"]["status"], "pass")
        continuity_codes = {item["code"] for item in gates["continuity"]["issues"]}
        self.assertIn("continuity_wardrobe_change", continuity_codes)
        issue = next(
            item
            for item in report["issues"]
            if item["code"] == "continuity_wardrobe_change"
        )
        self.assertEqual(issue["gate"], "continuity")
        checks = report["continuityChecks"]
        self.assertEqual(checks["entries"], 2)
        self.assertEqual(checks["warnings"], 1)
        self.assertEqual(checks["wardrobeChanges"], 1)
        self.assertEqual(len(checks["ledger"]), 2)
        contract_checks = report["shotContractChecks"]
        self.assertEqual(contract_checks["checked"], 2)
        self.assertEqual(contract_checks["declared"], 2)
        self.assertEqual(contract_checks["explicit"], 2)
        self.assertEqual(contract_checks["inferred"], 0)
        self.assertEqual(contract_checks["errors"], 0)
        self.assertEqual(contract_checks["warnings"], 0)
        self.assertEqual(len(contract_checks["items"]), 2)
        self.assertEqual(contract_checks["items"][0]["shotSize"], "中景")

    def test_contract_error_blocks_shot_contract_gate(self):
        scene = self.make_scene(1, "雨衣")
        scene["contract"] = {"shotSize": "超级特写"}
        episode = self.make_episode([scene])
        report = self.quality_for(episode).audit("ep0001", mode="preflight")
        self.assertFalse(report["ready"])
        gates = {gate["id"]: gate for gate in report["gates"]}
        self.assertEqual(gates["shot_contract"]["status"], "fail")
        codes = {item["code"] for item in gates["shot_contract"]["issues"]}
        self.assertIn("contract_invalid_shot_size", codes)
        self.assertEqual(report["shotContractChecks"]["errors"], 1)
        self.assertEqual(report["shotContractChecks"]["inferred"], 0)
        issue = next(
            item for item in report["issues"] if item["code"] == "contract_invalid_shot_size"
        )
        self.assertEqual(issue["gate"], "shot_contract")

    def test_frame_missing_postflight_routes_to_continuity_gate(self):
        scene = self.make_scene(1, "雨衣")
        scene["firstFrameImageId"] = "i-missing"
        episode = self.make_episode([scene])
        report = self.quality_for(episode).audit("ep0001", mode="preflight")
        gates = {gate["id"]: gate for gate in report["gates"]}
        codes = {item["code"] for item in gates["continuity"]["issues"]}
        self.assertIn("missing_first_frame", codes)  # 既有质量门检查
        self.assertIn("contract_frame_missing", codes)  # postflight 契约检查
        issue = next(
            item for item in report["issues"] if item["code"] == "contract_frame_missing"
        )
        self.assertEqual(issue["gate"], "continuity")
        self.assertEqual(issue["level"], "warning")


class ShotContractApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix="darkroom-contract-api-")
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

    def test_contract_api_roundtrip(self):
        base = self.base
        response = requests.get(f"{base}/api/episodes/ep-golden/contracts", timeout=10)
        self.assertEqual(response.status_code, 200, response.text)
        state = response.json()["state"]
        self.assertEqual(state["summary"]["sceneCount"], 2)
        self.assertEqual(state["summary"]["inferredContracts"], 2)
        self.assertEqual(state["summary"]["errors"], 0)

        payload = {
            "shotSize": "特写",
            "cameraMove": "push_in",
            "cast": [{"name": "织雪", "wardrobe": "新雨衣", "screenSide": "left"}],
            "lighting": {"timeOfDay": "night"},
            "props": [{"name": "黑面包", "state": "held", "holder": "织雪"}],
        }
        response = requests.put(
            f"{base}/api/episodes/ep-golden/scenes/s1/contract", json=payload, timeout=10
        )
        self.assertEqual(response.status_code, 200, response.text)
        episode = response.json()["episode"]
        scene = next(item for item in episode["scenes"] if item["id"] == "s1")
        self.assertEqual(scene["contract"]["source"], "explicit")
        self.assertEqual(scene["contract"]["cast"][0]["wardrobe"], "新雨衣")
        self.assertTrue(episode.get("continuityLedger"))
        self.assertEqual(len(episode["continuityLedger"]["entries"]), 2)

        response = requests.get(
            f"{base}/api/episodes/ep-golden/contracts?stage=both", timeout=10
        )
        self.assertEqual(response.status_code, 200, response.text)
        state = response.json()["state"]
        self.assertEqual(state["summary"]["explicitContracts"], 1)
        self.assertEqual(state["summary"]["inferredContracts"], 1)
        self.assertTrue(state["savedLedgerUpdatedAt"])
        self.assertIsNotNone(state["postflight"])
        self.assertEqual(state["ledger"][0]["cast"][0]["wardrobe"], "新雨衣")

        # 非法契约返回 400，且不覆盖已保存的显式契约
        response = requests.put(
            f"{base}/api/episodes/ep-golden/scenes/s1/contract",
            json={"shotSize": "不存在", "focalLengthMm": 5},
            timeout=10,
        )
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("镜头契约校验未通过", response.json()["error"])
        response = requests.get(
            f"{base}/api/episodes/ep-golden/contracts", timeout=10
        )
        self.assertEqual(response.json()["state"]["summary"]["explicitContracts"], 1)

        response = requests.post(
            f"{base}/api/episodes/ep-golden/contracts/validate",
            json={"stage": "preflight", "refreshLedger": True},
            timeout=10,
        )
        self.assertEqual(response.status_code, 200, response.text)
        state = response.json()["state"]
        self.assertEqual(state["summary"]["errors"], 0)
        self.assertTrue(state["savedLedgerUpdatedAt"])

        response = requests.delete(
            f"{base}/api/episodes/ep-golden/scenes/s1/contract", timeout=10
        )
        self.assertEqual(response.status_code, 200, response.text)
        response = requests.get(f"{base}/api/episodes/ep-golden/contracts", timeout=10)
        state = response.json()["state"]
        self.assertEqual(state["summary"]["explicitContracts"], 0)
        self.assertEqual(state["summary"]["inferredContracts"], 2)
        saved = requests.get(f"{base}/api/episodes/ep-golden", timeout=10).json()["episode"]
        scene = next(item for item in saved["scenes"] if item["id"] == "s1")
        self.assertIsNone(scene.get("contract"))

        response = requests.delete(
            f"{base}/api/episodes/ep-golden/scenes/missing/contract", timeout=10
        )
        self.assertEqual(response.status_code, 404, response.text)


if __name__ == "__main__":
    unittest.main(verbosity=2)

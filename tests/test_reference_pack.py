# -*- coding: utf-8 -*-
"""镜头级参考包（ReferencePack）+ 多候选评审 + 定向重抽 + 预算上限。

覆盖：
- 纯函数：六槽位构建、指纹/血统、参考图顺序、提示词块、评审简报、diff、预算账；
- 视觉复查：normalize_shot_review / judge_shot_review / VisualAuditor.review_shot；
- 服务层：参考包读写与 stale、候选评审、VLM 缓存/异常回退、定向重抽、
  人工改选追溯、generate_keyframes 与自动重试的预算闸门；
- HTTP 路由：GET/PUT reference-pack、review、reroll 参数校验、keyframe source。

Run:  python -m unittest tests.test_reference_pack -v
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
from unittest import mock

import requests
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom import pipeline as pipeline_module  # noqa: E402
from darkroom import reference_pack as rp  # noqa: E402
from darkroom import shot_contract as sc  # noqa: E402
from darkroom import vision  # noqa: E402
from darkroom.config import Config  # noqa: E402
from darkroom.decisions import read_decisions  # noqa: E402
from darkroom.pipeline import EpisodeService  # noqa: E402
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


# ---------------------------------------------------------------------------
# 纯函数夹具
# ---------------------------------------------------------------------------
def base_episode() -> dict:
    return {
        "id": "ep-ref",
        "ratio": "16:9",
        "settings": {"styleKey": "semi"},
        "cast": [
            {
                "name": "织雪",
                "referenceImageId": "i0001",
                "referenceImageIds": ["i0001", "i0003"],
                "face": "窄长脸",
                "hair": "黑色长发",
                "body": "纤细",
                "outfit": "米色雨衣",
            }
        ],
        "locations": [
            {
                "id": "SCN-0001",
                "assetId": "LOC-1",
                "name": "面包店",
                "imageId": "i-loc",
                "sceneAnchors": ["柜台", "玻璃窗"],
            }
        ],
        "props": [
            {
                "id": "p1",
                "assetId": "PROP-1",
                "name": "黑面包",
                "visualLock": "椭圆形深褐色硬壳面包",
                "forbidden": ["金黄法棍"],
            }
        ],
    }


def base_scene(**overrides) -> dict:
    scene = {
        "id": "s1",
        "title": "递面包",
        "index": 1,
        "beatId": "b1",
        "duration": 4,
        "setting": "雨夜的面包店，玻璃窗外雨丝斜落",
        "characters": ["织雪"],
        "castRefs": [{"name": "织雪", "lookId": "i-look"}],
        "sceneAssetId": "SCN-0001",
        "propAssetIds": ["p1"],
        "entryState": "站在柜台前",
        "exitState": "把面包递出",
        "prompt": "中景，织雪站在画面左侧，手里拿着黑面包",
        "videoPrompt": "中景，织雪站在画面左侧，手里拿着黑面包",
        "contract": {
            "source": "explicit",
            "shotSize": "中景",
            "cameraAngle": "eye_level",
            "focalLengthMm": 35,
            "cameraMove": "push_in",
            "axis": {"line": ["织雪"], "screenDirection": "left_to_right"},
            "lighting": {"timeOfDay": "night", "sources": ["暖灯"], "direction": "back"},
            "location": {
                "sceneAssetId": "SCN-0001",
                "name": "面包店",
                "anchors": ["柜台", "玻璃窗"],
            },
            "cast": [
                {"name": "织雪", "wardrobe": "米色雨衣", "screenSide": "left", "facing": "right"}
            ],
            "props": [{"name": "黑面包", "state": "held", "holder": "织雪"}],
            "action": {"entry": "站在柜台前", "exit": "把面包递出"},
            "dialogue": [],
        },
    }
    scene.update(overrides)
    return scene


def raw_grade(identity=90, size="中景", palette=80, presence=True) -> dict:
    return {
        "source": "keyframe",
        "identity": {"avg": identity},
        "shotSize": {"label": size, "faceRatio": 0.2},
        "presence": {"framesWithFace": 1 if presence else 0, "expected": 1},
        "palette": {"avg": palette},
    }


class FakeScorer:
    def __init__(self, values: dict | None = None):
        self.values = values or {}
        self.calls: list[dict] = []
        self.index_refreshed = False

    def refresh_index(self) -> None:
        self.index_refreshed = True

    def references_for(self, _episode: dict) -> dict:
        return {"cast": ["refs"]}

    def score_image(self, image_id, names, references, palette, text, staging=None):
        self.calls.append(
            {
                "imageId": image_id,
                "names": list(names),
                "references": references,
                "palette": list(palette),
                "text": text,
                "staging": staging,
            }
        )
        value = self.values.get(image_id, raw_grade(90))
        if isinstance(value, Exception):
            raise value
        return value


class FakeAuditor:
    def __init__(self, responses: list | None = None, available: bool = True):
        self.responses = list(responses or [])
        self.available_flag = available
        self.calls: list[dict] = []

    def available(self) -> bool:
        return self.available_flag

    def review_shot(self, path, *, contract=None, reference_pack=None, cast=None):
        self.calls.append(
            {
                "path": Path(path),
                "contract": contract,
                "pack": reference_pack,
                "cast": cast,
            }
        )
        if not self.responses:
            return {"verdict": "pass", "checks": [], "issues": [], "summary": "一致"}
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


# ---------------------------------------------------------------------------
# 纯函数：参考包 schema / 指纹 / 差异 / 提示词
# ---------------------------------------------------------------------------
class PackBuildTests(unittest.TestCase):
    def build(self, **kwargs) -> dict:
        episode = copy.deepcopy(base_episode())
        scene = copy.deepcopy(base_scene())
        params = {
            "episode": episode,
            "scene": scene,
            "role": "first",
            "refs": ["i-loc", "i0001", "i0003", "i-prev"],
            "previous_last_image_id": "i-prev",
            "palette": ["#112233", "#445566"],
            "style_data": {
                "name": "测试画风",
                "negativeTerms": ["低清晰度", "高饱和"],
                "promptSuffix": "雨夜胶片颗粒",
                "lut": {"path": "luts/a.cube", "enabled": True, "ready": True},
            },
            "taste_bans": "不要画成现代汽车",
            "extra_negative": "雨夜不要出现太阳",
            "built_at": "2026-12-24T10:00:00+08:00",
        }
        params.update(kwargs)
        return rp.build_pack(**params)

    def test_slots_lineage_versions_and_refs(self):
        pack = self.build()
        self.assertEqual(pack["schemaVersion"], rp.SCHEMA_VERSION)
        self.assertEqual(pack["episodeId"], "ep-ref")
        self.assertEqual(pack["sceneId"], "s1")
        self.assertEqual(pack["role"], "first")
        self.assertEqual(pack["contractSource"], "explicit")
        self.assertEqual(set(pack["slots"]), set(rp.SLOT_KEYS))
        self.assertEqual(pack["id"], "RB-" + pack["fingerprint"][:8].upper())
        self.assertEqual(len(pack["fingerprint"]), 16)
        self.assertEqual(len(pack["contractFingerprint"]), 16)

        identity = pack["slots"]["identity"][0]
        self.assertEqual(identity["name"], "织雪")
        self.assertEqual(identity["asset"], "cast")
        self.assertEqual(identity["assetId"], "CAST-0001")
        self.assertEqual(identity["lookId"], "i-look")
        self.assertEqual(identity["styleKey"], "semi")
        self.assertEqual(identity["imageIds"], ["i0001", "i0003", "i-look"])
        self.assertIn("黑色长发", identity["look"])
        self.assertIn("米色雨衣", identity["look"])
        self.assertEqual(len(identity["version"]), 16)

        outfit = pack["slots"]["outfit"][0]
        self.assertEqual(outfit["outfit"], "米色雨衣")
        self.assertEqual(outfit["source"], "contract")
        self.assertEqual(outfit["lookId"], "i-look")
        self.assertEqual(len(outfit["version"]), 16)

        location = pack["slots"]["location"]
        self.assertEqual(location["asset"], "location")
        self.assertEqual(location["assetId"], "SCN-0001")
        self.assertEqual(location["worldAssetId"], "LOC-1")
        self.assertEqual(location["name"], "面包店")
        self.assertEqual(location["imageId"], "i-loc")
        self.assertEqual(location["anchors"], ["柜台", "玻璃窗"])
        self.assertEqual(location["setting"], "雨夜的面包店，玻璃窗外雨丝斜落")
        self.assertEqual(len(location["version"]), 16)

        prop = pack["slots"]["prop"][0]
        self.assertEqual(prop["asset"], "prop")
        self.assertEqual(prop["assetId"], "p1")
        self.assertEqual(prop["worldAssetId"], "PROP-1")
        self.assertEqual(prop["name"], "黑面包")
        self.assertEqual(prop["state"], "held")
        self.assertEqual(prop["holder"], "织雪")
        self.assertEqual(prop["visualLock"], "椭圆形深褐色硬壳面包")
        self.assertEqual(prop["forbidden"], ["金黄法棍"])
        self.assertEqual(prop["source"], "card")

        style = pack["slots"]["style"]
        self.assertEqual(style["assetId"], "semi")
        self.assertEqual(style["styleKey"], "semi")
        self.assertEqual(style["name"], "测试画风")
        self.assertEqual(style["palette"], ["#112233", "#445566"])
        self.assertEqual(style["promptSuffix"], "雨夜胶片颗粒")
        self.assertEqual(style["negativeTerms"], ["低清晰度", "高饱和"])
        self.assertEqual(style["lut"], {"path": "luts/a.cube", "enabled": True, "ready": True})
        self.assertGreater(style["revision"], 0)
        self.assertTrue(style["visualLine"])
        self.assertEqual(len(style["version"]), 16)

        negative = pack["slots"]["negative"]
        sources = [item["source"] for item in negative["items"]]
        self.assertEqual(sources, ["style", "bible", "taste", "prop", "tone"])
        self.assertIn("低清晰度；高饱和", negative["text"])
        self.assertIn("不要画成现代汽车", negative["text"])
        self.assertIn("黑面包不要画成：金黄法棍", negative["text"])
        self.assertIn("雨夜不要出现太阳", negative["text"])
        self.assertEqual(pack["negative"], negative["text"])
        self.assertEqual(len(negative["digest"]), 16)

        self.assertEqual(
            [(item["imageId"], item["role"], item["slot"]) for item in pack["refs"]],
            [
                ("i-loc", "scene", "location"),
                ("i0001", "identity", "identity"),
                ("i0003", "identity", "identity"),
                ("i-prev", "prev", "action"),
            ],
        )
        self.assertEqual(pack["refs"][0]["label"], "场景卡（面包店）")
        self.assertEqual(pack["refs"][1]["label"], "织雪角色参考")
        self.assertEqual(pack["refs"][3]["label"], "上一镜尾帧（连续性）")
        self.assertEqual(len(pack["refs"][0]["version"]), 16)

        lineage = pack["lineage"]
        self.assertEqual(
            [entry["slot"] for entry in lineage],
            ["identity", "outfit", "location", "prop", "style", "negative"]
            + ["ref", "ref", "ref", "ref"],
        )
        self.assertEqual(rp.lineage(pack), lineage)
        self.assertEqual(rp.pack_fingerprint(pack), pack["fingerprint"])
        self.assertEqual(rp.lineage(None), [])
        fallback = rp.lineage({"slots": pack["slots"], "refs": []})
        self.assertTrue(all(item["slot"] != "ref" for item in fallback))

        counts = pack["counts"]
        self.assertEqual(
            counts,
            {
                "identity": 1,
                "outfit": 1,
                "location": 1,
                "prop": 1,
                "style": 1,
                "negative": 5,
                "refs": 4,
                "missing": 0,
                "warnings": 0,
            },
        )
        self.assertEqual(pack["missing"], [])
        self.assertEqual(pack["warnings"], [])

    def test_prompt_block_and_review_brief(self):
        pack = self.build()
        block = rp.prompt_block(pack)
        self.assertTrue(block.startswith("参考包 RB-"))
        self.assertIn("只作一致性核对，不替代镜头契约", block)
        self.assertIn("身份：织雪（CAST-0001/i-look）", block)
        self.assertIn("服装：织雪：米色雨衣", block)
        self.assertIn("场景：面包店（SCN-0001），已有场景卡参考图，锚点：柜台、玻璃窗", block)
        self.assertIn("道具：黑面包[held]（椭圆形深褐色硬壳面包）", block)
        self.assertIn("画风：", block)
        self.assertIn("反向：", block)
        self.assertIn(
            "参考图：第1张=场景卡（面包店）；第2张=织雪角色参考；"
            "第3张=织雪角色参考；第4张=上一镜尾帧（连续性）",
            block,
        )
        self.assertEqual(pack["prompt"], block)
        self.assertEqual(rp.prompt_block({}), "")
        self.assertEqual(rp.prompt_block(None), "")
        partial = rp.prompt_block(
            {"id": "RB-X", "slots": {}, "refs": [{"imageId": "i1", "role": "identity", "label": "角色"}]}
        )
        self.assertEqual(partial, "参考包 RB-X（只作一致性核对，不替代镜头契约）：参考图：第1张=角色。")

        brief = rp.review_brief(pack)
        self.assertIn("参考包 RB-", brief)
        self.assertIn("身份槽位：织雪", brief)
        self.assertIn("服装槽位：织雪：米色雨衣（来源 contract）", brief)
        self.assertIn("场景槽位：面包店", brief)
        self.assertIn("道具槽位：黑面包", brief)
        self.assertIn("画风槽位：", brief)
        self.assertIn("反向槽位：[style]", brief)
        self.assertIn("参考图顺序：第1张 scene/location 场景卡（面包店）（i-loc）", brief)
        self.assertEqual(rp.review_brief(None), "（没有参考包）")

    def test_fingerprint_stable_across_build_time_and_refs_keep_four(self):
        first = self.build(built_at="2026-12-24T10:00:00+08:00")
        second = self.build(built_at="2026-12-25T10:00:00+08:00")
        self.assertEqual(first["fingerprint"], second["fingerprint"])
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(first["slots"], second["slots"])
        more = self.build(refs=["i-loc", "i0001", "i0003", "i-prev", "i-extra"])
        self.assertEqual([item["imageId"] for item in more["refs"]], ["i-loc", "i0001", "i0003", "i-prev"])
        other_role = self.build(role="last", refs=["i-loc"], previous_last_image_id="")
        self.assertNotEqual(first["fingerprint"], other_role["fingerprint"])

    def test_outfit_prefers_contract_but_falls_back_for_generic_wardrobe(self):
        episode = base_episode()
        scene = base_scene()
        scene["contract"]["cast"][0]["wardrobe"] = "固定造型 · i0001"
        pack = rp.build_pack(episode, scene, refs=[])
        self.assertEqual(pack["slots"]["outfit"][0]["source"], "cast")
        self.assertEqual(pack["slots"]["outfit"][0]["outfit"], "米色雨衣")

        scene2 = base_scene()
        scene2["contract"]["cast"][0]["wardrobe"] = "深蓝雨衣"
        pack2 = rp.build_pack(episode, scene2, refs=[])
        self.assertEqual(pack2["slots"]["outfit"][0]["source"], "contract")
        self.assertEqual(pack2["slots"]["outfit"][0]["outfit"], "深蓝雨衣")
        self.assertNotEqual(
            pack["slots"]["outfit"][0]["version"], pack2["slots"]["outfit"][0]["version"]
        )

    def test_warnings_and_missing_for_sparse_scene(self):
        episode = {"id": "ep-empty", "cast": [], "locations": [], "props": []}
        scene = {"id": "s9", "characters": ["无卡角色"], "prompt": ""}
        pack = rp.build_pack(episode, scene, refs=[])
        self.assertEqual(pack["counts"]["identity"], 1)
        self.assertEqual(pack["slots"]["identity"][0]["asset"], "scene")
        self.assertEqual(pack["slots"]["identity"][0]["assetId"], "CAST-0001")
        self.assertEqual(pack["slots"]["identity"][0]["look"], "")
        self.assertEqual(pack["slots"]["identity"][0]["imageIds"], [])
        self.assertEqual([item["slot"] for item in pack["missing"]], ["identity", "location"])
        self.assertEqual(pack["slots"]["location"], {})
        self.assertEqual(pack["counts"]["location"], 0)
        messages = [item["message"] for item in pack["warnings"]]
        self.assertIn("缺少服装锁定（人物卡与镜头契约都为空）", messages)
        brief = rp.review_brief(pack)
        self.assertIn("缺失：", brief)
        self.assertIn("警告：", brief)

        # 有场景卡但没参考图；有描述没参考图；有参考图没描述
        episode2 = {
            "id": "ep-warn",
            "cast": [
                {"name": "甲", "face": "圆脸", "hair": "短发", "body": "中等"},
                {"name": "乙", "referenceImageId": "i-b"},
            ],
            "locations": [{"id": "SCN-0002", "name": "街道"}],
            "props": [],
        }
        scene2 = {
            "id": "s2",
            "characters": ["甲", "乙"],
            "sceneAssetId": "SCN-0002",
            "prompt": "中景，两人站在街道",
        }
        pack2 = rp.build_pack(episode2, scene2, refs=[])
        warnings = [(item["slot"], item["name"], item["message"]) for item in pack2["warnings"]]
        self.assertIn(
            ("identity", "甲", "缺少角色参考图，仅靠文字锁身份"),
            warnings,
        )
        self.assertIn(
            ("identity", "乙", "缺少外形描述，仅靠参考图锁身份"),
            warnings,
        )
        self.assertIn(
            ("location", "街道", "场景「街道」缺少场景卡参考图"),
            warnings,
        )
        self.assertEqual(pack2["missing"], [])

    def test_role_last_refs_anchor_and_first_prev_derivation(self):
        episode = base_episode()
        episode["scenes"] = [
            base_scene(id="s0", index=1, lastFrameImageId="i-prev"),
            base_scene(id="s1", index=2, firstFrameImageId="i-first"),
        ]
        episode["scenes"][1].pop("contract")
        current = episode["scenes"][1]
        last_pack = rp.build_pack(episode, current, role="last")
        self.assertEqual(
            [(item["imageId"], item["role"], item["slot"], item["label"]) for item in last_pack["refs"]],
            [("i-first", "anchor", "action", "本镜首帧锚点")],
        )
        current["firstFrameSource"] = "generated_from_prev"
        first_pack = rp.build_pack(episode, current, role="first")
        self.assertEqual([item["imageId"] for item in first_pack["refs"]], ["i-loc", "i0001", "i0003", "i-prev"])
        self.assertEqual(first_pack["refs"][-1]["role"], "prev")

    def test_props_from_contract_and_extra_prop_slot(self):
        episode = base_episode()
        scene = base_scene()
        scene["propAssetIds"] = []
        scene["contract"]["props"] = [
            {"name": "黑面包", "state": "on_table", "holder": ""},
            {"name": "纸袋", "state": "held", "holder": "织雪"},
        ]
        pack = rp.build_pack(episode, scene, refs=[])
        props = pack["slots"]["prop"]
        self.assertEqual([item["name"] for item in props], ["黑面包", "纸袋"])
        self.assertEqual(props[0]["assetId"], "p1")
        self.assertEqual(props[0]["state"], "on_table")
        self.assertEqual(props[0]["holder"], "")
        self.assertEqual(props[0]["source"], "card")
        self.assertEqual(props[1]["assetId"], "PROP:纸袋")
        self.assertEqual(props[1]["source"], "contract")
        self.assertEqual(props[1]["visualLock"], "")
        self.assertEqual(props[1]["forbidden"], [])

    def test_golden_fixture_castrefs_only_pack(self):
        config = Config(GOLDEN_FIXTURE)
        library = Library(config)
        episode = json.loads((GOLDEN_FIXTURE / "episodes" / "ep-golden.json").read_text(encoding="utf-8"))
        scene = episode["scenes"][0]
        pack = rp.build_pack(episode, scene, library=library)
        identity = pack["slots"]["identity"][0]
        self.assertEqual(identity["name"], "织雪")
        self.assertEqual(identity["asset"], "character")
        self.assertEqual(identity["characterId"], "c0001")
        self.assertEqual(identity["identityCode"], "CHR-D2C64E13")
        self.assertEqual(identity["assetId"], "CHR-D2C64E13")
        self.assertEqual(identity["lookId"], "i0001")
        self.assertEqual(identity["imageIds"], ["i0001"])
        self.assertEqual(pack["slots"]["outfit"][0]["outfit"], "")
        self.assertEqual(pack["slots"]["outfit"][0]["source"], "missing")
        warning_slots = [item["slot"] for item in pack["warnings"]]
        self.assertEqual(warning_slots, ["identity", "outfit", "location"])
        self.assertEqual([item["imageId"] for item in pack["refs"]], ["i0001"])
        self.assertEqual(pack["refs"][0]["role"], "identity")
        last_pack = rp.build_pack(episode, scene, role="last", library=library)
        self.assertEqual([item["imageId"] for item in last_pack["refs"]], ["i0002"])
        self.assertEqual(last_pack["refs"][0]["role"], "anchor")
        self.assertEqual(last_pack["refs"][0]["label"], "本镜首帧锚点")


class PackDiffTests(unittest.TestCase):
    def setUp(self):
        self.episode = base_episode()
        self.scene = base_scene()
        self.pack = rp.build_pack(self.episode, self.scene, refs=["i-loc", "i0001", "i0003"])

    def test_diff_identical_added_removed_and_fallback(self):
        same = rp.build_pack(self.episode, self.scene, refs=["i-loc", "i0001", "i0003"], built_at="later")
        self.assertEqual(rp.diff_packs(self.pack, same), [])
        added = rp.diff_packs(None, self.pack)
        self.assertEqual(len(added), 1)
        self.assertEqual(added[0]["slot"], "pack")
        self.assertEqual(added[0]["change"], "added")
        self.assertEqual(added[0]["to"], self.pack["fingerprint"])
        removed = rp.diff_packs(self.pack, None)
        self.assertEqual(removed[0]["change"], "removed")
        self.assertEqual(removed[0]["from"], self.pack["fingerprint"])
        self.assertEqual(rp.diff_packs(None, None), [])
        fallback = rp.diff_packs(
            {"fingerprint": "aaa", "slots": {}, "refs": []},
            {"fingerprint": "bbb", "slots": {}, "refs": []},
        )
        self.assertEqual(
            fallback,
            [
                {
                    "slot": "pack",
                    "key": "fingerprint",
                    "name": "包指纹",
                    "change": "changed",
                    "from": "aaa",
                    "to": "bbb",
                }
            ],
        )

    def test_diff_reports_outfit_location_prop_and_ref_changes(self):
        changed_scene = copy.deepcopy(self.scene)
        changed_scene["contract"]["cast"][0]["wardrobe"] = "深蓝雨衣"
        changed_scene["contract"]["location"]["anchors"] = ["门", "长桌"]
        changed_scene["contract"]["props"].append(
            {"name": "纸袋", "state": "held", "holder": "织雪"}
        )
        fresh = rp.build_pack(self.episode, changed_scene, refs=["i-loc", "i0001"])
        changes = rp.diff_packs(self.pack, fresh)
        by_key = {(item["slot"], item["key"], item["change"]) for item in changes}
        self.assertIn(("outfit", "CAST-0001", "changed"), by_key)
        self.assertIn(("location", "location", "changed"), by_key)
        self.assertIn(("prop", "PROP:纸袋", "added"), by_key)
        self.assertIn(("ref", "i0003", "removed"), by_key)
        outfit_change = next(
            item for item in changes if item["slot"] == "outfit" and item["change"] == "changed"
        )
        self.assertNotEqual(outfit_change["from"], outfit_change["to"])

    def test_prop_removed_and_style_negative_changes(self):
        keep_prop_scene = copy.deepcopy(self.scene)
        keep_prop_scene["contract"]["props"] = []
        keep_prop_scene["propAssetIds"] = []
        fresh = rp.build_pack(self.episode, keep_prop_scene, refs=["i-loc", "i0001", "i0003"])
        changes = rp.diff_packs(self.pack, fresh)
        by_key = {(item["slot"], item["key"], item["change"]) for item in changes}
        self.assertIn(("prop", "p1", "removed"), by_key)
        negative_changed = rp.build_pack(
            self.episode,
            self.scene,
            refs=["i-loc", "i0001", "i0003"],
            extra_negative="不要出现现代汽车",
        )
        slot_changes = rp.diff_packs(self.pack, negative_changed)
        self.assertIn(("negative", "negative", "changed"), {(c["slot"], c["key"], c["change"]) for c in slot_changes})


# ---------------------------------------------------------------------------
# 预算账 / 重抽上限
# ---------------------------------------------------------------------------
class BudgetTests(unittest.TestCase):
    def test_candidate_usage_stored_is_authoritative(self):
        scene = {
            "candidateUsage": {"images": 5, "rerolls": 2, "costYuan": 1.25, "updated": "t1"},
            "keyframeCandidates": [{"imageId": "i1"}, {"imageId": "i2"}],
            "firstFrameImageId": "i3",
        }
        usage = rp.candidate_usage(scene)
        self.assertEqual(usage, {"images": 5, "rerolls": 2, "costYuan": 1.25, "updated": "t1"})
        no_cost = rp.candidate_usage({"candidateUsage": {"images": 4, "rerolls": 1}})
        self.assertEqual(no_cost["costYuan"], 1.0)

    def test_candidate_usage_legacy_derivation(self):
        scene = {
            "keyframeCandidates": [
                {"imageId": "i1", "rerollRound": 1},
                {"imageId": "i1", "rerollRound": 1},
                {"imageId": "i2", "retryRound": 1},
            ],
            "firstFrameImageId": "i3",
            "lastFrameCandidates": [{"imageId": "i4"}],
            "lastFrameImageId": "i5",
            "keyframeRetry": {"round": 1},
            "rerollHistory": [{"round": 2}],
            "lastReroll": {"round": 2},
        }
        usage = rp.candidate_usage(scene, unit_price=0.5)
        self.assertEqual(usage["images"], 5)
        # retry round 1 + reroll round 1 + reroll round 2
        self.assertEqual(usage["rerolls"], 3)
        self.assertEqual(usage["costYuan"], 2.5)
        self.assertEqual(usage["updated"], "")
        # 空镜头
        empty = rp.candidate_usage({})
        self.assertEqual(empty, {"images": 0, "rerolls": 0, "costYuan": 0.0, "updated": ""})

    def test_budget_state_zero_and_money_semantics(self):
        budget = rp.budget_state({})
        self.assertEqual(budget["limits"], {"maxImages": 8, "maxRerolls": 2, "limitYuan": 0.0, "unitPrice": 0.25})
        self.assertEqual(budget["remainingImages"], 8)
        self.assertEqual(budget["remainingRerolls"], 2)
        self.assertIsNone(budget["remainingYuan"])
        self.assertEqual(budget["allowedImages"], 8)
        self.assertTrue(budget["canGenerate"])
        self.assertTrue(budget["canReroll"])
        self.assertEqual(budget["exhaustedReasons"], [])

        # 0 张图上限 = 不限图；0 次重抽 = 关闭重抽
        unlimited = rp.budget_state({}, max_images=0, max_rerolls=0)
        self.assertIsNone(unlimited["remainingImages"])
        self.assertIsNone(unlimited["allowedImages"])
        self.assertTrue(unlimited["canGenerate"])
        self.assertFalse(unlimited["canReroll"])
        self.assertEqual(unlimited["remainingRerolls"], 0)
        self.assertIn("重抽次数已达上限（0/0 次）", unlimited["exhaustedReasons"])

        # 金额预算：按单价折算允许张数（向下取整）
        priced = rp.budget_state(
            {"candidateUsage": {"images": 1, "rerolls": 0, "costYuan": 0.25}},
            limit_yuan=0.5,
            unit_price=0.25,
        )
        self.assertEqual(priced["remainingYuan"], 0.25)
        self.assertEqual(priced["allowedImages"], 1)
        self.assertTrue(priced["canReroll"])
        broke = rp.budget_state(
            {"candidateUsage": {"images": 1, "rerolls": 0, "costYuan": 0.25}},
            limit_yuan=0.2,
            unit_price=0.25,
        )
        self.assertEqual(broke["remainingYuan"], 0.0)
        self.assertEqual(broke["allowedImages"], 0)
        self.assertFalse(broke["canGenerate"])
        self.assertFalse(broke["canReroll"])
        self.assertIn("金额预算不足", broke["exhaustedReasons"][0])

        # 单价为 0 时金额上限不折算张数
        free = rp.budget_state(
            {"candidateUsage": {"images": 2, "rerolls": 0, "costYuan": 0.0}},
            limit_yuan=1.0,
            unit_price=0.0,
        )
        self.assertEqual(free["remainingYuan"], 1.0)
        self.assertEqual(free["allowedImages"], 6)
        self.assertTrue(free["canGenerate"])

    def test_budget_exhausted_reasons(self):
        scene = {"candidateUsage": {"images": 8, "rerolls": 2, "costYuan": 2.0}}
        budget = rp.budget_state(scene)
        self.assertEqual(budget["remainingImages"], 0)
        self.assertEqual(budget["remainingRerolls"], 0)
        self.assertEqual(budget["allowedImages"], 0)
        self.assertFalse(budget["canGenerate"])
        self.assertFalse(budget["canReroll"])
        joined = "；".join(budget["exhaustedReasons"])
        self.assertIn("图片数已达上限（8/8 张）", joined)
        self.assertIn("重抽次数已达上限（2/2 次）", joined)

    def test_consume_budget_snapshot_and_increment(self):
        scene = {"candidateUsage": {"images": 2, "rerolls": 1, "costYuan": 0.5, "updated": "old"}}
        base = {"images": 2, "rerolls": 1, "costYuan": 0.5, "updated": "old"}
        usage = rp.consume_budget(
            scene, images=2, rerolls=1, unit_price=0.25, updated="2026-12-24T00:00:00", base=base
        )
        self.assertEqual(
            usage,
            {
                "images": 4,
                "rerolls": 2,
                "costYuan": 1.0,
                "updated": "2026-12-24T00:00:00",
            },
        )
        self.assertEqual(scene["candidateUsage"], usage)
        again = rp.consume_budget(scene, images=1, rerolls=0, unit_price=0.25)
        self.assertEqual(again["images"], 5)
        self.assertEqual(again["rerolls"], 2)
        self.assertEqual(again["costYuan"], 1.25)
        self.assertTrue(again["updated"])
        zero = rp.consume_budget({}, images=0, rerolls=0, unit_price=0.25, updated="t")
        self.assertEqual(zero["images"], 0)
        self.assertEqual(zero["rerolls"], 0)
        self.assertEqual(zero["costYuan"], 0.0)


# ---------------------------------------------------------------------------
# 视觉复查：normalize / judge / VisualAuditor.review_shot
# ---------------------------------------------------------------------------
class ShotReviewTests(unittest.TestCase):
    def test_normalize_variants_and_synthetic_issue(self):
        empty = vision.normalize_shot_review({})
        self.assertEqual(empty["verdict"], "pass")
        self.assertTrue(empty["ok"])
        self.assertEqual(empty["issues"], [])
        self.assertEqual(empty["corrections"], [])

        data = {
            "checks": {
                "people": {"ok": True, "note": "1 人"},
                "shot_size": False,
            },
            "issues": [
                "画面多了一个人",
                {"code": "outfit color", "slot": "outfit", "level": "warning", "message": "雨衣偏暗", "correction": "改回米色雨衣"},
                {"slot": "people", "level": "error", "message": "出现陌生人", "fix": "去掉背景陌生人"},
            ],
        }
        normalized = vision.normalize_shot_review(data)
        self.assertEqual(
            normalized["checks"],
            [
                {"slot": "people", "ok": True, "note": "1 人"},
                {"slot": "shot_size", "ok": False, "note": ""},
            ],
        )
        self.assertEqual(normalized["verdict"], "fail")
        self.assertFalse(normalized["ok"])
        issues = normalized["issues"]
        self.assertEqual(len(issues), 3)
        self.assertEqual(issues[0]["code"], "shot_other")
        self.assertEqual(issues[0]["slot"], "other")
        self.assertEqual(issues[0]["level"], "warning")
        self.assertEqual(issues[0]["message"], "画面多了一个人")
        self.assertEqual(issues[0]["correction"], "画面多了一个人")
        self.assertEqual(issues[1]["code"], "shot_outfit_color")
        self.assertEqual(issues[1]["slot"], "outfit")
        self.assertEqual(issues[1]["level"], "warning")
        self.assertEqual(issues[2]["code"], "shot_identity")
        self.assertEqual(issues[2]["slot"], "identity")
        self.assertEqual(issues[2]["level"], "error")
        self.assertEqual(issues[2]["correction"], "去掉背景陌生人")
        # error 的修正排在 warning 前面
        self.assertEqual(
            normalized["corrections"],
            ["去掉背景陌生人", "画面多了一个人", "改回米色雨衣"],
        )

        fail_without_issue = vision.normalize_shot_review({"verdict": "fail"})
        self.assertEqual(fail_without_issue["verdict"], "fail")
        self.assertEqual(fail_without_issue["issues"][0]["code"], "shot_other")
        self.assertEqual(fail_without_issue["issues"][0]["level"], "error")
        self.assertFalse(fail_without_issue["ok"])
        self.assertTrue(fail_without_issue["summary"])

        warn_without_issue = vision.normalize_shot_review({"verdict": "warn"})
        self.assertEqual(warn_without_issue["issues"][0]["level"], "warning")
        self.assertTrue(warn_without_issue["ok"])

        warn_with_only_warning = vision.normalize_shot_review(
            {"verdict": "warn", "issues": [{"message": "轻微偏色"}]}
        )
        self.assertEqual(warn_with_only_warning["verdict"], "warn")
        self.assertEqual(warn_with_only_warning["issues"][0]["slot"], "other")

        error_upgraded = vision.normalize_shot_review(
            {"verdict": "fail", "issues": [{"message": "轻微偏色", "level": "warning"}]}
        )
        self.assertEqual(error_upgraded["issues"][0]["level"], "error")

    def test_normalize_is_idempotent_and_judge(self):
        data = {
            "verdict": "fail",
            "checks": [{"slot": "prop", "ok": False, "note": "画成法棍"}],
            "issues": [
                {
                    "code": "prop_wrong",
                    "slot": "prop",
                    "level": "error",
                    "message": "黑面包被画成法棍",
                    "correction": "按道具卡重画黑面包",
                }
            ],
            "summary": "道具不符",
        }
        once = vision.normalize_shot_review(data)
        twice = vision.normalize_shot_review(once)
        self.assertEqual(once, twice)
        judged = vision.judge_shot_review(once)
        self.assertFalse(judged["ok"])
        self.assertEqual(judged["verdict"], "fail")
        self.assertEqual(judged["problems"], ["黑面包被画成法棍"])
        self.assertEqual(judged["corrections"], ["按道具卡重画黑面包"])
        passed = vision.judge_shot_review({"verdict": "pass"})
        self.assertTrue(passed["ok"])
        self.assertEqual(passed["problems"], [])
        self.assertEqual(vision.judge_shot_review(None)["verdict"], "pass")

    def test_visual_auditor_review_shot_prompt_retry_and_errors(self):
        with tempfile.TemporaryDirectory(prefix="darkroom-shot-review-") as tmp:
            config = Config(Path(tmp) / "vault")
            image_path = Path(tmp) / "frame.png"
            image_path.write_bytes(png_bytes())
            auditor = vision.VisualAuditor(config)
            auditor.key = "local-test-key-not-real"
            calls = []

            def fake_chat(prompt, encoded, max_tokens):
                calls.append({"prompt": prompt, "encoded": encoded, "max_tokens": max_tokens})
                if len(calls) == 1:
                    return ""
                return json.dumps(
                    {
                        "verdict": "warn",
                        "checks": [{"slot": "identity", "ok": True, "note": "织雪一致"}],
                        "issues": [
                            {
                                "code": "outfit",
                                "slot": "outfit",
                                "level": "warning",
                                "message": "雨衣颜色偏暗",
                                "correction": "米色雨衣",
                            }
                        ],
                        "summary": "仅服装轻微偏暗",
                    },
                    ensure_ascii=False,
                )

            auditor._chat = fake_chat
            pack = rp.build_pack(base_episode(), base_scene(), refs=["i-loc", "i0001"])
            contract = sc.contract_of(base_scene(), base_episode())
            result = auditor.review_shot(
                image_path,
                contract=contract,
                reference_pack=pack,
                cast=[{"name": "织雪", "look": "黑色长发，米色雨衣"}],
            )
            self.assertEqual(len(calls), 2)
            self.assertEqual([call["max_tokens"] for call in calls], [5200, 7200])
            self.assertTrue(calls[0]["encoded"].startswith("data:image/jpeg;base64,"))
            prompt = calls[0]["prompt"]
            self.assertIn("镜头契约（必须遵守）", prompt)
            self.assertIn("中景", prompt)
            self.assertIn(f"参考包 {pack['id']}", prompt)
            self.assertIn("织雪", prompt)
            self.assertEqual(result["verdict"], "warn")
            self.assertTrue(result["ok"])
            self.assertEqual(result["corrections"], ["米色雨衣"])
            self.assertEqual(result["issues"][0]["code"], "shot_outfit")
            self.assertEqual(result["checks"][0]["slot"], "identity")
            self.assertIn("raw", result)
            self.assertIn("仅服装轻微偏暗", result["raw"])

            # 没有契约时给出占位，而不是空着
            calls.clear()
            auditor._chat = lambda prompt, encoded, max_tokens: (
                calls.append(prompt) or json.dumps({"verdict": "pass", "issues": []})
            )
            empty_contract = auditor.review_shot(
                image_path, contract={}, reference_pack=None, cast=[]
            )
            self.assertEqual(empty_contract["verdict"], "pass")
            self.assertIn("镜头契约缺失", calls[0])
            self.assertIn("没有参考包", calls[0])

            # 两次失败后抛出明确错误
            auditor._chat = lambda prompt, encoded, max_tokens: "不是 JSON"
            with self.assertRaises(RuntimeError) as bad:
                auditor.review_shot(image_path, contract=contract, reference_pack=pack)
            self.assertIn("镜头审查失败", str(bad.exception))
            with self.assertRaises(FileNotFoundError):
                auditor.review_shot(Path(tmp) / "missing.png")
            auditor.key = ""
            with self.assertRaises(RuntimeError) as no_key:
                auditor.review_shot(image_path)
            self.assertIn("没有配置 DeepSeek Key", str(no_key.exception))


# ---------------------------------------------------------------------------
# 服务层夹具
# ---------------------------------------------------------------------------
def service_episode() -> dict:
    return {
        "id": "ep-ref-svc",
        "title": "参考包测试",
        "ratio": "16:9",
        "settings": {"styleKey": "semi"},
        "cast": [
            {
                "name": "织雪",
                "characterId": "c0001",
                "referenceImageId": "i0001",
                "referenceImageIds": ["i0001"],
                "face": "窄长脸",
                "hair": "黑色长发",
                "body": "纤细",
                "outfit": "米色雨衣",
            }
        ],
        "locations": [{"id": "SCN-0001", "name": "面包店"}],
        "props": [],
        "scenes": [
            {
                "id": "s1",
                "title": "递面包",
                "index": 1,
                "beatId": "b1",
                "duration": 4,
                "sceneAssetId": "SCN-0001",
                "characters": ["织雪"],
                "castRefs": [{"name": "织雪", "characterId": "c0001", "lookId": "i0001"}],
                "setting": "雨夜的面包店，柜台上有暖灯",
                "entryState": "站在柜台前",
                "exitState": "把面包递出",
                "prompt": "中景，织雪站在画面左侧，手里拿着黑面包",
                "videoPrompt": "中景，织雪站在画面左侧，手里拿着黑面包",
                "firstFrameImageId": "i0002",
                "keyframeCandidates": [
                    {
                        "imageId": "i0002",
                        "score": 70,
                        "scoreNote": "色板",
                        "source": "generate",
                    }
                ],
                "contract": copy.deepcopy(base_scene()["contract"]),
            }
        ],
    }


class ServiceBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-refpack-")
        self.vault = Path(self.tmp.name) / "vault"
        shutil.copytree(GOLDEN_FIXTURE, self.vault, ignore=shutil.ignore_patterns(".DS_Store"))
        self.config = Config(self.vault)
        self.library = Library(self.config)
        self.service = EpisodeService(self.config, self.library)

    def tearDown(self):
        self.tmp.cleanup()

    def write_episode(self, episode: dict | None = None, *, scene_overrides: dict | None = None) -> dict:
        data = copy.deepcopy(episode or service_episode())
        if scene_overrides:
            data["scenes"][0].update(scene_overrides)
        self.service._save(data)
        return data

    def scene_of(self, episode_id: str, scene_id: str = "s1") -> dict:
        saved = self.service._load(episode_id)
        return next(item for item in saved["scenes"] if item.get("id") == scene_id)

    def fake_generate(self, ids: list[str] | None = None):
        ids = list(ids or ["i9001"])
        calls: list[dict] = []

        def generate(_self, **kwargs):
            index = len(calls)
            calls.append(kwargs)
            image_id = ids[min(index, len(ids) - 1)]
            return {
                "images": [
                    {
                        "id": image_id,
                        "imageUrl": f"/media/images/{image_id}.jpg",
                        "thumbUrl": f"/media/thumbs/{image_id}.jpg",
                    }
                ]
            }

        return generate, calls


class ReferencePackServiceTests(ServiceBase):
    def test_scene_reference_pack_read_refresh_stale_and_roles(self):
        self.write_episode()
        first = self.service.scene_reference_pack("ep-ref-svc", "s1")
        self.assertEqual(first["role"], "first")
        self.assertEqual(first["episodeId"], "ep-ref-svc")
        self.assertEqual(first["sceneId"], "s1")
        self.assertEqual(first["pack"]["role"], "first")
        self.assertIsNone(first["stored"])
        self.assertFalse(first["stale"])
        self.assertEqual(first["storedAt"], "")
        self.assertEqual(first["changes"][0]["slot"], "pack")
        self.assertEqual(first["changes"][0]["change"], "added")
        self.assertEqual(first["pack"]["slots"]["identity"][0]["name"], "织雪")
        self.assertEqual(first["pack"]["slots"]["identity"][0]["asset"], "character")
        self.assertEqual(first["pack"]["slots"]["identity"][0]["assetId"], "CAST-0001")
        self.assertEqual(first["pack"]["slots"]["identity"][0]["identityCode"], "CHR-D2C64E13")
        self.assertEqual(first["pack"]["slots"]["outfit"][0]["outfit"], "米色雨衣")
        self.assertEqual(first["pack"]["slots"]["location"]["name"], "面包店")
        # 推导参考图：角色定妆图
        self.assertEqual(
            [(item["imageId"], item["role"]) for item in first["pack"]["refs"]],
            [("i0001", "identity")],
        )
        self.assertEqual(first["budget"]["usage"]["images"], 1)
        self.assertIsNone(first["review"])
        self.assertIn("scenes", first["episode"])

        saved = self.service.scene_reference_pack("ep-ref-svc", "s1", refresh=True)
        self.assertFalse(saved["stale"])
        self.assertEqual(saved["changes"], [])
        self.assertIsNotNone(saved["stored"])
        self.assertEqual(saved["stored"]["fingerprint"], saved["pack"]["fingerprint"])
        self.assertTrue(saved["storedAt"])
        scene = self.scene_of("ep-ref-svc")
        self.assertEqual(scene["referencePacks"]["first"]["fingerprint"], saved["pack"]["fingerprint"])
        self.assertEqual(scene["referencePack"]["fingerprint"], saved["pack"]["fingerprint"])
        self.assertTrue(scene["referencePackUpdatedAt"])

        # 再读：包指纹不变 → 不 stale，不重写
        again = self.service.scene_reference_pack("ep-ref-svc", "s1")
        self.assertFalse(again["stale"])
        self.assertEqual(again["changes"], [])
        self.assertEqual(again["stored"]["fingerprint"], saved["pack"]["fingerprint"])
        self.assertEqual(again["storedAt"], saved["stored"]["builtAt"])

        # 修改服装 → 已存包 stale，但不覆盖已存包
        episode = self.service._load("ep-ref-svc")
        episode["scenes"][0]["contract"]["cast"][0]["wardrobe"] = "深蓝雨衣"
        self.service._save(episode)
        stale = self.service.scene_reference_pack("ep-ref-svc", "s1")
        self.assertTrue(stale["stale"])
        self.assertEqual(stale["stored"]["slots"]["outfit"][0]["outfit"], "米色雨衣")
        self.assertEqual(stale["pack"]["slots"]["outfit"][0]["outfit"], "深蓝雨衣")
        self.assertNotEqual(stale["stored"]["fingerprint"], stale["pack"]["fingerprint"])
        self.assertTrue(
            any(
                item["slot"] == "outfit" and item["change"] == "changed"
                for item in stale["changes"]
            )
        )
        refreshed = self.service.scene_reference_pack("ep-ref-svc", "s1", refresh=True)
        self.assertFalse(refreshed["stale"])
        self.assertEqual(refreshed["changes"], [])
        self.assertEqual(
            self.scene_of("ep-ref-svc")["referencePacks"]["first"]["slots"]["outfit"][0]["outfit"],
            "深蓝雨衣",
        )

        # 尾帧角色独立存包，legacy referencePack 保持首帧包
        last = self.service.scene_reference_pack("ep-ref-svc", "s1", role="LAST", refresh=True)
        self.assertEqual(last["role"], "last")
        self.assertEqual(last["pack"]["role"], "last")
        self.assertEqual(
            [(item["imageId"], item["role"], item["slot"]) for item in last["pack"]["refs"]],
            [("i0002", "anchor", "action")],
        )
        scene = self.scene_of("ep-ref-svc")
        self.assertEqual(scene["referencePacks"]["last"]["role"], "last")
        self.assertEqual(scene["referencePack"]["role"], "first")
        read_last = self.service.scene_reference_pack("ep-ref-svc", "s1", role="last")
        self.assertFalse(read_last["stale"])
        self.assertEqual(read_last["changes"], [])
        self.assertEqual(read_last["stored"]["fingerprint"], last["pack"]["fingerprint"])

    def test_scene_reference_pack_errors(self):
        self.write_episode(scene_overrides={"trashed": True})
        with self.assertRaises(ValueError) as trashed:
            self.service.scene_reference_pack("ep-ref-svc", "s1")
        self.assertIn("分镜已移入回收站", str(trashed.exception))
        with self.assertRaises(KeyError) as missing:
            self.service.scene_reference_pack("ep-ref-svc", "missing")
        self.assertIn("分镜不存在", str(missing.exception))

    def test_keyframe_prompt_injects_pack_only_when_given(self):
        episode = self.service._load("ep-golden")
        scene = episode["scenes"][0]
        baseline = self.service._keyframe_prompt(episode, scene, [])
        self.assertEqual(self.service._keyframe_prompt(episode, scene, [], reference_pack={}), baseline)
        self.assertEqual(self.service._keyframe_prompt(episode, scene, [], reference_pack=None), baseline)
        pack = self.service._build_scene_pack(episode, scene, refs=["i0001"])
        injected = self.service._keyframe_prompt(episode, scene, ["i0001"], reference_pack=pack)
        self.assertNotEqual(injected, baseline)
        self.assertIn("参考包 RB-", injected)
        self.assertIn("只作一致性核对，不替代镜头契约", injected)
        self.assertIn("织雪", injected)
        self.assertIn(pack["prompt"], injected)

        # 显式契约：契约块在前，参考包在后
        rich = service_episode()
        self.write_episode(rich)
        saved = self.service._load("ep-ref-svc")
        scene = saved["scenes"][0]
        pack = self.service._build_scene_pack(saved, scene, refs=["i0001"])
        prompt = self.service._keyframe_prompt(saved, scene, ["i0001"], reference_pack=pack)
        self.assertLess(prompt.index("镜头契约（必须遵守）"), prompt.index("参考包 RB-"))

    def test_generate_keyframes_records_pack_and_respects_budget(self):
        episode = service_episode()
        episode["scenes"][0]["candidateUsage"] = {
            "images": 7,
            "rerolls": 0,
            "costYuan": 1.75,
            "updated": "t0",
        }
        episode["scenes"][0]["keyframeCandidates"] = []
        self.write_episode(episode)
        generate, calls = self.fake_generate(["i9001"])
        with mock.patch.object(pipeline_module.ImageGenerationService, "generate", new=generate):
            result = self.service.generate_keyframes(
                "ep-ref-svc", scene_ids=["s1"], count=2, size="512x512"
            )
        self.assertEqual(len(calls), 1)  # 预算只允许再出 1 张
        self.assertEqual(result["generated"], 1)
        self.assertEqual(result["budgetSkipped"], [])
        kwargs = calls[0]
        self.assertEqual(kwargs["reference_image_ids"], ["i0001"])
        self.assertIn("参考包 RB-", kwargs["prompt"])
        self.assertIn("只作一致性核对，不替代镜头契约", kwargs["prompt"])
        self.assertEqual(kwargs["size"], "512x512")
        scene = self.scene_of("ep-ref-svc")
        self.assertEqual(scene["candidateUsage"]["images"], 8)
        self.assertEqual(scene["candidateUsage"]["rerolls"], 0)
        self.assertEqual(scene["candidateUsage"]["costYuan"], 2.0)
        self.assertEqual(len(scene["keyframeCandidates"]), 1)
        candidate = scene["keyframeCandidates"][0]
        self.assertEqual(candidate["imageId"], "i9001")
        self.assertEqual(candidate["source"], "generate")
        self.assertTrue(candidate["packFingerprint"])
        pack = scene["referencePacks"]["first"]
        self.assertEqual(pack["fingerprint"], candidate["packFingerprint"])
        self.assertEqual(scene["referencePack"]["id"], pack["id"])
        self.assertIn("参考包 RB-", scene["keyframePrompt"])
        self.assertEqual(scene["keyframeImageIds"], ["i9001"])
        ledger = [
            json.loads(line)
            for line in (self.vault / "costs" / "ledger.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.assertTrue(
            any(
                item.get("label") == "keyframes"
                and item.get("episodeId") == "ep-ref-svc"
                and item.get("units") == 1
                for item in ledger
            )
        )

        # 预算已满：规划阶段直接跳过，不出图也不写包
        exhausted = service_episode()
        exhausted["scenes"][0]["candidateUsage"] = {
            "images": 8,
            "rerolls": 0,
            "costYuan": 2.0,
            "updated": "t0",
        }
        exhausted["scenes"][0]["keyframeCandidates"] = []
        self.write_episode(exhausted)
        generate2, calls2 = self.fake_generate(["i9002"])
        with mock.patch.object(pipeline_module.ImageGenerationService, "generate", new=generate2):
            skipped = self.service.generate_keyframes(
                "ep-ref-svc", scene_ids=["s1"], count=1, size="512x512"
            )
        self.assertEqual(calls2, [])
        self.assertEqual(skipped["generated"], 0)
        self.assertEqual(len(skipped["budgetSkipped"]), 1)
        item = skipped["budgetSkipped"][0]
        self.assertEqual(item["sceneId"], "s1")
        self.assertEqual(item["title"], "递面包")
        self.assertIn("图片数已达上限（8/8 张）", item["reasons"][0])
        self.assertFalse(item["budget"]["canGenerate"])
        scene = self.scene_of("ep-ref-svc")
        self.assertNotIn("referencePacks", scene)
        self.assertNotIn("keyframePrompt", scene)

    def test_retry_keyframe_round_respects_budget_and_writes_pack(self):
        episode = service_episode()
        scene = copy.deepcopy(episode["scenes"][0])
        scene["candidateUsage"] = {
            "images": 8,
            "rerolls": 0,
            "costYuan": 2.0,
            "updated": "t0",
        }
        generate, calls = self.fake_generate(["i9301"])
        with mock.patch.object(pipeline_module.ImageGenerationService, "generate", new=generate):
            self.assertEqual(
                self.service._retry_keyframe_round(
                    episode, scene, ["#fff"], {"problems": ["多了一个人"]}, round_index=1
                ),
                0,
            )
        self.assertEqual(calls, [])

        scene2 = copy.deepcopy(service_episode()["scenes"][0])
        scene2["keyframeCandidates"] = []
        scene2["firstFrameImageId"] = ""
        scene2["candidateUsage"] = {
            "images": 7,
            "rerolls": 0,
            "costYuan": 1.75,
            "updated": "t0",
        }
        episode2 = service_episode()
        episode2["scenes"] = [scene2]
        self.service._save(episode2)
        generate, calls = self.fake_generate(["i9301"])
        with mock.patch.object(pipeline_module.ImageGenerationService, "generate", new=generate):
            blocked = {"blocked": [{"problems": ["多了一个人"]}]}
            generated = self.service._retry_keyframe_round(
                episode2, scene2, ["#fff"], blocked, round_index=1, count=2
            )
        self.assertEqual(generated, 1)
        self.assertEqual(len(calls), 1)
        self.assertIn("参考包 RB-", calls[0]["prompt"])
        self.assertIn("本镜修正", calls[0]["prompt"])
        self.assertEqual(scene2["candidateUsage"]["images"], 8)
        self.assertEqual(scene2["candidateUsage"]["rerolls"], 1)
        self.assertEqual(scene2["candidateUsage"]["costYuan"], 2.0)
        self.assertEqual(scene2["keyframeCandidates"][0]["source"], "auto_retry")
        self.assertEqual(scene2["keyframeCandidates"][0]["retryRound"], 1)
        self.assertEqual(
            scene2["referencePacks"]["first"]["fingerprint"],
            scene2["keyframeCandidates"][0]["packFingerprint"],
        )


class CandidateReviewTests(ServiceBase):
    def test_review_ranking_vlm_and_persistence(self):
        episode = service_episode()
        episode["scenes"][0]["keyframeCandidates"] = [
            {"imageId": "i0001", "score": 60, "scoreNote": "色板", "source": "generate"},
            {"imageId": "i0002", "score": 75, "scoreNote": "色板", "source": "generate"},
        ]
        self.write_episode(episode)
        scorer = FakeScorer({"i0001": raw_grade(70), "i0002": raw_grade(92)})
        auditor = FakeAuditor(
            [
                {
                    "verdict": "warn",
                    "checks": [{"slot": "outfit", "ok": False, "note": "雨衣偏暗"}],
                    "issues": [
                        {
                            "code": "outfit_color",
                            "slot": "outfit",
                            "level": "warning",
                            "message": "服装颜色偏暗",
                            "correction": "把雨衣改成米色",
                        }
                    ],
                    "summary": "服装有偏差",
                },
                {
                    "verdict": "pass",
                    "checks": [{"slot": "people", "ok": True, "note": "人数正确"}],
                    "issues": [],
                    "summary": "一致",
                },
            ]
        )
        result = self.service.review_scene_candidates(
            "ep-ref-svc", "s1", role="first", run_vlm=True, scorer=scorer, auditor=auditor
        )
        review = result["review"]
        self.assertTrue(scorer.index_refreshed)
        self.assertEqual([call["imageId"] for call in scorer.calls], ["i0001", "i0002"])
        self.assertEqual(len(auditor.calls), 2)
        first_call = auditor.calls[0]
        self.assertTrue(first_call["path"].exists())
        self.assertEqual(first_call["contract"]["shotSize"], "中景")
        self.assertEqual(first_call["pack"]["id"], result["pack"]["id"])
        self.assertEqual(first_call["cast"][0]["name"], "织雪")
        self.assertTrue(first_call["cast"][0]["look"])

        self.assertEqual(review["ranked"], ["i0002", "i0001"])
        self.assertEqual(review["best"]["imageId"], "i0002")
        self.assertEqual(review["best"]["grade"], "A")
        self.assertEqual(review["best"]["problems"], [])
        self.assertEqual(review["best"]["corrections"], [])
        self.assertEqual(review["best"]["vision"]["verdict"], "pass")
        self.assertTrue(review["best"]["selected"])
        self.assertEqual(review["counts"]["total"], 2)
        self.assertEqual(review["counts"]["A"], 1)
        self.assertEqual(review["counts"]["C"], 1)
        self.assertEqual(review["counts"]["B"], 0)
        self.assertEqual(review["counts"]["F"], 0)
        self.assertEqual(
            review["vlm"],
            {
                "enabled": True,
                "available": True,
                "ran": 2,
                "passed": 1,
                "warned": 1,
                "failed": 0,
                "errors": 0,
                "skipped": 0,
                "reason": "",
            },
        )
        self.assertEqual(review["recommendation"]["action"], "use")
        self.assertEqual(review["recommendation"]["imageId"], "i0002")
        self.assertEqual(review["recommendation"]["reasons"], ["综合排序第一"])
        self.assertTrue(review["summary"]["hasUsable"])
        self.assertFalse(review["summary"]["needsReroll"])
        self.assertEqual(review["summary"]["bestImageId"], "i0002")
        self.assertEqual(review["summary"]["problems"], [])
        self.assertEqual(review["summary"]["corrections"], [])
        self.assertIn("weights", review)

        worse = next(row for row in review["candidates"] if row["imageId"] == "i0001")
        self.assertEqual(worse["grade"], "C")
        self.assertFalse(worse["selected"])
        self.assertEqual(worse["failed"], ["身份"])
        self.assertEqual(worse["vision"]["status"], "ok")
        self.assertEqual(worse["vision"]["verdict"], "warn")
        self.assertEqual(worse["vision"]["issues"][0]["code"], "shot_outfit_color")
        self.assertIn("身份相似度不足（70）", worse["problems"])
        self.assertIn("服装颜色偏暗", worse["problems"])
        self.assertEqual(worse["corrections"], ["把雨衣改成米色"])
        self.assertEqual(worse["material"], "ready")

        # 已落盘：参考包、候选评审与每个候选的 review
        scene = self.scene_of("ep-ref-svc")
        self.assertEqual(scene["referencePacks"]["first"]["fingerprint"], result["pack"]["fingerprint"])
        self.assertEqual(scene["referencePack"]["fingerprint"], result["pack"]["fingerprint"])
        self.assertEqual(scene["candidateReviews"]["first"]["packFingerprint"], result["pack"]["fingerprint"])
        self.assertEqual(scene["candidateReview"]["best"]["imageId"], "i0002")
        saved_candidates = {item["imageId"]: item for item in scene["keyframeCandidates"]}
        self.assertEqual(saved_candidates["i0002"]["review"]["grade"], "A")
        self.assertEqual(saved_candidates["i0001"]["review"]["grade"], "C")
        self.assertEqual(saved_candidates["i0001"]["review"]["vision"]["verdict"], "warn")
        # 评审不消耗出图预算
        self.assertNotIn("candidateUsage", scene)
        self.assertEqual(result["budget"]["usage"]["images"], 2)
        self.assertEqual(result["budget"]["remainingImages"], 6)
        self.assertTrue(result["budget"]["canReroll"])
        self.assertEqual(result["episode"]["id"], "ep-ref-svc")

    def test_review_cache_force_and_run_vlm_false(self):
        episode = service_episode()
        episode["scenes"][0]["keyframeCandidates"] = [
            {"imageId": "i0002", "score": 75, "source": "generate"}
        ]
        self.write_episode(episode)
        first_auditor = FakeAuditor(
            [{"verdict": "pass", "checks": [], "issues": [], "summary": "一致"}]
        )
        first = self.service.review_scene_candidates(
            "ep-ref-svc",
            "s1",
            run_vlm=True,
            scorer=FakeScorer({"i0002": raw_grade(90)}),
            auditor=first_auditor,
        )
        self.assertEqual(len(first_auditor.calls), 1)
        self.assertEqual(first["review"]["vlm"]["ran"], 1)

        # 包指纹未变：复用已存 VLM 结果，不再调视觉模型
        cached_auditor = FakeAuditor([RuntimeError("不应该被调用")])
        cached = self.service.review_scene_candidates(
            "ep-ref-svc",
            "s1",
            run_vlm=True,
            scorer=FakeScorer({"i0002": raw_grade(90)}),
            auditor=cached_auditor,
        )
        self.assertEqual(cached_auditor.calls, [])
        self.assertEqual(cached["review"]["vlm"]["ran"], 1)
        self.assertEqual(cached["review"]["vlm"]["passed"], 1)
        self.assertEqual(cached["review"]["best"]["vision"]["summary"], "一致")

        # force=True 强制重新调视觉
        forced_auditor = FakeAuditor(
            [{"verdict": "warn", "issues": [{"message": "轻微偏色", "level": "warning"}], "summary": "偏色"}]
        )
        forced = self.service.review_scene_candidates(
            "ep-ref-svc",
            "s1",
            run_vlm=True,
            force=True,
            scorer=FakeScorer({"i0002": raw_grade(90)}),
            auditor=forced_auditor,
        )
        self.assertEqual(len(forced_auditor.calls), 1)
        self.assertEqual(forced["review"]["best"]["vision"]["verdict"], "warn")
        self.assertEqual(forced["review"]["recommendation"]["action"], "use")
        self.assertIn("视觉复查有警告，可定向重抽", forced["review"]["recommendation"]["reasons"])

    def test_review_run_vlm_false_and_save_false(self):
        episode = service_episode()
        episode["scenes"][0]["keyframeCandidates"] = [
            {"imageId": "i0001", "score": 60, "source": "generate"},
            {"imageId": "i0002", "score": 75, "source": "generate"},
        ]
        self.write_episode(episode)
        result = self.service.review_scene_candidates(
            "ep-ref-svc",
            "s1",
            run_vlm=False,
            scorer=FakeScorer({"i0001": raw_grade(70), "i0002": raw_grade(90)}),
            save=False,
        )
        review = result["review"]
        self.assertFalse(review["vlm"]["enabled"])
        self.assertEqual(review["vlm"]["ran"], 0)
        self.assertEqual(review["vlm"]["skipped"], 2)
        self.assertEqual(review["vlm"]["reason"], "未启用视觉评审")
        for row in review["candidates"]:
            self.assertEqual(row["vision"]["status"], "skipped")
            self.assertEqual(row["vision"]["reason"], "未启用视觉评审")
        self.assertEqual(review["best"]["imageId"], "i0002")
        # save=False 不落盘
        scene = self.scene_of("ep-ref-svc")
        self.assertNotIn("referencePacks", scene)
        self.assertNotIn("candidateReviews", scene)
        for candidate in scene["keyframeCandidates"]:
            self.assertNotIn("review", candidate)

        saved = self.service.review_scene_candidates(
            "ep-ref-svc",
            "s1",
            run_vlm=False,
            scorer=FakeScorer({"i0001": raw_grade(70), "i0002": raw_grade(90)}),
        )
        self.assertTrue(saved["review"]["vlm"]["enabled"] is False)
        scene = self.scene_of("ep-ref-svc")
        self.assertIn("referencePacks", scene)
        self.assertIn("candidateReviews", scene)

    def test_review_vlm_fail_excludes_best_and_manual_recommendation(self):
        episode = service_episode()
        episode["scenes"][0]["keyframeCandidates"] = [
            {"imageId": "i0002", "score": 75, "source": "generate"}
        ]
        self.write_episode(episode)
        fail_issue = {
            "verdict": "fail",
            "issues": [
                {
                    "code": "prop_wrong",
                    "slot": "prop",
                    "level": "error",
                    "message": "道具变成了法棍",
                    "correction": "画回黑面包",
                }
            ],
            "summary": "道具不符",
        }
        result = self.service.review_scene_candidates(
            "ep-ref-svc",
            "s1",
            run_vlm=True,
            scorer=FakeScorer({"i0002": raw_grade(92)}),
            auditor=FakeAuditor([fail_issue]),
        )
        review = result["review"]
        self.assertIsNone(review["best"])
        self.assertEqual(review["counts"]["A"], 1)
        self.assertEqual(review["vlm"]["failed"], 1)
        self.assertFalse(review["summary"]["hasUsable"])
        self.assertTrue(review["summary"]["needsReroll"])
        self.assertEqual(review["summary"]["bestImageId"], "")
        self.assertIn("道具变成了法棍", review["summary"]["problems"])
        self.assertEqual(review["summary"]["corrections"], ["画回黑面包"])
        self.assertEqual(review["recommendation"]["action"], "reroll")
        row = review["candidates"][0]
        self.assertEqual(row["grade"], "A")
        self.assertEqual(row["vision"]["status"], "ok")
        self.assertEqual(row["vision"]["verdict"], "fail")
        self.assertFalse(row["vision"]["ok"])
        self.assertEqual(row["problems"], ["道具变成了法棍"])
        self.assertEqual(row["corrections"], ["画回黑面包"])

        # 重抽上限关闭 → 没有合格候选时只能人工处理
        self.write_episode(episode)
        manual = self.service.review_scene_candidates(
            "ep-ref-svc",
            "s1",
            run_vlm=True,
            max_rerolls=0,
            scorer=FakeScorer({"i0002": raw_grade(92)}),
            auditor=FakeAuditor([fail_issue]),
        )
        recommendation = manual["review"]["recommendation"]
        self.assertEqual(recommendation["action"], "manual")
        self.assertIn("没有合格候选，且重抽预算/次数已用尽或已关闭，请人工处理", recommendation["reasons"][0])
        self.assertTrue(any("重抽次数已达上限（0/0 次）" in reason for reason in recommendation["reasons"]))

    def test_review_vlm_error_missing_image_and_no_candidates(self):
        # VLM 异常不淘汰候选，回退到评分
        episode = service_episode()
        episode["scenes"][0]["keyframeCandidates"] = [
            {"imageId": "i0002", "score": 75, "source": "generate"}
        ]
        self.write_episode(episode)
        result = self.service.review_scene_candidates(
            "ep-ref-svc",
            "s1",
            run_vlm=True,
            scorer=FakeScorer({"i0002": raw_grade(92)}),
            auditor=FakeAuditor([RuntimeError("vlm down")]),
        )
        review = result["review"]
        row = review["candidates"][0]
        self.assertEqual(row["material"], "ready")
        self.assertEqual(row["grade"], "A")
        self.assertEqual(row["vision"]["status"], "error")
        self.assertTrue(row["vision"]["available"])
        self.assertIn("RuntimeError: vlm down", row["vision"]["reason"])
        self.assertEqual(review["best"]["imageId"], "i0002")
        self.assertEqual(review["recommendation"]["action"], "use")
        self.assertEqual(review["vlm"]["errors"], 1)
        self.assertEqual(review["vlm"]["ran"], 0)
        self.assertEqual(review["vlm"]["reason"], "")

        # 图片文件不存在：不调 VLM，材料缺失
        missing_episode = service_episode()
        missing_episode["scenes"][0]["keyframeCandidates"] = [
            {"imageId": "i-missing", "score": 10, "source": "generate"}
        ]
        self.write_episode(missing_episode)
        auditor = FakeAuditor([])
        missing = self.service.review_scene_candidates(
            "ep-ref-svc",
            "s1",
            run_vlm=True,
            scorer=FakeScorer({}),
            auditor=auditor,
        )
        self.assertEqual(auditor.calls, [])
        mrow = missing["review"]["candidates"][0]
        self.assertEqual(mrow["material"], "missing")
        self.assertEqual(mrow["grade"], "F")
        self.assertEqual(mrow["failed"], ["图片"])
        self.assertIn("图片文件不存在，无法评分", mrow["problems"])
        self.assertEqual(mrow["vision"]["status"], "skipped")
        self.assertEqual(mrow["vision"]["reason"], "图片文件不存在")
        self.assertEqual(missing["review"]["vlm"]["skipped"], 1)
        self.assertEqual(missing["review"]["recommendation"]["action"], "reroll")

        # 没有候选：建议先出图
        no_candidates = service_episode()
        no_candidates["scenes"][0]["keyframeCandidates"] = []
        no_candidates["scenes"][0]["firstFrameImageId"] = ""
        self.write_episode(no_candidates)
        empty = self.service.review_scene_candidates(
            "ep-ref-svc", "s1", run_vlm=False, scorer=FakeScorer({})
        )
        ereview = empty["review"]
        self.assertEqual(ereview["counts"]["total"], 0)
        self.assertIsNone(ereview["best"])
        self.assertEqual(ereview["candidates"], [])
        self.assertEqual(ereview["recommendation"]["action"], "generate")
        self.assertEqual(ereview["recommendation"]["reasons"], ["还没有候选图，先生成候选"])
        self.assertFalse(ereview["summary"]["hasUsable"])
        self.assertTrue(ereview["summary"]["needsReroll"])

    def test_review_scorer_error_and_grade_shape(self):
        episode = service_episode()
        episode["scenes"][0]["keyframeCandidates"] = [
            {"imageId": "i0001", "score": 60, "source": "generate"},
            {"imageId": "i0002", "score": 75, "source": "generate"},
        ]
        self.write_episode(episode)
        explicit_b = {
            "source": "keyframe",
            "grade": {
                "grade": "B",
                "composite": 71.5,
                "gates": [
                    {
                        "name": "景别",
                        "ok": False,
                        "value": "近景",
                        "want": "中景",
                        "distance": 2,
                        "problems": [],
                    }
                ],
                "failed": ["景别"],
                "wantSize": "中景",
                "sizeDistance": 2,
                "faceRatio": 0.4,
                "dimensions": {"identity": 90.0, "sizeFit": 26.0, "palette": 80.0},
            },
        }
        result = self.service.review_scene_candidates(
            "ep-ref-svc",
            "s1",
            run_vlm=False,
            scorer=FakeScorer({"i0001": RuntimeError("boom"), "i0002": explicit_b}),
        )
        review = result["review"]
        self.assertEqual(review["ranked"], ["i0002", "i0001"])
        self.assertEqual(review["best"]["imageId"], "i0002")
        self.assertEqual(review["best"]["grade"], "B")
        self.assertEqual(review["counts"]["B"], 1)
        self.assertEqual(review["counts"]["F"], 1)
        self.assertEqual(review["recommendation"]["action"], "use")
        self.assertIn("当前最优等级 B，建议人工复核", review["recommendation"]["reasons"])
        failed = next(row for row in review["candidates"] if row["imageId"] == "i0001")
        self.assertEqual(failed["material"], "error")
        self.assertEqual(failed["grade"], "F")
        self.assertEqual(failed["failed"], ["评分"])
        self.assertEqual(failed["scoreError"], "RuntimeError: boom")
        self.assertIn("评分不可用：RuntimeError", failed["problems"])
        self.assertIn("RuntimeError: boom", failed["problems"])
        self.assertTrue(failed["corrections"])
        b_row = next(row for row in review["candidates"] if row["imageId"] == "i0002")
        self.assertEqual(b_row["material"], "ready")
        self.assertEqual(b_row["failed"], ["景别"])
        self.assertEqual(b_row["dimensions"], {"identity": 90.0, "sizeFit": 26.0, "palette": 80.0})
        self.assertIn("景别不符：要求中景，画面为近景", b_row["problems"])
        self.assertTrue(any("严格按镜头契约规定" in text for text in b_row["corrections"]))


class RerollTests(ServiceBase):
    def test_reroll_explicit_problems_generates_and_audits(self):
        episode = service_episode()
        episode["scenes"][0]["keyframeCandidates"] = [
            {"imageId": "i0002", "score": 70, "source": "generate"}
        ]
        self.write_episode(episode)
        generate, calls = self.fake_generate(["i9001", "i9002"])
        with mock.patch.object(pipeline_module.ImageGenerationService, "generate", new=generate):
            result = self.service.reroll_scene_candidates(
                "ep-ref-svc",
                "s1",
                role="first",
                count=2,
                problems=["服装颜色偏暗", "道具被画成法棍"],
                corrections=["把雨衣改成米色"],
            )
        self.assertTrue(result["ok"])
        self.assertEqual(result["generated"], 2)
        self.assertEqual(result["skipped"], "")
        self.assertEqual(result["role"], "first")
        self.assertEqual(result["round"], 1)
        self.assertEqual([item["imageId"] for item in result["candidates"]], ["i9001", "i9002"])
        self.assertEqual(len(calls), 2)
        prompt = calls[0]["prompt"]
        self.assertIn("定向重抽修正（依据镜头契约与参考包 RB-", prompt)
        self.assertIn("问题：服装颜色偏暗；道具被画成法棍", prompt)
        self.assertIn("修正：把雨衣改成米色", prompt)
        self.assertIn("保持镜头契约、参考包槽位、参考图顺序与绑定角色数量不变", prompt)
        self.assertIn("镜头契约（必须遵守）", prompt)
        self.assertIn("只作一致性核对，不替代镜头契约", prompt)
        self.assertEqual(calls[0]["reference_image_ids"], ["i0001"])
        self.assertEqual(calls[0]["style_key"], "semi")
        self.assertEqual(calls[0]["size"], "2048x1152")
        self.assertIn("定向重抽", calls[0]["extra_tags"])
        self.assertEqual(calls[1]["prompt"], prompt)
        for entry in result["candidates"]:
            self.assertEqual(entry["source"], "reroll")
            self.assertEqual(entry["rerollRound"], 1)
            self.assertEqual(entry["packFingerprint"], result["pack"]["fingerprint"])
            self.assertEqual(entry["problems"], ["服装颜色偏暗", "道具被画成法棍"])
            self.assertEqual(entry["corrections"], ["把雨衣改成米色"])
        self.assertEqual(result["problems"], ["服装颜色偏暗", "道具被画成法棍"])
        self.assertEqual(result["corrections"], ["把雨衣改成米色"])
        usage = result["budget"]["usage"]
        self.assertEqual(usage["images"], 3)
        self.assertEqual(usage["rerolls"], 1)
        self.assertEqual(usage["costYuan"], 0.75)
        self.assertEqual(result["budget"]["remainingImages"], 5)
        self.assertEqual(result["budget"]["remainingRerolls"], 1)
        self.assertTrue(result["budget"]["canReroll"])
        last = result["lastReroll"]
        self.assertEqual(last["round"], 1)
        self.assertEqual(last["role"], "first")
        self.assertEqual(last["generated"], 2)
        self.assertEqual(last["packId"], result["pack"]["id"])
        self.assertEqual(last["packFingerprint"], result["pack"]["fingerprint"])
        self.assertEqual(last["candidateIds"], ["i9001", "i9002"])
        self.assertEqual(last["problems"], ["服装颜色偏暗", "道具被画成法棍"])
        self.assertEqual(last["corrections"], ["把雨衣改成米色"])

        scene = self.scene_of("ep-ref-svc")
        # 人工已选首帧不被重抽覆盖
        self.assertEqual(scene["firstFrameImageId"], "i0002")
        self.assertEqual(
            [item["imageId"] for item in scene["keyframeCandidates"]],
            ["i0002", "i9001", "i9002"],
        )
        self.assertEqual(scene["keyframeImageIds"], ["i0002", "i9001", "i9002"])
        self.assertEqual(scene["keyframePrompt"], prompt)
        self.assertEqual(scene["keyframeStatus"], "candidates")
        self.assertEqual(scene["keyframeError"], "")
        self.assertEqual(scene["referencePacks"]["first"]["fingerprint"], result["pack"]["fingerprint"])
        self.assertEqual(scene["referencePack"]["fingerprint"], result["pack"]["fingerprint"])
        self.assertEqual(scene["candidateUsage"]["images"], 3)
        self.assertEqual(scene["candidateUsage"]["rerolls"], 1)
        self.assertEqual(scene["candidateUsage"]["costYuan"], 0.75)
        self.assertTrue(scene["candidateUsage"]["updated"])
        self.assertEqual(len(scene["rerollHistory"]), 1)
        self.assertEqual(scene["rerollHistory"][0]["round"], 1)
        self.assertEqual(scene["lastReroll"]["candidateIds"], ["i9001", "i9002"])

        ledger = [
            json.loads(line)
            for line in (self.vault / "costs" / "ledger.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        reroll_events = [item for item in ledger if item.get("label") == "keyframe-reroll"]
        self.assertEqual(len(reroll_events), 1)
        self.assertEqual(reroll_events[0]["kind"], "image")
        self.assertEqual(reroll_events[0]["units"], 2)
        self.assertEqual(reroll_events[0]["episodeId"], "ep-ref-svc")
        self.assertEqual(reroll_events[0]["sceneId"], "s1")
        decisions = [item for item in read_decisions(self.config) if item.get("kind") == "reference_reroll"]
        self.assertEqual(len(decisions), 1)
        self.assertEqual(decisions[0]["round"], 1)
        self.assertEqual(decisions[0]["generated"], 2)
        self.assertEqual(decisions[0]["packFingerprint"], result["pack"]["fingerprint"])
        self.assertEqual(decisions[0]["role"], "first")

    def test_reroll_skips_when_best_candidate_passes_review(self):
        episode = service_episode()
        episode["scenes"][0]["keyframeCandidates"] = [
            {"imageId": "i0002", "score": 75, "source": "generate"}
        ]
        self.write_episode(episode)
        generate, calls = self.fake_generate(["i9001"])
        auditor = FakeAuditor(
            [{"verdict": "pass", "checks": [], "issues": [], "summary": "一致"}]
        )
        with mock.patch.object(pipeline_module.ImageGenerationService, "generate", new=generate):
            result = self.service.reroll_scene_candidates(
                "ep-ref-svc",
                "s1",
                count=2,
                run_vlm=True,
                scorer=FakeScorer({"i0002": raw_grade(92)}),
                auditor=auditor,
            )
        self.assertTrue(result["ok"])
        self.assertEqual(result["generated"], 0)
        self.assertEqual(result["skipped"], "review_passed")
        self.assertEqual(result["round"], 0)
        self.assertEqual(result["candidates"], [])
        self.assertEqual(result["prompt"], "")
        self.assertEqual(result["problems"], [])
        self.assertEqual(result["corrections"], [])
        self.assertIsNone(result["lastReroll"])
        self.assertEqual(calls, [])
        self.assertEqual(len(auditor.calls), 1)
        self.assertEqual(result["review"]["best"]["imageId"], "i0002")
        self.assertEqual(result["review"]["best"]["corrections"], [])
        self.assertEqual(result["budget"]["usage"]["rerolls"], 0)
        scene = self.scene_of("ep-ref-svc")
        self.assertEqual(len(scene["keyframeCandidates"]), 1)
        self.assertNotIn("candidateUsage", scene)
        self.assertNotIn("lastReroll", scene)
        self.assertNotIn("rerollHistory", scene)
        self.assertEqual(scene["candidateReviews"]["first"]["best"]["imageId"], "i0002")
        self.assertEqual(scene["referencePacks"]["first"]["fingerprint"], result["pack"]["fingerprint"])

    def test_reroll_from_review_and_second_round_uses_stored_prompt(self):
        episode = service_episode()
        episode["scenes"][0]["keyframeCandidates"] = [
            {"imageId": "i0001", "score": 60, "source": "generate"}
        ]
        episode["scenes"][0]["firstFrameImageId"] = ""
        self.write_episode(episode)
        generate, calls = self.fake_generate(["i9101"])
        auditor = FakeAuditor(
            [
                {
                    "verdict": "warn",
                    "issues": [
                        {
                            "code": "outfit_color",
                            "slot": "outfit",
                            "level": "warning",
                            "message": "服装颜色偏暗",
                            "correction": "把雨衣改成米色",
                        }
                    ],
                    "summary": "服装偏暗",
                }
            ]
        )
        with mock.patch.object(pipeline_module.ImageGenerationService, "generate", new=generate):
            first = self.service.reroll_scene_candidates(
                "ep-ref-svc",
                "s1",
                count=1,
                run_vlm=True,
                scorer=FakeScorer({"i0001": raw_grade(70)}),
                auditor=auditor,
            )
        self.assertEqual(first["generated"], 1)
        self.assertEqual(first["round"], 1)
        self.assertEqual(len(auditor.calls), 1)
        self.assertIsNotNone(first["review"])
        self.assertEqual(first["review"]["best"]["grade"], "C")
        self.assertEqual(first["problems"], ["身份相似度不足（70）", "服装颜色偏暗"])
        self.assertEqual(first["corrections"], ["把雨衣改成米色"])
        self.assertEqual(len(calls), 1)
        prompt = calls[0]["prompt"]
        self.assertIn("问题：身份相似度不足（70）；服装颜色偏暗", prompt)
        self.assertIn("修正：把雨衣改成米色", prompt)
        self.assertEqual(calls[0]["reference_image_ids"], ["i0001"])
        scene = self.scene_of("ep-ref-svc")
        self.assertEqual(scene["candidateUsage"]["images"], 2)
        self.assertEqual(scene["candidateUsage"]["rerolls"], 1)
        self.assertEqual(scene["keyframeCandidates"][-1]["source"], "reroll")
        self.assertEqual(scene["keyframeCandidates"][-1]["rerollRound"], 1)
        stored_prompt = scene["keyframePrompt"]
        self.assertEqual(stored_prompt, prompt)

        # 第二轮：沿用已存 keyframePrompt，不重复注入参考包块，累计到重抽上限
        generate2, calls2 = self.fake_generate(["i9102"])
        with mock.patch.object(pipeline_module.ImageGenerationService, "generate", new=generate2):
            second = self.service.reroll_scene_candidates(
                "ep-ref-svc",
                "s1",
                count=1,
                problems=["道具比例不对"],
                corrections=["按黑面包道具卡保持形状"],
            )
        self.assertEqual(second["generated"], 1)
        self.assertEqual(second["round"], 2)
        self.assertEqual(len(calls2), 1)
        second_prompt = calls2[0]["prompt"]
        self.assertTrue(second_prompt.startswith(stored_prompt.rstrip()))
        self.assertEqual(second_prompt.count(second["pack"]["prompt"]), 1)
        self.assertIn("问题：道具比例不对", second_prompt)
        self.assertIn("修正：按黑面包道具卡保持形状", second_prompt)
        scene = self.scene_of("ep-ref-svc")
        self.assertEqual(scene["candidateUsage"]["images"], 3)
        self.assertEqual(scene["candidateUsage"]["rerolls"], 2)
        self.assertEqual(scene["candidateUsage"]["costYuan"], 0.75)
        self.assertEqual(len(scene["rerollHistory"]), 2)
        self.assertEqual(scene["lastReroll"]["round"], 2)
        self.assertEqual(
            [item["imageId"] for item in scene["keyframeCandidates"]],
            ["i0001", "i9101", "i9102"],
        )
        self.assertEqual(second["budget"]["remainingRerolls"], 0)
        self.assertFalse(second["budget"]["canReroll"])
        self.assertEqual(second["budget"]["exhaustedReasons"], ["重抽次数已达上限（2/2 次）"])

        generate3, calls3 = self.fake_generate(["i9103"])
        with mock.patch.object(pipeline_module.ImageGenerationService, "generate", new=generate3):
            with self.assertRaises(ValueError) as capped:
                self.service.reroll_scene_candidates(
                    "ep-ref-svc", "s1", count=1, problems=["再来一次"]
                )
        self.assertIn("不能定向重抽", str(capped.exception))
        self.assertIn("重抽次数已达上限（2/2 次）", str(capped.exception))
        self.assertEqual(calls3, [])

    def test_reroll_budget_limits_and_validation(self):
        self.write_episode()
        generate, calls = self.fake_generate(["i9401"])
        with mock.patch.object(pipeline_module.ImageGenerationService, "generate", new=generate):
            with self.assertRaises(ValueError) as no_rerolls:
                self.service.reroll_scene_candidates(
                    "ep-ref-svc", "s1", problems=["服装不对"], max_rerolls=0
                )
            self.assertIn("重抽次数已达上限（0/0 次）", str(no_rerolls.exception))
            with self.assertRaises(ValueError) as no_images:
                self.service.reroll_scene_candidates(
                    "ep-ref-svc", "s1", problems=["服装不对"], max_images=1
                )
            self.assertIn("图片数已达上限（1/1 张）", str(no_images.exception))
            with self.assertRaises(ValueError) as no_money:
                self.service.reroll_scene_candidates(
                    "ep-ref-svc", "s1", problems=["服装不对"], limit_yuan=0.25
                )
            self.assertIn("金额预算不足", str(no_money.exception))
            with self.assertRaises(ValueError) as bad_size:
                self.service.reroll_scene_candidates(
                    "ep-ref-svc", "s1", problems=["服装不对"], size="bad"
                )
            self.assertIn("图片尺寸格式应为", str(bad_size.exception))
            self.assertEqual(calls, [])
            self.assertNotIn("lastReroll", self.scene_of("ep-ref-svc"))

            # count 被剩余图片额度夹到 1
            clamped = self.service.reroll_scene_candidates(
                "ep-ref-svc",
                "s1",
                count=3,
                problems=["服装不对"],
                max_images=2,
            )
        self.assertEqual(clamped["generated"], 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(clamped["round"], 1)
        self.assertEqual(clamped["budget"]["usage"]["images"], 2)
        self.assertEqual(clamped["budget"]["usage"]["rerolls"], 1)
        self.assertEqual(clamped["budget"]["remainingImages"], 0)
        self.assertFalse(clamped["budget"]["canGenerate"])
        self.assertFalse(clamped["budget"]["canReroll"])
        self.assertEqual(clamped["budget"]["remainingRerolls"], 1)

        # 非法契约在预算检查之前就被拦住
        bad_contract = service_episode()
        bad_contract["scenes"][0]["contract"] = {"source": "explicit", "shotSize": "坏景别"}
        self.write_episode(bad_contract)
        generate2, calls2 = self.fake_generate(["i9402"])
        with mock.patch.object(pipeline_module.ImageGenerationService, "generate", new=generate2):
            with self.assertRaises(ValueError) as blocked:
                self.service.reroll_scene_candidates(
                    "ep-ref-svc", "s1", problems=["服装不对"]
                )
        self.assertTrue(str(blocked.exception).startswith("生成关键帧前镜头契约校验未通过"))
        self.assertEqual(calls2, [])

        # 回收站与不存在
        self.write_episode(scene_overrides={"trashed": True})
        with self.assertRaises(ValueError) as trashed:
            self.service.reroll_scene_candidates(
                "ep-ref-svc", "s1", problems=["服装不对"]
            )
        self.assertIn("分镜已移入回收站", str(trashed.exception))
        with self.assertRaises(KeyError) as missing:
            self.service.reroll_scene_candidates(
                "ep-ref-svc", "missing", problems=["服装不对"]
            )
        self.assertIn("分镜不存在", str(missing.exception))

    def test_reroll_last_role_uses_first_frame_anchor_and_keeps_first(self):
        episode = service_episode()
        episode["scenes"][0]["lastFrameCandidates"] = []
        episode["scenes"][0]["lastFrameImageId"] = ""
        self.write_episode(episode)
        generate, calls = self.fake_generate(["i9201"])
        with mock.patch.object(pipeline_module.ImageGenerationService, "generate", new=generate):
            result = self.service.reroll_scene_candidates(
                "ep-ref-svc",
                "s1",
                role="last",
                count=1,
                problems=["尾帧动作没有推进"],
                corrections=["让手再往前递一点"],
            )
        self.assertEqual(result["role"], "last")
        self.assertEqual(result["generated"], 1)
        self.assertEqual(result["round"], 1)
        self.assertEqual(len(calls), 1)
        kwargs = calls[0]
        self.assertEqual(kwargs["reference_image_ids"], ["i0002"])
        self.assertIn("本镜首帧", kwargs["prompt"])
        self.assertIn("问题：尾帧动作没有推进", kwargs["prompt"])
        self.assertIn("修正：让手再往前递一点", kwargs["prompt"])
        self.assertIn("只作一致性核对，不替代镜头契约", kwargs["prompt"])
        self.assertIn("尾帧", kwargs["extra_tags"])
        scene = self.scene_of("ep-ref-svc")
        self.assertEqual(scene["firstFrameImageId"], "i0002")
        self.assertEqual(scene["lastFrameImageId"], "")
        self.assertEqual([item["imageId"] for item in scene["lastFrameCandidates"]], ["i9201"])
        self.assertEqual(scene["lastFrameImageIds"], ["i9201"])
        self.assertEqual(scene["lastFramePrompt"], result["prompt"])
        self.assertEqual(scene["lastFrameStatus"], "candidates")
        self.assertEqual([item["imageId"] for item in scene["keyframeCandidates"]], ["i0002"])
        self.assertEqual(scene["referencePacks"]["last"]["role"], "last")
        self.assertEqual(
            [(item["imageId"], item["role"]) for item in scene["referencePacks"]["last"]["refs"]],
            [("i0002", "anchor")],
        )
        self.assertEqual(scene["lastReroll"]["role"], "last")
        self.assertEqual(scene["candidateUsage"]["images"], 2)
        self.assertEqual(scene["candidateUsage"]["rerolls"], 1)

    def test_reroll_empty_generation_does_not_charge_reroll(self):
        self.write_episode()
        calls = []

        def generate(_self, **kwargs):
            calls.append(kwargs)
            return {"images": []}

        with mock.patch.object(pipeline_module.ImageGenerationService, "generate", new=generate):
            result = self.service.reroll_scene_candidates(
                "ep-ref-svc", "s1", count=1, problems=["服装不对"]
            )
        self.assertFalse(result["ok"])
        self.assertEqual(result["generated"], 0)
        self.assertEqual(result["skipped"], "")
        self.assertEqual(len(calls), 1)
        scene = self.scene_of("ep-ref-svc")
        # 重抽未出图不计次，但保留一次尝试历史
        self.assertEqual(scene["candidateUsage"]["rerolls"], 0)
        self.assertEqual(scene["candidateUsage"]["images"], 1)
        self.assertEqual(scene["lastReroll"]["generated"], 0)
        self.assertEqual(scene["rerollHistory"][-1]["generated"], 0)
        decisions = [item for item in read_decisions(self.config) if item.get("kind") == "reference_reroll"]
        self.assertEqual(decisions, [])


class SelectionHistoryTests(ServiceBase):
    def test_selection_history_tracks_override_grade_and_pack(self):
        episode = service_episode()
        scene = episode["scenes"][0]
        scene["firstFrameImageId"] = "i0001"
        scene["autoPickedFrame"] = "i0001"
        scene["keyframeCandidates"] = [
            {"imageId": "i0001", "source": "generate"},
            {
                "imageId": "i0002",
                "source": "reroll",
                "review": {
                    "grade": "A",
                    "packFingerprint": "fp-cand",
                    "vision": {"verdict": "warn"},
                },
            },
        ]
        scene["referencePacks"] = {"first": {"id": "RB-STORED", "fingerprint": "fp-stored"}}
        self.write_episode(episode)

        self.service.set_keyframe("ep-ref-svc", "s1", "i0002", "first", source="human")
        scene = self.scene_of("ep-ref-svc")
        self.assertEqual(scene["firstFrameImageId"], "i0002")
        self.assertEqual(scene["autoPickedFrame"], "i0001")
        self.assertEqual(len(scene["selectionHistory"]), 1)
        item = scene["selectionHistory"][0]
        self.assertEqual(item["role"], "first")
        self.assertEqual(item["imageId"], "i0002")
        self.assertEqual(item["previous"], "i0001")
        self.assertEqual(item["source"], "human")
        self.assertFalse(item["autoPicked"])
        self.assertTrue(item["override"])
        self.assertEqual(item["grade"], "A")
        self.assertEqual(item["reviewVerdict"], "warn")
        self.assertEqual(item["packFingerprint"], "fp-cand")
        self.assertNotIn("candidateUsage", scene)

        self.service.set_keyframe("ep-ref-svc", "s1", "i0001", "first", source="auto")
        scene = self.scene_of("ep-ref-svc")
        self.assertEqual(scene["firstFrameImageId"], "i0001")
        self.assertEqual(scene["autoPickedFrame"], "i0001")
        self.assertEqual(len(scene["selectionHistory"]), 2)
        item = scene["selectionHistory"][1]
        self.assertEqual(item["previous"], "i0002")
        self.assertEqual(item["source"], "auto")
        self.assertTrue(item["autoPicked"])
        self.assertFalse(item["override"])
        self.assertEqual(item["grade"], "")
        self.assertEqual(item["reviewVerdict"], "")
        self.assertEqual(item["packFingerprint"], "fp-stored")

        self.service.set_keyframe("ep-ref-svc", "s1", "i0002", "first", source="review")
        scene = self.scene_of("ep-ref-svc")
        self.assertEqual(len(scene["selectionHistory"]), 3)
        item = scene["selectionHistory"][2]
        self.assertEqual(item["source"], "review")
        self.assertFalse(item["autoPicked"])
        self.assertTrue(item["override"])
        self.assertEqual(item["previous"], "i0001")
        self.assertEqual(item["grade"], "A")
        self.assertEqual(item["packFingerprint"], "fp-cand")
        self.assertNotIn("candidateUsage", scene)
        self.assertEqual(scene["firstFrameImageId"], "i0002")


# ---------------------------------------------------------------------------
# HTTP API
# ---------------------------------------------------------------------------
class ReferencePackApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix="darkroom-refpack-api-")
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

    def test_reference_pack_read_refresh_and_review_api(self):
        base = self.base
        response = requests.get(
            f"{base}/api/episodes/ep-golden/scenes/s1/reference-pack", timeout=10
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["role"], "first")
        self.assertEqual(data["sceneId"], "s1")
        self.assertIsNone(data["stored"])
        self.assertFalse(data["stale"])
        self.assertEqual(data["changes"][0]["slot"], "pack")
        self.assertEqual(data["changes"][0]["change"], "added")
        self.assertIsNone(data["review"])
        self.assertEqual(set(data["pack"]["slots"]), set(rp.SLOT_KEYS))
        self.assertTrue(data["pack"]["id"].startswith("RB-"))
        self.assertEqual(data["pack"]["slots"]["identity"][0]["name"], "织雪")
        self.assertEqual(
            [(item["imageId"], item["role"]) for item in data["pack"]["refs"]],
            [("i0001", "identity")],
        )
        self.assertEqual(data["budget"]["usage"]["images"], 1)
        self.assertEqual(data["budget"]["limits"]["maxImages"], 8)
        self.assertEqual(data["budget"]["limits"]["maxRerolls"], 2)
        self.assertEqual(data["episode"]["id"], "ep-golden")

        refreshed = requests.put(
            f"{base}/api/episodes/ep-golden/scenes/s1/reference-pack",
            json={"role": "first"},
            timeout=10,
        )
        self.assertEqual(refreshed.status_code, 200, refreshed.text)
        saved = refreshed.json()
        self.assertEqual(saved["changes"], [])
        self.assertFalse(saved["stale"])
        self.assertTrue(saved["storedAt"])
        fingerprint = saved["stored"]["fingerprint"]
        self.assertEqual(fingerprint, saved["pack"]["fingerprint"])

        last_saved = requests.put(
            f"{base}/api/episodes/ep-golden/scenes/s1/reference-pack",
            json={"role": "last"},
            timeout=10,
        )
        self.assertEqual(last_saved.status_code, 200, last_saved.text)
        last_data = last_saved.json()
        self.assertEqual(last_data["role"], "last")
        self.assertEqual(
            [(item["imageId"], item["role"]) for item in last_data["pack"]["refs"]],
            [("i0002", "anchor")],
        )
        last_read = requests.get(
            f"{base}/api/episodes/ep-golden/scenes/s1/reference-pack",
            params={"role": "last"},
            timeout=10,
        )
        self.assertEqual(last_read.status_code, 200, last_read.text)
        self.assertFalse(last_read.json()["stale"])
        self.assertEqual(last_read.json()["changes"], [])
        self.assertEqual(last_read.json()["stored"]["role"], "last")

        keyframes = requests.get(
            f"{base}/api/episodes/ep-golden/keyframes", timeout=10
        )
        self.assertEqual(keyframes.status_code, 200, keyframes.text)
        scenes = {item["id"]: item for item in keyframes.json()["scenes"]}
        self.assertEqual(scenes["s1"]["referencePacks"]["first"]["fingerprint"], fingerprint)
        self.assertEqual(scenes["s1"]["referencePack"]["role"], "first")
        self.assertEqual(scenes["s1"]["referencePacks"]["last"]["role"], "last")
        self.assertTrue(scenes["s1"]["referencePackUpdatedAt"])
        self.assertEqual(scenes["s1"]["candidateReviews"], {})
        self.assertEqual(scenes["s1"]["selectionHistory"], [])

        review = requests.post(
            f"{base}/api/episodes/ep-golden/scenes/s1/reference-pack/review",
            json={"role": "first", "runVlm": False},
            timeout=20,
        )
        self.assertEqual(review.status_code, 200, review.text)
        review_data = review.json()
        self.assertEqual(review_data["review"]["counts"]["total"], 0)
        self.assertEqual(review_data["review"]["recommendation"]["action"], "generate")
        self.assertFalse(review_data["review"]["vlm"]["enabled"])
        self.assertEqual(review_data["review"]["role"], "first")
        self.assertEqual(review_data["pack"]["role"], "first")

        after = requests.get(
            f"{base}/api/episodes/ep-golden/scenes/s1/reference-pack", timeout=10
        )
        self.assertEqual(after.status_code, 200, after.text)
        after_data = after.json()
        self.assertIsNotNone(after_data["stored"])
        self.assertIsNotNone(after_data["review"])
        self.assertEqual(after_data["review"]["packFingerprint"], after_data["pack"]["fingerprint"])
        keyframes2 = requests.get(
            f"{base}/api/episodes/ep-golden/keyframes", timeout=10
        ).json()
        scene1 = next(item for item in keyframes2["scenes"] if item["id"] == "s1")
        self.assertEqual(scene1["candidateReviews"]["first"]["packFingerprint"], after_data["pack"]["fingerprint"])
        self.assertEqual(scene1["candidateReview"]["packFingerprint"], after_data["pack"]["fingerprint"])

        missing = requests.get(
            f"{base}/api/episodes/ep-golden/scenes/missing/reference-pack", timeout=10
        )
        self.assertEqual(missing.status_code, 404, missing.text)
        self.assertIn("分镜不存在", missing.json()["error"])

    def test_keyframe_source_selection_and_reroll_guards_api(self):
        base = self.base
        initial = requests.get(f"{base}/api/episodes/ep-golden", timeout=10).json()["episode"]
        scene_before = next(item for item in initial["scenes"] if item["id"] == "s2")
        original_first = scene_before["firstFrameImageId"]

        picked = requests.post(
            f"{base}/api/episodes/ep-golden/scenes/s2/keyframe",
            json={"imageId": "i0001", "role": "first", "source": "human"},
            timeout=10,
        )
        self.assertEqual(picked.status_code, 200, picked.text)
        episode = picked.json()["episode"]
        scene = next(item for item in episode["scenes"] if item["id"] == "s2")
        self.assertEqual(scene["firstFrameImageId"], "i0001")
        history = scene["selectionHistory"]
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["source"], "human")
        self.assertEqual(history[0]["imageId"], "i0001")
        self.assertEqual(history[0]["previous"], original_first)
        self.assertFalse(history[0]["autoPicked"])
        self.assertFalse(history[0]["override"])

        auto = requests.post(
            f"{base}/api/episodes/ep-golden/scenes/s2/keyframe",
            json={"imageId": "i0002", "role": "first", "source": "auto"},
            timeout=10,
        )
        self.assertEqual(auto.status_code, 200, auto.text)
        scene = next(item for item in auto.json()["episode"]["scenes"] if item["id"] == "s2")
        self.assertEqual(scene["autoPickedFrame"], "i0002")
        self.assertEqual(scene["selectionHistory"][-1]["source"], "auto")
        self.assertTrue(scene["selectionHistory"][-1]["autoPicked"])
        self.assertFalse(scene["selectionHistory"][-1]["override"])

        override = requests.post(
            f"{base}/api/episodes/ep-golden/scenes/s2/keyframe",
            json={"imageId": "i0001", "role": "first", "source": "review"},
            timeout=10,
        )
        self.assertEqual(override.status_code, 200, override.text)
        scene = next(item for item in override.json()["episode"]["scenes"] if item["id"] == "s2")
        self.assertEqual(scene["firstFrameImageId"], "i0001")
        self.assertEqual(len(scene["selectionHistory"]), 3)
        self.assertEqual(scene["selectionHistory"][-1]["source"], "review")
        self.assertTrue(scene["selectionHistory"][-1]["override"])

        bad_source = requests.post(
            f"{base}/api/episodes/ep-golden/scenes/s2/keyframe",
            json={"imageId": "i0001", "role": "first", "source": "Bad Source!"},
            timeout=10,
        )
        self.assertEqual(bad_source.status_code, 400, bad_source.text)
        self.assertIn("source 只能是", bad_source.json()["error"])
        again = requests.get(f"{base}/api/episodes/ep-golden", timeout=10).json()["episode"]
        scene = next(item for item in again["scenes"] if item["id"] == "s2")
        self.assertEqual(len(scene["selectionHistory"]), 3)

        # 重抽参数/预算闸门：不会触发真实出图网络
        no_rerolls = requests.post(
            f"{base}/api/episodes/ep-golden/scenes/s2/reference-pack/reroll",
            json={"role": "first", "problems": ["服装不对"], "maxRerolls": 0},
            timeout=10,
        )
        self.assertEqual(no_rerolls.status_code, 400, no_rerolls.text)
        self.assertIn("不能定向重抽", no_rerolls.json()["error"])
        self.assertIn("重抽次数已达上限（0/0 次）", no_rerolls.json()["error"])

        bad_size = requests.post(
            f"{base}/api/episodes/ep-golden/scenes/s2/reference-pack/reroll",
            json={"role": "first", "problems": ["服装不对"], "size": "bad-size"},
            timeout=10,
        )
        self.assertEqual(bad_size.status_code, 400, bad_size.text)
        self.assertIn("图片尺寸格式应为", bad_size.json()["error"])

        after = requests.get(f"{base}/api/episodes/ep-golden", timeout=10).json()["episode"]
        scene_after = next(item for item in after["scenes"] if item["id"] == "s2")
        self.assertIsNone(scene_after.get("lastReroll"))
        self.assertIsNone(scene_after.get("referencePacks"))
        self.assertEqual(scene_after["firstFrameImageId"], "i0001")


if __name__ == "__main__":
    unittest.main(verbosity=2)

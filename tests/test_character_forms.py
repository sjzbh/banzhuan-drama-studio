"""Unit tests for same-character multi-form (gender swap / transformation) handling.

Run:  python -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import EpisodeService  # noqa: E402
from darkroom.store import Library  # noqa: E402

CHAPTER = (
    "星瑕是个十八岁的男生，今天刚被魔女学院绑走。"
    "“喝下这杯药水，你就不会难受了。”红发老师把粉色汽水推过来。"
    "星瑕喝下药水，头一晕，栽倒在桌上。"
    "再醒来时，星瑕发现自己变成了一个少女。"
    "镜子里的她眉眼清秀，栗色长发垂到腰际。"
    "“这下你总可以入学了吧。”老师笑着说。"
)


def build_service() -> EpisodeService:
    config = Config(vault_dir=Path(tempfile.mkdtemp(prefix="darkroom-forms-")))
    library = Library(config)
    return EpisodeService(config, library)


class CharacterFormTests(unittest.TestCase):
    def setUp(self) -> None:
        self.service = build_service()
        self.sentences = self.service._split_sentences(CHAPTER)

    def analyze(self, raw: dict) -> dict:
        return self.service._normalize_analysis(
            raw,
            title="入学",
            chapter=CHAPTER,
            sentences=self.sentences,
            target_seconds=120,
            duration=5,
            ratio="16:9",
            style="",
        )

    def base_raw(self, characters: list[dict], beats: list[dict]) -> dict:
        return {
            "episodeTitle": "入学",
            "summary": "星瑕喝下药水变成少女。",
            "visualStyle": "写实电影感",
            "characters": characters,
            "beats": beats,
        }

    def test_same_character_two_forms_survive_dedup(self) -> None:
        raw = self.base_raw(
            [
                {
                    "name": "星瑕·变身前",
                    "formOf": "星瑕",
                    "formLabel": "变身前",
                    "formChangeAt": 0,
                    "people": ["少年"],
                    "appearance": "十八岁清秀少年，黑色短发",
                    "outfit": "校服",
                },
                {
                    "name": "星瑕·变身后",
                    "formOf": "星瑕",
                    "formLabel": "变身后",
                    "formChangeAt": 4,
                    "people": ["少女"],
                    "appearance": "原文尚未描写，待补：栗色长发少女",
                    "outfit": "校服",
                },
            ],
            [
                {"title": "被绑", "summary": "星瑕被绑", "characters": ["星瑕"], "sentenceStart": 1, "sentenceEnd": 2},
                {"title": "喝药", "summary": "星瑕喝药", "characters": ["星瑕"], "sentenceStart": 3, "sentenceEnd": 4},
                {"title": "醒来", "summary": "星瑕变成少女", "characters": ["星瑕"], "sentenceStart": 5, "sentenceEnd": 6},
            ],
        )

        result = self.analyze(raw)

        self.assertEqual([member["name"] for member in result["cast"]], ["星瑕·变身前", "星瑕·变身后"])
        self.assertEqual(result["cast"][1]["formOf"], "星瑕")
        self.assertEqual(result["cast"][1]["formChangeAt"], 4)
        # Before the change point the pre-change form is used.
        self.assertEqual(result["beats"][0]["characters"], ["星瑕·变身前"])
        # A beat that crosses the change point resolves to the post-change form.
        self.assertEqual(result["beats"][1]["characters"], ["星瑕·变身后"])
        self.assertEqual(result["beats"][2]["characters"], ["星瑕·变身后"])

    def test_missing_full_name_is_rebuilt_from_form_fields(self) -> None:
        raw = self.base_raw(
            [
                {
                    "name": "星瑕",
                    "formOf": "星瑕",
                    "formLabel": "变身后",
                    "formChangeAt": 0,
                    "people": ["少女"],
                    "appearance": "栗色长发少女",
                    "outfit": "校服",
                }
            ],
            [
                {"title": "醒来", "summary": "星瑕变成少女", "characters": ["星瑕"], "sentenceStart": 1, "sentenceEnd": 2},
            ],
        )

        result = self.analyze(raw)

        self.assertEqual(result["cast"][0]["name"], "星瑕·变身后")
        self.assertEqual(result["beats"][0]["characters"], ["星瑕·变身后"])

    def test_duplicate_form_is_dropped(self) -> None:
        character = {
            "name": "星瑕·变身前",
            "formOf": "星瑕",
            "formLabel": "变身前",
            "formChangeAt": 0,
            "people": ["少年"],
            "appearance": "清秀少年",
        }
        raw = self.base_raw(
            [character, dict(character)],
            [{"title": "开场", "summary": "星瑕出场", "characters": ["星瑕·变身前"], "sentenceStart": 1, "sentenceEnd": 2}],
        )

        result = self.analyze(raw)

        self.assertEqual(len(result["cast"]), 1)

    def test_span_picker_defaults_to_first_form_without_change_points(self) -> None:
        members = [
            {"name": "星瑕·变身前", "formOf": "星瑕", "formLabel": "变身前", "formChangeAt": 0},
            {"name": "星瑕·变身后", "formOf": "星瑕", "formLabel": "变身后", "formChangeAt": 0},
        ]

        picked = self.service._pick_form_for_span(members, 5, 8)

        self.assertEqual(picked["name"], "星瑕·变身前")

    def test_update_beat_name_resolution_uses_beat_span(self) -> None:
        episode = {
            "cast": [
                {"name": "星瑕·变身前", "formOf": "星瑕", "formLabel": "变身前", "formChangeAt": 0},
                {"name": "星瑕·变身后", "formOf": "星瑕", "formLabel": "变身后", "formChangeAt": 4},
            ],
            "beats": [
                {"index": 1, "sentenceStart": 5, "sentenceEnd": 6},
            ],
        }

        resolved = self.service._resolve_cast_names(episode["cast"], "星瑕", 5, 6)

        self.assertEqual(resolved, ["星瑕·变身后"])

    def test_loose_form_name_resolves_by_base_prefix(self) -> None:
        cast = [
            {"name": "星瑕·变身前", "formOf": "星瑕", "formLabel": "变身前", "formChangeAt": 0},
            {
                "name": "星瑕·变化后（待揭晓）",
                "formOf": "星瑕",
                "formLabel": "变化后（待揭晓）",
                "formChangeAt": 128,
            },
        ]

        # 模型少写了「（待揭晓）」也能归到同一形态组，再按区间选形态。
        before = self.service._resolve_cast_names(cast, "星瑕·变化后", 1, 2)
        after = self.service._resolve_cast_names(cast, "星瑕·变化后", 130, 132)

        self.assertEqual(before, ["星瑕·变身前"])
        self.assertEqual(after, ["星瑕·变化后（待揭晓）"])


class ManualCastTests(unittest.TestCase):
    """手写 cast：AI 漏角色/漏形态时的兜底入口。"""

    def setUp(self) -> None:
        self.service = build_service()
        self.config = self.service.config
        episode = {
            "id": "ep0001",
            "title": "测试项目",
            "cast": [],
            "beats": [],
            "scenes": [],
            "takes": [],
            "status": "plan",
        }
        (self.config.episodes_dir / "ep0001.json").write_text(
            json.dumps(episode, ensure_ascii=False), encoding="utf-8"
        )

    def test_add_plain_member(self) -> None:
        result = self.service.add_cast_member(
            "ep0001", {"name": "星瑕", "people": ["少年"], "appearance": "清秀少年"}
        )

        self.assertEqual(len(result["cast"]), 1)
        self.assertEqual(result["cast"][0]["name"], "星瑕")
        self.assertTrue(result["cast"][0]["manual"])
        self.assertEqual(result["cast"][0]["status"], "draft")

    def test_add_form_member_builds_full_name(self) -> None:
        self.service.add_cast_member("ep0001", {"name": "星瑕"})
        result = self.service.add_cast_member(
            "ep0001", {"name": "星瑕", "formOf": "星瑕", "formLabel": "变身后"}
        )

        self.assertEqual([member["name"] for member in result["cast"]], ["星瑕", "星瑕·变身后"])
        form_member = result["cast"][1]
        self.assertEqual(form_member["formOf"], "星瑕")
        self.assertEqual(form_member["formLabel"], "变身后")

    def test_duplicate_name_is_rejected(self) -> None:
        self.service.add_cast_member("ep0001", {"name": "星瑕"})

        with self.assertRaises(ValueError):
            self.service.add_cast_member("ep0001", {"name": "星瑕"})

    def test_remove_member_clears_references(self) -> None:
        self.service.add_cast_member("ep0001", {"name": "星瑕"})
        self.service.add_cast_member("ep0001", {"name": "织雪"})
        episode = self.service._load("ep0001")
        episode["beats"] = [
            {"index": 1, "characters": ["星瑕", "织雪"]},
        ]
        episode["scenes"] = [
            {
                "id": "s1",
                "characters": ["星瑕", "织雪"],
                "dialogue": [{"speaker": "星瑕", "line": "喂"}],
            }
        ]
        self.service._save(episode)

        result = self.service.remove_cast_member("ep0001", 0)

        self.assertEqual([member["name"] for member in result["cast"]], ["织雪"])
        self.assertEqual(result["beats"][0]["characters"], ["织雪"])
        self.assertEqual(result["scenes"][0]["characters"], ["织雪"])
        self.assertEqual(result["scenes"][0]["dialogue"], [])

    def test_add_member_links_existing_card(self) -> None:
        """新项目默认不按姓名自动继承人物卡，链接要靠显式 characterId。

        见 ``_existing_character``：「新项目默认是空项目：不按姓名去资产库里自动继承」。
        """
        card = self.service.library.create_character(
            {"name": "星瑕", "people": ["少年"], "appearance": "清秀少年"}
        )
        result = self.service.add_cast_member("ep0001", {"name": "星瑕"})
        self.assertIsNone(result["cast"][0]["existingCharacterId"])

        result = self.service.add_cast_member(
            "ep0001", {"name": "星瑕·少女", "characterId": card["id"]}
        )
        self.assertEqual(result["cast"][1]["existingCharacterId"], card["id"])


if __name__ == "__main__":
    unittest.main()

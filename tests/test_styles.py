"""Style preset plumbing: analyze, character sheet, scene prompt, storage."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from darkroom.config import Config
from darkroom.pipeline import EpisodeService
from darkroom.season import SeasonService
from darkroom.store import Character, Library
from darkroom.styles import (
    DEFAULT_STYLE_KEY,
    STYLE_PRESETS,
    infer_style_key,
    normalize_style_key,
    resolve_style,
    strip_style_words,
    style_anchor,
    style_conflict_words,
    style_negative,
    style_options,
    style_revision,
    style_scene,
    style_scene_line,
    style_visual,
    style_visual_line,
    style_words_in,
)

PLAN = {
    "episodeTitle": "雨夜站台",
    "summary": "顾青在雨夜站台等车。",
    "visualStyle": "",
    "characters": [
        {
            "name": "顾青",
            "people": ["少女"],
            "appearance": "十七岁少女，齐肩黑发",
            "outfit": "灰色外套",
            "personality": "克制",
            "tags": [],
        }
    ],
    "beats": [
        {
            "title": "等车",
            "summary": "顾青站在站台边，听见有人叫她。",
            "characters": ["顾青"],
            "sentenceStart": 1,
            "sentenceEnd": 3,
            "setting": "外景·雨夜·站台",
            "estimatedShots": 1,
            "targetDuration": 5,
        }
    ],
}

CHAPTER = "雨下了一整晚，末班车的灯从道路尽头慢慢靠近。顾青站在站台边，雨水沿着棚顶落下来。她没有回头，只是握紧了书包肩带。" * 2


class FakeChat:
    def chat_json(self, messages, **kwargs):
        return json.loads(json.dumps(PLAN, ensure_ascii=False))


class StylePresetTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-style-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.library = Library(self.config)
        self.episodes = EpisodeService(self.config, self.library)
        self.episodes._text_llm = lambda settings: (FakeChat(), "test-text", "deepseek")
        self.seasons = SeasonService(self.config, self.library, self.episodes)

    def tearDown(self):
        self.tmp.cleanup()

    def test_age_and_gender_guards(self):
        service = self.episodes
        male = Character(id="c1", seq=1, name="星瑕", people=["少年"], tags=["男主"], appearance="十八岁，清秀，黑色短发")
        self.assertIn("成年", service._age_guard(male))
        self.assertIn("男性", service._gender_guard(male))
        self.assertNotIn("女性形态", service._gender_guard(male))
        loli = Character(id="c2", seq=2, name="星瑕·变身后", people=["少女"], tags=["女主"], appearance="萝莉形态，银色长发")
        self.assertIn("女性", service._gender_guard(loli))
        self.assertIn("萝莉", service._age_guard(loli))

    def test_semi_slot_holds_the_witch_drama_look(self):
        """semi 槽位 rev 8：只留媒材/质感/光，五官段整段退休。"""
        self.assertEqual(style_revision("semi"), 8)
        preset = resolve_style("semi")
        self.assertEqual(preset["label"], "2.5D 漫剧半写实")
        self.assertIn("2.5D", preset["visual"])
        self.assertIn("肤质细腻如瓷", preset["visual"])
        self.assertNotIn("次世代高模", preset["visual"])
        self.assertIn("手办", preset["negative"])
        self.assertTrue(style_scene_line("semi").startswith("2.5D 半写实漫剧"))
        self.assertIn("不是实拍", style_visual_line("semi"))
        # rev 8：这四句在 i0315–i0319 的对照里与人物卡逐项对撞，已从画风段退休。
        for phrase in ("眼睛大而圆长", "鼻子极小", "下巴尖而干净", "薄腮红"):
            self.assertNotIn(phrase, preset["character"])

    def test_style_presets_do_not_repeat_the_sheet_tail(self):
        """画风段不许自带构图/背景/棚光：这三样只由 CHARACTER_SHEET_TAIL 说一次。"""
        for key, preset in STYLE_PRESETS.items():
            if preset.get("hidden"):
                continue
            body = "".join(
                str(preset.get(part) or "") for part in ("visual", "character", "scene")
            )
            for phrase in ("半身像", "奶油背景", "中性灰", "棚拍光", "棚光", "三分之四侧身"):
                self.assertNotIn(phrase, body, f"{key} 的画风段又在写「{phrase}」")

    def test_character_sheet_tail_is_written_once(self):
        character = Character(
            id="c0001", seq=1, name="星瑕", appearance="十八岁少年，黑色短发", style_key="semi",
        )
        prompt = self.episodes._character_image_prompt(character, "semi")
        # 「半身像」在人体比例里本来就会出现一次（即使是半身像……），
        # 所以这里盯的是那几个只该由尾句说一次的短语。
        for phrase in ("中性灰背景", "柔和棚拍光", "统一面部特征与发型"):
            self.assertEqual(prompt.count(phrase), 1, f"「{phrase}」出现了 {prompt.count(phrase)} 次")
        self.assertNotIn("三分之四侧身", prompt)
        # 「五官按人物卡」只出现一次；不许再逐项指定眼睛/鼻子/下巴。
        self.assertEqual(prompt.count("按人物卡"), 1)

    def test_cgcine_carries_the_cg_recipe(self):
        """CG 电影感 2026-12-03 按实测配方补齐（rev 1），不再是空壳。"""
        preset = resolve_style("cgcine")
        self.assertEqual(preset["label"], "CG 电影感")
        self.assertEqual(style_revision("cgcine"), 1)
        self.assertIn("高级CG渲染", preset["visual"])
        self.assertIn("肤质细腻如瓷", preset["visual"])
        self.assertIn("8K", preset["visual"])
        self.assertIn("不是实拍", style_visual_line("cgcine"))
        for phrase in ("眼睛大", "鼻子极小", "下巴尖"):
            self.assertNotIn(phrase, preset["character"])

    def test_empty_preset_prompts_stay_clean(self):
        """画风清空后，提示词里不能留下「画风：。」这种空壳。"""
        preset = STYLE_PRESETS["cgcine"]
        saved = {part: preset.get(part) for part in ("visual", "character", "scene", "anchor", "negative")}
        try:
            for part in saved:
                preset[part] = ""
            # 清空的预设不能把人物卡里每个画风词都报成冲突
            self.assertEqual(style_conflict_words("写实电影感皮肤", "cgcine"), [])

            character = Character(
                id="c0001", seq=1, name="星瑕", appearance="十八岁少年，黑发",
                style_key="cgcine",
            )
            card = self.episodes._character_image_prompt(character, "cgcine")
            self.assertNotIn("画风：", card)
            self.assertNotIn("反向约束（画面不要出现）：。", card)
            self.assertIn("半身像", card)

            episode = {
                "id": "ep0002",
                "ratio": "16:9",
                "settings": {"styleKey": "cgcine"},
                "cast": [],
                "scenes": [],
            }
            scene = {"id": "s1", "setting": "魔女学院走廊", "videoPrompt": "中景，推近。", "characters": []}
            keyframe = self.episodes._keyframe_prompt(episode, scene, [])
            self.assertNotIn("画风：", keyframe)

            asset = self.episodes._scene_asset_prompt(body="魔女学院走廊", style_key="cgcine")
            self.assertIn("空镜", asset)
            self.assertNotIn("画风：", asset)
            self.assertNotIn("反向约束", asset)
        finally:
            preset.update(saved)

    def test_presets_resolve_by_key_label_and_inference(self):
        # 12 visible project presets; "original" is img2img-only and hidden.
        visible = [preset for preset in STYLE_PRESETS.values() if not preset.get("hidden")]
        self.assertEqual(len(visible), 12)
        self.assertEqual(DEFAULT_STYLE_KEY, "semi")
        self.assertIn("2.5D", style_visual("semi"))
        self.assertEqual(normalize_style_key("cel"), "cel")
        self.assertEqual(normalize_style_key("日漫赛璐璐"), "cel")
        self.assertEqual(normalize_style_key("2.5D 半写实"), "semi")
        self.assertEqual(normalize_style_key("原图画风"), "original")
        self.assertEqual(infer_style_key("半写实国漫，真人比例"), "semi")
        self.assertEqual(infer_style_key("写实电影感，低饱和"), "realistic")
        self.assertEqual(infer_style_key("水墨国风，宣纸质感"), "ink")
        self.assertEqual(normalize_style_key("不存在"), DEFAULT_STYLE_KEY)
        self.assertIn("半厚涂", style_visual("guoman"))
        self.assertIn("赛璐璐", style_visual("cel"))
        self.assertIn("照片写实", style_negative("guoman"))
        self.assertIn("水墨", style_scene("ink"))

    def test_analyze_stores_style_key_and_combines_extra_words(self):
        episode = self.episodes.analyze(
            title="雨夜站台",
            chapter=CHAPTER,
            target_seconds=60,
            style="低饱和，雨夜冷光",
            style_key="cel",
        )
        self.assertEqual(episode["settings"]["styleKey"], "cel")
        self.assertIn("赛璐璐", episode["visualStyle"])
        self.assertIn("低饱和", episode["visualStyle"])

    def test_character_sheet_follows_style(self):
        character = Character(
            id="c0001", seq=1, name="顾青", appearance="十七岁少女，齐肩黑发",
            style_key="guoman",
        )
        anime = self.episodes._character_image_prompt(character, "guoman")
        self.assertIn("国漫半厚涂", anime)
        self.assertNotIn("真实自然皮肤纹理", anime)
        realistic = self.episodes._character_image_prompt(character, "realistic")
        self.assertIn("自然皮肤纹理", realistic)

    def test_action_prompts_drop_pose_but_the_sheet_keeps_it(self):
        """表情/脸朝向属于「这一张怎么拍」：定妆图保留，分镜与关键帧必须剥掉。"""
        created = self.library.create_character({
            "name": "顾青",
            "people": ["少女"],
            "face": "清秀，表情平静，嘴角自然不笑，正面，头部正对镜头，眼型细长",
            "hair": "齐肩黑发",
            "styleKey": "semi",
        })
        card = self.library.get_character(created["id"])
        assert card is not None

        sheet = self.episodes._character_image_prompt(card, "semi")
        self.assertIn("头部正对镜头", sheet)

        episode = {
            "id": "ep0009",
            "ratio": "16:9",
            "settings": {"styleKey": "semi"},
            "cast": [{"name": "顾青", "characterId": card.id}],
            "scenes": [],
            "beats": [],
        }
        scene = {
            "id": "s1",
            "setting": "内景·走廊·日",
            "videoPrompt": "中景，顾青回头看向门口。",
            "characters": ["顾青"],
            "dialogue": [],
            "duration": 5,
        }
        for prompt in (
            self.episodes._keyframe_prompt(episode, scene, []),
            self.episodes._scene_prompt(episode, scene, ["顾青"], lean=False),
        ):
            self.assertNotIn("表情平静", prompt)
            self.assertNotIn("头部正对镜头", prompt)
            self.assertIn("眼型细长", prompt)

    def test_generic_scene_rules_carry_no_story_residue(self):
        """通用条款里不许留上一个项目的剧情（老师抱起空气 / 报名表 / 被抱走的椅子）。"""
        episode = {
            "id": "ep0010",
            "ratio": "16:9",
            "settings": {"styleKey": "semi"},
            "cast": [],
            "scenes": [],
            "beats": [],
        }
        scene = {
            "id": "s1",
            "setting": "内景·走廊",
            "videoPrompt": "中景，两个人站在窗边。",
            "characters": [],
            "dialogue": [],
            "duration": 5,
        }
        prompt = self.episodes._scene_prompt(episode, scene, [], lean=False)
        for residue in ("老师", "报名表", "被抱走", "抱起空气"):
            self.assertNotIn(residue, prompt)

    def test_original_style_is_img2img_only(self):
        keys = {item["key"] for item in style_options()}
        self.assertNotIn("original", keys)
        preset = resolve_style("原图画风")
        self.assertEqual(preset["key"], "original")
        self.assertEqual(preset["label"], "原图画风")
        self.assertEqual(preset["character"], "")

    def test_reference_prompt_drops_txt2img_staging(self):
        character = Character(
            id="c0001",
            seq=1,
            name="莉娜",
            face="脸型偏窄，眉眼温和",
            hair="深棕色长发",
            body="身高178cm，身形偏瘦",
            outfit_top="白色女仆装",
            style_key="gag3d",
        )
        prompt = self.episodes._character_reference_prompt(
            character, "gag3d", reference_count=2
        )
        self.assertIn("参考图（2 张）", prompt)
        self.assertIn("脸型偏窄", prompt)
        self.assertIn("身高178cm", prompt)
        self.assertIn("白色女仆装", prompt)
        self.assertNotIn("半身像", prompt)
        self.assertNotIn("中性灰背景", prompt)
        self.assertNotIn("柔和棚拍光", prompt)
        self.assertNotIn("人体比例", prompt)
        self.assertIn("保持参考图的脸型", prompt)

        original = self.episodes._character_reference_prompt(
            character, "original", reference_count=1
        )
        self.assertIn("完全跟随参考图", original)
        self.assertNotIn("3D 国漫", original)
        self.assertNotIn("反向约束", original)

    def test_scene_prompt_carries_style_and_negative(self):
        episode = {"settings": {"styleKey": "ink"}, "visualStyle": style_visual("ink"), "cast": []}
        scene = {"id": "s1", "prompt": "雨夜站台，顾青站在灯牌下。", "dialogue": []}
        prompt = self.episodes._scene_prompt(episode, scene, [], lean=False)
        self.assertIn("水墨", prompt)
        self.assertIn("照片写实", prompt)
        self.assertNotIn("电影级写实质感", prompt)

    def test_scene_line_puts_medium_anchor_first(self):
        """场景串必须先说媒材再说材质，否则会被读成摄影简报。"""
        line = style_scene_line("semi")
        self.assertTrue(line.startswith("2.5D 半写实漫剧"))
        self.assertIn("不是实拍", line)
        self.assertIn("浅景深", line)
        # 锚点在前，lean 模式截 110 字也截不掉
        self.assertLess(line.index("不是实拍"), line.index("场景"))
        self.assertIn("不是实拍", style_visual_line("semi"))
        # 写实/真人两档本来就要照片感，不许加锚点
        self.assertEqual(style_anchor("realistic"), "")
        self.assertEqual(style_anchor("photo"), "")
        self.assertIn("水墨动画的一帧", style_scene_line("ink"))

    def test_keyframe_prompt_carries_medium_anchor_and_negative(self):
        episode = {
            "id": "ep0002",
            "ratio": "16:9",
            "settings": {"styleKey": "semi"},
            "cast": [],
            "scenes": [],
        }
        scene = {
            "id": "s1",
            "setting": "外景·星门通道",
            "videoPrompt": "中景，镜头缓缓推近。",
            "characters": [],
        }
        prompt = self.episodes._keyframe_prompt(episode, scene, [])
        self.assertIn("不是实拍", prompt)
        self.assertIn("反向约束", prompt)
        self.assertIn("手办", prompt)
        # 2026-12-03 修：这里曾经是「项目风格：项目风格：主风格」（两层标签套在一起）
        self.assertIn("项目风格：主风格", prompt)
        self.assertNotIn("项目风格：项目风格", prompt)

    def test_scene_asset_prompt_is_empty_shot_with_negative(self):
        prompt = self.episodes._scene_asset_prompt(
            body="悬在高空中的巨大环形通道",
            style_key="semi",
        )
        self.assertIn("悬在高空中的巨大环形通道", prompt)
        self.assertIn("不是实拍", prompt)
        self.assertIn("空镜", prompt)
        self.assertIn("反向约束", prompt)
        # 负向里必须点名「实拍 / 手办」，不然模型兜底成实景板或手游建模
        self.assertIn("实拍", prompt.split("反向约束")[-1])
        self.assertIn("手办", prompt.split("反向约束")[-1])

    def test_character_card_style_lock_roundtrip(self):
        created = self.library.create_character(
            {"name": "顾青", "appearance": "十七岁少女", "styleKey": "korean"}
        )
        self.assertEqual(created.get("styleKey"), "korean")
        stored = self.library.get_character(created["id"])
        self.assertEqual(stored.style_key, "korean")
        self.library.update_character(created["id"], {"styleKey": "cel"})
        self.assertEqual(self.library.get_character(created["id"]).style_key, "cel")

    def test_season_context_carries_style(self):
        season = {
            "id": "se0001",
            "title": "测试季",
            "styleKey": "retro",
            "bible": {"tone": {"visual": "旧纸色"}, "castRoster": [], "props": []},
        }
        context = SeasonService._season_context(season)
        self.assertEqual(context["styleKey"], "retro")
        self.assertIn("连环画", context["style"])
        self.assertEqual(context["style"], style_visual("retro"))


def _image_bytes() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), (30, 30, 30)).save(buffer, "JPEG")
    return buffer.getvalue()


class StyleLookTests(unittest.TestCase):
    """A card may hold several per-style 定妆; the pipeline must pick the right one."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-style-look-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.library = Library(self.config)
        self.episodes = EpisodeService(self.config, self.library)

    def tearDown(self):
        self.tmp.cleanup()

    def add_image(self, style_key: str, title: str) -> dict:
        return self.library.add_image_bytes(
            _image_bytes(), title=title, source="seedream", style_key=style_key
        )

    def test_reference_image_selects_matching_style(self):
        realistic = self.add_image("realistic", "写实定妆")
        cel = self.add_image("cel", "赛璐璐定妆")
        created = self.library.create_character(
            {
                "name": "顾青",
                "appearance": "十七岁少女",
                "styleKey": "realistic",
                "imageIds": [realistic["id"], cel["id"]],
            }
        )
        character = self.library.get_character(created["id"])
        self.assertIsNotNone(character)
        self.assertEqual(self.episodes._reference_image(character, "cel")[0], cel["id"])
        self.assertEqual(self.episodes._reference_image(character, "realistic")[0], realistic["id"])
        self.assertIsNone(self.episodes._reference_image(character, "ink"))

    def test_legacy_untagged_image_only_matches_card_style(self):
        legacy = self.add_image("", "旧参考图")
        created = self.library.create_character(
            {
                "name": "顾青",
                "appearance": "十七岁少女",
                "styleKey": "realistic",
                "imageIds": [legacy["id"]],
            }
        )
        character = self.library.get_character(created["id"])
        self.assertIsNone(self.episodes._reference_image(character, "semi"))
        self.assertEqual(self.episodes._reference_image(character, "realistic")[0], legacy["id"])

    def test_restyle_tags_legacy_images_with_old_style(self):
        legacy = self.add_image("", "旧参考图")
        created = self.library.create_character(
            {
                "name": "顾青",
                "appearance": "十七岁少女",
                "styleKey": "realistic",
                "imageIds": [legacy["id"]],
            }
        )
        tagged = self.library.tag_character_untagged_images(created["id"], "realistic")
        self.assertEqual(tagged, 1)
        image = self.library.get_image(legacy["id"])
        self.assertEqual(image.style_key, "realistic")
        character = self.library.get_character(created["id"])
        self.assertIsNone(self.episodes._reference_image(character, "semi"))
        self.assertEqual(self.episodes._reference_image(character, "realistic")[0], legacy["id"])

    def test_style_switch_marks_cast_stale_and_blocks_video(self):
        image = self.add_image("realistic", "写实定妆")
        created = self.library.create_character(
            {
                "name": "顾青",
                "appearance": "十七岁少女",
                "styleKey": "realistic",
                "imageIds": [image["id"]],
            }
        )
        episode = {
            "id": "ep0001",
            "settings": {"styleKey": "realistic"},
            "visualStyle": style_visual("realistic"),
            "cast": [
                {
                    "name": "顾青",
                    "characterId": created["id"],
                    "referenceImageId": image["id"],
                    "styleKey": "realistic",
                    "status": "ready",
                }
            ],
            "scenes": [
                {
                    "id": "s1",
                    "selected": True,
                    "duration": 5,
                    "lineType": "visual",
                    "characters": ["顾青"],
                    "status": "draft",
                }
            ],
        }
        self.assertFalse(self.episodes._public(episode)["cast"][0]["styleStale"])

        episode["settings"]["styleKey"] = "semi"
        episode["visualStyle"] = style_visual("semi")
        self.assertTrue(self.episodes._auto_link_cast(episode))
        self.assertEqual(episode["cast"][0]["status"], "draft")
        self.assertEqual(episode["cast"][0]["referenceImageId"], image["id"])
        public = self.episodes._public(episode)
        self.assertTrue(public["cast"][0]["styleStale"])
        report = self.episodes.validate_scenes(episode)
        self.assertIn(
            "style_mismatch",
            {item["code"] for item in report["issues"] if item["level"] == "error"},
        )

    def test_style_words_are_stripped_from_appearance_prompt(self):
        # 2026-12-03：「皮肤质感」本身也是画风词。以前只删前半段，卡上会剩一个
        # 没有主语的尾巴（星瑕卡里就留着「……眉眼温和，皮肤质感」），
        # 而现在「皮肤质感」进了 STYLE_WORD_MARKERS，整段一起删掉。
        self.assertEqual(
            strip_style_words("十八岁，写实电影感皮肤质感，黑色短发"),
            "十八岁，黑色短发",
        )
        self.assertEqual(style_words_in("写实电影感，皮肤质感"), ["写实电影感", "皮肤质感"])
        self.assertEqual(style_conflict_words("写实电影感皮肤", "semi"), ["写实电影感"])
        self.assertEqual(style_conflict_words("写实电影感皮肤", "realistic"), [])
        character = Character(
            id="c0001",
            seq=1,
            name="顾青",
            appearance="十八岁，写实电影感皮肤质感，黑色短发",
            style_key="cel",
        )
        prompt = self.episodes._character_image_prompt(character, "cel")
        self.assertIn("赛璐璐", prompt)
        self.assertIn("反向约束", prompt)
        self.assertIn("黑色短发", prompt)
        self.assertNotIn("写实电影感", prompt)

    def test_style_options_expose_character_and_negative(self):
        options = {item["key"]: item for item in style_options()}
        self.assertTrue(options["cel"]["character"])
        self.assertTrue(options["cel"]["negative"])
        self.assertIn("照片写实", options["cel"]["negative"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

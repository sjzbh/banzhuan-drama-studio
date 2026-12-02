"""Prompt shape: concise looks, intent-driven shots, no source prose in prompts."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.config import Config  # noqa: E402
from darkroom.looks import compose_look, look_text  # noqa: E402
from darkroom.pipeline import (  # noqa: E402
    BREAKDOWN_SYSTEM_PROMPT,
    DIRECTOR_SYSTEM_PROMPT,
    EpisodeService,
    _beat_brief,
    _normalize_dialogue,
)
from darkroom.store import Character, Library  # noqa: E402


class PromptShapeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-prompts-")
        self.config = Config(Path(self.tmp.name) / "vault")
        self.library = Library(self.config)
        self.service = EpisodeService(self.config, self.library)

    def tearDown(self):
        self.tmp.cleanup()

    def test_compose_look_order_and_legacy_fallback(self):
        self.assertEqual(
            compose_look(
                face="清秀",
                hair="黑色短发",
                body="身高178cm",
                outfit_top="浅色短袖衬衫",
                outfit_bottom="深色休闲长裤",
                shoes="旧帆布鞋",
            ),
            "黑色短发，浅色短袖衬衫，深色休闲长裤，旧帆布鞋，清秀。身高178cm",
        )
        self.assertEqual(
            compose_look(
                face="清秀",
                hair="黑色短发",
                body="身高178cm",
                outfit="浅色短袖衬衫、深色休闲长裤、旧帆布鞋",
            ),
            "黑色短发，浅色短袖衬衫、深色休闲长裤、旧帆布鞋，清秀。身高178cm",
        )
        # A card with only an outfit is not a complete look.
        self.assertEqual(compose_look(outfit="灰色卫衣"), "")
        legacy = Character(id="c1", seq=1, name="顾青", appearance="十七岁，青灰短发")
        self.assertEqual(look_text(legacy), "十七岁，青灰短发")

    def test_character_prompt_uses_only_face_hair_body_outfit(self):
        character = Character(
            id="c0001",
            seq=1,
            name="星瑕",
            appearance="黑色短发，浅色短袖衬衫，清秀。身高178cm",
            face="清秀",
            hair="黑色短发",
            body="身高178cm",
            outfit="浅色短袖衬衫、深色休闲长裤、旧帆布鞋",
            personality="表面怂、反应真实，吐槽型内心戏",
            background="刚高中毕业，被魔女学院老师绑走",
            one_liner="被入室抢劫式招生绑进女校的普通毕业生",
            style_key="semi",
        )
        prompt = self.service._character_image_prompt(character, "semi")
        self.assertIn("黑色短发", prompt)
        self.assertIn("浅色短袖衬衫", prompt)
        self.assertIn("清秀", prompt)
        self.assertIn("身高178cm", prompt)
        self.assertIn("2.5D", prompt)
        self.assertIn("反向约束", prompt)
        self.assertNotIn("表面怂", prompt)
        self.assertNotIn("刚高中毕业", prompt)
        self.assertNotIn("入室抢劫", prompt)

    def test_source_look_is_kept_for_review_but_not_sent_to_image_model(self):
        created = self.library.create_character(
            {
                "name": "莉娜",
                "people": ["少女"],
                "face": "漂亮清冷，身高178，身材瘦，胸有D罩杯，眼睛细长",
                "hair": "深棕色长发",
                "body": "",
                "outfitTop": "白色女仆装",
                "appearance": "原文：漂亮清冷，身高178，身材瘦，胸有D罩杯。",
                "styleKey": "gag3d",
            }
        )
        character = self.library.get_character(created["id"])
        assert character is not None
        self.assertEqual(character.appearance, "原文：漂亮清冷，身高178，身材瘦，胸有D罩杯。")
        self.assertEqual(character.face, "漂亮清冷，眼睛细长")
        self.assertIn("身高178", character.body)
        self.assertNotIn("身高178", character.face)
        prompt = self.service._character_image_prompt(character, "gag3d")
        self.assertNotIn("原文：", prompt)
        self.assertIn("身高178", prompt)
        self.assertIn("眼睛细长", prompt)

    def test_beat_brief_hides_source_text(self):
        beat = {
            "title": "绑架式招生",
            "summary": "老师强行把星瑕带走，星瑕挣扎但无法脱身。",
            "intent": "强势与弱势的权力关系；观众感到荒诞和受胁迫。",
            "dialogue": [{"speaker": "老师", "line": "别客气，跟我走。", "delivery": "爽朗"}],
            "characters": ["星瑕", "红发老师"],
            "setting": "星瑕家门口·日",
            "targetDuration": 10,
            "estimatedShots": 2,
            "sourceText": "星瑕的母亲用绳子把他捆起来，塞进麻袋。",
        }
        brief = _beat_brief(beat)
        dumped = json.dumps(brief, ensure_ascii=False)
        self.assertNotIn("sourceText", brief)
        self.assertNotIn("绳子", dumped)
        self.assertNotIn("麻袋", dumped)
        self.assertIn("权力关系", dumped)
        self.assertIn("别客气", dumped)

    def test_normalize_dialogue_keeps_verbatim_and_extracts_old_quotes(self):
        dialogue = _normalize_dialogue(
            [{"speaker": "老师", "line": "跟我走。", "delivery": "爽朗"}]
        )
        self.assertEqual(dialogue[0]["speaker"], "老师")
        self.assertEqual(dialogue[0]["line"], "跟我走。")
        extracted = _normalize_dialogue([], "老师：“别客气，跟我走。”星瑕：“我不去。”")
        self.assertEqual([item["line"] for item in extracted], ["别客气，跟我走。", "我不去。"])

    def test_analyze_builds_structured_cast_and_intent(self):
        plan = {
            "episodeTitle": "绑架式招生",
            "summary": "老师把星瑕带走。",
            "characters": [
                {
                    "name": "星瑕",
                    "people": ["少年"],
                    "face": "清秀，眉眼温和",
                    "hair": "黑色短发",
                    "body": "身高178cm",
                    "outfit": "浅色短袖衬衫、深色休闲长裤、旧帆布鞋",
                    "appearance": "原文：清秀，眉眼温和；黑色短发；浅色短袖衬衫、深色休闲长裤、旧帆布鞋。",
                    "personality": "表面怂、反应真实",
                    "background": "刚高中毕业",
                    "tags": ["男主"],
                    "evidence": [1],
                }
            ],
            "locations": [
                {
                    "name": "星瑕家门口",
                    "time": "白天",
                    "interiorExterior": "外景",
                    "description": "普通住宅门口，台阶与门框",
                    "light": "午后硬光",
                    "setDressing": "门框、门槛",
                    "evidence": [1, 2],
                }
            ],
            "props": [
                {
                    "name": "报名表",
                    "description": "折过的魔女学院报名表",
                    "material": "纸",
                    "color": "米白",
                    "state": "被老师拿着",
                    "evidence": [1],
                }
            ],
            "beats": [
                {
                    "title": "强行带走",
                    "summary": "老师搂住星瑕把他带走，星瑕挣扎但无法脱身。",
                    "intent": "强势与弱势的权力关系；观众感到荒诞和受胁迫。",
                    "dialogue": [{"speaker": "老师", "line": "别客气，跟我走。", "delivery": "爽朗"}],
                    "characters": ["星瑕"],
                    "location": "星瑕家门口",
                    "props": ["报名表"],
                    "sentenceStart": 1,
                    "sentenceEnd": 2,
                    "setting": "星瑕家门口·日",
                    "estimatedShots": 1,
                    "targetDuration": 5,
                    "productionMode": "standard",
                    "modeTags": [],
                }
            ],
        }

        class FakeChat:
            def chat_json(self, messages, **kwargs):
                return json.loads(json.dumps(plan, ensure_ascii=False))

        self.service._text_llm = lambda settings: (FakeChat(), "test-text", "deepseek")
        chapter = "老师笑着搂住星瑕的肩膀，把他夹在腋下往门外走。星瑕挣扎着喊：“放我下来！”" * 3
        episode = self.service.analyze(title="绑架式招生", chapter=chapter, target_seconds=30)
        member = episode["cast"][0]
        self.assertEqual(member["face"], "清秀，眉眼温和")
        self.assertEqual(member["hair"], "黑色短发")
        self.assertEqual(member["body"], "身高178cm")
        self.assertEqual(
            member["appearance"],
            "原文：清秀，眉眼温和；黑色短发；浅色短袖衬衫、深色休闲长裤、旧帆布鞋。",
        )
        beat = episode["beats"][0]
        self.assertIn("权力关系", beat["intent"])
        self.assertEqual(beat["dialogue"][0]["line"], "别客气，跟我走。")
        self.assertEqual(beat["location"], "星瑕家门口")
        self.assertEqual(beat["props"], ["报名表"])
        self.assertIn("老师笑着", beat["sourceText"])
        self.assertEqual(episode["locations"][0]["name"], "星瑕家门口")
        self.assertEqual(episode["locations"][0]["evidence"], [1, 2])
        self.assertEqual(episode["props"][0]["name"], "报名表")
        self.assertEqual(episode["props"][0]["color"], "米白")
        self.assertEqual(member["evidence"], [1])

    def test_direct_and_breakdown_do_not_send_source_prose(self):
        director = {
            "purpose": "action",
            "audienceTakeaway": "老师强势，星瑕无法脱身",
            "visualThesis": "门框把两人夹在狭窄空间里",
            "revealOrder": ["门框", "老师的手臂", "星瑕悬空的脚"],
            "focusObject": "老师夹住星瑕的手臂",
            "subtext": "这是一次以招生为名的强行带走",
            "performanceNotes": "老师笑容不变，星瑕先僵后挣",
            "mustShow": ["门框", "手臂", "悬空的脚"],
            "mustNotDo": ["绳子", "麻袋"],
            "coverage": [
                {
                    "function": "action",
                    "content": "中景，门口；老师侧身用一只手臂把星瑕夹在腋下，星瑕双脚离地，手抓住门框又被带开；镜头跟着两人向门外移，午后硬光在地面拉出长影。",
                    "actionKey": "carry_xingxia_out",
                    "duration": 5,
                    "shotSize": "中景",
                    "camera": "横向跟移",
                    "performance": "老师笑意不变，星瑕先僵住再挣扎",
                    "lighting": "午后硬光，地面长影",
                    "foreground": "门框与门槛",
                    "text": "",
                    "sound": "鞋底摩擦地面",
                    "transition": "切到门外",
                }
            ],
        }
        shots = {
            "shots": [
                {
                    "title": "夹在腋下带走",
                    "function": "action",
                    "actionKey": "carry_xingxia_out",
                    "characters": ["星瑕"],
                    "duration": 5,
                    "readableText": [],
                    "shotSize": "中景",
                    "camera": "横向跟移",
                    "action": "老师把星瑕夹在腋下往门外走",
                    "performance": "星瑕双脚离地，手抓门框",
                    "subtext": "以招生为名的强行带走",
                    "entryState": "星瑕站在门口",
                    "exitState": "星瑕被带出门外",
                    "sound": "鞋底摩擦地面",
                    "transition": "切到门外",
                    "prompt": "中景，门口，老师侧身用一只手臂把星瑕夹在腋下……" * 8,
                    "dialogue": [
                        {"speaker": "老师", "line": "别客气，跟我走。", "delivery": "爽朗"}
                    ],
                }
            ]
        }

        class CaptureChat:
            def __init__(self):
                self.calls = []

            def chat_json(self, messages, **kwargs):
                self.calls.append(messages)
                system = messages[0]["content"]
                if "DIRECTOR_V1" in system:
                    return json.loads(json.dumps(director, ensure_ascii=False))
                if "BREAKDOWN_V1" in system:
                    return json.loads(json.dumps(shots, ensure_ascii=False))
                if "CRITIC_V1" in system:
                    return {"ok": True, "issues": [], "shots": shots["shots"]}
                return {}

        chat = CaptureChat()
        self.service._text_llm = lambda settings: (chat, "test-text", "deepseek")
        episode = {
            "id": "ep0001",
            "title": "绑架式招生",
            "chapter": "老师笑着搂住星瑕的肩膀，把他夹在腋下往门外走。星瑕挣扎着喊：“放我下来！”",
            "visualStyle": "",
            "targetSeconds": 30,
            "settings": {"styleKey": "semi"},
            "cast": [
                {
                    "index": 0,
                    "name": "星瑕",
                    "people": ["少年"],
                    "identityCode": "CHR-TEST",
                    "face": "清秀",
                    "hair": "黑色短发",
                    "body": "身高178cm",
                    "outfit": "浅色短袖衬衫",
                    "personality": "表面怂、反应真实",
                    "status": "ready",
                    "referenceImageId": "i0001",
                }
            ],
            "beats": [
                {
                    "id": "b1",
                    "index": 1,
                    "title": "强行带走",
                    "summary": "老师搂住星瑕把他带走，星瑕挣扎但无法脱身。",
                    "intent": "强势与弱势的权力关系；观众感到荒诞和受胁迫。",
                    "dialogue": [{"speaker": "老师", "line": "别客气，跟我走。", "delivery": "爽朗"}],
                    "characters": ["星瑕"],
                    "sentenceStart": 1,
                    "sentenceEnd": 1,
                    "sourceText": "老师笑着搂住星瑕的肩膀，把他夹在腋下往门外走。",
                    "setting": "星瑕家门口·日",
                    "targetDuration": 5,
                    "estimatedShots": 1,
                    "productionMode": "standard",
                    "modeTags": [],
                    "status": "planned",
                    "sceneIds": [],
                }
            ],
            "scenes": [],
            "takes": [],
        }
        self.service._save(episode)
        self.service.direct_beat("ep0001", 1)
        self.service.breakdown_beat("ep0001", 1)

        user_texts = [
            message["content"]
            for call in chat.calls
            for message in call
            if message.get("role") == "user"
        ]
        joined = "\n".join(user_texts)
        self.assertNotIn("老师笑着搂住星瑕的肩膀", joined)
        self.assertNotIn("sourceText", joined)
        self.assertNotIn("章节原文", joined)
        self.assertIn("权力关系", joined)
        self.assertIn("别客气", joined)
        self.assertIn("carry_xingxia_out", joined)

    def test_scene_prompt_keeps_dialogue_lifelike(self):
        episode = {
            "settings": {"styleKey": "semi"},
            "visualStyle": "",
            "cast": [],
            "beats": [],
            "locations": [],
            "props": [],
        }
        scene = {
            "id": "s1",
            "title": "对话",
            "characters": [],
            "setting": "教室",
            "prompt": "她抬头看向门口。",
            "videoPrompt": "",
            "script": "",
            "dialogue": [{"speaker": "织雪", "line": "你来了。", "delivery": "低声、停顿"}],
        }
        prompt = self.service._scene_prompt(episode, scene, [], lean=False)
        self.assertIn("不要播音腔", prompt)
        self.assertIn("不要用力过猛", prompt)
        self.assertIn("生活痕迹", prompt)
        self.assertIn("不允许先出现空椅", prompt)

    def test_validate_warns_empty_room_camera_and_too_many_actions(self):
        episode = {
            "id": "ep0001",
            "settings": {"styleKey": "semi"},
            "cast": [],
            "scenes": [
                {
                    "id": "s1",
                    "characters": ["星瑕"],
                    "duration": 5,
                    "prompt": "起幅对着空椅和空荡房间，航拍高位下压，老师踹门、抄起星瑕扛上肩、冲出楼道。",
                }
            ],
        }
        report = self.service.validate_scenes(episode)
        codes = {issue["code"] for issue in report["issues"]}
        self.assertIn("empty_room_with_cast", codes)
        self.assertIn("camera_path_implausible", codes)
        self.assertIn("too_many_actions", codes)
        levels = {issue["code"]: issue["level"] for issue in report["issues"]}
        self.assertEqual(levels["empty_room_with_cast"], "error")
        self.assertEqual(levels["too_many_actions"], "error")

    def test_scene_prompt_uses_location_and_prop_cards(self):
        episode = {
            "settings": {"styleKey": "semi"},
            "visualStyle": "",
            "cast": [],
            "locations": [
                {
                    "name": "牢房",
                    "time": "雨夜",
                    "interiorExterior": "内景",
                    "description": "石墙与铁栅",
                    "light": "冷蓝雨光",
                    "setDressing": "稻草和铁链",
                }
            ],
            "props": [
                {"name": "图鉴", "description": "青蓝半透明书册", "color": "青蓝", "state": "展开"}
            ],
            "beats": [{"id": "b1", "location": "牢房", "props": ["图鉴"]}],
        }
        scene = {
            "id": "s1",
            "beatId": "b1",
            "characters": [],
            "prompt": "沈砚抬头看向铁栅。",
            "dialogue": [],
        }
        prompt = self.service._scene_prompt(episode, scene, [], lean=False)
        self.assertIn("场景卡（牢房）", prompt)
        self.assertIn("冷蓝雨光", prompt)
        self.assertIn("道具卡（图鉴）", prompt)
        self.assertIn("青蓝半透明书册", prompt)

    def test_shot_prompts_do_not_ask_for_source_text(self):
        self.assertNotIn("sourceText", DIRECTOR_SYSTEM_PROMPT)
        self.assertNotIn("sourceText", BREAKDOWN_SYSTEM_PROMPT)
        self.assertIn("捆绑式招生", DIRECTOR_SYSTEM_PROMPT)
        self.assertIn("捆绑式招生", BREAKDOWN_SYSTEM_PROMPT)
        self.assertIn("intent", DIRECTOR_SYSTEM_PROMPT)
        self.assertIn("intent", BREAKDOWN_SYSTEM_PROMPT)
        self.assertIn("不要依赖原文", DIRECTOR_SYSTEM_PROMPT)
        self.assertIn("不是把 summary 或原文逐句翻译", BREAKDOWN_SYSTEM_PROMPT)


    def test_lean_prompt_mode_keeps_picture_drops_boilerplate(self):
        episode = {
            "settings": {"styleKey": "semi"},
            "visualStyle": "",
            "cast": [],
            "locations": [
                {
                    "name": "牢房",
                    "time": "雨夜",
                    "interiorExterior": "内景",
                    "description": "石墙与铁栅",
                    "light": "冷蓝雨光",
                    "setDressing": "稻草和铁链",
                }
            ],
            "props": [{"name": "图鉴", "description": "青蓝半透明书册"}],
            "beats": [{"id": "b1", "location": "牢房", "props": ["图鉴"]}],
        }
        scene = {
            "id": "s1",
            "beatId": "b1",
            "characters": ["星瑕"],
            "setting": "牢房·雨夜·内景",
            "prompt": "沈砚抬头看向铁栅，冷蓝雨光从高窗斜切下来，铁链轻响。" * 6,
            "videoPrompt": "",
            "dialogue": [{"speaker": "星瑕", "line": "你来了。", "delivery": "压低"}],
        }
        bindings = ["图片1 是角色「星瑕」的参考组"]
        full = self.service._scene_prompt(episode, scene, bindings, lean=False)
        lean = self.service._scene_prompt(episode, scene, bindings, lean=True)
        self.assertLess(len(lean), len(full))
        self.assertLess(len(lean), 700)
        self.assertIn(scene["prompt"][:30], lean)
        self.assertIn("一镜只完成一个主动作", lean)
        self.assertIn("星瑕「你来了。」", lean)
        self.assertNotIn("场景卡（牢房）", lean)
        self.assertNotIn("生活痕迹", lean)
        self.assertIn("场景卡（牢房）", full)
        self.assertIn("生活痕迹", full)
        # 设置切到 lean 后，不传参数也要走短提示词。
        self.config.save_settings({"prompt_mode": "lean"})
        self.assertEqual(self.service._scene_prompt(episode, scene, bindings), lean)

    def test_prompt_mode_setting_defaults_to_lean(self):
        # T1 实测：同一首帧下 lean 的身份分数不输 full，且字数少 73%。
        self.assertEqual(self.config.load_settings()["prompt_mode"], "lean")
        self.config.save_settings({"prompt_mode": "full"})
        self.assertEqual(self.config.load_settings()["prompt_mode"], "full")
        self.config.save_settings({"prompt_mode": "nonsense"})
        self.assertEqual(self.config.load_settings()["prompt_mode"], "full")


if __name__ == "__main__":
    unittest.main(verbosity=2)

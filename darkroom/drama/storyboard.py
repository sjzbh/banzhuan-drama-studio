"""Pipeline stage: storyboard.

Extracted from the former 595 KB pipeline.py. Methods operate on the same
EpisodeService instance via mixin inheritance.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .. import tone as tone_layer
from .. import voice as voice_layer
from .. import speech as speech_layer
from .. import timing as timing_layer
from .. import keyframe_chain
from .. import situation as situation_layer
from .. import semantic as semantic_layer
from .. import shot_contract as shot_contract_layer
from .. import reference_pack as reference_pack_layer
from .. import frame_check
from .. import voice_style
from ..seed_audio import SeedAudioClient, extract_audio
from .. import composite as composite_layer
from .. import graphic as graphic_layer
from ..config import Config
from ..gallery import Gallery
from ..people import AGE_BAND_LABELS, AGE_BAND_WORDS, FEMALE_WORDS, MALE_WORDS, age_band_of, gender_of
from ..assets import AssetService
from ..bible import CharacterBibleService
from ..cost import CostService
from .. import director_styles as director_style_layer
from .. import shot_lod as shot_lod_layer
from .. import world_culture as world_culture_layer
from ..director import action_plan_for_beat, format_action_plan, format_rules, rules_for
from ..graphic import detect as detect_graphic_blocks
from ..gag import (
    ability_line as gag_ability_line,
    coerce_enabled,
    gag_enabled,
    image_lines as gag_image_lines,
    merge_negative as gag_merge_negative,
    negative_extra as gag_negative_extra,
    normalize_gag as gag_normalize,
    performance_clause as gag_performance_clause,
    video_lines as gag_video_lines,
)
from ..style_bible import StyleBibleService
from ..looks import compose_look, compose_outfit, look_text, normalize_face_body
from ..providers import (
    ArkClient,
    DeepSeekClient,
    ImageGenerationService,
    ProviderError,
    build_text_provider,
    _extract_video_url,
    _normalize_status,
)
from ..store import Character, Library
from ..taste import TasteStore
from ..staging import (
    framing_lock as staging_framing_lock,
    staging_from_scene,
    validate_scene as validate_scene_staging,
)
from ..styles import (
    CHARACTER_SHEET_TAIL,
    DEFAULT_STYLE_KEY,
    PROPORTION_HALF,
    infer_style_key,
    normalize_style_key,
    resolve_style,
    strip_composition,
    strip_pose,
    strip_style_words,
    style_character,
    style_conflict_words,
    style_negative,
    style_revision,
    style_scene,
    style_scene_line,
    style_visual,
    style_visual_line,
)
from ..utils import atomic_write_json, atomic_write_text, clip_text, now_iso, read_json, split_list
from .common import *  # noqa: F401,F403


def _pipeline_live():
    """Late-binding hook so tests patching darkroom.pipeline.* keep working."""
    from .. import pipeline as module
    return module


class StoryboardMixin:
    @staticmethod
    def _frame_scale_label(scale: str) -> str:
        return {
            "wide": "全景/远景（先给空间与尺度）",
            "close": "近景/特写（细节优先）",
        }.get(str(scale or ""), "中景/中近景")

    def _frame_mode(self, scene: dict[str, Any]) -> dict[str, Any]:
        """这一镜的首尾帧属于哪一类（决定尾帧该怎么出、要不要出）。

        - fixed      固定机位/只推进动作 → 尾帧用首帧派生，只改动作；
        - same_scale 同景别小运镜       → 尾帧用首帧派生，只改构图位移；
        - cross_scale 跨景别大运镜      → 首尾帧差异太大，一起送视频容易中途变形，
                                          建议只用首帧 + 运镜，或拆成两镜。
        """
        start, end = timing_layer.framing_pair(scene.get("shotSize"))
        delta = abs(end - start) if start is not None and end is not None else 0
        camera = f"{scene.get('camera') or ''} {scene.get('action') or ''}"
        if delta >= 3 or any(hint in camera for hint in ("航拍", "俯冲", "穿过", "擦过", "掠过", "钻过")):
            return {
                "mode": "cross_scale",
                "delta": delta,
                "label": "跨景别运镜",
                "hint": "起落幅差得远：首尾帧一起送视频容易中途变形。建议只用首帧 + 运镜提示，或拆成两镜硬切。",
            }
        if delta >= 1:
            return {
                "mode": "same_scale",
                "delta": delta,
                "label": "同景别运镜",
                "hint": "尾帧要以首帧为底图派生（只改构图位移），两张各自文生图一定会漂。",
            }
        return {
            "mode": "fixed",
            "delta": delta,
            "label": "固定机位 / 只推进动作",
            "hint": "尾帧要以首帧为底图派生（只改动作与道具位置），不要重新构图。",
        }

    def _frame_plan(self, scene: dict[str, Any], role: str) -> dict[str, Any]:
        """这一镜的**首帧**和**尾帧**分别画什么。

        同一镜的首帧是起幅、尾帧是落幅，景别、状态、人物是否入画都可能不同：
        航拍俯冲的开场，首帧是集市全景（人物可以完全不出现），尾帧才是摊前两人中景。
        以前两者共用一份「只画第一帧」的提示词，所以首帧和尾帧长得一样。
        """
        role = "last" if str(role or "").strip().lower() == "last" else "first"
        start, end = timing_layer.framing_pair(scene.get("shotSize"))
        depth = start if role == "first" else end
        if depth is None:
            scale = shot_lod_layer.classify(scene.get("shotSize") or scene.get("title") or "")
        elif depth <= 2:
            scale = "wide"
        elif depth <= 5:
            scale = "medium"
        else:
            scale = "close"
        state = str(
            (scene.get("exitState") if role == "last" else scene.get("entryState")) or ""
        ).strip()
        if not state:
            state = str(scene.get("prompt") or "").strip()
        names = [str(name) for name in (scene.get("characters") or []) if str(name).strip()]
        cast_in_frame = bool(names)
        if role == "first" and scale == "wide":
            # 大远景/航拍的起幅常常还没落到人：只有写明人在画面里才算入画，
            # 否则不许把主角放大成特写（这正是之前「首帧只给莉娜特写」的成因）。
            body = state + " " + str(scene.get("action") or "")
            if re.search(r"尚未|还没|未落到|还没落到|只有人流|无人|不见人|空镜|还没入画", body):
                cast_in_frame = False
            elif not any(name in body for name in names):
                cast_in_frame = False
        return {
            "role": role,
            "depth": depth,
            "scale": scale,
            "state": state,
            "castInFrame": cast_in_frame,
            "label": "尾帧（落幅）" if role == "last" else "首帧（起幅）",
        }

    def _keyframe_prompt(
        self,
        episode: dict[str, Any],
        scene: dict[str, Any],
        refs: list[str],
        scene_ref: bool = False,
        role: str = "first",
        prev_frame_note: str = "",
        anchor_note: str = "",
        reference_pack: dict[str, Any] | None = None,
    ) -> str:
        plan = self._frame_plan(scene, role)
        style_key = _episode_style_key(episode)
        tone_data = tone_layer.tone_for_episode(episode)
        preset = resolve_style(style_key)
        style_suffix = self.style_bible.prompt_suffix(str(episode.get("id") or ""))
        style_negative = self.style_bible.negative_suffix(str(episode.get("id") or ""))
        director_block = self._director_image_block(episode)
        world_line = self._world_culture_line(episode)
        taste_hint, taste_bans = self._taste_hints(episode)
        negative = "；".join(
            part.strip("；;。 ")
            for part in (str(preset.get("negative") or ""), style_negative, taste_bans)
            if part.strip()
        )
        cast_by_name = {str(member.get("name")): member for member in (episode.get("cast") or [])}
        shot_scale = plan["scale"]
        cast_lines: list[str] = []
        ability_lines: list[str] = []
        lod_lines: list[str] = []
        for name in (scene.get("characters") if plan["castInFrame"] else []) or []:
            member = cast_by_name.get(str(name)) or {}
            character_id = str(member.get("characterId") or "")
            character = self.library.get_character(character_id) if character_id else None
            if character:
                # 表情/脸朝向属于「这一张怎么拍」，镜头自己有；cast 行里剥掉，
                # 否则卡片上的「正面，头部正对镜头」会和「回头看向门口」打架。
                lod = shot_lod_layer.lod_for(member, shot_scale)
                lod_text = str(lod.get("text") or "").strip()
                if lod_text:
                    cast_lines.append(f"{name}：{lod_text}")
                    if lod.get("line"):
                        lod_lines.append(str(lod["line"]))
                else:
                    cast_lines.append(f"{name}：{strip_pose(look_text(character))}")
                    lod_lines.append(shot_lod_layer.generic_line(str(name), shot_scale))
                line = gag_ability_line(str(name), character) if gag_enabled(episode) else ""
                if line:
                    ability_lines.append(line)
        visibility_text = str(scene.get("entryState") or "").strip()
        if not visibility_text:
            visibility_text = str(scene.get("prompt") or "")
        if shot_scale == "close" and re.search(r"看不到|遮住|压住|挡住|背对|只露|只剩", visibility_text):
            lod_lines.append(
                "遮挡优先：本帧被帽檐/前景遮住的细节不要强行露出；LOD 只在可见时生效，"
                "不要为了展示泪痣/眼睛把帽子掀开或改机位。"
            )
        gag_on = gag_enabled(episode)
        comedy_negative = gag_negative_extra(scene, style_key, enabled=gag_on) if gag_on else ""
        if comedy_negative:
            negative = gag_merge_negative(negative, comedy_negative)
        tone_negative = tone_layer.negative_for(tone_data, scene) if tone_data else ""
        if tone_negative:
            negative = "；".join(part for part in (negative, tone_negative) if part)
        refs_note = (
            f"参考图只锁定这些角色的脸型、发型、发色、体型和固定服装：{len(refs)} 张。"
            if refs else ""
        )
        if scene_ref and refs:
            blockout = str(scene.get("blockoutImageId") or "").strip()
            if blockout and blockout in refs:
                refs_note = (
                    f"第 1 张是**场景参考图**：只锁定空间结构、家具位置、陈设和光线方向，不要复制其中的人物、文字或水印；"
                    f"第 2 张是**本镜空间构图白模**：只锁定机位、景别、物件在画面里的左右/前后关系和大小比例，"
                    f"不要照搬它的方块造型和配色；"
                    f"其余 {max(0, len(refs) - 2)} 张是**角色参考图**：只锁定脸型、发型、发色、体型和固定服装。"
                )
            else:
                refs_note = (
                    f"第 1 张是**场景参考图**：只锁定空间结构、家具位置、陈设和光线方向，不要复制其中的人物、文字或水印；"
                    f"其余 {len(refs) - 1} 张是**角色参考图**：只锁定脸型、发型、发色、体型和固定服装。"
                )
        if anchor_note and refs and not scene_ref:
            refs_note = (
                "参考图就是本镜首帧：只锁定人物、服装、光线方向、背景陈设与机位，"
                "不要复刻它的动作状态；动作要往前推进一点点。"
            )
        cast_lock = ""
        eyeline_lock = ""
        if cast_lines:
            names_text = "、".join(str(name) for name in scene.get("characters") or [])
            count = len([n for n in scene.get("characters") or [] if str(n).strip()])
            cast_lock = (
                f"出场人物锁定：画面里只允许出现 {names_text} 这 {count} 个人；"
                "不得出现第三个人、路人，也不要用无关人物的后脑或肩膀占据前景。"
            )
            eyeline_lock = (
                "视线与朝向：每个角色的视线必须落在本镜正在对话/互动的对象身上，不要看镜头；"
                "两个人以上同框时，要能一眼看出谁在看谁、谁在说、谁在听。"
            )
            eyeline_lock += (
                "过肩构图：如果机位在某个人身后，前景的后脑/肩线就是那个人本人（同一个人的过肩视角），"
                "不要把他/她画成第二个人，人数不因此增加。"
            )
        shot_body = str(scene.get("videoPrompt") or scene.get("prompt") or "").strip()
        camera_line = re.split(r"[。；;]", shot_body, maxsplit=1)[0].strip() if shot_body else ""
        state_text = plan["state"]
        role = plan["role"]
        # 首帧只画「起幅那一瞬」，尾帧只画「落幅那一瞬」。整条镜头的动作交给视频，
        # 不进单帧图——否则一张图里会出现"事情已经做完"或"首尾帧长一样"。
        if role == "last":
            frame_content = "；".join(
                part
                for part in (
                    f"机位与景别：落幅 {self._frame_scale_label(plan['scale'])}",
                    f"这一镜结束的一瞬（落幅）：{(state_text or '动作已经完成、人物停在落幅位置')[:220]}",
                )
                if part
            )
        else:
            frame_content = "；".join(
                part
                for part in (
                    f"机位与景别：起幅 {self._frame_scale_label(plan['scale'])}"
                    + (f"（{camera_line[:100]}）" if camera_line else ""),
                    f"这一镜开始的一瞬（起幅）：{(state_text or '动作刚开始、尚未完成的那一瞬')[:220]}",
                )
                if part
            )
        gag_lines = gag_image_lines(scene, style_key, enabled=gag_enabled(episode))
        if gag_lines:
            # 喜剧镜头的关键帧要画「笑点定格」，正剧的「只画第一帧、别画结果」会把它掐掉。
            timing_lock = (
                "这一镜的笑点本身就是一张定格：直接画变形完成后的那一瞬（方块头 / 缩小 / 白眼都要画出来），"
                "不要画「准备变形」的过程，也不要把整条镜头的动作压进同一张图。"
            )
        elif role == "last":
            timing_lock = (
                "只画这一镜的**最后一帧**（落幅）：动作已经完成、人物已经停在该停的位置，"
                "不要画成动作刚开始的样子，也不要把整条镜头压进同一张图。"
            )
        else:
            timing_lock = (
                "只画这一镜的**第一帧**（起幅）：表现动作开始之前或刚开始的瞬间，不是中段，也不是结尾。"
                "不要提前画出动作结果（杯子已经递到手里、人已经坐下、人已经转身、门已经关上等）；"
                "也不要把整条镜头的动作压进同一张图。"
            )
        if plan["role"] == "first" and plan["scale"] == "wide" and (scene.get("characters") or []):
            # 起幅是大远景/航拍：这里是环境与尺度，不要为了"角色出场"把人放大成特写。
            lod_lines.append(
                "起幅是大远景/航拍：先给空间、尺度、人流和光；绑定角色只以剪影、局部或人群中的一小点出现，"
                "不要在这一帧给人物近景/特写，也不要为了露脸改机位。"
            )
        # 构图不再用固定常数（“中近景 60% 以上”）：先算机位距离、两人间距、
        # 中间物与画幅，再推头高区间和遮挡预算。换场景/换桌子/换画幅时，
        # 这一层会跟着变，阈值与标定方法见 docs/STAGING.md。
        staging_info = staging_from_scene(scene, episode)
        if plan["scale"] == "wide":
            # 起幅是全景/航拍：不能套用"中景 + 吧台遮挡"的人物构图锁，
            # 否则图片模型会把这一帧直接画成莉娜特写（首帧/尾帧就长一样了）。
            framing_lock = (
                "景别锁定：大远景/全景。先给空间、尺度、人流、陈设和光；"
                "绑定角色只作为环境里的小剪影、局部或人群中的一点出现，"
                "不要把任何角色放大成中景/近景，这一帧不是人物特写。"
            )
        else:
            framing_lock = staging_framing_lock(staging_info)
        tone_lock = tone_layer.keyframe_block(tone_data, scene) if tone_data else ""
        # 关键帧/尾帧以前完全不带道具卡，尾帧把黑面包画成金黄面包就是这么来的
        prop_locks, prop_banned = prop_lock_lines(episode, scene)
        if prop_banned:
            negative = "；".join(part for part in (negative, "；".join(prop_banned)) if part)
        contract_block = shot_contract_layer.prompt_block(
            shot_contract_layer.contract_of(scene, episode)
        )
        reference_block = (
            reference_pack_layer.prompt_block(reference_pack) if reference_pack else ""
        )
        return "\n".join(
            part for part in (
                "单帧关键画面，电影级构图，画面只表现一个瞬间，不要多格/分镜排版/漫画格。",
                f"画面比例：{episode.get('ratio') or '16:9'}。",
                (f"镜头衔接：{prev_frame_note}" if prev_frame_note else ""),
                (f"与首帧一致：{anchor_note}" if anchor_note else ""),
                frame_content,
                timing_lock,
                framing_lock,
                contract_block,
                reference_block,
                tone_lock,
                f"场景：{scene.get('setting') or ''}",
                *prop_locks,
                "角色：" + "；".join(cast_lines) if cast_lines else "",
                cast_lock,
                *lod_lines,
                *(ability_lines),
                *gag_lines,
                eyeline_lock,
                (
                    "关键帧必须同时出现本镜的所有绑定角色，并让他们处在彼此可交互、可被注视的合理位置；"
                    "不能只画空椅、空房间或空荡门口，再把角色留给视频模型凭空生成。"
                    if cast_lines else ""
                ),
                "空间布局锁定：门、桌、椅、窗和家具位置固定；空椅只能对应本镜角色原本坐的那把椅子，不要新增家具。",
                "室内生活场景要有生活痕迹：桌面物品、鞋架、衣物、墙面便签等；不要只画一把孤立椅子或空墙。",
                f"{style_suffix}。" if style_suffix else "",
                (
                    f"画风：{style_visual_line(style_key)}。"
                    if style_visual_line(style_key) else ""
                ),
                f"{world_line}。" if world_line else "",
                (
                    f"导演风格：\n{director_block}"
                    if director_block else ""
                ),
                f"习惯偏好（保留这些细节）：{taste_hint}。" if taste_hint else "",
                refs_note,
                "保持人物身份、服装和场景空间一致；动作自然，允许抓拍感；不要字幕、UI 文字、额外人物或乱码。",
                (
                    f"反向约束（画面不要出现）：{negative}。"
                    if negative else ""
                ),
            ) if part
        )

    @staticmethod
    def _keyframe_color_score(path: Path, palette: list[str]) -> tuple[float, str]:
        try:
            from PIL import Image

            with Image.open(path) as img:
                img = img.convert("RGB").resize((48, 48))
                pixels = list(img.getdata())
            average = tuple(sum(pixel[index] for pixel in pixels) / len(pixels) for index in range(3))
            colors = []
            for value in palette:
                text = str(value).lstrip("#")
                if len(text) == 6:
                    colors.append(tuple(int(text[index:index + 2], 16) for index in (0, 2, 4)))
            if not colors:
                return 0.0, "无风格色板"
            nearest = min(
                sum((average[index] - color[index]) ** 2 for index in range(3)) ** 0.5
                for color in colors
            )
            score = round(max(0.0, min(1.0, 1.0 - nearest / 441.67)), 3)
            return score, "色板接近度（非人脸相似度）"
        except Exception:
            return 0.0, "评分不可用"

    def link_prev_last_frame(self, episode_id: str, scene_id: str) -> dict[str, Any]:
        """把**上一镜的尾帧**直接接成这一镜的首帧（长镜头首尾相连，不花出图钱）。

        长镜头被拆成多段时，切点两边应该是同一帧：上一段的末帧就是下一段的首帧，
        否则接起来会跳（人物位置、构图、光位都会重来一遍）。
        """
        with self.lock:
            episode = self._load(episode_id)
            ordered = sorted(
                [s for s in (episode.get("scenes") or []) if isinstance(s, dict) and not s.get("trashed")],
                key=lambda s: int(s.get("index") or 0),
            )
            position = next(
                (index for index, scene in enumerate(ordered) if str(scene.get("id")) == str(scene_id)),
                None,
            )
            if position is None:
                raise KeyError("分镜不存在")
            if position == 0:
                raise ValueError("这是第一镜，前面没有上一镜可接")
            scene = ordered[position]
            previous = ordered[position - 1]
            image_id = str(previous.get("lastFrameImageId") or "").strip()
            if not image_id:
                raise ValueError(
                    f"上一镜（{previous.get('id')}）还没有尾帧：先给它出尾帧，"
                    "或用长镜头生成后自动提取末帧"
                )
            image = self.library.get_image(image_id)
            if not image:
                raise ValueError("上一镜尾帧的图片文件不存在")
            keyframes = [item for item in (scene.get("keyframes") or []) if isinstance(item, dict)]
            existing = next((item for item in keyframes if item.get("role") == "first"), None)
            note = f"（沿用上一镜 {previous.get('id')} 的尾帧）"
            if existing:
                existing["imageId"] = image_id
                existing["prompt"] = note
            else:
                keyframes.append(
                    {
                        "keyframeId": self._new_keyframe_id(str(scene.get("id") or ""), 0),
                        "imageId": image_id,
                        "sceneId": str(scene.get("id") or ""),
                        "role": "first",
                        "order": 0,
                        "event": "",
                        "prompt": note,
                        "created": now_iso(),
                    }
                )
            scene["keyframes"] = keyframes
            # 让这张图也出现在首帧候选里：否则弹窗里只有一行 ID，人工挑选时看不到图
            candidates = [item for item in (scene.get("keyframeCandidates") or []) if isinstance(item, dict)]
            if not any(str(item.get("imageId")) == str(image_id) for item in candidates):
                candidates.append(
                    {
                        "imageId": image_id,
                        "imageUrl": f"/media/images/{getattr(image, 'file', '')}",
                        "thumbUrl": f"/media/thumbs/{getattr(image, 'thumb', '') or ''}",
                        "score": 0.0,
                        "scoreNote": f"沿用上一镜 {previous.get('id')} 尾帧",
                        "source": "prev_last",
                        "created": now_iso(),
                    }
                )
            scene["keyframeCandidates"] = candidates[-16:]
            scene["keyframeImageIds"] = [
                str(item.get("imageId")) for item in scene["keyframeCandidates"] if item.get("imageId")
            ]
            scene["keyframeStatus"] = "selected"
            scene["firstFrameImageId"] = image_id
            scene["keyframeImageId"] = image_id
            scene["firstFrameKind"] = "chain"
            scene["firstFrameSource"] = "prev_last"
            scene["firstFrameFromSceneId"] = str(previous.get("id") or "")
            scene["firstFrameFromImageId"] = image_id
            scene["chainFromExitState"] = str(previous.get("exitState") or "")
            scene["chainFromCamera"] = str(previous.get("camera") or "")
            scene["updated"] = now_iso()
            self._sync_scene_keyframe_fields(scene)
            self._save(episode)
            return self._public(episode)

    def autofill_prop_locks(self, episode_id: str, force: bool = False) -> dict[str, Any]:
        """用文本模型给道具卡补「必画特征 + 禁画清单」。

        为什么需要：模型不认识"中世纪黑面包"，看到"面包"就画金黄法棍。
        人写一遍很累，而且每换一本书都要重来——让文本模型按道具卡 + 世界观写，
        写完存进卡片，之后每次出图/出视频都自动带上，不用再靠运气。
        """
        with self.lock:
            episode = self._load(episode_id)
            props = [item for item in (episode.get("props") or []) if isinstance(item, dict)]
            targets = [
                item for item in props
                if force or not str(item.get("visualLock") or "").strip()
            ]
            if not targets:
                return self._public(episode)
            settings = self.config.load_settings()
            client, text_model, provider = self._text_llm(settings)
            culture = episode.get("worldCulture") or {}
            payload = {
                "世界观": {
                    "label": culture.get("label") or "",
                    "script": culture.get("script") or "",
                    "signagePolicy": culture.get("signagePolicy") or "",
                },
                "道具": [
                    {
                        key: item.get(key)
                        for key in ("id", "name", "description", "material", "color", "state")
                    }
                    for item in targets
                ],
            }
        raw = client.chat_json(
            [
                {"role": "system", "content": PROP_LOCK_SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
            model=text_model,
            temperature=0.3,
            max_tokens=4000,
        )
        written = 0
        with self.lock:
            episode = self._load(episode_id)
            by_name = {
                str(item.get("name") or "").strip(): item
                for item in (episode.get("props") or [])
                if isinstance(item, dict)
            }
            by_id = {
                str(item.get("id") or "").strip(): item
                for item in (episode.get("props") or [])
                if isinstance(item, dict)
            }
            for item in raw.get("props") or []:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or "").strip()
                prop = by_name.get(name) or by_id.get(str(item.get("id") or "").strip())
                if prop is None:
                    continue
                lock = str(item.get("visualLock") or "").strip()
                forbidden = [
                    str(value).strip()[:24]
                    for value in (item.get("forbidden") or [])
                    if str(value).strip()
                ][:6]
                if lock:
                    prop["visualLock"] = lock[:400]
                    written += 1
                if forbidden:
                    prop["forbidden"] = forbidden
                prop["lockModel"] = text_model
                prop["lockProvider"] = provider
            episode["updated"] = now_iso()
            self._save(episode)
            return self._public(episode)

    def generate_keyframes(
        self,
        episode_id: str,
        *,
        scene_ids: list[str] | None = None,
        count: int = 4,
        size: str = "",
        model: str = "",
        role: str = "first",
        use_prev_last: bool = False,
    ) -> dict[str, Any]:
        """生成关键帧候选。role=first 出首帧（起幅），role=last 出尾帧（落幅）。

        首帧按 entryState + 起幅景别，尾帧按 exitState + 落幅景别。``use_prev_last``
        只对首帧有效：把上一镜尾帧当参考图送进去续画；要完全不花钱地首尾相连，
        用 ``link_prev_last_frame()``。

        实现上是三段：锁内规划 → 锁外出图 → 锁内落盘。
        出图要几十秒到几分钟，**绝不能拿着 self.lock 调接口**：否则别人删候选、
        改镜头、切画风全被堵住，界面上就是"点了没反应"。
        """
        role = "last" if str(role or "").strip().lower() == "last" else "first"
        plans: list[dict[str, Any]] = []
        deferred_warnings: list[tuple[str, str]] = []
        budget_skipped: list[dict[str, Any]] = []

        # ── 1. 规划：锁内只读，把每镜要发的 prompt / 参考图先算好 ──────────
        with self.lock:
            episode = self._load(episode_id)
            self.guard_animatic(episode, action="生成关键帧")
            self._ensure_asset_ids(episode)
            selected = {str(value) for value in (scene_ids or []) if str(value).strip()}
            scenes = [
                scene for scene in (episode.get("scenes") or [])
                if isinstance(scene, dict) and not scene.get("trashed")
                and (not selected or str(scene.get("id")) in selected)
            ]
            if not scenes:
                raise ValueError("没有可生成关键帧的分镜")
            count = max(1, min(4, int(count or 4)))
            settings = self.config.load_settings()
            model = str(model or settings["image_model"]).strip()
            ratio = str(episode.get("ratio") or "16:9")
            default_size = "1152x2048" if ratio == "9:16" else ("2048x2048" if ratio == "1:1" else "2048x1152")
            size = str(size or default_size).strip()
            if not re.match(r"^(?:[1-4]K|\d{3,5}x\d{3,5})$", size):
                raise ValueError("图片尺寸格式应为 1K/2K/4K 或 宽x高")
            style_key = _episode_style_key(episode)
            style_data = self.style_bible.load(episode_id)
            palette = style_data.get("palette") or resolve_style(style_key).get("palette") or []
            budget_cfg = self.reference_budget_settings()
            budget_kwargs = self._budget_kwargs(budget_cfg)
            cast_by_name = {
                str(member.get("name")): member
                for member in (episode.get("cast") or [])
                if isinstance(member, dict)
            }
            ordered_scenes = sorted(
                [scene for scene in (episode.get("scenes") or [])
                 if isinstance(scene, dict) and not scene.get("trashed")],
                key=lambda item: int(item.get("index") or 0),
            )
            for scene in scenes:
                contract_check = shot_contract_layer.preflight_scene(
                    scene, episode, include_staging=False
                )
                if contract_check["errors"]:
                    raise ValueError(
                        shot_contract_layer.blocking_message(
                            contract_check["issues"], "生成关键帧"
                        )
                    )
                for warning in contract_check["warnings"]:
                    deferred_warnings.append(
                        (
                            f"{scene.get('id')}：{warning['message']}",
                            f"{scene.get('id')}「{scene.get('title') or ''}」：{warning['message']}",
                        )
                    )
                scene_budget = reference_pack_layer.budget_state(scene, **budget_kwargs)
                allowed_count = count
                if scene_budget.get("allowedImages") is not None:
                    allowed_count = min(count, int(scene_budget["allowedImages"]))
                if allowed_count <= 0:
                    reasons = "；".join(
                        scene_budget.get("exhaustedReasons") or ["没有剩余预算"]
                    )
                    deferred_warnings.append(
                        (
                            f"{scene.get('id')}：参考包预算已用完",
                            f"{scene.get('id')}「{scene.get('title') or ''}」跳过出图：{reasons}",
                        )
                    )
                    budget_skipped.append(
                        {
                            "sceneId": str(scene.get("id") or ""),
                            "title": str(scene.get("title") or ""),
                            "reasons": list(scene_budget.get("exhaustedReasons") or []),
                            "budget": scene_budget,
                        }
                    )
                    continue
                refs: list[str] = []
                for name in scene.get("characters") or []:
                    member = cast_by_name.get(str(name))
                    if not member or not member.get("referenceImageId"):
                        continue
                    for image_id in self._reference_ids_for_scene(scene, member):
                        value = str(image_id or "")
                        if value and value not in refs:
                            refs.append(value)
                scene_image = self._scene_location_image(episode, scene)
                scene_ref = False
                if scene_image and scene_image not in refs:
                    refs = [scene_image] + refs
                    scene_ref = True
                # 逐镜空间白模（构图参考）：位置在场景卡之后、人物参考之前。
                blockout = str(scene.get("blockoutImageId") or "").strip()
                if blockout and blockout not in refs:
                    refs.insert(1 if scene_ref else 0, blockout)
                prev_note = ""
                prev_image = ""
                chain_patch: dict[str, Any] = {}
                if role == "first" and use_prev_last:
                    position = next(
                        (index for index, item in enumerate(ordered_scenes)
                         if str(item.get("id")) == str(scene.get("id"))),
                        None,
                    )
                    previous = ordered_scenes[position - 1] if position else None
                    prev_image = str((previous or {}).get("lastFrameImageId") or "").strip()
                    if prev_image and prev_image not in refs:
                        refs = refs[:3] + [prev_image]
                        prev_note = (
                            f"第 {len(refs)} 张是上一镜（{previous.get('id')}）的尾帧："
                            "延续它的构图轴线、人物位置、朝向和光线方向，只把动作推进半步；"
                            "不要重新构图，也不要把它当成另一场戏的人。"
                        )
                        chain_patch = {
                            "firstFrameSource": "generated_from_prev",
                            "firstFrameFromSceneId": str(previous.get("id") or ""),
                            "chainFromExitState": str(previous.get("exitState") or ""),
                            "chainFromCamera": str(previous.get("camera") or ""),
                        }
                anchor_note = ""
                if role == "last":
                    first_id = str(scene.get("firstFrameImageId") or "").strip()
                    if first_id:
                        # 尾帧必须以首帧为底图：各自文生图，脸、光、背景都会不一样。
                        refs = [first_id]
                        scene_ref = False
                        anchor_note = (
                            "第 1 张是本镜首帧：只改动作进展和道具位置，"
                            "人物、服装、光线方向、背景陈设、机位与景别必须与首帧一致；"
                            "不要重新构图、不要换角度、不要换光、不要换服装。"
                        )
                    else:
                        deferred_warnings.append(
                            (
                                f"{scene.get('id')}：还没有首帧就出尾帧",
                                f"{scene.get('id')}「{scene.get('title') or ''}」还没有首帧就出尾帧："
                                "两张图各画各的，视频中途一定会变形。建议先锁首帧，再用它派生尾帧。",
                            )
                        )
                refs = refs[:4]
                pack = self._build_scene_pack(
                    episode,
                    scene,
                    role=role,
                    refs=refs,
                    contract=contract_check["contract"],
                    style_data=style_data,
                    palette=palette,
                    previous_last_image_id=prev_image if role == "first" else "",
                )
                prompt = self._keyframe_prompt(
                    episode,
                    scene,
                    refs,
                    scene_ref=scene_ref,
                    role=role,
                    prev_frame_note=prev_note,
                    anchor_note=anchor_note,
                    reference_pack=pack,
                )
                plans.append(
                    {
                        "sceneId": str(scene.get("id") or ""),
                        "title": str(scene.get("title") or "镜头")[:24],
                        "prompt": prompt,
                        "refs": refs,
                        "chain": chain_patch,
                        "pack": pack,
                        "allowedCount": allowed_count,
                    }
                )

        # ── 2. 出图：锁外，慢；期间别的接口可以照常删候选 / 改镜头 ──────────
        batches: list[dict[str, Any]] = []
        for plan in plans:
            entries: list[dict[str, Any]] = []
            for index in range(int(plan.get("allowedCount") or count)):
                result = _pipeline_live().ImageGenerationService(self.library, self.config).generate(
                    prompt=plan["prompt"],
                    prompt_id=None,
                    model=model,
                    size=size,
                    watermark=False,
                    character_id=None,
                    reference_image_ids=plan["refs"],
                    title_suffix=(
                        f"{'尾帧' if role == 'last' else '关键帧'}·{plan['title']}-{index + 1}"
                    ),
                    extra_tags=[
                        "关键帧",
                        "尾帧" if role == "last" else "首帧",
                        str(episode_id),
                        plan["sceneId"],
                    ],
                    style_key=style_key,
                )
                for image in result.get("images") or []:
                    image_id = str(image.get("id") or "")
                    if not image_id:
                        continue
                    image_data = self.library.get_image(image_id)
                    path = self.config.images_dir / image_data.file if image_data else None
                    score, note = self._keyframe_color_score(path, palette) if path else (0.0, "评分不可用")
                    entries.append(
                        {
                            "imageId": image_id,
                            "imageUrl": image.get("imageUrl"),
                            "thumbUrl": image.get("thumbUrl"),
                            "score": score,
                            "scoreNote": note,
                            "created": now_iso(),
                            "source": "generate",
                            "packFingerprint": (plan.get("pack") or {}).get("fingerprint"),
                        }
                    )
            batches.append({**plan, "entries": entries})

        # ── 3. 落盘：锁内，快；重读后再"追加"，不覆盖生成期间的删除 ──────────
        with self.lock:
            episode = self._load(episode_id)
            candidate_key = "lastFrameCandidates" if role == "last" else "keyframeCandidates"
            generated = 0
            for batch in batches:
                scene = next(
                    (
                        item for item in (episode.get("scenes") or [])
                        if isinstance(item, dict) and str(item.get("id")) == batch["sceneId"]
                    ),
                    None,
                )
                if not scene or scene.get("trashed"):
                    continue
                if batch["chain"]:
                    scene.update(batch["chain"])
                usage_before = reference_pack_layer.candidate_usage(
                    scene, budget_cfg["unit_price"]
                )
                candidates = list(scene.get(candidate_key) or [])
                candidates.extend(batch["entries"])
                scene[candidate_key] = candidates[-16:]
                image_ids = [item.get("imageId") for item in scene[candidate_key] if item.get("imageId")]
                generated += len(batch["entries"])
                if batch.get("pack"):
                    self._save_pack_to_scene(
                        scene, role, batch["pack"], at=now_iso()
                    )
                if batch["entries"]:
                    reference_pack_layer.consume_budget(
                        scene,
                        images=len(batch["entries"]),
                        rerolls=0,
                        unit_price=budget_cfg["unit_price"],
                        updated=now_iso(),
                        base=usage_before,
                    )
                if role == "last":
                    first_id = str(scene.get("firstFrameImageId") or "").strip()
                    first_image = self.library.get_image(first_id) if first_id else None
                    first_path = (
                        self.config.images_dir / getattr(first_image, "file", "")
                        if first_image else None
                    )
                    if first_path and first_path.exists():
                        for entry in batch["entries"]:
                            candidate_image = self.library.get_image(str(entry.get("imageId") or ""))
                            candidate_path = (
                                self.config.images_dir / getattr(candidate_image, "file", "")
                                if candidate_image else None
                            )
                            if not candidate_path or not candidate_path.exists():
                                continue
                            try:
                                result = frame_check.compare(first_path, candidate_path)
                            except Exception as exc:  # noqa: BLE001
                                LOGGER.warning("首尾帧比对失败：%s", exc)
                                continue
                            entry["similarity"] = result["score"]
                            entry["similarityNote"] = frame_check.describe(result)
                            if result["score"] < 0.62:
                                _warn_once(
                                    episode,
                                    f"{scene.get('id')}：尾帧和首帧差得多",
                                    f"{scene.get('id')}「{scene.get('title') or ''}」的尾帧候选与首帧只有 "
                                    f"{round(result['score'] * 100)}%（{result['note']}）；"
                                    "这种组合送进视频，中段只能靠变形过渡。建议改用首帧派生、或把这一镜拆开。",
                                )
                    scene["lastFrameImageIds"] = image_ids
                    scene["lastFramePrompt"] = batch["prompt"]
                    scene["lastFrameStatus"] = "candidates" if image_ids else "none"
                else:
                    scene["keyframeImageIds"] = image_ids
                    scene["keyframePrompt"] = batch["prompt"]
                    scene["keyframeStatus"] = "candidates" if image_ids else "none"
                scene["keyframeError"] = ""
            for key, message in deferred_warnings:
                _warn_once(episode, key, message)
            if generated:
                self.costs.record(
                    "image",
                    provider="ark",
                    model=model,
                    units=generated,
                    episode_id=episode_id,
                    label="keyframes",
                )
            episode["updated"] = now_iso()
            self._save(episode)
            scene_id_list = [str(item["sceneId"]) for item in batches]
            auto_picked = (
                self._auto_pick_frames(episode_id, scene_id_list, palette)
                if role == "first" else []
            )
            auto_picked_last = (
                self._auto_pick_last_frames(episode_id, scene_id_list)
                if role == "last" else []
            )
            fresh = self._load(episode_id)
            alerts = [
                item
                for item in (fresh.get("autoAlerts") or [])
                if isinstance(item, dict) and item.get("kind") == "auto_retry_exhausted"
            ]
            return {
                "episode": self._public(fresh),
                "generated": generated,
                "count": count,
                "size": size,
                "autoPicked": auto_picked,
                "autoPickedLast": auto_picked_last,
                "role": role,
                "budgetSkipped": budget_skipped,
                "alerts": alerts[-1:],
            }

    def _auto_pick_last_frames(
        self,
        episode_id: str,
        scene_ids: list[str],
    ) -> list[dict[str, Any]]:
        """尾帧自动选片：按色板分挑一张即可，人工点过的不会被覆盖。

        尾帧只用来兜住"落幅长什么样"，不像首帧那样要求身份一致性，
        所以不走人脸审核那一套，只挑候选里分最高的一张。
        """
        picked: list[dict[str, Any]] = []
        for scene_id in scene_ids:
            episode = self._load(episode_id)
            scene = next(
                (item for item in (episode.get("scenes") or []) if str(item.get("id")) == scene_id),
                None,
            )
            if scene is None or scene.get("lastFrameImageId"):
                continue
            candidates = [
                item for item in (scene.get("lastFrameCandidates") or [])
                if str(item.get("imageId") or "").strip()
            ]
            if not candidates:
                continue
            best = max(candidates, key=lambda item: float(item.get("score") or 0))
            try:
                self.set_keyframe(
                    episode_id, scene_id, str(best["imageId"]), role="last", source="auto"
                )
                picked.append(
                    {
                        "sceneId": scene_id,
                        "imageId": str(best["imageId"]),
                        "score": best.get("score"),
                        "scoreNote": best.get("scoreNote"),
                    }
                )
            except Exception as exc:  # 尾帧选片失败不该打断整批
                LOGGER.warning("尾帧自动选片失败 %s/%s：%s", episode_id, scene_id, exc)
        return picked

    def _auto_pick_frames(
        self,
        episode_id: str,
        scene_ids: list[str],
        palette: list[str],
    ) -> list[dict[str, Any]]:
        """按等级自动选首帧。只对「还没有首帧」的镜头生效，人工点过的不会被覆盖。"""
        settings = self.config.load_settings()
        if not bool(settings.get("auto_pick_keyframe", True)):
            return []
        try:
            from ..autopick import auto_select_first_frame
            from ..scoring import ShotScorer
        except Exception:
            return []
        episode = self._load(episode_id)
        scorer = None
        auditor = None
        if bool(settings.get("vision_audit", True)):
            try:
                from ..vision import VisualAuditor

                candidate = VisualAuditor(self.config)
                auditor = candidate if candidate.available() else None
            except Exception:
                auditor = None
        # 自动重试轮数：人被移出审批位之后，全被否的一镜必须自己想办法再出一轮。
        rounds = 0
        if bool(settings.get("auto_retry_keyframe", True)):
            try:
                rounds = max(0, min(2, int(settings.get("auto_retry_rounds") or 0)))
            except (TypeError, ValueError):
                rounds = 1
        picked: list[dict[str, Any]] = []
        exhausted: list[dict[str, Any]] = []
        for scene_id in scene_ids:
            scene = next((item for item in episode.get("scenes") or [] if str(item.get("id")) == scene_id), None)
            if scene is None or scene.get("firstFrameImageId"):
                continue
            try:
                scorer = scorer or ShotScorer(self.config)
                result = auto_select_first_frame(
                    self, scorer, episode, scene, palette, auditor=auditor
                )
            except MemoryError:
                scene["keyframeError"] = "自动选帧跳过：内存不足，可在 UI 里手动点选"
                self._save(episode)
                break
            except Exception as exc:  # 评分失败不该阻断出图
                scene["keyframeError"] = f"自动选帧跳过：{type(exc).__name__}"
                self._save(episode)
                continue
            if not result:
                continue
            if not result.get("imageId"):
                budget_stopped = False
                budget_reason = ""
                for round_index in range(1, rounds + 1):
                    current_budget = reference_pack_layer.budget_state(
                        scene, **self._budget_kwargs(self.reference_budget_settings())
                    )
                    if (
                        not current_budget.get("canGenerate")
                        or not current_budget.get("canReroll")
                        or (
                            current_budget.get("allowedImages") is not None
                            and int(current_budget.get("allowedImages")) <= 0
                        )
                    ):
                        budget_stopped = True
                        budget_reason = "；".join(
                            current_budget.get("exhaustedReasons")
                            or ["重抽预算已用尽"]
                        )
                        scene["keyframeError"] = "自动重试预算已用完：" + budget_reason
                        self._save(episode)
                        break
                    try:
                        generated = self._retry_keyframe_round(
                            episode,
                            scene,
                            palette,
                            result,
                            round_index=round_index,
                        )
                    except Exception as exc:  # 重试失败不该把整批选帧打断
                        scene["keyframeError"] = f"自动重试失败：{type(exc).__name__}"
                        generated = 0
                    if not generated:
                        current_budget = reference_pack_layer.budget_state(
                            scene, **self._budget_kwargs(self.reference_budget_settings())
                        )
                        if not current_budget.get("canReroll") or not current_budget.get("canGenerate"):
                            budget_stopped = True
                            budget_reason = "；".join(
                                current_budget.get("exhaustedReasons")
                                or ["重抽预算已用尽"]
                            )
                            scene["keyframeError"] = "自动重试预算已用完：" + budget_reason
                            self._save(episode)
                        break
                    episode = self._load(episode_id)
                    scene = next(
                        (item for item in episode.get("scenes") or [] if str(item.get("id")) == scene_id),
                        None,
                    )
                    if scene is None:
                        break
                    try:
                        scorer = scorer or ShotScorer(self.config)
                        result = auto_select_first_frame(
                            self, scorer, episode, scene, palette, auditor=auditor
                        )
                    except Exception as exc:
                        scene["keyframeError"] = f"自动重试后选帧失败：{type(exc).__name__}"
                        break
                    if result and result.get("imageId"):
                        break
            if result:
                picked.append(result)
                # 评分报告留档：人改选时靠它对比「自动选的」和「人选的」。
                # 注意必须立刻落盘——autopick 里的 set_keyframe 已经存过一次，
                # 这里不存的话，成功自动选片的镜头就没有报告可用（校准会断粮）。
                ranked = result.get("ranked") or []
                if ranked:
                    scene["autoPickReport"] = ranked[:12]
                    self._save(episode)
                if not result.get("imageId"):
                    # 重试也用完了：留一条状态给 UI 看，等人有空再点，但绝不是审批门。
                    if not budget_stopped:
                        scene["keyframeError"] = "自动重试后仍没有合格候选；可稍后重跑，或直接在 UI 里点一张"
                    problems_extra = (
                        [f"预算停止：{budget_reason}"] if budget_stopped and budget_reason else []
                    )
                    exhausted.append(
                        {
                            "sceneId": scene_id,
                            "title": str(scene.get("title") or scene_id),
                            "problems": (
                                problems_extra
                                + [
                                    problem
                                    for row in ranked
                                    for problem in (row.get("problems") or [])
                                ]
                            )[:5],
                        }
                    )
                    self._save(episode)
                episode = self._load(episode_id)
        if exhausted:
            self._push_alert(
                episode,
                {
                    "kind": "auto_retry_exhausted",
                    "count": len(exhausted),
                    "scenes": exhausted[:8],
                    "message": f"{len(exhausted)} 个镜头自动重试后仍没有合格候选，稍后可一键重跑（不是审批）。",
                },
            )
        return picked

    def _push_alert(self, episode: dict[str, Any], alert: dict[str, Any]) -> None:
        """软提醒：记在 episode.autoAlerts 里给 UI 显示，不是审批门。"""
        if not isinstance(episode, dict):
            return
        alerts = episode.get("autoAlerts")
        if not isinstance(alerts, list):
            alerts = []
        entry = dict(alert)
        entry["at"] = now_iso()
        alerts.append(entry)
        episode["autoAlerts"] = alerts[-20:]
        try:
            self._save(episode)
        except Exception:
            pass

    def _scene_frame_refs(
        self, episode: dict[str, Any], scene: dict[str, Any]
    ) -> tuple[list[str], bool]:
        """本镜出图用的参考图（角色定妆 + 场景卡），返回 (refs, scene_ref)。"""
        refs: list[str] = []
        cast_by_name = {
            str(member.get("name")): member
            for member in (episode.get("cast") or [])
            if isinstance(member, dict)
        }
        for name in scene.get("characters") or []:
            member = cast_by_name.get(str(name))
            if not member or not member.get("referenceImageId"):
                continue
            for image_id in self._reference_ids_for_scene(scene, member):
                value = str(image_id or "")
                if value and value not in refs:
                    refs.append(value)
        scene_image = self._scene_location_image(episode, scene)
        scene_ref = False
        if scene_image and scene_image not in refs:
            refs = [scene_image] + refs
            scene_ref = True
        # 逐镜空间白模（构图参考）：位置在场景卡之后、人物参考之前。
        blockout = str(scene.get("blockoutImageId") or "").strip()
        if blockout and blockout not in refs:
            refs.insert(1 if scene_ref else 0, blockout)
        return refs[:4], scene_ref

    @staticmethod
    def _corrective_note(blocked: dict[str, Any]) -> tuple[str, list[str]]:
        """把上一轮被判掉的原因翻成「这一轮必须避免什么」。"""
        problems: list[str] = []
        for item in blocked.get("blocked") or []:
            if not isinstance(item, dict):
                continue
            for problem in item.get("problems") or []:
                text = str(problem or "").strip()
                if text and text not in problems:
                    problems.append(text)
        if not problems:
            return "", []
        note = (
            "本镜修正（上一轮被判不合格的原因，这一轮必须避免）："
            + "；".join(problems[:5])
            + "。人数、视线、景别与画面结构严格按上面的提示词执行；每个绑定角色只出现一次。"
        )
        return note, problems

    def _retry_keyframe_round(
        self,
        episode: dict[str, Any],
        scene: dict[str, Any],
        palette: list[str],
        blocked: dict[str, Any],
        *,
        round_index: int = 1,
        count: int = 2,
    ) -> int:
        """自动重试一轮：按失败原因补一句修正，再出 ``count`` 张候选写回镜头。

        返回实际生成的张数（0 表示这一轮没出图，调用方应停止重试）。
        这里不改变镜头的首帧选择——出完图还是要回到 autopick 重新评分挑选。
        """
        settings = self.config.load_settings()
        model = str(settings["image_model"]).strip()
        ratio = str(episode.get("ratio") or "16:9")
        size = "1152x2048" if ratio == "9:16" else ("2048x2048" if ratio == "1:1" else "2048x1152")
        style_key = _episode_style_key(episode)
        budget_cfg = self.reference_budget_settings()
        budget = reference_pack_layer.budget_state(
            scene, **self._budget_kwargs(budget_cfg)
        )
        if not budget.get("canGenerate") or not budget.get("canReroll"):
            return 0
        requested = max(1, min(4, int(count)))
        allowed_images = budget.get("allowedImages")
        if allowed_images is not None:
            requested = min(requested, int(allowed_images))
        if requested <= 0:
            return 0
        refs, scene_ref = self._scene_frame_refs(episode, scene)
        pack = self._stored_pack(scene, "first") or self._build_scene_pack(
            episode, scene, role="first", refs=refs
        )
        base_prompt = str(scene.get("keyframePrompt") or "").strip()
        if not base_prompt:
            base_prompt = self._keyframe_prompt(
                episode, scene, refs, scene_ref=scene_ref, reference_pack=pack
            )
        else:
            pack_prompt = str(pack.get("prompt") or "").strip()
            if pack_prompt and pack_prompt not in base_prompt:
                base_prompt = base_prompt.rstrip() + "\n" + pack_prompt
        note, problems = self._corrective_note(blocked)
        prompt = f"{base_prompt}\n{note}" if note else base_prompt
        candidates = list(scene.get("keyframeCandidates") or [])
        usage_before = reference_pack_layer.candidate_usage(
            scene, budget_cfg["unit_price"]
        )
        generated = 0
        for index in range(requested):
            result = _pipeline_live().ImageGenerationService(self.library, self.config).generate(
                prompt=prompt,
                prompt_id=None,
                model=model,
                size=size,
                watermark=False,
                character_id=None,
                reference_image_ids=refs,
                title_suffix=f"关键帧重试·{str(scene.get('title') or '镜头')[:20]}-{index + 1}",
                extra_tags=["关键帧", "自动重试", str(episode.get("id") or ""), str(scene.get("id") or "")],
                style_key=style_key,
            )
            for image in result.get("images") or []:
                image_id = str(image.get("id") or "")
                image_data = self.library.get_image(image_id)
                path = self.config.images_dir / image_data.file if image_data else None
                score, score_note = (
                    self._keyframe_color_score(path, palette) if path else (0.0, "评分不可用")
                )
                candidates.append(
                    {
                        "imageId": image_id,
                        "imageUrl": image.get("imageUrl"),
                        "thumbUrl": image.get("thumbUrl"),
                        "score": score,
                        "scoreNote": score_note,
                        "created": now_iso(),
                        "retryRound": round_index,
                        "source": "auto_retry",
                        "packFingerprint": pack.get("fingerprint"),
                    }
                )
                generated += 1
        scene["keyframeCandidates"] = candidates[-16:]
        scene["keyframeImageIds"] = [
            item.get("imageId") for item in scene["keyframeCandidates"] if item.get("imageId")
        ]
        scene["keyframeRetry"] = {
            "round": round_index,
            "problems": problems[:5],
            "at": now_iso(),
        }
        self._save_pack_to_scene(scene, "first", pack, at=now_iso())
        if generated:
            reference_pack_layer.consume_budget(
                scene,
                images=generated,
                rerolls=1,
                unit_price=budget_cfg["unit_price"],
                updated=now_iso(),
                base=usage_before,
            )
        self._save(episode)
        if generated:
            self.costs.record(
                "image",
                provider="ark",
                model=model,
                units=generated,
                episode_id=str(episode.get("id") or ""),
                label="keyframe-retry",
            )
            try:
                from ..decisions import log_decision

                log_decision(
                    self.config,
                    {
                        "episode": str(episode.get("id") or ""),
                        "sceneId": str(scene.get("id") or ""),
                        "kind": "auto_retry",
                        "round": round_index,
                        "generated": generated,
                        "problems": problems[:5],
                    },
                )
            except Exception:
                pass
        return generated

    def _keyframe_asset_prompt(
        self,
        episode: dict[str, Any],
        scene: dict[str, Any],
        keyframe: dict[str, Any],
        refs: list[str],
        scene_ref: bool = False,
    ) -> str:
        """按单个关键帧（事件）拼出图提示词。"""
        base = self._keyframe_prompt(episode, scene, refs, scene_ref=scene_ref)
        event = str(keyframe.get("event") or "").strip()
        if not event:
            return base
        return "\n".join(
            (
                f"本关键帧要发生的事件：{event}",
                "画面必须停在该事件发生的瞬间，人物动作、视线与身体朝向要与这个事件一致。",
                base,
            )
        )

    def generate_keyframe_asset(
        self,
        episode_id: str,
        keyframe_id: str,
        *,
        count: int = 1,
        size: str = "",
        model: str = "",
    ) -> dict[str, Any]:
        """给单个关键帧出图，并把结果写回该 keyframe 的 imageId。"""
        with self.lock:
            episode = self._load(episode_id)
            self.guard_animatic(episode, action="生成关键帧")
            self._migrate_keyframes(episode)
            scene, item = self._find_keyframe(episode, keyframe_id)
            if not item:
                raise KeyError("关键帧不存在")
            count = max(1, min(4, int(count or 1)))
            settings = self.config.load_settings()
            model = str(model or settings["image_model"]).strip()
            ratio = str(episode.get("ratio") or "16:9")
            default_size = "1152x2048" if ratio == "9:16" else ("2048x2048" if ratio == "1:1" else "2048x1152")
            size = str(size or default_size).strip()
            if not re.match(r"^(?:[1-4]K|\d{3,5}x\d{3,5})$", size):
                raise ValueError("图片尺寸格式应为 1K/2K/4K 或 宽x高")
            style_key = _episode_style_key(episode)
            cast_by_name = {
                str(member.get("name")): member
                for member in (episode.get("cast") or [])
                if isinstance(member, dict)
            }
            refs: list[str] = []
            for name in scene.get("characters") or []:
                member = cast_by_name.get(str(name))
                if not member or not member.get("referenceImageId"):
                    continue
                for image_id in self._reference_ids_for_scene(scene, member):
                    value = str(image_id or "")
                    if value and value not in refs:
                        refs.append(value)
            scene_image = self._scene_location_image(episode, scene)
            scene_ref = False
            if scene_image and scene_image not in refs:
                refs = [scene_image] + refs
                scene_ref = True
            refs = refs[:4]
            prompt = self._keyframe_asset_prompt(episode, scene, item, refs, scene_ref=scene_ref)
            result = _pipeline_live().ImageGenerationService(self.library, self.config).generate(
                prompt=prompt,
                prompt_id=None,
                model=model,
                size=size,
                watermark=False,
                character_id=None,
                reference_image_ids=refs,
                title_suffix=f"关键帧·{str(item.get('event') or '事件')[:20]}",
                extra_tags=["关键帧", str(episode.get("id") or ""), str(scene.get("id") or "")],
                style_key=style_key,
            )
            images = result.get("images") or []
            if not images:
                raise ValueError("关键帧图片生成失败")
            last = images[-1]
            item["imageId"] = str(last.get("id") or "")
            item["prompt"] = prompt
            item["generatedAt"] = now_iso()
            self._sync_scene_keyframe_fields(scene)
            self.costs.record(
                "image",
                provider="ark",
                model=model,
                units=len(images),
                episode_id=episode_id,
                label="keyframe-asset",
            )
            self._save(episode)
            return {
                "episode": self._public(episode),
                "keyframe": self._keyframe_view(item, scene),
                "image": last,
                "generated": len(images),
            }

    def _scene_asset_prompt(
        self,
        *,
        body: str,
        style_key: str,
        preset: dict[str, Any] | None = None,
        project_id: str = "",
        episode: dict[str, Any] | None = None,
    ) -> str:
        """场景卡空镜的提示词：地点 + 带媒材锚点的画风 + 反向约束。

        三件缺一不可。2026-11-28 的现场是只有「地点 + scene 串」：scene 里全是
        「PBR 材质 / 电影级光影 / 浅景深」这种摄影简报用语，没有锚点也没有负向，
        Seedream 就按实拍执行，出了 i0169 那种实拍级场景板；而场景板还会当空间
        参考喂给关键帧，写实会顺着参考图扩散到整集。人物卡之所以没歪，是因为
        ``preset["character"]`` 自带「角色设定图 / 棚拍 / 中性灰背景」的媒材语境，
        又带了反向约束——场景这边必须补齐同样的两件事。
        """
        resolved = preset if isinstance(preset, dict) else resolve_style(style_key)
        taste_hint, taste_bans = self._taste_hints(episode)
        negative = "；".join(
            part.strip("；;。 ")
            for part in (
                str(resolved.get("negative") or ""),
                self.style_bible.negative_suffix(project_id),
                taste_bans,
            )
            if part.strip()
        )
        style_line = style_scene_line(style_key)
        world_line = self._world_culture_line(episode) if isinstance(episode, dict) else ""
        landmark_line = self._world_landmark_line(episode) if isinstance(episode, dict) else ""
        if world_line:
            # 有文化锁时，招牌/价目牌是实景资产，不能再用「无文字」一刀切；
            # 只禁字幕/标题/水印/UI。反向约束里的「画面文字」也要改成「字幕/UI文字」。
            signage_rule = (
                "不要字幕、标题、水印、UI 文字；"
                "招牌/价目牌按世界文化规则保留（拉丁/构造文字或图形），不要乱码。"
            )
            negative = negative.replace("画面文字", "字幕/UI文字")
        else:
            signage_rule = "不要字幕、标题、水印、UI 文字；招牌/价目牌做旧、不要乱码。"
        movable_rule = (
            "只表现固定陈设和建筑；不要人物、可移动载具、魔导步行机、报童、行人；"
            "这些另做资产，不要塞进空镜场景卡。"
        )
        parts = [f"{body}。"]
        if style_line:
            parts.append(f"画风：{style_line}。")
            if world_line:
                parts.append(f"{world_line}。")
            if landmark_line:
                parts.append(f"{landmark_line}。")
            director_block = self._director_image_block(episode).replace("\n", "；") if episode else ""
            if director_block:
                parts.append(f"导演风格：{director_block}。")
            parts.append(
                "空镜，画面里不要出现人物，只表现一个地点；"
                "渲染语言与人物定妆图同一套，不要另起画风。"
                "不要分格、不要拼图。"
                + movable_rule
                + signage_rule
            )
        else:
            # 预设提示词被清空时（cgcine 待补）只给空镜约束，不硬塞画风词。
            parts.append(
                "空镜，画面里不要出现人物，只表现一个地点。"
                "不要分格、不要拼图。"
                + movable_rule
                + signage_rule
            )
        if taste_hint:
            parts.append(f"习惯偏好（保留这些细节）：{taste_hint}。")
        if negative:
            parts.append(f"反向约束（画面不要出现）：{negative}。")
        return "".join(parts)

    def generate_location_scene(
        self,
        episode_id: str,
        index: int,
        *,
        model: str = "",
        size: str = "",
        style_key: str = "",
        force: bool = False,
    ) -> dict[str, Any]:
        """按 episode.locations[index] 生成场景空镜，并落成可复用的 SCENE 资产。"""
        with self.lock:
            episode = self._load(episode_id)
            locations = list(episode.get("locations") or [])
            if index < 0 or index >= len(locations):
                raise ValueError("场景索引不存在")
            location = dict(locations[index])
            name = str(location.get("name") or "").strip() or "未命名场景"
            # 一次性场景不产出一致性场景卡图：它只出现一次，出图的钱花在镜头上更值。
            # 但 reuse 是分析模型猜的，会猜错；先用实际用量兜底，再看是不是用户
            # 在场景卡上明确点了“生成”（force），明确点击永远优先。
            usage = _location_usage(episode, name)
            if location.get("reuse") is False and usage <= 1 and not force:
                return {
                    "episode": self._public(episode),
                    "location": location,
                    "asset": None,
                    "images": [],
                    "usage": usage,
                    "skipped": "一次性场景，不生成场景卡图；直接在镜头语言里画",
                }
            description = str(location.get("description") or "").strip()
            light = str(location.get("light") or "").strip()
            dressing = self._fixed_set_dressing(str(location.get("setDressing") or "").strip())
            time_text = str(location.get("time") or "").strip()
            ie_text = str(location.get("interiorExterior") or "").strip()
            body_parts = [
                part
                for part in (
                    description,
                    f"时间：{time_text}" if time_text else "",
                    f"内外景：{ie_text}" if ie_text else "",
                    f"光线：{light}" if light else "",
                    f"陈设：{dressing}" if dressing else "",
                )
                if part
            ]
            prompt_body = "；".join(body_parts) or name
            settings = self.config.load_settings()
            current_style = normalize_style_key(style_key or _episode_style_key(episode))
            preset = resolve_style(current_style)
            asset_id = str(location.get("assetId") or "")
            asset = self.asset_service.get(asset_id) if asset_id else None
            if not asset:
                asset = self._scene_asset_for_location(str(episode.get("id") or ""), name)
            payload = {
                "category": "scene",
                "name": name,
                "summary": description[:120],
                "params": {
                    "地点": name,
                    "时间": time_text,
                    "光线": light,
                    "陈设": dressing,
                },
                "prompt": prompt_body,
                "tags": ["场景卡", str(episode.get("id") or "")],
            }
            if asset:
                asset = self.asset_service.update(asset["id"], payload)
            else:
                asset = self.asset_service.create(payload)
            prompt = self._scene_asset_prompt(
                body=str(asset.get("prompt") or name),
                style_key=current_style,
                preset=preset,
                project_id=str(episode.get("id") or ""),
                episode=episode,
            )
            reference_paths: list[Path] = []
            master_id = self._world_master_image_id(str(episode.get("id") or ""))
            if master_id:
                master_image = self.library.get_image(master_id)
                if master_image:
                    reference_paths.append(self.config.images_dir / master_image.file)
            for landmark_id in [str(value) for value in (episode.get("landmarkImageIds") or []) if str(value).strip()]:
                landmark_image = self.library.get_image(landmark_id)
                if landmark_image:
                    landmark_path = self.config.images_dir / landmark_image.file
                    if landmark_path not in reference_paths:
                        reference_paths.append(landmark_path)
            result = _pipeline_live().ImageGenerationService(self.library, self.config).generate(
                prompt=prompt,
                prompt_id=None,
                model=str(model or settings["image_model"]),
                size=str(size or settings.get("defaultImageSize") or "2048x1152"),
                watermark=False,
                character_id=None,
                reference_image_paths=reference_paths,
                title_suffix=f"{asset.get('code') or 'SCENE'} 场景图",
                # 地点名进标题和标签：资产库里按「星门通道」搜得到这张图，
                # 而不是只能靠提示词原文或 SCENE 编号去翻。
                extra_tags=["场景卡", str(asset.get("code") or ""), f"画风:{preset['label']}", name],
                style_key=current_style,
                title_override=f"{name} · 场景空镜",
            )
            images = result.get("images") or []
            if not images:
                raise ValueError("场景图生成失败")
            image_ids = list(asset.get("imageIds") or [])
            for image in images:
                value = str(image.get("id") or "")
                if value and value not in image_ids:
                    image_ids.append(value)
            asset = self.asset_service.update(asset["id"], {"imageIds": image_ids[-6:]})
            saved_ids = list(asset.get("imageIds") or [])
            location["assetId"] = asset["id"]
            location["imageIds"] = saved_ids
            location["imageId"] = saved_ids[-1] if saved_ids else ""
            location["scenePrompt"] = prompt
            locations[index] = location
            episode["locations"] = locations
            self.costs.record(
                "image",
                provider="ark",
                model=str(model or settings["image_model"]),
                units=len(images),
                episode_id=episode_id,
                label="scene-image",
            )
            self._save(episode)
            return {
                "episode": self._public(episode),
                "location": location,
                "asset": asset,
                "images": images,
            }

    def set_scene_pose(self, episode_id: str, scene_id: str, pose_id: str) -> dict[str, Any]:
        """给一镜挂一个骨架。之后出首帧时按这个姿态走 ControlNet。

        poseId 只是引用，骨架本体留在 vault/poses 里；删姿势不会破坏分镜，
        只会让这一镜退化成普通抽卡。
        """
        with self.lock:
            episode = self._load(episode_id)
            scene = next(
                (
                    item
                    for item in (episode.get("scenes") or [])
                    if str(item.get("id")) == str(scene_id)
                ),
                None,
            )
            if not scene:
                raise KeyError("分镜不存在")
            scene["poseId"] = str(pose_id or "").strip()[:40]
            scene["updated"] = now_iso()
            self._save(episode)
            return episode

    def set_keyframe(
        self,
        episode_id: str,
        scene_id: str,
        image_id: str,
        role: str = "first",
        event: str = "",
        source: str = "human",
    ) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            self._migrate_keyframes(episode)
            scene = next(
                (item for item in (episode.get("scenes") or []) if str(item.get("id")) == str(scene_id)),
                None,
            )
            if not scene:
                raise KeyError("分镜不存在")
            image = self.library.get_image(str(image_id))
            if not image:
                raise KeyError("关键帧图片不存在")
            previous_first = str(scene.get("firstFrameImageId") or "")
            previous_last = str(scene.get("lastFrameImageId") or "")
            role = str(role or "first").strip().lower()
            if role not in {"first", "last", "key", "event"}:
                raise ValueError("关键帧角色只能是 first / last / event")
            normalized = "first" if role == "first" else ("last" if role == "last" else "event")
            normalized_role = "first" if str(role or "first").strip().lower() == "first" else (
                "last" if str(role or "").strip().lower() == "last" else "event"
            )
            candidate_key = "lastFrameCandidates" if normalized_role == "last" else "keyframeCandidates"
            candidates = list(scene.get(candidate_key) or [])
            if not any(str(item.get("imageId")) == str(image_id) for item in candidates):
                candidates.append(
                    {
                        "imageId": image.id,
                        "imageUrl": f"/media/images/{getattr(image, 'file', '')}",
                        "thumbUrl": f"/media/thumbs/{getattr(image, 'thumb', '') or ''}",
                        "score": 0.0,
                        "scoreNote": "手动选择",
                        "created": now_iso(),
                    }
                )
            scene[candidate_key] = candidates[-16:]
            keyframes = [item for item in (scene.get("keyframes") or []) if isinstance(item, dict)]
            scene_id_text = str(scene.get("id") or "")
            if normalized == "first":
                existing = next((item for item in keyframes if item.get("role") == "first"), None)
            else:
                existing = next(
                    (item for item in keyframes if str(item.get("imageId")) == str(image_id)),
                    None,
                )
            if existing:
                existing["imageId"] = str(image_id)
                existing["role"] = normalized
                if event:
                    existing["event"] = str(event).strip()[:400]
            else:
                order = len(keyframes)
                keyframes.append(
                    {
                        "keyframeId": self._new_keyframe_id(scene_id_text, order),
                        "imageId": str(image_id),
                        "sceneId": scene_id_text,
                        "role": normalized,
                        "order": order,
                        "event": str(event or "").strip()[:400],
                        "prompt": str(scene.get("keyframePrompt") or ""),
                        "created": now_iso(),
                    }
                )
            scene["keyframes"] = keyframes
            scene["keyframeImageId"] = image_id
            scene["keyframeStatus"] = "selected"
            scene["updated"] = now_iso()
            self._sync_scene_keyframe_fields(scene)
            contract_post = shot_contract_layer.postflight_scene(
                scene, episode, config=self.config, library=self.library
            )
            scene["contractCheck"] = {
                "stage": "postflight",
                "checkedAt": now_iso(),
                "ok": contract_post["ok"],
                "source": contract_post["contract"].get("source"),
                "issues": contract_post["issues"],
            }
            if source == "auto":
                scene["autoPickedFrame"] = str(image_id)
            try:
                chosen_candidate = next(
                    (
                        item
                        for item in (scene.get(candidate_key) or [])
                        if isinstance(item, dict) and str(item.get("imageId")) == str(image_id)
                    ),
                    None,
                ) or {}
                candidate_review = (
                    chosen_candidate.get("review")
                    if isinstance(chosen_candidate.get("review"), dict)
                    else {}
                )
                pack_fp = str(candidate_review.get("packFingerprint") or "")
                if not pack_fp:
                    stored = self._stored_pack(scene, normalized if normalized in {"first", "last"} else "first")
                    pack_fp = str((stored or {}).get("fingerprint") or "")
                vision_info = (
                    candidate_review.get("vision")
                    if isinstance(candidate_review.get("vision"), dict)
                    else {}
                )
                auto_pick = str(scene.get("autoPickedFrame") or "")
                history = [
                    item for item in (scene.get("selectionHistory") or []) if isinstance(item, dict)
                ]
                history.append(
                    {
                        "at": now_iso(),
                        "role": normalized,
                        "imageId": str(image_id),
                        "previous": (
                            previous_first
                            if normalized == "first"
                            else (previous_last if normalized == "last" else "")
                        ),
                        "source": str(source or "human"),
                        "autoPicked": source == "auto",
                        "override": bool(
                            normalized == "first"
                            and source != "auto"
                            and auto_pick
                            and auto_pick != str(image_id)
                        ),
                        "grade": str(candidate_review.get("grade") or ""),
                        "reviewVerdict": str(vision_info.get("verdict") or ""),
                        "packFingerprint": pack_fp,
                    }
                )
                scene["selectionHistory"] = history[-20:]
            except Exception:
                pass
            self._save(episode)
            if normalized == "first":
                try:
                    from ..decisions import log_decision

                    log_decision(
                        self.config,
                        {
                            "episode": episode_id,
                            "sceneId": scene_id,
                            "kind": "keyframe_pick",
                            "source": source,
                            "chosen": str(image_id),
                            "previous": previous_first or None,
                            "autoPick": str(scene.get("autoPickedFrame") or "") or None,
                        },
                    )
                except Exception:
                    pass
                # 人工改选了自动选中的那张 → 记一次 override，用来量「AI 离人有多远」。
                try:
                    auto_pick = str(scene.get("autoPickedFrame") or "")
                    is_override = bool(source != "auto" and auto_pick and auto_pick != str(image_id))
                    self.taste.scoped(self._taste_scope(episode)).record_pick(
                        source=source, override=is_override
                    )
                    if is_override:
                        # 同一份评分报告里找出两张的维度，喂给评分校准。
                        report = scene.get("autoPickReport") or []
                        auto_row = next(
                            (row for row in report if str(row.get("imageId")) == auto_pick), None
                        )
                        human_row = next(
                            (row for row in report if str(row.get("imageId")) == str(image_id)), None
                        )
                        if auto_row and human_row:
                            from ..calibration import record_pair

                            record_pair(
                                self.config,
                                episode_id=episode_id,
                                scene_id=scene_id,
                                auto=auto_row,
                                human=human_row,
                            )
                except Exception:
                    pass
            return self._public(episode)

    def _iter_keyframes(self, episode: dict[str, Any]):
        for scene in episode.get("scenes") or []:
            if not isinstance(scene, dict) or scene.get("trashed"):
                continue
            for item in scene.get("keyframes") or []:
                if isinstance(item, dict):
                    yield scene, item

    def _find_keyframe(self, episode: dict[str, Any], keyframe_id: str):
        for scene, item in self._iter_keyframes(episode):
            if str(item.get("keyframeId")) == str(keyframe_id):
                return scene, item
        return None, None

    def _keyframe_view(self, item: dict[str, Any], scene: dict[str, Any]) -> dict[str, Any]:
        data = dict(item)
        scene_id = str(item.get("sceneId") or scene.get("id") or "")
        data["sceneId"] = scene_id
        data["sceneTitle"] = str(scene.get("title") or "")
        data["sceneIndex"] = int(scene.get("index") or 0)
        image_id = str(item.get("imageId") or "")
        image = self.library.images.get(image_id) if image_id else None
        if image:
            data["imageUrl"] = f"/media/images/{quote(image.file)}"
            data["thumbUrl"] = f"/media/thumbs/{quote(image.thumb)}"
        return data

    def list_keyframes(self, episode_id: str) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            changed = self._migrate_keyframes(episode)
            if changed:
                self._save(episode)
            scenes = sorted(
                (scene for scene in (episode.get("scenes") or []) if isinstance(scene, dict)),
                key=lambda scene: int(scene.get("index") or 0),
            )
            result = []
            for scene in scenes:
                for item in scene.get("keyframes") or []:
                    if isinstance(item, dict):
                        result.append(self._keyframe_view(item, scene))
            return {"episodeId": episode_id, "keyframes": result, "scenes": self._public(episode).get("scenes") or []}

    def add_keyframe(
        self,
        episode_id: str,
        scene_id: str,
        *,
        image_id: str = "",
        role: str = "event",
        event: str = "",
        prompt: str = "",
        frame_seconds: Any = None,
    ) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            self._migrate_keyframes(episode)
            scene = next(
                (item for item in (episode.get("scenes") or []) if str(item.get("id")) == str(scene_id)),
                None,
            )
            if not scene:
                raise KeyError("分镜不存在")
            keyframes = [item for item in (scene.get("keyframes") or []) if isinstance(item, dict)]
            role = self._normalize_keyframe_role(role)
            if role == "first":
                for item in keyframes:
                    if item.get("role") == "first":
                        item["role"] = "event"
            if image_id:
                image = self.library.get_image(str(image_id))
                if not image:
                    raise KeyError("关键帧图片不存在")
            scene_id_text = str(scene.get("id") or "")
            order = len(keyframes)
            item = {
                "keyframeId": self._new_keyframe_id(scene_id_text, order),
                "imageId": str(image_id or ""),
                "sceneId": scene_id_text,
                "role": role,
                "order": order,
                "event": str(event or "").strip()[:400],
                "prompt": str(prompt or "").strip()[:2000],
                "created": now_iso(),
            }
            frame_seconds_value = keyframe_chain.normalize_frame_seconds(frame_seconds, default=None)
            if frame_seconds_value is not None:
                item["frameSeconds"] = frame_seconds_value
            keyframes.append(item)
            scene["keyframes"] = keyframes
            self._sync_scene_keyframe_fields(scene)
            self._save(episode)
            return {"episode": self._public(episode), "keyframe": self._keyframe_view(item, scene)}

    def update_keyframe(self, episode_id: str, keyframe_id: str, data: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            self._migrate_keyframes(episode)
            scene, item = self._find_keyframe(episode, keyframe_id)
            if not item:
                raise KeyError("关键帧不存在")
            if "event" in data:
                item["event"] = str(data.get("event") or "").strip()[:400]
            if "prompt" in data:
                item["prompt"] = str(data.get("prompt") or "").strip()[:2000]
            if "imageId" in data:
                new_image_id = str(data.get("imageId") or "").strip()
                if new_image_id and not self.library.get_image(new_image_id):
                    raise KeyError("关键帧图片不存在")
                item["imageId"] = new_image_id
            if "role" in data:
                role = self._normalize_keyframe_role(data.get("role"))
                if role == "first":
                    for other in scene.get("keyframes") or []:
                        if isinstance(other, dict) and other is not item and other.get("role") == "first":
                            other["role"] = "event"
                item["role"] = role
            if "frameSeconds" in data:
                raw_frame = data.get("frameSeconds")
                if raw_frame is None or str(raw_frame).strip() == "":
                    item.pop("frameSeconds", None)
                else:
                    normalized_frame = keyframe_chain.normalize_frame_seconds(raw_frame, default=None)
                    if normalized_frame is None:
                        raise ValueError("帧距无效：需要 0.2–2.5 秒的数字")
                    item["frameSeconds"] = normalized_frame
            self._sync_scene_keyframe_fields(scene)
            self._save(episode)
            return {"episode": self._public(episode), "keyframe": self._keyframe_view(item, scene)}

    def delete_keyframe(self, episode_id: str, keyframe_id: str) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            self._migrate_keyframes(episode)
            for scene in episode.get("scenes") or []:
                if not isinstance(scene, dict):
                    continue
                keyframes = [item for item in (scene.get("keyframes") or []) if isinstance(item, dict)]
                if not any(str(item.get("keyframeId")) == str(keyframe_id) for item in keyframes):
                    continue
                removed = next(item for item in keyframes if str(item.get("keyframeId")) == str(keyframe_id))
                keyframes = [item for item in keyframes if str(item.get("keyframeId")) != str(keyframe_id)]
                # 删掉首帧后，把剩下的第一个提升为首帧，保证每个镜头都有代表帧
                if removed.get("role") == "first" and keyframes:
                    keyframes[0]["role"] = "first"
                for index, item in enumerate(keyframes):
                    item["order"] = index
                scene["keyframes"] = keyframes
                if not any(item.get("role") == "first" for item in keyframes):
                    scene["keyframeImageId"] = ""
                    scene["firstFrameImageId"] = ""
                    scene.pop("firstFrameKind", None)
                    scene.pop("firstFrameSource", None)
                # 删掉的如果是尾帧，lastFrameImageId 也要跟着清掉，
                # 否则"删除尾帧锁定"看起来没生效，视频还会带着旧尾帧去生成。
                if removed.get("role") == "last" and str(scene.get("lastFrameImageId") or "") == str(
                    removed.get("imageId") or ""
                ):
                    scene["lastFrameImageId"] = ""
                if not any(item.get("role") == "last" for item in keyframes):
                    scene["lastFrameStatus"] = "candidates" if (scene.get("lastFrameCandidates") or []) else "none"
                self._sync_scene_keyframe_fields(scene)
                self._save(episode)
                return {"episode": self._public(episode), "removed": removed.get("keyframeId")}
            raise KeyError("关键帧不存在")

    @staticmethod
    def _frame_candidate_key(role: str) -> str:
        return "lastFrameCandidates" if str(role or "").strip().lower() == "last" else "keyframeCandidates"

    def _unlock_frame(self, scene: dict[str, Any], role: str) -> None:
        """只解除锁定，不动候选列表。"""
        if str(role or "").strip().lower() == "last":
            scene["lastFrameImageId"] = ""
            scene.pop("lastFrameKind", None)
            keyframes = [
                item for item in (scene.get("keyframes") or [])
                if not (isinstance(item, dict) and item.get("role") == "last")
            ]
            scene["keyframes"] = keyframes
            scene["lastFrameStatus"] = "candidates" if (scene.get("lastFrameCandidates") or []) else "none"
            return
        scene["firstFrameImageId"] = ""
        for key in ("firstFrameKind", "firstFrameSource", "firstFrameFromSceneId", "firstFrameFromImageId",
                    "chainFromExitState", "chainFromCamera"):
            scene.pop(key, None)
        keyframes = [
            item for item in (scene.get("keyframes") or [])
            if not (isinstance(item, dict) and item.get("role") == "first")
        ]
        scene["keyframes"] = keyframes
        scene["keyframeImageId"] = ""
        scene["keyframeStatus"] = "candidates" if (scene.get("keyframeCandidates") or []) else "none"

    def delete_frame_candidate(
        self,
        episode_id: str,
        scene_id: str,
        image_id: str,
        role: str = "first",
    ) -> dict[str, Any]:
        """删掉一张首帧/尾帧候选；如果它正锁着，顺手解锁。"""
        role = "last" if str(role or "").strip().lower() == "last" else "first"
        with self.lock:
            episode = self._load(episode_id)
            scene = next(
                (item for item in (episode.get("scenes") or []) if str(item.get("id")) == str(scene_id)),
                None,
            )
            if not scene:
                raise KeyError("分镜不存在")
            key = self._frame_candidate_key(role)
            items = [item for item in (scene.get(key) or []) if isinstance(item, dict)]
            kept = [item for item in items if str(item.get("imageId")) != str(image_id)]
            if len(kept) == len(items):
                raise KeyError("候选不存在")
            scene[key] = kept
            ids = [str(item.get("imageId")) for item in kept if item.get("imageId")]
            locked_id = str(
                (scene.get("lastFrameImageId") if role == "last" else scene.get("firstFrameImageId")) or ""
            )
            if locked_id == str(image_id):
                self._unlock_frame(scene, role)
            if role == "last":
                scene["lastFrameImageIds"] = ids
                if not scene.get("lastFrameImageId"):
                    scene["lastFrameStatus"] = "candidates" if ids else "none"
            else:
                scene["keyframeImageIds"] = ids
                if not scene.get("firstFrameImageId"):
                    scene["keyframeStatus"] = "candidates" if ids else "none"
            scene["updated"] = now_iso()
            self._save(episode)
            return self._public(episode)

    def clear_frame_candidates(
        self,
        episode_id: str,
        scene_id: str,
        role: str = "first",
        lock_only: bool = False,
    ) -> dict[str, Any]:
        """清空一类候选（lock_only=True 时只解锁、保留候选）。"""
        role = "last" if str(role or "").strip().lower() == "last" else "first"
        with self.lock:
            episode = self._load(episode_id)
            scene = next(
                (item for item in (episode.get("scenes") or []) if str(item.get("id")) == str(scene_id)),
                None,
            )
            if not scene:
                raise KeyError("分镜不存在")
            if lock_only:
                self._unlock_frame(scene, role)
            else:
                key = self._frame_candidate_key(role)
                scene[key] = []
                self._unlock_frame(scene, role)
                if role == "last":
                    scene["lastFrameImageIds"] = []
                    scene["lastFrameStatus"] = "none"
                else:
                    scene["keyframeImageIds"] = []
                    scene["keyframeStatus"] = "none"
            scene["updated"] = now_iso()
            self._save(episode)
            return self._public(episode)

    def reorder_keyframes(self, episode_id: str, scene_id: str, keyframe_ids: list[str]) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            self._migrate_keyframes(episode)
            scene = next(
                (item for item in (episode.get("scenes") or []) if str(item.get("id")) == str(scene_id)),
                None,
            )
            if not scene:
                raise KeyError("分镜不存在")
            index_by_id = {str(value): position for position, value in enumerate(keyframe_ids or [])}
            keyframes = [item for item in (scene.get("keyframes") or []) if isinstance(item, dict)]
            keyframes.sort(key=lambda item: index_by_id.get(str(item.get("keyframeId")), 999))
            for position, item in enumerate(keyframes):
                item["order"] = position
            scene["keyframes"] = keyframes
            self._sync_scene_keyframe_fields(scene)
            self._save(episode)
            return {"episode": self._public(episode)}

    def breakdown_beat(self, episode_id: str, beat_index: int, force: bool = False) -> dict[str, Any]:
        # 和 direct_beat 同一套：读盘、拼 prompt 在锁内（毫秒级），模型调用在锁外。
        # 一次拆镜 30–40 秒，占着锁会让整页其它漫剧请求一起排队（看起来就是假死）。
        with self.lock:
            episode = self._load(episode_id)
            beat = self._beat_by_index(episode, beat_index)
            if not beat:
                raise ValueError("节拍不存在")
            existing_ids = [str(value) for value in (beat.get("sceneIds") or [])]
            existing_scenes = [
                scene for scene in (episode.get("scenes") or []) if str(scene.get("id")) in existing_ids
            ]
            if existing_scenes and not force:
                return self._public(episode)
            needs_director = not beat.get("director")

        if needs_director:
            # 补导演计划；它自己会把锁放掉再调模型，所以不能在这个锁里调。
            self.direct_beat(episode_id, beat_index)

        with self.lock:
            episode = self._load(episode_id)
            beat = self._beat_by_index(episode, beat_index)
            if not beat:
                raise ValueError("节拍不存在")
            settings = self.config.load_settings()
            client, text_model, provider = self._text_llm(settings)
            cast = [_cast_brief(member) for member in episode.get("cast", [])]
            context = self._beat_context(episode, beat_index)
            brief = _beat_brief(beat)
            action_plan = beat.get("actionPlan") or action_plan_for_beat(beat)
            director_rules = format_rules(beat, limit=12)
            if action_plan:
                beat["actionPlan"] = action_plan
                if beat.get("director"):
                    beat["director"] = self._ensure_action_coverage(
                        beat["director"], action_plan, beat
                    )
            neighbors = {
                "previous": context["previous"].get("summary") if context["previous"] else None,
                "next": context["following"].get("summary") if context["following"] else None,
                "lastScene": {
                    "actionKey": context["lastScene"].get("actionKey"),
                    "exitState": context["lastScene"].get("exitState"),
                    "prompt": context["lastScene"].get("prompt"),
                }
                if context["lastScene"]
                else None,
            }
            season_context = episode.get("seasonContext") or {}
            tone_block = ""
            if not (isinstance(season_context, dict) and season_context.get("tone")):
                tone_block = tone_layer.season_block(tone_layer.tone_for_episode(episode))
            director_plan_line = self._director_plan_line(episode)
            visual_line = (
                f"{director_plan_line}\n"
                if director_plan_line
                else f"统一视觉风格：{_episode_visual(episode)}\n"
            )
            culture_line = world_culture_layer.lock_line(episode.get("worldCulture"))
            if culture_line:
                culture_line = (
                    f"世界文化锁（画面内的招牌/报头/价牌/告示文字必须遵守）：{culture_line}\n"
                    "readableText 只写拉丁字母、构造文字或图形符号；中文只能进字幕和台词，"
                    "绝不要写成画面内文字。\n"
                )
            used_motifs = action_motifs(episode, exclude_beat=str(beat.get("id") or ""))
            situation_line = situation_layer.prompt_for_beat(episode, beat_index)
            semantic_block = semantic_layer.prompt_block(beat)
            semantic_hint = semantic_layer.breakdown_instruction(beat, beat.get("director"))
            instruction = (
                f"章节标题：{episode.get('title') or '未命名'}\n"
                f"{visual_line}"
                f"{culture_line}"
                f"已知角色（禁止换人、换核心外观）：{json.dumps(cast, ensure_ascii=False)}\n"
                f"当前节拍（不含原文）：{json.dumps(brief, ensure_ascii=False)}\n"
                f"{situation_line + chr(10) if situation_line else ''}"
                f"{semantic_block + chr(10) if semantic_block else ''}"
                f"{semantic_hint + chr(10) if semantic_hint else ''}"
                f"场景一致性（所有镜头必须保持）：{brief['setting'] or '按节拍 summary 推导'}\n"
                f"{shot_budget_line(*_prompt_budget(beat))}\n"
                f"导演计划（必须遵守）：{json.dumps(beat.get('director') or {}, ensure_ascii=False)}\n"
                "镜头契约（可选）：每镜可写 contract 字段锁定 cameraAngle / focalLengthMm / cameraMove / "
                "axis.screenDirection / lighting.timeOfDay / lighting.sources / lighting.direction / "
                "location.anchors / cast[name,wardrobe,screenSide,facing] / props[name,state,holder] / "
                "action{entry,exit,main} / dialogue[speaker,delivery,emotion]；程序会自动从 shotSize/camera/"
                "action/entryState/exitState 推导其余字段，只在需要额外锁定站位、服装、道具归属、时段光线或轴线时写 contract，"
                "且不能与已有字段矛盾。\n"
                f"前后节拍与上一镜：{json.dumps(neighbors, ensure_ascii=False)}\n"
                f"已使用动作：{json.dumps(context['usedActions'], ensure_ascii=False)}\n"
                f"已用过的手部母题（本镜不要再用，通用小动作全章最多一次）：{('、'.join(used_motifs) if used_motifs else '无')}\n"
                f"{tone_block}\n"
                f"{_season_prompt_block(episode.get('seasonContext'))}\n"
                f"{_mode_instruction(beat)}\n"
                f"{_narration_block(beat)}\n"
                f"导演知识库（必须遵守）：\n{director_rules}\n"
                f"{format_action_plan(action_plan)}\n\n"
                "从 intent / summary / dialogue / setting 和导演 coverage 设计可见动作；"
                "不要依赖原文，不要把 summary 逐句翻译成画面。按导演 coverage 的 function/actionKey 逐镜输出，只输出 JSON。"
            )
            used_actions = context["usedActions"]

        try:
            raw = client.chat_json(
                [
                    {"role": "system", "content": BREAKDOWN_SYSTEM_PROMPT},
                    {"role": "user", "content": instruction},
                ],
                model=text_model,
                temperature=0.2,
                max_tokens=16000,
            )
            shots = raw.get("shots") if isinstance(raw.get("shots"), list) else []
            if shots:
                shots = self._critique_shots(client, text_model, episode, beat, shots, used_actions)
        except Exception as exc:
            self._mark_beat_failed(episode_id, beat_index, str(exc))
            raise
        if not shots:
            self._mark_beat_failed(episode_id, beat_index, "文本模型没有返回可用镜头")
            raise ValueError("文本模型没有返回可用镜头")

        with self.lock:
            episode = self._load(episode_id)
            beat = self._beat_by_index(episode, beat_index)
            if not beat:
                raise ValueError("节拍不存在")
            beats = episode.get("beats") if isinstance(episode.get("beats"), list) else []
            insert_at = None
            if force:
                original_scenes = episode.get("scenes") if isinstance(episode.get("scenes"), list) else []
                touched_ids = {str(value) for value in (beat.get("sceneIds") or [])}
                touched = [scene for scene in original_scenes if str(scene.get("id")) in touched_ids]
                if touched:
                    insert_at = min(
                        (
                            position
                            for position, scene in enumerate(original_scenes)
                            if str(scene.get("id")) in touched_ids
                        ),
                        default=0,
                    )
                    takes = episode.get("takes", [])
                    for old_scene in touched:
                        old_scene["trashed"] = True
                        old_scene["primaryTakeId"] = None
                        old_scene["videoFile"] = None
                        old_scene["takeIds"] = []
                        old_scene["status"] = "draft"
                        for take in takes:
                            if take.get("sceneId") == old_scene.get("id") and take.get("status") == "active":
                                take["status"] = "trash"
                                take["trashedFromSceneId"] = old_scene.get("id")
                                take["trashedAt"] = now_iso()
                                take["sceneId"] = None
                    beat["sceneIds"] = []
                    episode["finalVideoFile"] = None
                    episode["finalDuration"] = 0
            scenes = episode.get("scenes") if isinstance(episode.get("scenes"), list) else []
            used_ids = {str(scene.get("id")) for scene in scenes}
            next_number = 1
            while f"s{next_number}" in used_ids:
                next_number += 1
            known_names = {str(member.get("name")) for member in episode.get("cast", [])}
            beat_start = int(beat.get("sentenceStart") or 0)
            beat_end = int(beat.get("sentenceEnd") or 0)
            fallback_cast = list(beat.get("characters") or [])
            created_ids: list[str] = []
            created_seconds = 0
            created_at = now_iso()
            uncast_lines: list[str] = []
            # Split the beat's time budget across its shots.  Without this the
            # shot designer treats every shot as an independent 5s request and a
            # 10s beat can come back as 20s (or a 15s beat as 5s).
            usable_shots = [
                item for item in shots[:8]
                if isinstance(item, dict) and str(item.get("prompt") or "").strip()
            ]
            for item in usable_shots:
                covers = semantic_layer.normalize_covers(
                    item.get("covers") if item.get("covers") is not None else item.get("semanticBeats"),
                    beat,
                )
                if covers:
                    item["covers"] = covers
                    seconds = semantic_layer.coverage_seconds(beat, covers)
                    if seconds > 0:
                        item["semanticSeconds"] = seconds
                else:
                    item.pop("covers", None)
                    item.pop("semanticSeconds", None)
            # 时长由台词决定：每镜下限 = 这一镜要说的台词按语速念完的时间，
            # 加起来超出节拍预算就加长这一拍（不压语速、不改台词）。
            budget_seconds, speech_total = effective_beat_budget(beat)
            shot_budget = budget_seconds or sum(
                _clamp_scene_duration(item.get("duration"), default=5) for item in usable_shots
            )
            # 4 秒是单镜下限：模型多给的镜头会让这一拍凭 4×N 把预算撑长，
            # 所以这里硬收口，并记一条 warning 说明砍了几个（不静默丢）。
            shot_cap = shot_cap_for_budget(shot_budget) if shot_budget else len(usable_shots)
            if len(usable_shots) > shot_cap:
                _warn_once(
                    episode,
                    f"{beat.get('title') or beat.get('id')}：拆镜给了",
                    f"{beat.get('title') or beat.get('id')}：拆镜给了 {len(usable_shots)} 镜，"
                    f"{shot_budget} 秒最多 {shot_cap} 镜，已截断多余的镜头",
                )
                usable_shots = usable_shots[:shot_cap]
            shot_durations, allocated_seconds = allocate_shot_durations(usable_shots, shot_budget)
            planned_target = int(beat.get("targetDuration") or 0)
            if allocated_seconds != planned_target:
                beat["durationPlanned"] = planned_target
                beat["targetDuration"] = allocated_seconds
                beat["speechSeconds"] = speech_total or round(
                    sum(speech_layer.shot_seconds(item) for item in usable_shots), 2
                )
                beat["durationSource"] = (
                    "speech"
                    if speech_total and allocated_seconds > planned_target
                    else "minimum"
                )
                if speech_total and allocated_seconds > planned_target:
                    _warn_once(
                        episode,
                        f"{beat.get('title') or beat.get('id')}：台词按语速要",
                        f"{beat.get('title') or beat.get('id')}：台词按语速要 {beat['speechSeconds']}s，"
                        f"原预算 {planned_target}s 装不下，这一拍已加到 {allocated_seconds}s"
                        "（要压回原时长只能删/砍台词，程序不会替你把台词念快）。",
                    )
            for item, seconds in zip(usable_shots, shot_durations):
                item["duration"] = seconds
            for item in usable_shots:
                prompt = str(item.get("prompt") or "").strip()
                characters = self._resolve_cast_names(
                    episode.get("cast"), item.get("characters"), beat_start, beat_end
                )
                if not characters:
                    characters = [name for name in fallback_cast if name in known_names]
                shot_duration = _clamp_scene_duration(item.get("duration"), default=5)
                timing_info = timing_layer.shot_floor(item)
                dialogue: list[dict[str, str]] = []
                for line_item in item.get("dialogue") or []:
                    if not isinstance(line_item, dict):
                        continue
                    speaker = str(line_item.get("speaker") or "").strip()
                    line_text = str(line_item.get("line") or "").strip()
                    if not speaker or not line_text:
                        continue
                    # A shot description accidentally written as dialogue must
                    # never be spoken and subtitled.
                    if re.match(
                        r"^\s*(空镜|远景|全景|中景|近景|特写|大特写|建立镜头|气氛镜头|画面|镜头)[：:]",
                        line_text,
                    ):
                        continue
                    resolved_speaker = self._resolve_cast_names(
                        episode.get("cast"), speaker, beat_start, beat_end
                    )
                    if not resolved_speaker:
                        # 不在 cast 里的说话人（围观者、画外人声、群像）不能静默丢掉：
                        # 台词丢了观众就听不到这一拍的信息。留成画外音，字幕照出，
                        # 不进 characters（不给它生成定妆图）。
                        uncast_lines.append(f"{speaker}：{line_text[:40]}")
                        dialogue.append(
                            {
                                "speaker": speaker[:20],
                                "line": line_text[:220],
                                "delivery": str(line_item.get("delivery") or "").strip()[:80],
                                "uncast": True,
                            }
                        )
                        continue
                    speaker = resolved_speaker[0]
                    dialogue.append(
                        {
                            "speaker": speaker,
                            "line": line_text[:220],
                            "delivery": str(line_item.get("delivery") or "").strip()[:80],
                        }
                    )
                line_type = str(item.get("lineType") or "").strip().lower()
                if line_type not in {"visual", "dialogue", "voiceover"}:
                    line_type = "dialogue" if dialogue else "visual"
                scene_id = f"s{next_number}"
                next_number += 1
                while scene_id in used_ids:
                    scene_id = f"s{next_number}"
                    next_number += 1
                asset_refs = self._scene_asset_refs(episode, beat, characters)
                scene = {
                    "id": scene_id,
                    "index": len(scenes) + 1,
                    "beatId": beat.get("id"),
                    "beatIndex": beat.get("index"),
                    "serial": self._new_numeric_id(episode),
                    "assetRefs": asset_refs,
                    "sceneAssetId": asset_refs["scene"].get("id", ""),
                    "propAssetIds": [item.get("id") for item in asset_refs.get("props", []) if item.get("id")],
                    "castRefs": asset_refs.get("cast", []),
                    "styleId": asset_refs["style"].get("id", ""),
                    "lutId": asset_refs.get("lut", {}).get("id", ""),
                    "setting": str(beat.get("setting") or "").strip()[:300],
                    "title": str(item.get("title") or f"镜头 {len(scenes) + 1}").strip()[:40],
                    "characters": characters,
                    "lineType": line_type,
                    "prompt": prompt[:2400],
                    "dialogue": dialogue,
                    "performance": str(item.get("performance") or "").strip()[:600],
                    "subtext": str(item.get("subtext") or "").strip()[:400],
                    "visualDetail": str(item.get("visualDetail") or "").strip()[:600],
                    "videoPrompt": "",
                    "script": "",
                    "sourcePrompt": "",
                    "function": str(item.get("function") or "").strip()[:40],
                    "actionKey": str(item.get("actionKey") or "").strip()[:60],
                    "readableText": [
                        str(value).strip()[:80]
                        for value in (item.get("readableText") or [])
                        if str(value).strip()
                    ][:2],
                    "entryState": str(item.get("entryState") or "").strip()[:300],
                    "exitState": str(item.get("exitState") or "").strip()[:300],
                    "sound": str(item.get("sound") or "").strip()[:240],
                    "transition": str(item.get("transition") or "").strip()[:240],
                    "shotSize": str(item.get("shotSize") or "").strip()[:40],
                    "staging": item.get("staging") if isinstance(item.get("staging"), dict) else {},
                    "camera": str(item.get("camera") or "").strip()[:200],
                    "action": str(item.get("action") or "").strip()[:400],
                    "duration": shot_duration,
                    # 这一镜为什么是这么多秒：台词/运镜/动作/特写各占多少
                    "timing": timing_info,
                    "durationReason": timing_layer.describe(timing_info),
                    "needsLastFrame": bool(timing_info.get("needsLastFrame")),
                    **semantic_layer.scene_fields(beat, item.get("covers")),
                    "bearer": semantic_layer.normalize_bearer(item.get("bearer")),
                    "selected": True,
                    "status": "draft",
                    "providerTaskId": None,
                    "providerStatus": "",
                    "promptSent": "",
                    "referenceImageIds": [],
                    "videoFile": None,
                    "takeIds": [],
                    "primaryTakeId": None,
                    "trashed": False,
                    "error": "",
                    "created": created_at,
                }
                scene["contract"] = shot_contract_layer.build_contract(scene, episode, shot=item)
                contract_check = shot_contract_layer.preflight_scene(scene, episode)
                if contract_check["issues"]:
                    scene["contractIssues"] = [
                        {
                            "level": issue["level"],
                            "code": issue["code"],
                            "message": issue["message"],
                        }
                        for issue in contract_check["issues"]
                    ]
                scenes.append(scene)
                created_ids.append(scene_id)
                created_seconds += shot_duration
            if created_ids:
                beat["actualSeconds"] = created_seconds
                beat["budgetDrift"] = created_seconds - shot_budget
                beat["budgetClamped"] = created_seconds != shot_budget
                if uncast_lines:
                    beat["uncastLines"] = uncast_lines[:8]
                    _warn_once(
                        episode,
                        f"{beat.get('title') or beat.get('id')}：说话人不在 cast 里",
                        f"{beat.get('title') or beat.get('id')}：{len(uncast_lines)} 句说话人不在 cast 里"
                        "（群像/画外）。台词照念、字幕照出，但不生成定妆图；"
                        "要给他们定妆就先把群像登记成 cast——" + " / ".join(uncast_lines[:3]),
                    )
                # 台词落镜检查：节拍里的每一句都必须出现在某个镜头里，丢了要报出来。
                spoken = [
                    (str(line.get("speaker") or ""), str(line.get("line") or ""))
                    for line in (beat.get("dialogue") or [])
                    if isinstance(line, dict) and str(line.get("speaker") or "").strip()
                ]
                landed = [line for scene in scenes if str(scene.get("beatId")) == str(beat.get("id"))
                          for line in (scene.get("dialogue") or [])]
                missing = [
                    f"{speaker}：{line[:30]}"
                    for speaker, line in spoken
                    if not any(line and (line in str(item.get("line") or "")
                                         or str(item.get("line") or "") in line)
                               for item in landed)
                ]
                motif_counts = {}
                for scene in scenes:
                    if str(scene.get("beatId")) != str(beat.get("id")):
                        continue
                    body = " ".join(str(scene.get(key) or "") for key in ("action", "performance"))
                    for motif in ACTION_MOTIFS:
                        if motif in body:
                            motif_counts[motif] = motif_counts.get(motif, 0) + 1
                repeated = [name for name, count in motif_counts.items() if count >= 2]
                if repeated:
                    _warn_once(
                        episode,
                        f"{beat.get('title') or beat.get('id')}：动作母题重复",
                        f"{beat.get('title') or beat.get('id')}：这一拍里「{'、'.join(repeated)}」用了不止一次，"
                        "同一种小动作全章最多一次；把多余的那次改成这一场特有的动作，或者让人物不动。",
                    )
                if missing:
                    beat["missingLines"] = missing[:8]
                    _warn_once(
                        episode,
                        f"{beat.get('title') or beat.get('id')}：有 {len(missing)} 句台词没落进",
                        f"{beat.get('title') or beat.get('id')}：有 {len(missing)} 句台词没落进任何镜头："
                        + " / ".join(missing[:3]),
                    )
            if not created_ids:
                beat["status"] = "failed"
                beat["error"] = "镜头缺少可用的视觉提示词"
                self._save(episode)
                raise ValueError("镜头缺少可用的视觉提示词")
            auto_chain = bool(self.config.load_settings().get("continuityAutoChain", False))
            is_chain = (
                str(beat.get("productionMode") or "") == "oner"
                or "continuity_chain" in (beat.get("modeTags") or [])
                # 同拍多镜自动连续拍：上一镜末帧接下一镜首帧；换拍自然重起新链。
                or (auto_chain and len(created_ids) > 1)
            )
            if is_chain and created_ids:
                chain_id = f"chain-{beat.get('id')}"
                beat["chainId"] = chain_id
                for chain_index, scene_id in enumerate(created_ids, start=1):
                    chained = next((item for item in scenes if item.get("id") == scene_id), None)
                    if not chained:
                        continue
                    chained["chainId"] = chain_id
                    chained["chainIndex"] = chain_index
                    chained["chainTotal"] = len(created_ids)
                    if chain_index > 1:
                        previous = next(
                            (item for item in scenes if item.get("id") == created_ids[chain_index - 2]),
                            None,
                        )
                        chained["continuityFromSceneId"] = created_ids[chain_index - 2]
                        chained["chainFromExitState"] = (previous or {}).get("exitState", "")
                        chained["chainFromCamera"] = (previous or {}).get("camera", "")
                        chained["firstFrameImageId"] = None
            if insert_at is not None:
                created = [scene for scene in scenes if scene.get("id") in created_ids]
                rest = [scene for scene in scenes if scene.get("id") not in created_ids]
                rest[insert_at:insert_at] = created
                scenes = rest
            for position, scene in enumerate(scenes, start=1):
                scene["index"] = position
            episode["scenes"] = scenes
            # force 重拆：这一拍的旧镜头要从流水线撤下（进回收站），否则新旧同时挂在
            # 页面上，看起来就像"重拆没生效"，而且越拆越多。
            old_ids = {
                str(value) for value in (beat.get("sceneIds") or [])
            } - set(created_ids)
            if old_ids:
                for old_scene in scenes:
                    if isinstance(old_scene, dict) and str(old_scene.get("id")) in old_ids:
                        old_scene["trashed"] = True
                        old_scene["primaryTakeId"] = None
                        old_scene["videoFile"] = None
                for take in episode.get("takes") or []:
                    if not isinstance(take, dict):
                        continue
                    if str(take.get("sceneId") or "") in old_ids:
                        if str(take.get("status") or "") == "active":
                            take["status"] = "trash"
                            take["trashedFromSceneId"] = take.get("sceneId")
                            take["sceneId"] = None
            beat["status"] = "expanded"
            beat["sceneIds"] = created_ids
            beat["error"] = ""
            if beats and all(item.get("sceneIds") for item in beats):
                episode["status"] = "storyboard"
            else:
                episode["status"] = "plan"
            # 成片实际时长（按语速定出来的镜头时长之和），和 targetSeconds 分开记：
            # 「按台词算出来要多久」和「原本想做多长」是两件事。
            episode["measuredSeconds"] = sum(
                int(scene.get("duration") or 0)
                for scene in scenes
                if isinstance(scene, dict) and not scene.get("trashed")
            )
            episode["measuredSpeechSeconds"] = round(
                sum(float(item.get("speechSeconds") or 0) for item in beats), 2
            )
            target_seconds = int(episode.get("targetSeconds") or 0)
            if target_seconds and episode["measuredSeconds"] > target_seconds * 1.05:
                _warn_once(
                    episode,
                    f"按语速成片 {episode['measuredSeconds']}s",
                    f"按语速，这 {len(beats)} 拍成片 {episode['measuredSeconds']}s，超过目标 "
                    f"{target_seconds}s（台词本身 {episode['measuredSpeechSeconds']}s）。"
                    "程序不会为了凑目标把台词念快：要缩短只能删/合并台词，或减少事件节拍。",
                )
            episode["breakdownProvider"] = provider
            episode["breakdownModel"] = text_model
            episode["updated"] = now_iso()
            self._auto_link_cast(episode)
            self._normalize_scene_cast(episode)
            episode["continuityLedger"] = shot_contract_layer.ledger_payload(episode)
            self._save(episode)
            new_scene_ids = list(created_ids)
            has_dialogue = any(
                (scene.get("dialogue") or [])
                for scene in scenes
                if str(scene.get("id")) in set(created_ids)
            )
        # 锁外：让文本模型给新镜头的台词断句配速（一次小调用；失败不影响拆镜）
        if self._auto_pacing_enabled() and has_dialogue:
            try:
                self.plan_line_pacing(episode_id, new_scene_ids)
            except Exception as exc:
                LOGGER.warning("分句配速失败（保留整句倍率）：%s", exc)
        with self.lock:
            return self._public(self._load(episode_id))

    @staticmethod
    def _scriptify_batches(
        episode: dict[str, Any], scenes: list[dict[str, Any]]
    ) -> list[list[dict[str, Any]]]:
        """按所属节拍把镜头分批：一批就是一个节拍的那 2–3 个镜头。

        一次把整集三十多个镜头塞进一次调用，输出长、解析脆、失败全丢；
        按拍拆开后单批输出小得多，坏一批只重跑那一批。
        """
        order = {
            str(beat.get("id")): position
            for position, beat in enumerate(episode.get("beats") or [])
            if isinstance(beat, dict)
        }
        buckets: dict[str, list[dict[str, Any]]] = {}
        for scene in scenes:
            buckets.setdefault(str(scene.get("beatId") or ""), []).append(scene)
        keys = sorted(buckets, key=lambda key: (order.get(key, len(order)), key))
        return [buckets[key] for key in keys]

    def scriptify(self, episode_id: str, scene_ids: list[str] | None = None) -> dict[str, Any]:
        """剧本化：按节拍分批调用，一批只喂该拍的那几个镜头。

        每批写完立刻落盘：中途某批失败不会丢掉前面已经生成好的场次，
        再点一次只会重算这些场次（幂等覆盖）。
        """
        with self.lock:
            episode = self._load(episode_id)
            selected = set(scene_ids or [])
            scenes = [
                scene for scene in episode.get("scenes", [])
                if not selected or scene.get("id") in selected
            ]
            if not scenes:
                raise ValueError("没有可剧本化的分镜")
            settings = self.config.load_settings()
            client, text_model, provider = self._text_llm(settings)
            cast = [_cast_brief(member) for member in episode.get("cast", [])]
            beats_by_id = {
                str(beat.get("id")): beat
                for beat in (episode.get("beats") or [])
                if isinstance(beat, dict)
            }
            batches = self._scriptify_batches(episode, scenes)
            situation_entries = situation_layer.entries_of(episode)
            header = (
                f"章节标题：{episode.get('title') or '未命名'}\n"
                f"统一视觉风格：{_episode_visual(episode)}\n"
                f"角色核心（禁止换人/换核心外观）：{json.dumps(cast, ensure_ascii=False)}\n"
            )

        updated_total = 0
        failures: list[str] = []
        previous_scene: dict[str, Any] | None = None
        for position, batch in enumerate(batches, start=1):
            beat = beats_by_id.get(str(batch[0].get("beatId") or "")) or {}
            brief = _beat_brief(beat) if beat else {}
            scene_payload = [
                {
                    "id": scene.get("id"),
                    "title": scene.get("title"),
                    "characters": scene.get("characters", []),
                    "dialogue": scene.get("dialogue") or [],
                    "duration": scene.get("duration", 5),
                    "currentPrompt": scene.get("videoPrompt") or scene.get("prompt") or "",
                    "existingScript": scene.get("script") or "",
                    "beatSummary": brief.get("summary") or "",
                    "beatIntent": brief.get("intent") or "",
                    "beatDialogue": brief.get("dialogue") or [],
                    "setting": brief.get("setting") or "",
                    "contract": shot_contract_layer.prompt_block(
                        shot_contract_layer.contract_of(scene, episode)
                    ),
                }
                for scene in batch
            ]
            narration_block = _narration_block(beat)
            situation_line = situation_layer.prompt_block(
                situation_layer.entry_for_beat(situation_entries, int(beat.get("index") or 0))
            )
            instruction = (
                header
                + f"本批是第 {position}/{len(batches)} 批，只包含节拍「{beat.get('title') or '未标注'}」"
                f"的 {len(batch)} 个镜头。\n"
                + "上一镜（只用来延续空间、服装和光线，不是本批内容）："
                + (json.dumps(previous_scene, ensure_ascii=False) if previous_scene else "无")
                + "\n"
                + f"分镜（含所属节拍的 summary / intent / dialogue / setting，不含原文）：{json.dumps(scene_payload, ensure_ascii=False, indent=2)}\n\n"
                + (f"{situation_line}\n" if situation_line else "")
                + (f"{narration_block}\n" if narration_block else "")
                + "只输出本批这几个 SCENE ID 的结果，按 SCENE ID 逐场输出剧本和 videoPrompt。"
                "videoPrompt 要表达节拍 intent，不要把 summary 逐句翻译成画面；台词只能来自输入 dialogue。\n"
                "每个镜头的 contract 是硬约束：景别/机位/运镜、轴线方向、角色站位与服装、道具归属、时段光线、动作起止必须遵守，不要在 videoPrompt 里改掉。只输出 JSON。\n"
                "叙述规则（硬约束）：\n"
                "1. 剧本里不许出现【旁白】/画外音/OS 段落；没有输入台词就只写【动作】【表演】【镜头】。\n"
                "2. 画面内文字（招牌/报纸/告示/票根）每场最多 1 条、每条 ≤12 字，写进【镜头】或【动作】，不要写成台词。\n"
                "3. 不要用「气氛紧张」「内心复杂」这类评价代替可见动作；心理活动一律转成停顿、呼吸、手部动作、眼神。\n"
                "4. 拍不出来的背景信息，宁可留到下一镜用画面交代，也不要写进旁白。\n"
                "5. 只有「叙述分诊」里点名允许的旁白，才能写进场次的 narration 字段（≤40 字）；没有分诊就不要给 narration。\n"
                "6. narration 是后期配音/字幕，不是画面：不要把它写进 videoPrompt 或【镜头】。"
            )
            try:
                raw = client.chat_json(
                    [
                        {"role": "system", "content": SCRIPT_SYSTEM_PROMPT},
                        {"role": "user", "content": instruction},
                    ],
                    model=text_model,
                    temperature=0.35,
                    max_tokens=16000,
                )
            except Exception as exc:  # 单批失败不拖垮整集
                failures.append(f"B{position:02d}「{beat.get('title') or '未标注'}」{str(exc)[:160]}")
                LOGGER.warning("剧本化第 %d/%d 批失败：%s", position, len(batches), exc)
                continue
            items = raw.get("scenes") if isinstance(raw.get("scenes"), list) else []
            with self.lock:
                episode = self._load(episode_id)
                by_id = {
                    str(scene.get("id")): scene
                    for scene in episode.get("scenes", [])
                    if isinstance(scene, dict)
                }
                now = now_iso()
                updated = 0
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    scene = by_id.get(str(item.get("id") or ""))
                    if not scene:
                        continue
                    script = str(item.get("script") or "").strip()
                    video_prompt = str(item.get("videoPrompt") or "").strip()
                    if not script or not video_prompt:
                        continue
                    if not scene.get("sourcePrompt"):
                        scene["sourcePrompt"] = scene.get("prompt") or ""
                    scene["script"] = script[:6000]
                    scene["videoPrompt"] = video_prompt[:2000]
                    scene["performance"] = str(item.get("performance") or scene.get("performance") or "").strip()[:600]
                    scene["subtext"] = str(item.get("subtext") or scene.get("subtext") or "").strip()[:400]
                    narration_text = str(item.get("narration") or "").strip()[:80]
                    if narration_text:
                        scene["narration"] = narration_text
                    else:
                        scene.pop("narration", None)
                    scene["scriptProvider"] = provider
                    scene["scriptModel"] = text_model
                    scene["scriptUpdated"] = now
                    updated += 1
                if updated:
                    episode["scriptifiedAt"] = now
                    self._save(episode)
                    updated_total += updated
                tail = by_id.get(str(batch[-1].get("id"))) or batch[-1]
                previous_scene = {
                    "title": tail.get("title"),
                    "videoPrompt": str(tail.get("videoPrompt") or tail.get("prompt") or "")[:300],
                }

        if not updated_total:
            detail = failures[0] if failures else "文本模型没有返回可用的剧本与视频提示词"
            raise ValueError(f"{detail}，请重试")
        if failures:
            LOGGER.warning(
                "剧本化完成 %d 场，但 %d 批失败：%s",
                updated_total,
                len(failures),
                "；".join(failures)[:600],
            )
        with self.lock:
            episode = self._load(episode_id)
            public = self._public(episode)
        report = self._scriptify_report(public, [str(scene.get("id") or "") for scene in scenes])
        if report["narrationHits"]:
            LOGGER.warning(
                "剧本化产出里仍有 %d 处旁白段，建议改成画面或画面文字", report["narrationHits"]
            )
        public["scriptifyReport"] = report
        return public

    @staticmethod
    def _scriptify_report(episode: dict[str, Any], wanted: list[str]) -> dict[str, Any]:
        """剧本化的体检数字：多少场没台词、有没有旁白段落。给前端提示和日志用。"""
        wanted_ids = {str(item) for item in wanted if item}
        scenes = [
            scene
            for scene in (episode.get("scenes") or [])
            if isinstance(scene, dict) and (not wanted_ids or str(scene.get("id")) in wanted_ids)
        ]
        scripted = [scene for scene in scenes if str(scene.get("script") or "").strip()]
        no_dialogue = [scene for scene in scripted if not (scene.get("dialogue") or [])]
        narration_lines = [scene for scene in scripted if str(scene.get("narration") or "").strip()]
        narration_hits = sum(
            len(re.findall(r"【\s*(?:旁白|画外音|OS)\s*】", str(scene.get("script") or ""), flags=re.IGNORECASE))
            for scene in scripted
        )
        return {
            "total": len(scenes),
            "scripted": len(scripted),
            "noDialogue": len(no_dialogue),
            "noDialogueRatio": round(len(no_dialogue) / len(scripted), 3) if scripted else 0,
            "narrationHits": narration_hits,
            "narrationLines": len(narration_lines),
        }

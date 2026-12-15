"""短视频流水线：选题 → 分镜脚本 → 首帧 → 短片 → 发布包。

和漫剧流水线共用同一套生成通道（Seedream 出图、Seedance 出视频、ffmpeg
合成），但**不锁角色身份**：短视频的每一镜可以有自己的脸、场景和风格，
所以流程更短，也没有角色 Bible / 导演 coverage / 连续性门禁。

数据落在 ``vault/shorts/<项目 id>/`` 与同名 JSON 上；图片和视频仍然进
影像库（``vault/images`` / ``vault/videos``），方便复用与追溯。
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any

from . import shorts_check
from .config import Config
from .cost import CostService
from .errors import ProviderError
from .looks import look_text
from .providers import ArkClient, DeepSeekClient, ImageGenerationService, VideoTaskService, build_text_provider
from .speech import line_seconds
from .store import Library
from .styles import (
    normalize_style_key,
    resolve_style,
    style_character,
    style_negative,
    style_visual_line,
)
from .utils import (
    atomic_write_json,
    clip_text,
    ensure_inside,
    now_iso,
    parse_bool,
    read_json,
    safe_slug,
    split_list,
)

PROJECT_ID_RE = re.compile(r"^sv\d{4,}$")
SHOT_ID_RE = re.compile(r"^s\d{2,}$")
CAST_ID_RE = re.compile(r"^c\d{2,}$")

RATIOS: dict[str, dict[str, Any]] = {
    "9:16": {
        "label": "竖屏 9:16",
        "width": 720,
        "height": 1280,
        "imageSize": "1440x2560",
        "coverSize": (1080, 1920),
        "prompt": "竖屏 9:16 构图，主体居中偏上，画面上下留出安全边距",
    },
    "16:9": {
        "label": "横屏 16:9",
        "width": 1280,
        "height": 720,
        "imageSize": "2560x1440",
        "coverSize": (1920, 1080),
        "prompt": "横屏 16:9 构图，主体落在三分线附近，画面左右留呼吸空间",
    },
}

KINDS: dict[str, dict[str, str]] = {
    "drama": {
        "label": "剧情短片",
        "guide": "按时间顺序讲一个完整的小故事：人物、目标、阻碍、结果；有起承转合但不强制反转，结尾可以落在情绪或关系变化上。可以有 0–2 句对白。",
    },
    "story": {
        "label": "剧情反转",
        "guide": "用一个具体冲突开场，中段升级，结尾反转或留钩子；可以有 1-2 句对白。",
    },
    "talk": {
        "label": "口播观点",
        "guide": "第一句就给结论或反常识判断，后面用 2-3 个具体例子支撑；画面是说话人/相关意象。",
    },
    "knowledge": {
        "label": "知识科普",
        "guide": "先抛问题，再给一个可记住的比喻或步骤；信息准确、不要编数据。",
    },
    "vibe": {
        "label": "氛围情绪",
        "guide": "弱剧情、强画面和声音；用连续的意象和一句短文案带情绪，不解释太多。",
    },
    "product": {
        "label": "种草展示",
        "guide": "先给使用场景和痛点，再展示细节与效果；不写夸大功效和绝对化用语。",
    },
}

PLATFORM_LABELS = {"bilibili": "B 站", "douyin": "抖音"}

SYSTEM_PROMPT = """你是一个短视频编导，负责把选题拆成可以直接出图、出视频的分镜脚本。

只输出一个 JSON 对象，不要 Markdown 代码块，不要解释，不要写 JSON 以外的任何字符。

硬性要求：
1. 第一镜必须在 3 秒内给出钩子；最后一镜要留回味、反转或互动引导。
2. 每镜时长 4–12 秒（视频模型单镜下限 4 秒、上限 12 秒）。duration 必须按 narration 的语速算：中文约 4.9 字/秒，再加标点停顿；旁白念不完就把这一镜加长，不要硬塞。所有镜头 duration 之和尽量等于 targetSeconds（±10%）；镜头数不够就加镜，不要靠拖慢单镜凑时长。纯环境镜给 4–6 秒，不要单独占一镜。
3. narration 是旁白/台词，口语、短句，念出来自然；没有旁白就留空。
4. onScreenText 是画面上的大字（不超过 14 个字），没有就留空；不要和旁白重复。
5. imagePrompt 只写「这一帧里看得见的东西」：主体、动作、环境、光线、景别、构图。不写画风词（系统会统一追加画风），不写镜头运动，不写心理活动，不写文字/水印。
6. videoPrompt 写「从这一帧开始怎么动」：人物动作、镜头运动、节奏、环境变化；不要换场景、不要切镜、不要新增人物。
7. shot 的 imagePrompt 和 videoPrompt 必须能独立成立；不要互相引用「同上」。
8. 不要出现真实名人、真实品牌、可识别的地标；不要写平台审核敏感内容。
9. hashtags 给 3-6 个，不带 # 也可以，系统会补。
10. caption 是发布文案，120 字以内，口语，不要标题党式惊叹号堆叠。
11. 首镜的 narration 或 onScreenText 必须在开头就给出 hook；最后一镜不能空着收尾。

JSON 结构：
{
  "title": "30 字以内的短片标题",
  "hook": "第一镜的钩子，一句话",
  "caption": "发布文案，120 字以内",
  "hashtags": ["短视频", "AI短片"],
  "shots": [
    {
      "narration": "这一镜的旁白或台词，可空",
      "onScreenText": "画面大字，可空",
      "imagePrompt": "首帧画面提示词，具体可拍",
      "videoPrompt": "这一镜的运动与动作提示词",
      "duration": 5
    }
  ]
}
"""


def _iso_now() -> str:
    return now_iso()


def _clamp_int(value: Any, default: int, low: int, high: int) -> int:
    try:
        number = int(round(float(value)))
    except (TypeError, ValueError):
        number = default
    return max(low, min(high, number))


def _clean_text(value: Any, limit: int) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:limit]


def _normalize_hashtags(value: Any) -> list[str]:
    tags: list[str] = []
    for item in split_list(value):
        tag = re.sub(r"^#+", "", item).strip()
        tag = re.sub(r"\s+", "", tag)
        if not tag:
            continue
        tag = tag[:24]
        if tag not in tags:
            tags.append(tag)
    return tags[:10]


def _default_title(topic: str) -> str:
    clean = _clean_text(topic, 60)
    if not clean:
        return "未命名短片"
    return clean if len(clean) <= 28 else clean[:27].rstrip() + "…"


class ShortVideoService:
    """Create and run lightweight short-video projects."""

    def __init__(
        self,
        config: Config,
        library: Library,
        image_service: ImageGenerationService | None = None,
        video_service: VideoTaskService | None = None,
        auditor: Any | None = None,
    ) -> None:
        self.config = config
        self.library = library
        self.images = image_service or ImageGenerationService(library, config)
        self.videos = video_service or VideoTaskService(library, config)
        self._auditor = auditor
        self.costs = CostService(config)
        self.lock = threading.RLock()
        self.config.shorts_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # files / storage
    # ------------------------------------------------------------------
    def _files(self) -> list[Path]:
        return sorted(self.config.shorts_dir.glob("sv*.json"))

    def _path(self, project_id: str) -> Path:
        if not PROJECT_ID_RE.match(str(project_id or "")):
            raise KeyError("短视频项目不存在")
        return self.config.shorts_dir / f"{project_id}.json"

    def _media_dir(self, project_id: str) -> Path:
        directory = self.config.shorts_dir / project_id
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def _next_id(self) -> str:
        highest = 0
        for path in self._files():
            match = re.match(r"sv(\d+)", path.stem)
            if match:
                highest = max(highest, int(match.group(1)))
        return f"sv{highest + 1:04d}"

    def _load(self, project_id: str) -> dict[str, Any]:
        path = self._path(project_id)
        raw = read_json(path, None)
        if not isinstance(raw, dict):
            raise KeyError("短视频项目不存在")
        return self._normalize_project(raw)

    def _save(self, project: dict[str, Any]) -> None:
        project["updated"] = _iso_now()
        project = self._normalize_project(project)
        atomic_write_json(self._path(str(project["id"])), project)

    def _record_cost(self, kind: str, project_id: str, **kwargs: Any) -> None:
        """记账失败不能影响出片：账本只是核对用，不是流水线的一部分。"""
        try:
            self.costs.record(kind, episode_id=project_id, **kwargs)
        except (OSError, TypeError, ValueError):
            pass

    def _review_auditor(self) -> Any | None:
        """首帧审查用的视觉模型；没有 Key/关掉 vision_audit 时返回 None。"""
        if self._auditor is not None:
            available = getattr(self._auditor, "available", None)
            return self._auditor if (available is None or available()) else None
        settings = self.config.load_settings()
        if not bool(settings.get("vision_audit", True)):
            return None
        try:
            from .vision import VisualAuditor

            self._auditor = VisualAuditor(self.config)
        except Exception:
            return None
        return self._auditor if self._auditor.available() else None

    def cost_summary(self, project_id: str) -> dict[str, Any]:
        """调用次数与视频秒数（不记价格，漫剧的约定）。"""
        summary = self.costs.summary(project_id)
        video_seconds = 0.0
        try:
            path = self.costs.path
            if path.exists():
                with path.open("r", encoding="utf-8", errors="replace") as handle:
                    for line in handle:
                        try:
                            event = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if str(event.get("episodeId") or "") != str(project_id):
                            continue
                        if str(event.get("kind") or "") != "video":
                            continue
                        metadata = event.get("metadata") if isinstance(event.get("metadata"), dict) else {}
                        try:
                            video_seconds += float(metadata.get("seconds") or 0)
                        except (TypeError, ValueError):
                            continue
        except OSError:
            video_seconds = 0.0
        summary["videoSeconds"] = round(video_seconds, 1)
        summary["projectId"] = project_id
        sections = {}
        for kind, units in (summary.get("totals") or {}).items():
            sections[kind] = int(units)
        summary["totals"] = sections
        return summary

    # ------------------------------------------------------------------
    # normalization / public view
    # ------------------------------------------------------------------
    def _normalize_project(self, raw: dict[str, Any]) -> dict[str, Any]:
        project = dict(raw)
        project_id = str(project.get("id") or "")
        if not PROJECT_ID_RE.match(project_id):
            raise ValueError("短视频项目编号无效")
        project["id"] = project_id
        project["title"] = _clean_text(project.get("title"), 80) or _default_title(
            str(project.get("topic") or "")
        )
        project["topic"] = _clean_text(project.get("topic"), 500)
        kind = str(project.get("kind") or "drama").strip().lower()
        project["kind"] = kind if kind in KINDS else "drama"
        ratio = str(project.get("ratio") or "9:16").strip()
        project["ratio"] = ratio if ratio in RATIOS else "9:16"
        project["targetDuration"] = _clamp_int(project.get("targetDuration"), 30, 10, 180)
        project["styleKey"] = normalize_style_key(project.get("styleKey"))
        project["hook"] = _clean_text(project.get("hook"), 200)
        project["caption"] = _clean_text(project.get("caption"), 1000)
        project["hashtags"] = _normalize_hashtags(project.get("hashtags"))
        project["platforms"] = [
            item for item in split_list(project.get("platforms"))
            if item in PLATFORM_LABELS
        ] or ["bilibili", "douyin"]
        project["generateAudio"] = parse_bool(project.get("generateAudio"), True)
        project["audio"] = self._normalize_audio(project.get("audio"))
        project["status"] = str(project.get("status") or "draft")
        project.setdefault("created", _iso_now())
        project["cast"] = self._normalize_cast(project.get("cast"))
        cast_ids = {str(member["id"]) for member in project["cast"]}
        shots: list[dict[str, Any]] = []
        raw_shots = project.get("shots")
        if isinstance(raw_shots, list):
            for index, item in enumerate(raw_shots, start=1):
                if not isinstance(item, dict):
                    continue
                shot = self._normalize_shot(item, index)
                shot["castIds"] = [cid for cid in shot.get("castIds", []) if cid in cast_ids]
                shots.append(shot)
        project["shots"] = shots
        project["status"] = str(project.get("status") or "draft")
        project.setdefault("finalFile", "")
        project.setdefault("finalDuration", 0)
        project.setdefault("finalHasAudio", False)
        project.setdefault("subtitled", False)
        project.setdefault("subtitleError", "")
        project.setdefault("coverFile", "")
        project.setdefault("coverBiliFile", "")
        project.setdefault("composeError", "")
        publish = project.get("publish")
        project["publish"] = publish if isinstance(publish, dict) else {}
        return project

    def _normalize_audio(self, value: Any) -> dict[str, Any]:
        """BGM 与响度：字段跟漫剧的 ``musicFile/musicGainDb/musicDucking`` 对齐。

        音乐只接受 ``vault`` 内的相对路径（``music/xxx.mp3``）或裸文件名；
        绝对路径和 ``..`` 一律丢弃，合成时再检查文件是否真的存在。
        """
        data = value if isinstance(value, dict) else {}
        music = _clean_text(data.get("musicFile"), 240).replace("\\", "/")
        parts = [part for part in music.split("/") if part]
        if not music or music.startswith("/") or any(part == ".." for part in parts):
            music = ""
        try:
            gain = float(data.get("musicGainDb", -18))
        except (TypeError, ValueError):
            gain = -18.0
        gain = max(-40.0, min(0.0, gain))
        return {
            "musicFile": music,
            "musicGainDb": round(gain, 1),
            "musicDucking": parse_bool(data.get("musicDucking"), True),
            "loudness": parse_bool(data.get("loudness"), True),
        }

    def _normalize_cast(self, value: Any) -> list[dict[str, Any]]:
        members: list[dict[str, Any]] = []
        if not isinstance(value, list):
            return members
        used_ids: set[str] = set()
        for index, item in enumerate(value[:8], start=1):
            if not isinstance(item, dict):
                continue
            raw_id = str(item.get("id") or "")
            cast_id = raw_id if CAST_ID_RE.match(raw_id) and raw_id not in used_ids else f"c{index:02d}"
            while cast_id in used_ids:
                index += 1
                cast_id = f"c{index:02d}"
            used_ids.add(cast_id)
            candidates: list[str] = []
            for image_id in item.get("candidates") or []:
                image_id = str(image_id or "").strip()
                if image_id and image_id not in candidates:
                    candidates.append(image_id)
            references: list[str] = []
            for image_id in item.get("referenceImageIds") or []:
                image_id = str(image_id or "").strip()
                if image_id and image_id not in references:
                    references.append(image_id)
            selected = str(item.get("selectedImageId") or "").strip()
            if selected not in candidates:
                selected = candidates[0] if candidates else ""
            members.append(
                {
                    "id": cast_id,
                    "name": _clean_text(item.get("name"), 40) or f"角色{index}",
                    "role": _clean_text(item.get("role"), 20),
                    "description": _clean_text(item.get("description"), 300),
                    "characterId": _clean_text(item.get("characterId"), 40),
                    "referenceImageIds": references[:4],
                    "candidates": candidates,
                    "selectedImageId": selected,
                }
            )
        return members

    def _normalize_shot(self, raw: dict[str, Any], index: int) -> dict[str, Any]:
        shot = dict(raw)
        old_id = str(shot.get("id") or "")
        shot_id = old_id if SHOT_ID_RE.match(old_id) else f"s{index:02d}"
        shot["id"] = shot_id
        shot["order"] = index
        shot["duration"] = _clamp_int(shot.get("duration"), 5, 4, 12)
        for key, limit in (
            ("narration", 400),
            ("onScreenText", 60),
            ("imagePrompt", 1200),
            ("videoPrompt", 800),
            ("imageId", 40),
            ("taskId", 60),
            ("videoId", 40),
            ("videoFile", 200),
            ("error", 600),
        ):
            shot[key] = _clean_text(shot.get(key), limit)
        shot["castIds"] = [
            str(cid) for cid in split_list(shot.get("castIds"))
            if CAST_ID_RE.match(str(cid))
        ]
        review_status = str(shot.get("reviewStatus") or "")
        if review_status not in {"", "pending", "reviewing", "pass", "warn", "fail", "approved"}:
            review_status = ""
        shot["reviewStatus"] = review_status
        shot["reviewSummary"] = _clean_text(shot.get("reviewSummary"), 300)
        shot["reviewError"] = _clean_text(shot.get("reviewError"), 600)
        shot["reviewImageId"] = _clean_text(shot.get("reviewImageId"), 40)
        shot["reviewedAt"] = _clean_text(shot.get("reviewedAt"), 40)
        shot["reviewApprovedAt"] = _clean_text(shot.get("reviewApprovedAt"), 40)
        reviewed = []
        for item in shot.get("reviewIssues") or []:
            if not isinstance(item, dict):
                continue
            reviewed.append(
                {
                    "code": _clean_text(item.get("code"), 40),
                    "level": _clean_text(item.get("level"), 20) or "warning",
                    "message": _clean_text(item.get("message"), 300),
                }
            )
        shot["reviewIssues"] = reviewed[-12:]
        status = str(shot.get("status") or "pending")
        shot["status"] = status if status in {
            "pending", "image", "queued", "running", "succeeded", "failed"
        } else "pending"
        shot["imageCandidates"] = self._normalize_image_candidates(shot)
        shot["takes"] = self._normalize_takes(shot)
        return shot

    @staticmethod
    def _normalize_image_candidates(shot: dict[str, Any]) -> list[dict[str, Any]]:
        """首帧候选：旧数据只有 ``imageId`` 时补成一条候选，不丢历史。"""
        candidates: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in shot.get("imageCandidates") or []:
            if isinstance(item, dict):
                image_id = str(item.get("imageId") or "").strip()
                score = item.get("score")
                note = _clean_text(item.get("scoreNote"), 80)
                created = _clean_text(item.get("created"), 40)
            else:
                image_id = str(item or "").strip()
                score = 0.0
                note = ""
                created = ""
            if not image_id or image_id in seen:
                continue
            try:
                score = round(max(0.0, min(1.0, float(score or 0))), 3)
            except (TypeError, ValueError):
                score = 0.0
            seen.add(image_id)
            candidates.append(
                {
                    "imageId": image_id,
                    "score": score,
                    "scoreNote": note,
                    "created": created,
                }
            )
        selected = str(shot.get("imageId") or "").strip()
        if selected and selected not in seen:
            candidates.insert(
                0,
                {"imageId": selected, "score": 0.0, "scoreNote": "旧版首帧", "created": ""},
            )
        return candidates[-8:]

    @staticmethod
    def _normalize_takes(shot: dict[str, Any]) -> list[dict[str, Any]]:
        """历史 Take：主成片仍在 ``videoId`` 上，这里只存被换下来的。"""
        takes: list[dict[str, Any]] = []
        used: set[str] = set()
        for item in shot.get("takes") or []:
            if not isinstance(item, dict):
                continue
            video_id = _clean_text(item.get("videoId"), 40)
            if not video_id:
                continue
            take_id = str(item.get("id") or "")
            if not re.match(r"^t\d{2,}$", take_id) or take_id in used:
                number = len(takes) + 1
                take_id = f"t{number:02d}"
                while take_id in used:
                    number += 1
                    take_id = f"t{number:02d}"
            used.add(take_id)
            takes.append(
                {
                    "id": take_id,
                    "videoId": video_id,
                    "videoFile": _clean_text(item.get("videoFile"), 200),
                    "duration": _clamp_int(item.get("duration"), 5, 1, 60),
                    "created": _clean_text(item.get("created"), 40),
                    "trashed": parse_bool(item.get("trashed"), False),
                }
            )
        return takes[-8:]

    def _cast_public(self, member: dict[str, Any]) -> dict[str, Any]:
        item = dict(member)
        images: list[dict[str, Any]] = []
        for image_id in member.get("candidates", []):
            image = self.library.get_image(str(image_id))
            if image:
                images.append(
                    {
                        "id": image.id,
                        "imageUrl": f"/media/images/{image.file}",
                        "thumbUrl": f"/media/thumbs/{image.thumb}",
                        "title": image.title,
                    }
                )
        item["candidateImages"] = images
        reference_images: list[dict[str, Any]] = []
        for image_id in member.get("referenceImageIds", []):
            image = self.library.get_image(str(image_id))
            if image:
                reference_images.append(
                    {
                        "id": image.id,
                        "imageUrl": f"/media/images/{image.file}",
                        "thumbUrl": f"/media/thumbs/{image.thumb}",
                        "title": image.title,
                    }
                )
        item["referenceImages"] = reference_images
        selected = self.library.get_image(str(member.get("selectedImageId") or ""))
        item["selectedImageUrl"] = f"/media/images/{selected.file}" if selected else ""
        item["selectedThumbUrl"] = f"/media/thumbs/{selected.thumb}" if selected else ""
        return item

    def _shot_public(self, project: dict[str, Any], shot: dict[str, Any]) -> dict[str, Any]:
        item = dict(shot)
        image = self.library.get_image(str(shot.get("imageId") or ""))
        if image:
            item["imageUrl"] = f"/media/images/{image.file}"
            item["thumbUrl"] = f"/media/thumbs/{image.thumb}"
            item["imageWidth"] = image.width
            item["imageHeight"] = image.height
        else:
            item["imageUrl"] = ""
            item["thumbUrl"] = ""
        video = self.library.get_video(str(shot.get("videoId") or ""))
        if video:
            item["videoUrl"] = f"/media/videos/{video.file}"
            item["videoFile"] = video.file
        else:
            item["videoUrl"] = ""
        info = shorts_check.shot_floor(shot)
        duration = _clamp_int(shot.get("duration"), 5, 4, 12)
        item["speechSeconds"] = info["speech"]
        item["floorSeconds"] = info["floor"]
        item["floorReason"] = info["reason"]
        item["durationFits"] = info["floor"] <= duration
        item["durationNote"] = (
            f"{duration}s · 下限 {info['floor']}s（{info['reason']}）"
        )
        candidates: list[dict[str, Any]] = []
        for entry in shot.get("imageCandidates") or []:
            if not isinstance(entry, dict):
                continue
            image_id = str(entry.get("imageId") or "")
            asset = self.library.get_image(image_id)
            if asset is None:
                continue
            candidates.append(
                {
                    "imageId": image_id,
                    "imageUrl": f"/media/images/{asset.file}",
                    "thumbUrl": f"/media/thumbs/{asset.thumb}",
                    "title": asset.title,
                    "score": float(entry.get("score") or 0),
                    "scoreNote": str(entry.get("scoreNote") or ""),
                    "created": str(entry.get("created") or ""),
                    "selected": image_id == str(shot.get("imageId") or ""),
                }
            )
        candidates.sort(key=lambda item_: -float(item_.get("score") or 0))
        item["imageCandidates"] = candidates
        takes: list[dict[str, Any]] = []
        for take in shot.get("takes") or []:
            if not isinstance(take, dict):
                continue
            asset = self.library.get_video(str(take.get("videoId") or ""))
            takes.append(
                {
                    **take,
                    "videoUrl": f"/media/videos/{asset.file}" if asset else "",
                    "fileExists": asset is not None,
                }
            )
        item["takes"] = takes
        return item

    def _public(self, project: dict[str, Any]) -> dict[str, Any]:
        data = dict(project)
        data["cast"] = [self._cast_public(member) for member in project.get("cast", [])]
        data["shots"] = [self._shot_public(project, shot) for shot in project.get("shots", [])]
        shots = [shot for shot in project.get("shots", []) if isinstance(shot, dict)]
        floors = [shorts_check.shot_floor(shot) for shot in shots]
        duration = sum(int(shot.get("duration") or 5) for shot in shots)
        video_seconds = sum(
            int(shot.get("duration") or 5)
            for shot in shots
            if shot.get("status") == "succeeded"
        )
        speech_seconds = round(sum(info["speech"] for info in floors), 2)
        floor_seconds = sum(info["floor"] for info in floors)
        try:
            target_seconds = int(project.get("targetDuration") or 0)
        except (TypeError, ValueError):
            target_seconds = 0
        data["budget"] = {
            "targetSeconds": target_seconds,
            "plannedSeconds": duration,
            "speechSeconds": speech_seconds,
            "floorSeconds": floor_seconds,
            "deviationSeconds": duration - target_seconds,
            "overBudget": bool(target_seconds and floor_seconds > target_seconds),
            "underBudget": bool(target_seconds and duration < target_seconds * 0.8),
        }
        data["stats"] = {
            "shots": len(shots),
            "plannedSeconds": duration,
            "videoSeconds": video_seconds,
            "speechSeconds": speech_seconds,
            "targetSeconds": target_seconds,
            "images": sum(1 for shot in shots if shot.get("imageId")),
            "videos": sum(1 for shot in shots if shot.get("videoId")),
            "ready": bool(project.get("finalFile")),
        }
        data["kindLabel"] = KINDS[project["kind"]]["label"]
        data["ratioLabel"] = RATIOS[project["ratio"]]["label"]
        data["styleLabel"] = str(resolve_style(project["styleKey"]).get("label") or project["styleKey"])
        data["platformLabels"] = [PLATFORM_LABELS.get(item, item) for item in project["platforms"]]
        media_dir = self.config.shorts_dir / project["id"]
        if project.get("finalFile"):
            data["finalUrl"] = f"/shorts-media/{project['id']}/{project['finalFile']}?v={project.get('updated', '')}"
        else:
            data["finalUrl"] = ""
        if project.get("coverFile"):
            data["coverUrl"] = f"/shorts-media/{project['id']}/{project['coverFile']}?v={project.get('updated', '')}"
        else:
            data["coverUrl"] = ""
        if project.get("coverBiliFile"):
            data["coverBiliUrl"] = f"/shorts-media/{project['id']}/{project['coverBiliFile']}?v={project.get('updated', '')}"
        else:
            data["coverBiliUrl"] = ""
        package_dir = media_dir / "publish"
        data["packageReady"] = (package_dir / "video.mp4").is_file()
        data["packagePath"] = str(package_dir) if data["packageReady"] else ""
        return data

    def list(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for path in self._files():
            raw = read_json(path, None)
            if not isinstance(raw, dict):
                continue
            try:
                project = self._normalize_project(raw)
            except (ValueError, KeyError):
                continue
            items.append(self._public(project))
        items.sort(key=lambda item: str(item.get("updated") or ""), reverse=True)
        return items

    def get(self, project_id: str) -> dict[str, Any]:
        with self.lock:
            return self._public(self._load(project_id))

    # ------------------------------------------------------------------
    # CRUD
    # ------------------------------------------------------------------
    def create(self, data: dict[str, Any]) -> dict[str, Any]:
        topic = _clean_text(data.get("topic") or data.get("title"), 500)
        if not topic:
            raise ValueError("先写一句选题或故事梗概")
        with self.lock:
            project_id = self._next_id()
            kind = str(data.get("kind") or "drama").strip().lower()
            if kind not in KINDS:
                kind = "drama"
            ratio = str(data.get("ratio") or "9:16").strip()
            if ratio not in RATIOS:
                ratio = "9:16"
            platforms = [item for item in split_list(data.get("platforms")) if item in PLATFORM_LABELS]
            project = {
                "id": project_id,
                "title": _clean_text(data.get("title"), 80) or _default_title(topic),
                "topic": topic,
                "kind": kind,
                "ratio": ratio,
                "targetDuration": _clamp_int(data.get("targetDuration") or data.get("duration"), 30, 10, 180),
                "styleKey": normalize_style_key(data.get("styleKey")),
                "platforms": platforms or ["bilibili", "douyin"],
                "generateAudio": parse_bool(data.get("generateAudio"), True),
                "status": "draft",
                "hook": "",
                "caption": "",
                "hashtags": [],
                "shots": [],
                "created": _iso_now(),
                "updated": _iso_now(),
                "publish": {},
            }
            self._save(project)
            self._media_dir(project_id)
            return self._public(self._load(project_id))

    def update(self, project_id: str, data: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            project = self._load(project_id)
            for key, limit in (("title", 80), ("topic", 500), ("hook", 200), ("caption", 1000)):
                if key in data:
                    project[key] = _clean_text(data.get(key), limit)
            if "kind" in data:
                kind = str(data.get("kind") or "").strip().lower()
                if kind in KINDS:
                    project["kind"] = kind
            if "ratio" in data:
                ratio = str(data.get("ratio") or "").strip()
                if ratio in RATIOS:
                    project["ratio"] = ratio
            if "targetDuration" in data:
                project["targetDuration"] = _clamp_int(data.get("targetDuration"), 30, 10, 180)
            if "styleKey" in data:
                project["styleKey"] = normalize_style_key(data.get("styleKey"))
            if "platforms" in data:
                platforms = [item for item in split_list(data.get("platforms")) if item in PLATFORM_LABELS]
                project["platforms"] = platforms or project.get("platforms") or ["bilibili", "douyin"]
            if "generateAudio" in data:
                project["generateAudio"] = parse_bool(data.get("generateAudio"), True)
            if "audio" in data:
                incoming = data.get("audio") if isinstance(data.get("audio"), dict) else {}
                project["audio"] = self._normalize_audio(
                    {**(project.get("audio") or {}), **incoming}
                )
            if "hashtags" in data:
                project["hashtags"] = _normalize_hashtags(data.get("hashtags"))
            raw_shots = data.get("shots")
            if isinstance(raw_shots, list):
                existing = {str(shot.get("id")): shot for shot in project.get("shots", [])}
                merged: list[dict[str, Any]] = []
                for index, item in enumerate(raw_shots[:14], start=1):
                    if not isinstance(item, dict):
                        continue
                    shot_id = str(item.get("id") or f"s{index:02d}")
                    base = dict(existing.get(shot_id) or {})
                    base.update(item)
                    base["id"] = shot_id
                    merged.append(self._normalize_shot(base, index))
                if merged:
                    project["shots"] = merged
                    if project.get("status") in {"", "draft"}:
                        project["status"] = "scripted"
            self._save(project)
            return self._public(self._load(project_id))

    def delete(self, project_id: str) -> dict[str, Any]:
        with self.lock:
            project = self._load(project_id)
            path = self._path(project_id)
            path.unlink(missing_ok=True)
            media_dir = self.config.shorts_dir / project_id
            if media_dir.is_dir() and ensure_inside(self.config.shorts_dir, media_dir):
                shutil.rmtree(media_dir, ignore_errors=True)
            return {"ok": True, "id": project["id"]}

    # ------------------------------------------------------------------
    # 1. script
    # ------------------------------------------------------------------
    def _text_client(self, settings: dict[str, Any], model: str = "") -> tuple[Any, str, str]:
        client, default_model, provider = build_text_provider(self.config, settings)
        return client, model or default_model, provider

    def generate_script(self, project_id: str, model: str = "", force: bool = False) -> dict[str, Any]:
        with self.lock:
            project = self._load(project_id)
            if not force:
                generated = [shot for shot in project.get("shots", []) if shot.get("imageId") or shot.get("videoId")]
                if generated:
                    raise ValueError("这个项目已经有生成过的画面/视频；重新写脚本会清空镜头映射。确定要重写请传 force=true。")
            settings = self.config.load_settings()
            client, model_name, provider = self._text_client(settings, model)
            payload = {
                "topic": project["topic"],
                "kind": KINDS[project["kind"]]["label"],
                "kindGuide": KINDS[project["kind"]]["guide"],
                "targetSeconds": project["targetDuration"],
                "ratio": RATIOS[project["ratio"]]["label"],
                "platforms": [PLATFORM_LABELS.get(item, item) for item in project["platforms"]],
                "style": project["styleKey"],
                "shotCountHint": max(2, min(14, round(project["targetDuration"] / 6))),
                "speechHint": "旁白按中文 4.9 字/秒 + 标点停顿估算；duration 必须 ≥ 旁白秒数 + 0.4 秒。",
                "durationRule": "单镜 4–12 秒；所有 duration 之和尽量等于 targetSeconds（±10%）。",
            }
            data = client.chat_json(
                [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {
                        "role": "user",
                        "content": json.dumps(payload, ensure_ascii=False, indent=2),
                    },
                ],
                model=model_name,
                temperature=0.75,
                max_tokens=7000,
            )
            script = self._normalize_script(data, project)
            project["title"] = script["title"] or project["title"]
            project["hook"] = script["hook"]
            project["caption"] = script["caption"]
            project["hashtags"] = script["hashtags"]
            project["shots"] = script["shots"]
            project["status"] = "scripted"
            project["scriptModel"] = f"{provider}:{model_name}"
            project["scriptedAt"] = _iso_now()
            project.pop("finalFile", None)
            project.pop("coverFile", None)
            project.pop("coverBiliFile", None)
            project["subtitled"] = False
            project["subtitleError"] = ""
            project["composeError"] = ""
            self._save(project)
            self._record_cost(
                "text",
                project_id,
                provider=provider,
                model=model_name,
                label="短视频脚本",
                metadata={
                    "shots": len(script["shots"]),
                    "budgetNotes": list(script["budget"].get("notes") or []),
                },
            )
            return self._public(self._load(project_id))

    def _normalize_script(self, data: dict[str, Any], project: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise ValueError("文本模型没有返回可用的分镜 JSON")
        raw_shots = data.get("shots")
        if not isinstance(raw_shots, list) or not raw_shots:
            raise ValueError("文本模型返回的分镜为空，请重试")
        shots: list[dict[str, Any]] = []
        target = int(project.get("targetDuration") or 30)
        for index, item in enumerate(raw_shots[:14], start=1):
            if not isinstance(item, dict):
                continue
            narration = _clean_text(item.get("narration"), 400)
            on_screen = _clean_text(item.get("onScreenText"), 60)
            image_prompt = _clean_text(item.get("imagePrompt"), 1200)
            video_prompt = _clean_text(item.get("videoPrompt"), 800)
            if not image_prompt:
                image_prompt = clip_text(narration or project.get("topic") or "一个电影感的短视频画面", 300)
            if not video_prompt:
                video_prompt = "镜头缓慢推近，人物动作自然，环境光影保持稳定。"
            default_duration = max(4, min(10, round(target / max(3, len(raw_shots)))))
            shots.append(
                {
                    "id": f"s{index:02d}",
                    "order": index,
                    "duration": _clamp_int(item.get("duration"), default_duration, 4, 12),
                    "narration": narration,
                    "onScreenText": on_screen,
                    "imagePrompt": image_prompt,
                    "videoPrompt": video_prompt,
                    "imageId": "",
                    "taskId": "",
                    "videoId": "",
                    "videoFile": "",
                    "imageCandidates": [],
                    "takes": [],
                    "status": "pending",
                    "error": "",
                }
            )
        if len(shots) < 2:
            raise ValueError("文本模型只返回了 1 个镜头，短视频至少需要 2 个镜头")
        # 时长的最后一公里：模型给的整数只是权重，镜头真正需要几秒由
        # 台词/运镜/动作的下限决定；超预算才往下压（短视频不靠拖长凑时长）。
        budget = shorts_check.reconcile_durations(
            [shot["duration"] for shot in shots],
            shots,
            target,
            shrink_only=True,
        )
        for shot, duration in zip(shots, budget["durations"]):
            shot["duration"] = int(duration)
        title = _clean_text(data.get("title"), 80) or project.get("title") or _default_title(project.get("topic", ""))
        hook = _clean_text(data.get("hook"), 200)
        caption = _clean_text(data.get("caption"), 1000)
        if not caption:
            caption = clip_text(hook or title, 120)
        return {
            "title": title,
            "hook": hook,
            "caption": caption,
            "hashtags": _normalize_hashtags(data.get("hashtags")),
            "shots": shots,
            "budget": budget,
        }

    # ------------------------------------------------------------------
    # 2. keyframes
    # ------------------------------------------------------------------
    def _find_shot(self, project: dict[str, Any], shot_id: str) -> dict[str, Any]:
        for shot in project.get("shots", []):
            if str(shot.get("id")) == str(shot_id):
                return shot
        raise KeyError("镜头不存在")

    def _find_cast(self, project: dict[str, Any], cast_id: str) -> dict[str, Any]:
        for member in project.get("cast", []):
            if str(member.get("id")) == str(cast_id):
                return member
        raise KeyError("角色不存在")

    def add_cast_member(self, project_id: str, data: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            project = self._load(project_id)
            name = _clean_text(data.get("name"), 40)
            if not name:
                raise ValueError("角色名不能为空")
            character_id = _clean_text(data.get("characterId"), 40)
            character = self.library.get_character(character_id) if character_id else None
            description = _clean_text(data.get("description"), 300)
            if character is not None and not description:
                description = look_text(character)[:300]
            references: list[str] = []
            for image_id in data.get("referenceImageIds") or []:
                image = self.library.get_image(str(image_id))
                if image and image.id not in references:
                    references.append(image.id)
            if character is not None and not references:
                references = list(character.image_ids[:4])
            used = {str(member.get("id")) for member in project.get("cast", [])}
            number = 1
            while f"c{number:02d}" in used:
                number += 1
            candidates: list[str] = []
            for image_id in data.get("imageIds") or []:
                image = self.library.get_image(str(image_id))
                if image and image.id not in candidates:
                    candidates.append(image.id)
            if not candidates:
                candidates = list(references)
            project.setdefault("cast", []).append(
                {
                    "id": f"c{number:02d}",
                    "name": name,
                    "role": _clean_text(data.get("role"), 20),
                    "description": description,
                    "characterId": character_id,
                    "referenceImageIds": references[:4],
                    "candidates": candidates[:8],
                    "selectedImageId": candidates[0] if candidates else "",
                }
            )
            self._save(project)
            return self._public(self._load(project_id))

    def update_cast_references(
        self, project_id: str, cast_id: str, image_ids: list[str]
    ) -> dict[str, Any]:
        with self.lock:
            project = self._load(project_id)
            member = self._find_cast(project, cast_id)
            references: list[str] = []
            for image_id in image_ids or []:
                image = self.library.get_image(str(image_id))
                if image and image.id not in references:
                    references.append(image.id)
            member["referenceImageIds"] = references[:4]
            self._save(project)
            return self._public(self._load(project_id))

    def remove_cast_member(self, project_id: str, cast_id: str) -> dict[str, Any]:
        with self.lock:
            project = self._load(project_id)
            member = self._find_cast(project, cast_id)
            project["cast"] = [
                item for item in project.get("cast", []) if str(item.get("id")) != str(member["id"])
            ]
            for shot in project.get("shots", []):
                shot["castIds"] = [cid for cid in shot.get("castIds", []) if str(cid) != str(member["id"])]
            self._save(project)
            return self._public(self._load(project_id))

    def _cast_prompt(self, project: dict[str, Any], member: dict[str, Any]) -> str:
        character = self.library.get_character(str(member.get("characterId") or ""))
        look = look_text(character) if character is not None else ""
        parts = [
            f"3D 沙雕喜剧角色设定图：{member.get('name') or '角色'}",
            str(member.get("role") or ""),
            look or str(member.get("description") or ""),
            "正面半身，完整头部到胸口，干净纯色背景，居中构图，表情夸张但五官清楚",
            style_character(project.get("styleKey", "")),
        ]
        prompt = "；".join(part.strip() for part in parts if str(part).strip())
        negative = style_negative(project.get("styleKey", ""))
        if negative:
            prompt += f"\n避免：{negative}"
        prompt += (
            "\n这是一张干净的角色参考图：不要漫画符号、问号、感叹号、汗滴、闪电、速度线、"
            "文字、水印、边框、分镜格或多余人物。"
        )
        return prompt[:6000]

    def generate_cast_candidates(
        self, project_id: str, cast_id: str, count: int = 4
    ) -> dict[str, Any]:
        with self.lock:
            project = self._load(project_id)
            member = self._find_cast(project, cast_id)
            count = _clamp_int(count, 4, 1, 6)
            references = list(member.get("referenceImageIds") or [])
            if not references and member.get("characterId"):
                character = self.library.get_character(str(member["characterId"]))
                if character is not None:
                    references = list(character.image_ids[:4])
            prompt = self._cast_prompt(project, member)
            if references:
                prompt += (
                    "\n参考图只锁这个角色的脸型、五官比例、发型、发色、体型和固定服装；"
                    "生成同一个角色的新角色参考图，不要复制参考图的背景、文字、水印或多余人物。"
                )
            settings = self.config.load_settings()
            images: list[dict[str, Any]] = []
            for _ in range(count):
                result = self.images.generate(
                    prompt=prompt,
                    prompt_id=None,
                    model=str(settings["image_model"]),
                    size="1728x2304",
                    watermark=False,
                    reference_image_ids=references,
                    title_override=f"{project['title']} · {member.get('name') or member['id']} · 抽卡",
                    extra_tags=["短视频", "角色抽卡", project_id, str(member["id"])],
                    style_key=project.get("styleKey", ""),
                )
                images.extend(result.get("images") or [])
            if not images:
                raise ProviderError("抽卡没有返回可保存的图片。", status=502)
            candidates = list(member.get("candidates") or [])
            for image in images:
                image_id = str(image.get("id") or "")
                if image_id and image_id not in candidates:
                    candidates.append(image_id)
            member["candidates"] = candidates
            if not member.get("selectedImageId") and candidates:
                member["selectedImageId"] = candidates[0]
            self._save(project)
            self._record_cost(
                "image",
                project_id,
                provider="ark",
                model=str(settings["image_model"]),
                units=len(images),
                scene_id=cast_id,
                label="角色抽卡",
            )
            return self._public(self._load(project_id))

    def select_cast_candidate(self, project_id: str, cast_id: str, image_id: str) -> dict[str, Any]:
        with self.lock:
            project = self._load(project_id)
            member = self._find_cast(project, cast_id)
            image_id = str(image_id or "").strip()
            if image_id not in (member.get("candidates") or []):
                raise ValueError("这张图不在该角色的候选里")
            member["selectedImageId"] = image_id
            self._save(project)
            return self._public(self._load(project_id))

    # ------------------------------------------------------------------
    # 2b. 首帧审查（不可跳过）
    # ------------------------------------------------------------------
    def review_shot_image(self, project_id: str, shot_id: str) -> dict[str, Any]:
        """调用视觉模型审当前选中的首帧；结果写回 shot。"""
        with self.lock:
            project = self._load(project_id)
            shot = self._find_shot(project, shot_id)
            image_id = str(shot.get("imageId") or "")
            if not image_id:
                raise ValueError("这一镜还没有首帧，不能审图")
            image = self.library.get_image(image_id)
            if not image:
                raise KeyError("首帧影像不存在")
            auditor = self._review_auditor()
            if auditor is None:
                raise ValueError("没有可用的视觉审核模型；先配置 DeepSeek Key / 打开 vision_audit，不能跳过审图。")
            cast = [
                {"name": str(member.get("name") or member.get("id") or ""), "look": str(member.get("description") or "")}
                for member in self._shot_cast_members(project, shot)
            ]
            path = self.config.images_dir / image.file
            try:
                result = auditor.review_frame(path, cast=cast, expectation=str(shot.get("imagePrompt") or ""))
            except Exception as exc:  # noqa: BLE001 - 审图失败不能静默通过
                shot["reviewStatus"] = "pending"
                shot["reviewError"] = f"{type(exc).__name__}: {exc}"[:600]
                shot["reviewedAt"] = _iso_now()
                self._save(project)
                raise
            verdict = str(result.get("verdict") or "").strip().lower()
            shot["reviewStatus"] = verdict if verdict in {"pass", "warn", "fail"} else "warn"
            shot["reviewIssues"] = list(result.get("issues") or [])
            shot["reviewSummary"] = str(result.get("summary") or "")[:300]
            shot["reviewImageId"] = image_id
            shot["reviewedAt"] = _iso_now()
            shot["reviewApprovedAt"] = ""
            shot["reviewError"] = ""
            self._save(project)
            return self._public(self._load(project_id))

    def approve_shot_review(self, project_id: str, shot_id: str) -> dict[str, Any]:
        """人工确认：审图 pass/warn 后放行；fail 不允许直接通过。"""
        with self.lock:
            project = self._load(project_id)
            shot = self._find_shot(project, shot_id)
            status = str(shot.get("reviewStatus") or "")
            if status == "fail":
                raise ValueError("审图结果是 fail；先重出首帧，不能直接通过。")
            if status not in {"pass", "warn"}:
                raise ValueError("这一镜还没有可确认的审图结果；先审图。")
            shot["reviewStatus"] = "approved"
            shot["reviewApprovedAt"] = _iso_now()
            self._save(project)
            return self._public(self._load(project_id))

    def _shot_cast_members(self, project: dict[str, Any], shot: dict[str, Any]) -> list[dict[str, Any]]:
        members = {str(member.get("id")): member for member in project.get("cast", [])}
        return [members[cid] for cid in shot.get("castIds", []) if cid in members]

    def _cast_reference_ids(self, project: dict[str, Any], shot: dict[str, Any]) -> list[str]:
        refs: list[str] = []
        for member in self._shot_cast_members(project, shot):
            image_id = str(member.get("selectedImageId") or "")
            if not image_id:
                candidates = member.get("candidates") or []
                image_id = str(candidates[0]) if candidates else ""
            if image_id and image_id not in refs and self.library.get_image(image_id):
                refs.append(image_id)
        return refs[:4]

    def _image_prompt(self, project: dict[str, Any], shot: dict[str, Any]) -> str:
        ratio = RATIOS[project["ratio"]]
        style_line = style_visual_line(project["styleKey"])
        style_negative_line = style_negative(project["styleKey"])
        base = shot.get("imagePrompt") or shot.get("narration") or project.get("topic", "")
        parts = [
            str(base).strip(),
            ratio["prompt"],
            style_line,
        ]
        cast_lines = []
        for member in self._shot_cast_members(project, shot):
            description = str(member.get("description") or "").strip()
            cast_lines.append(
                f"{member.get('name') or member['id']}（{description}）" if description
                else str(member.get("name") or member["id"])
            )
        if cast_lines:
            parts.append("出场角色：" + "；".join(cast_lines))
        prompt = "；".join(part for part in parts if part)
        if style_negative_line:
            prompt += f"\n避免：{style_negative_line}"
        prompt += "\n画面中不要出现任何文字、字幕、边框或 UI。"
        return prompt[:6000]

    def _video_prompt(self, project: dict[str, Any], shot: dict[str, Any]) -> str:
        base = shot.get("videoPrompt") or "镜头平稳运动，人物动作自然。"
        narration = str(shot.get("narration") or "").strip()
        text = (
            "以首帧为准，保持首帧里的人物、服装、构图、光线和色调。"
            f"{base}"
            "镜头运动平稳，动作自然连贯，不要切镜，不要换场景，不要新增人物，不要出现字幕或文字。"
        )
        if narration:
            # Seedance 的语音是生成式的，逐字准确度不保证；把台词/旁白放进
            # 提示词，至少让模型知道这一镜该说什么。
            text += f"如有对白或旁白，内容为：{narration}。"
        return text[:1200]

    @staticmethod
    def _color_score(path: Path | None, palette: list[str]) -> tuple[float, str]:
        """首帧候选的色板接近度（漫剧 P4 关键帧候选的同款评分）。"""
        if path is None:
            return 0.0, "评分不可用"
        try:
            from PIL import Image

            with Image.open(path) as img:
                img = img.convert("RGB").resize((48, 48))
                pixels = list(img.getdata())
            average = tuple(
                sum(pixel[index] for pixel in pixels) / len(pixels) for index in range(3)
            )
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
        except Exception:  # noqa: BLE001 - 评分失败不该挡住出图
            return 0.0, "评分不可用"

    @staticmethod
    def _style_palette(project: dict[str, Any]) -> list[str]:
        try:
            palette = resolve_style(project.get("styleKey", "")).get("palette") or []
        except Exception:  # noqa: BLE001
            return []
        return [str(value) for value in palette]

    def _invalidate_final(self, project: dict[str, Any]) -> None:
        project["finalFile"] = ""
        project["finalDuration"] = 0
        project["finalHasAudio"] = False
        project["coverFile"] = ""
        project["coverBiliFile"] = ""
        project["subtitled"] = False
        project["subtitleError"] = ""
        project["composeError"] = ""

    def _push_take(self, shot: dict[str, Any]) -> None:
        """把当前主成片挪进历史 Take，再清空主成片指针。"""
        video_id = str(shot.get("videoId") or "")
        if not video_id:
            return
        takes = [item for item in (shot.get("takes") or []) if isinstance(item, dict)]
        if any(str(item.get("videoId")) == video_id for item in takes):
            shot["videoId"] = ""
            shot["videoFile"] = ""
            return
        used = {str(item.get("id") or "") for item in takes}
        number = len(takes) + 1
        take_id = f"t{number:02d}"
        while take_id in used:
            number += 1
            take_id = f"t{number:02d}"
        takes.append(
            {
                "id": take_id,
                "videoId": video_id,
                "videoFile": str(shot.get("videoFile") or ""),
                "duration": _clamp_int(shot.get("duration"), 5, 1, 60),
                "created": _iso_now(),
                "trashed": False,
            }
        )
        shot["takes"] = takes[-8:]
        shot["videoId"] = ""
        shot["videoFile"] = ""

    def generate_shot_image(
        self, project_id: str, shot_id: str, count: int = 1
    ) -> dict[str, Any]:
        """出一镜的首帧候选。

        ``count=1`` 是「重出首帧」：新图直接选中，旧图留在候选里可切回；
        ``count=2–4`` 会按项目画风色板打分，默认选分最高的一张。
        """
        with self.lock:
            project = self._load(project_id)
            shot = self._find_shot(project, shot_id)
            count = _clamp_int(count, 1, 1, 4)
            settings = self.config.load_settings()
            ratio = RATIOS[project["ratio"]]
            title = f"{project['title']} · {shot['id']}"
            palette = self._style_palette(project)
            generated: list[dict[str, Any]] = []
            for _ in range(count):
                result = self.images.generate(
                    prompt=self._image_prompt(project, shot),
                    prompt_id=None,
                    model=str(settings["image_model"]),
                    size=str(ratio["imageSize"]),
                    watermark=False,
                    title_suffix="短视频首帧",
                    extra_tags=["短视频", project_id, shot["id"]],
                    style_key=project["styleKey"],
                    title_override=title,
                    reference_image_ids=self._cast_reference_ids(project, shot),
                )
                for image in result.get("images") or []:
                    image_id = str(image.get("id") or "")
                    if not image_id:
                        continue
                    asset = self.library.get_image(image_id)
                    path = self.config.images_dir / asset.file if asset is not None else None
                    score, note = self._color_score(path, palette)
                    generated.append(
                        {
                            "imageId": image_id,
                            "score": score,
                            "scoreNote": note,
                            "created": _iso_now(),
                        }
                    )
            if not generated:
                raise ProviderError("出图通道没有返回可保存的图片。", status=502)
            candidates = [
                entry for entry in (shot.get("imageCandidates") or []) if isinstance(entry, dict)
            ]
            seen = {str(entry.get("imageId") or "") for entry in candidates}
            for entry in generated:
                image_id = str(entry.get("imageId") or "")
                if not image_id or image_id in seen:
                    continue
                candidates.append(entry)
                seen.add(image_id)
            shot["imageCandidates"] = candidates[-8:]
            current = str(shot.get("imageId") or "")
            if not current or count >= 2:
                selected = str(max(generated, key=lambda entry: float(entry["score"]))["imageId"])
            else:
                selected = str(generated[-1]["imageId"])
            if selected != current:
                self._push_take(shot)
                shot["imageId"] = selected
            shot["taskId"] = ""
            shot["status"] = "image" if shot.get("imageId") else "pending"
            shot["error"] = ""
            auditor = self._review_auditor()
            shot["reviewStatus"] = "pending" if auditor else ""
            shot["reviewIssues"] = []
            shot["reviewSummary"] = ""
            shot["reviewError"] = ""
            shot["reviewImageId"] = ""
            shot["reviewedAt"] = ""
            shot["reviewApprovedAt"] = ""
            project["status"] = "frames"
            self._invalidate_final(project)
            self._save(project)
            self._record_cost(
                "image",
                project_id,
                provider="ark",
                model=str(settings["image_model"]),
                units=len(generated),
                scene_id=shot_id,
                label="短视频首帧",
            )
            if auditor:
                try:
                    return self.review_shot_image(project_id, shot_id)
                except Exception as exc:  # noqa: BLE001 - 审图失败不能把图丢掉
                    project = self._load(project_id)
                    failed = self._find_shot(project, shot_id)
                    failed["reviewStatus"] = "pending"
                    failed["reviewError"] = f"{type(exc).__name__}: {exc}"[:600]
                    self._save(project)
            return self._public(self._load(project_id))

    def select_shot_image(self, project_id: str, shot_id: str, image_id: str) -> dict[str, Any]:
        with self.lock:
            project = self._load(project_id)
            shot = self._find_shot(project, shot_id)
            image_id = str(image_id or "").strip()
            candidates = {
                str(entry.get("imageId") or "")
                for entry in (shot.get("imageCandidates") or [])
                if isinstance(entry, dict)
            }
            if image_id not in candidates:
                raise ValueError("这张图不在该镜头的候选里")
            if shot.get("status") in {"queued", "running"}:
                raise ValueError("这一镜的视频任务还在跑；等状态刷新后再换首帧。")
            if image_id == str(shot.get("imageId") or ""):
                return self._public(project)
            self._push_take(shot)
            shot["imageId"] = image_id
            shot["taskId"] = ""
            shot["status"] = "image"
            shot["error"] = ""
            auditor = self._review_auditor()
            shot["reviewStatus"] = "pending" if auditor else ""
            shot["reviewIssues"] = []
            shot["reviewSummary"] = ""
            shot["reviewError"] = ""
            shot["reviewImageId"] = ""
            shot["reviewedAt"] = ""
            shot["reviewApprovedAt"] = ""
            project["status"] = "frames"
            self._invalidate_final(project)
            self._save(project)
            return self._public(self._load(project_id))

    # ------------------------------------------------------------------
    # 3. videos
    # ------------------------------------------------------------------
    def start_shot_video(self, project_id: str, shot_id: str) -> dict[str, Any]:
        with self.lock:
            project = self._load(project_id)
            shot = self._find_shot(project, shot_id)
            if not shot.get("imageId"):
                raise ValueError("这一镜还没有首帧，先生成画面")
            review_status = str(shot.get("reviewStatus") or "")
            if review_status and review_status != "approved":
                if review_status == "fail":
                    raise ValueError("这一镜的首帧审查不通过；先按审查意见重出首帧，再审图。")
                if review_status == "warn":
                    raise ValueError("这一镜的首帧审查有提醒；人工确认后点「通过」，再生成视频。")
                if review_status == "pass":
                    raise ValueError("这一镜的首帧审查已通过，但还没人工确认；点「通过」后再生成视频。")
                raise ValueError("这一镜的首帧还没审图；先点「审图」，人工确认通过后再生成视频。")
            image = self.library.get_image(str(shot["imageId"]))
            project_style = normalize_style_key(project.get("styleKey"))
            raw_image_style = str(getattr(image, "style_key", "") or "").strip() if image else ""
            image_style = normalize_style_key(raw_image_style) if raw_image_style else ""
            if project_style and image_style and project_style != image_style:
                raise ValueError(
                    f"这一镜的首帧是「{resolve_style(image_style).get('label') or image_style}」画风，"
                    f"项目现在是「{resolve_style(project_style).get('label') or project_style}」；"
                    "先重出首帧再生成视频。"
                )
            if shot.get("status") in {"queued", "running"}:
                raise ValueError("这一镜的视频任务还在跑；先刷新状态，等它结束。")
            info = shorts_check.shot_floor(shot)
            if info["floor"] > _clamp_int(shot.get("duration"), 5, 4, 12):
                raise ValueError(
                    f"这一镜只有 {shot.get('duration')} 秒，但至少需要 {info['floor']} 秒"
                    f"（{info['reason']}）；先加时长再生成。"
                )
            settings = self.config.load_settings()
            result = self.videos.create(
                image_id=str(shot["imageId"]),
                prompt=self._video_prompt(project, shot),
                model=str(settings["video_model"]),
                resolution=str(settings.get("default_video_resolution") or "720p"),
                duration=int(shot["duration"]),
                ratio="adaptive",
                generate_audio=parse_bool(project.get("generateAudio"), True),
                watermark=False,
            )
            # 新任务创建成功后再把旧主成片挪进历史 Take：创建失败时不丢旧片。
            self._push_take(shot)
            shot["taskId"] = str(result.get("id") or "")
            shot["status"] = "queued" if str(result.get("status")) in {"queued", "pending"} else str(result.get("status") or "queued")
            shot["error"] = ""
            project["status"] = "videos"
            project["finalFile"] = ""
            self._save(project)
            self._record_cost(
                "video",
                project_id,
                provider="ark",
                model=str(settings["video_model"]),
                units=1,
                scene_id=shot_id,
                label="短视频镜头",
                metadata={"seconds": int(shot["duration"])},
            )
            jobs = getattr(self, "jobs", None)
            task_id = str(result.get("id") or "")
            if jobs is not None and task_id:
                jobs.enqueue(
                    "short_video",
                    {"projectId": project_id, "taskId": task_id},
                    idempotency_key=f"shorts:{project_id}:{task_id}",
                    provider_task_id=task_id,
                )
            return self._public(self._load(project_id))

    def poll(self, project_id: str) -> dict[str, Any]:
        with self.lock:
            project = self._load(project_id)
            changed = False
            for shot in project.get("shots", []):
                task_id = str(shot.get("taskId") or "")
                if not task_id or shot.get("status") in {"succeeded", "failed"}:
                    continue
                try:
                    task = self.videos.get_or_refresh(task_id)
                except ProviderError as exc:
                    shot["status"] = "failed"
                    shot["error"] = exc.message
                    changed = True
                    continue
                status = str(task.get("status") or "queued")
                shot["status"] = status if status in {"queued", "running", "succeeded", "failed", "expired"} else "running"
                if status == "succeeded":
                    video = task.get("video") if isinstance(task.get("video"), dict) else {}
                    video_id = str(video.get("id") or "")
                    if not video_id:
                        shot["status"] = "failed"
                        shot["error"] = "上游已完成，但没有拿到本地视频记录；请重试。"
                        changed = True
                        continue
                    if shot.get("videoId") and str(shot["videoId"]) != video_id:
                        self._push_take(shot)
                    shot["videoId"] = video_id
                    shot["videoFile"] = str(video.get("file") or "")
                    shot["status"] = "succeeded"
                    shot["error"] = ""
                elif status in {"failed", "expired"}:
                    shot["status"] = "failed"
                    shot["error"] = str(task.get("error") or "视频生成失败")[:600]
                else:
                    shot["error"] = ""
                changed = True
            if changed:
                if any(shot.get("status") in {"queued", "running"} for shot in project.get("shots", [])):
                    project["status"] = "videos"
                elif all(shot.get("status") == "succeeded" for shot in project.get("shots", [])):
                    project["status"] = "videos"
                self._save(project)
            return self._public(self._load(project_id))

    # ------------------------------------------------------------------
    # 3b. takes（历史成片 / 回收站）
    # ------------------------------------------------------------------
    def _find_take(self, shot: dict[str, Any], take_id: str) -> dict[str, Any]:
        for take in shot.get("takes") or []:
            if isinstance(take, dict) and str(take.get("id")) == str(take_id):
                return take
        raise KeyError("Take 不存在")

    def _save_take_change(self, project_id: str, project: dict[str, Any]) -> dict[str, Any]:
        self._invalidate_final(project)
        self._save(project)
        return self._public(self._load(project_id))

    def trash_take(self, project_id: str, shot_id: str, take_id: str) -> dict[str, Any]:
        with self.lock:
            project = self._load(project_id)
            shot = self._find_shot(project, shot_id)
            take = self._find_take(shot, take_id)
            if str(take.get("videoId")) == str(shot.get("videoId") or ""):
                raise ValueError("这是当前主成片；先换一条 Take 做主片，再把它放进回收站。")
            take["trashed"] = True
            return self._save_take_change(project_id, project)

    def restore_take(self, project_id: str, shot_id: str, take_id: str) -> dict[str, Any]:
        with self.lock:
            project = self._load(project_id)
            shot = self._find_shot(project, shot_id)
            take = self._find_take(shot, take_id)
            take["trashed"] = False
            return self._save_take_change(project_id, project)

    def set_primary_take(self, project_id: str, shot_id: str, take_id: str) -> dict[str, Any]:
        with self.lock:
            project = self._load(project_id)
            shot = self._find_shot(project, shot_id)
            take = self._find_take(shot, take_id)
            if take.get("trashed"):
                raise ValueError("这条 Take 在回收站里；先还原再设为主片。")
            selected_video = str(take.get("videoId") or "")
            if not selected_video:
                raise ValueError("这条 Take 没有可用的视频")
            current_video = str(shot.get("videoId") or "")
            if current_video:
                # 交换：选中的 Take 位置留成当前主片，主片换成选中的。
                take["videoId"] = current_video
                take["videoFile"] = str(shot.get("videoFile") or "")
                take["duration"] = _clamp_int(shot.get("duration"), 5, 1, 60)
                take["created"] = _iso_now()
            else:
                shot["takes"] = [
                    item for item in (shot.get("takes") or [])
                    if not (isinstance(item, dict) and str(item.get("id")) == str(take.get("id")))
                ]
            shot["videoId"] = selected_video
            shot["videoFile"] = str(take.get("videoFile") or "")
            shot["taskId"] = ""
            shot["status"] = "succeeded"
            shot["error"] = ""
            project["status"] = "videos"
            return self._save_take_change(project_id, project)

    # ------------------------------------------------------------------
    # 4. compose
    # ------------------------------------------------------------------
    def _probe_media(self, path: Path) -> tuple[bool, float]:
        ffprobe = shutil.which("ffprobe")
        if not ffprobe:
            ffmpeg = shutil.which("ffmpeg")
            if not ffmpeg:
                return False, 0.0
            result = subprocess.run(
                [ffmpeg, "-hide_banner", "-i", str(path)],
                capture_output=True,
                text=True,
                timeout=30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            text = result.stderr or ""
            match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
            duration = 0.0
            if match:
                hours, minutes, seconds = match.groups()
                duration = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
            return "Audio:" in text, duration
        result = subprocess.run(
            [
                ffprobe, "-v", "error",
                "-show_entries", "stream=codec_type",
                "-show_entries", "format=duration",
                "-of", "json",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode != 0:
            return False, 0.0
        try:
            payload = json.loads(result.stdout or "{}")
        except json.JSONDecodeError:
            return False, 0.0
        has_audio = any(
            isinstance(stream, dict) and stream.get("codec_type") == "audio"
            for stream in payload.get("streams", [])
        )
        try:
            duration = float((payload.get("format") or {}).get("duration") or 0)
        except (TypeError, ValueError):
            duration = 0.0
        return has_audio, duration

    @staticmethod
    def _srt_time(seconds: float) -> str:
        total_ms = max(0, int(round(float(seconds) * 1000)))
        hours = total_ms // 3_600_000
        minutes = (total_ms % 3_600_000) // 60_000
        whole = (total_ms % 60_000) // 1000
        millis = total_ms % 1000
        return f"{hours:02d}:{minutes:02d}:{whole:02d},{millis:03d}"

    @staticmethod
    def _subtitle_text(value: Any) -> str:
        text = re.sub(r"\s+", " ", str(value or "")).strip()
        # 剧本里的「老板：」「阿强：」只用于提示视频模型说话人，
        # 不烧进字幕；否则画面像把剧本贴了上去。
        text = re.sub(r"(^|[。！？…；\s])([^：:。！？…；\s]{1,16})[：:]", r"\1", text)
        return text.strip()

    @staticmethod
    def _narration_chunks(text: str) -> list[str]:
        """按句号/问号/叹号切字幕，不把一整段旁白压成一条长字幕。"""
        clean = re.sub(r"\s+", " ", str(text or "")).strip()
        if not clean:
            return []
        parts = re.findall(r"[^。！？；…]+[。！？；…]?", clean)
        chunks = [part.strip() for part in parts if part.strip()]
        return chunks or [clean]

    def _subtitle_tracks(
        self, shots: list[dict[str, Any]], durations: list[float]
    ) -> tuple[str, str]:
        narration_lines: list[str] = []
        onscreen_lines: list[str] = []
        cursor = 0.0
        for shot, duration in zip(shots, durations):
            actual = max(0.4, float(duration))
            narration = self._subtitle_text(shot.get("narration"))
            on_screen = self._subtitle_text(shot.get("onScreenText"))
            if narration:
                chunks = self._narration_chunks(narration)
                weights = [max(0.5, line_seconds(chunk)) for chunk in chunks]
                total_weight = sum(weights) or 1.0
                usable = max(0.6, actual - 0.2)
                # 只往小里压，不把短句拉长：旁白念完就收，剩下的时间留给画面。
                scale = min(1.0, usable / total_weight)
                offset = 0.06
                for chunk, weight in zip(chunks, weights):
                    span = max(0.55, weight * scale)
                    start = cursor + offset
                    end = min(cursor + actual - 0.06, start + span)
                    if end <= start + 0.12:
                        break
                    narration_lines.append(
                        f"{len(narration_lines) + 1}\n"
                        f"{self._srt_time(start)} --> {self._srt_time(end)}\n"
                        f"{self._wrap_subtitle(chunk, 16)}\n"
                    )
                    offset = end - cursor + 0.06
            if on_screen:
                onscreen_lines.append(
                    f"{len(onscreen_lines) + 1}\n"
                    f"{self._srt_time(cursor + 0.05)} --> {self._srt_time(cursor + min(actual - 0.05, 4.5))}\n"
                    f"{self._wrap_subtitle(on_screen, 10)}\n"
                )
            cursor += actual
        return "\n".join(narration_lines), "\n".join(onscreen_lines)

    @staticmethod
    def _wrap_subtitle(text: str, width: int) -> str:
        text = re.sub(r"\s+", " ", str(text or "")).strip()
        if len(text) <= width:
            return text
        lines = [text[index:index + width] for index in range(0, len(text), width)]
        return "\n".join(lines[:3])

    def compose(self, project_id: str, *, subtitles: bool = True) -> dict[str, Any]:
        with self.lock:
            project = self._load(project_id)
            shots = list(project.get("shots") or [])
            if not shots:
                raise ValueError("还没有分镜，先生成脚本")
            missing = [shot for shot in shots if shot.get("status") != "succeeded" or not shot.get("videoId")]
            if missing:
                names = "、".join(str(shot.get("id")) for shot in missing[:6])
                raise ValueError(f"还有 {len(missing)} 镜没有生成完成（{names}），不能合成")
            ffmpeg = shutil.which("ffmpeg")
            if not ffmpeg:
                raise ValueError("没有找到 ffmpeg，请先安装并加入 PATH")
            media_dir = self._media_dir(project_id)
            ratio = RATIOS[project["ratio"]]
            width, height = int(ratio["width"]), int(ratio["height"])
            inputs: list[str] = []
            filters: list[str] = []
            durations: list[float] = []
            audio_flags: list[bool] = []
            any_audio = False
            for index, shot in enumerate(shots):
                video = self.library.get_video(str(shot.get("videoId") or ""))
                if not video:
                    raise ValueError(f"镜头 {shot.get('id')} 的视频文件不在影像库里，请重新生成")
                path = self.config.videos_dir / video.file
                if not path.is_file():
                    raise ValueError(f"镜头 {shot.get('id')} 的视频文件缺失：{video.file}")
                has_audio, duration = self._probe_media(path)
                if duration <= 0:
                    duration = float(shot.get("duration") or 5)
                durations.append(duration)
                audio_flags.append(has_audio)
                any_audio = any_audio or has_audio
                inputs.extend(["-i", str(path)])
                filters.append(
                    f"[{index}:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
                    f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=24[v{index}]"
                )
            total_duration = sum(durations)
            audio_settings = project.get("audio") if isinstance(project.get("audio"), dict) else {}
            music_path = self._music_path(project)
            music_index = len(shots)
            if music_path:
                inputs.extend(["-stream_loop", "-1", "-i", str(music_path)])
            try:
                music_gain = max(-40.0, min(0.0, float(audio_settings.get("musicGainDb", -18))))
            except (TypeError, ValueError):
                music_gain = -18.0
            music_ducking = parse_bool(audio_settings.get("musicDucking"), True)
            want_loudness = parse_bool(audio_settings.get("loudness"), True)
            master_chain = "loudnorm=I=-16:TP=-1.5:LRA=11,alimiter=limit=0.891:level=false"
            if not want_loudness:
                master_chain = "alimiter=limit=0.891:level=false"
            music_filter = (
                f"[{music_index}:a]atrim=duration={total_duration:.3f},asetpts=PTS-STARTPTS,"
                f"aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"volume={music_gain:g}dB[bgm]"
            )
            if any_audio:
                for index, duration in enumerate(durations):
                    if audio_flags[index]:
                        filters.append(
                            f"[{index}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[a{index}]"
                        )
                    else:
                        filters.append(
                            f"anullsrc=channel_layout=stereo:sample_rate=48000,"
                            f"atrim=duration={duration:.3f},asetpts=PTS-STARTPTS[a{index}]"
                        )
                concat_inputs = "".join(f"[v{index}][a{index}]" for index in range(len(shots)))
                filters.append(f"{concat_inputs}concat=n={len(shots)}:v=1:a=1[outv][outa]")
                if music_path:
                    filters.append(music_filter)
                    if music_ducking:
                        filters.append("[outa]asplit=2[voice][sc]")
                        filters.append(
                            "[bgm][sc]sidechaincompress=threshold=0.01:ratio=8:attack=20:release=500[bgmduck]"
                        )
                        filters.append(
                            "[voice][bgmduck]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[premix]"
                        )
                    else:
                        filters.append(
                            "[outa][bgm]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[premix]"
                        )
                    filters.append(f"[premix]{master_chain},aresample=48000[aout]")
                else:
                    filters.append(f"[outa]{master_chain},aresample=48000[aout]")
                map_args = ["-map", "[outv]", "-map", "[aout]", "-c:a", "aac", "-b:a", "192k"]
            elif music_path:
                concat_inputs = "".join(f"[v{index}]" for index in range(len(shots)))
                filters.append(f"{concat_inputs}concat=n={len(shots)}:v=1:a=0[outv]")
                filters.append(music_filter)
                filters.append(f"[bgm]{master_chain},aresample=48000[aout]")
                map_args = ["-map", "[outv]", "-map", "[aout]", "-c:a", "aac", "-b:a", "192k"]
            else:
                concat_inputs = "".join(f"[v{index}]" for index in range(len(shots)))
                filters.append(f"{concat_inputs}concat=n={len(shots)}:v=1:a=0[outv]")
                map_args = ["-map", "[outv]", "-an"]
            temp = media_dir / ".final.tmp.mp4"
            output = media_dir / "final.mp4"
            command = [
                ffmpeg,
                "-hide_banner",
                "-loglevel", "error",
                "-y",
                *inputs,
                "-filter_complex", ";".join(filters),
                *map_args,
                "-c:v", "libx264",
                "-preset", "veryfast",
                "-crf", "20",
                "-pix_fmt", "yuv420p",
                "-movflags", "+faststart",
                str(temp),
            ]
            try:
                result = subprocess.run(
                    command,
                    capture_output=True,
                    text=True,
                    timeout=1200,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except subprocess.TimeoutExpired as exc:
                raise ValueError("ffmpeg 合成超时") from exc
            if result.returncode != 0 or not temp.exists():
                raise ValueError(f"ffmpeg 合成失败：{clip_text(result.stderr or '未知错误', 500)}")
            narration_srt, onscreen_srt = ("", "")
            if subtitles:
                narration_srt, onscreen_srt = self._subtitle_tracks(shots, durations)
            subtitle_error = ""
            subtitled = False
            if subtitles and (narration_srt or onscreen_srt):
                if narration_srt:
                    (media_dir / "subtitles.srt").write_text(narration_srt, encoding="utf-8-sig")
                if onscreen_srt:
                    (media_dir / "onscreen.srt").write_text(onscreen_srt, encoding="utf-8-sig")
                style_bottom = (
                    "FontName=Microsoft YaHei,FontSize=20,"
                    "PrimaryColour=&H00FFFFFF,OutlineColour=&H80000000,"
                    "BackColour=&H80000000,Outline=2,Shadow=0,MarginV=56,Alignment=2"
                )
                style_top = (
                    "FontName=Microsoft YaHei,FontSize=30,"
                    "PrimaryColour=&H00F5EAD6,OutlineColour=&H90000000,"
                    "BackColour=&H90000000,Outline=3,Shadow=0,MarginV=120,Alignment=8"
                )
                filters_v: list[str] = []
                if narration_srt:
                    filters_v.append(f"subtitles=subtitles.srt:force_style='{style_bottom}'")
                if onscreen_srt:
                    filters_v.append(f"subtitles=onscreen.srt:force_style='{style_top}'")
                burn = [
                    ffmpeg,
                    "-hide_banner",
                    "-loglevel", "error",
                    "-y",
                    "-i", str(temp),
                    "-vf", ",".join(filters_v),
                    "-c:v", "libx264",
                    "-preset", "veryfast",
                    "-crf", "20",
                    "-pix_fmt", "yuv420p",
                    "-c:a", "aac",
                    "-b:a", "192k",
                    "-movflags", "+faststart",
                    str(output),
                ]
                burned = None
                try:
                    burned = subprocess.run(
                        burn,
                        cwd=str(media_dir),
                        capture_output=True,
                        text=True,
                        timeout=1200,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                except subprocess.TimeoutExpired:
                    burned = None
                if burned is not None and burned.returncode == 0 and output.exists():
                    subtitled = True
                    try:
                        temp.unlink()
                    except OSError:
                        pass
                else:
                    subtitle_error = clip_text(
                        (burned.stderr if burned is not None else "") or "字幕烧录超时",
                        300,
                    )
            if not subtitled:
                if output.exists():
                    output.unlink()
                temp.replace(output)
            cover = self._extract_cover(ffmpeg, output, media_dir / "cover.jpg", ratio["coverSize"])
            bili_size = (1146, 717)
            cover_bili = self._extract_cover(ffmpeg, output, media_dir / "cover_bili.jpg", bili_size)
            project["finalFile"] = "final.mp4"
            project["finalDuration"] = round(total_duration, 2)
            project["finalHasAudio"] = bool(any_audio or music_path)
            project["musicApplied"] = bool(music_path)
            project["subtitled"] = subtitled
            project["subtitleError"] = subtitle_error
            project["composeError"] = ""
            project["coverFile"] = "cover.jpg" if cover else ""
            project["coverBiliFile"] = "cover_bili.jpg" if cover_bili else ""
            project["status"] = "composed"
            self._save(project)
            return self._public(self._load(project_id))

    # ------------------------------------------------------------------
    # 4b. music / preflight / costs
    # ------------------------------------------------------------------
    def music_options(self) -> list[dict[str, Any]]:
        """``vault/music/`` 下可用的 BGM；只列文件名与大小，不读内容。"""
        root = self.config.vault_dir / "music"
        items: list[dict[str, Any]] = []
        if not root.is_dir():
            return items
        allowed = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}
        for path in sorted(root.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in allowed:
                continue
            try:
                size = path.stat().st_size
            except OSError:
                continue
            items.append(
                {
                    "file": path.relative_to(self.config.vault_dir).as_posix(),
                    "name": path.name,
                    "size": size,
                }
            )
        return items[:200]

    def _music_path(self, project: dict[str, Any]) -> Path | None:
        audio = project.get("audio") if isinstance(project.get("audio"), dict) else {}
        value = str(audio.get("musicFile") or "").strip()
        if not value:
            return None
        if not value.startswith("music/"):
            value = f"music/{value}"
        root = self.config.vault_dir.resolve()
        candidate = (root / value).resolve()
        if candidate != root and root not in candidate.parents:
            raise ValueError("BGM 路径必须位于 vault 内")
        if not candidate.is_file():
            raise ValueError(f"BGM 文件不存在：{value}")
        return candidate

    def _image_index(self, project: dict[str, Any]) -> dict[str, dict[str, Any]]:
        index: dict[str, dict[str, Any]] = {}
        for shot in project.get("shots") or []:
            if not isinstance(shot, dict):
                continue
            for entry in shot.get("imageCandidates") or []:
                if not isinstance(entry, dict):
                    continue
                image_id = str(entry.get("imageId") or "")
                if not image_id:
                    continue
                asset = self.library.get_image(image_id)
                raw_style = str(getattr(asset, "style_key", "") or "") if asset is not None else ""
                index[image_id] = {
                    "exists": asset is not None,
                    "styleKey": normalize_style_key(raw_style) if raw_style.strip() else "",
                }
        return index

    def check(self, project_id: str, stage: str = "script") -> dict[str, Any]:
        """三级体检：脚本（还没花钱）/ 生成（出视频前）/ 交付（发布前）。"""
        with self.lock:
            project = self._load(project_id)
            key = str(stage or "script").strip().lower()
            if key in {"generation", "video", "shots"}:
                report = shorts_check.audit_generation(project, self._image_index(project))
            elif key in {"delivery", "publish", "final"}:
                media_dir = self.config.shorts_dir / project_id
                files = {
                    "final": (media_dir / str(project.get("finalFile") or "final.mp4")).is_file(),
                    "cover": (media_dir / str(project.get("coverFile") or "cover.jpg")).is_file(),
                    "coverBili": (media_dir / str(project.get("coverBiliFile") or "cover_bili.jpg")).is_file(),
                    "subtitles": (media_dir / "subtitles.srt").is_file() or bool(project.get("subtitled")),
                    "package": (media_dir / "publish" / "video.mp4").is_file(),
                }
                report = shorts_check.audit_delivery(
                    project, files, final_duration=float(project.get("finalDuration") or 0)
                )
            else:
                report = shorts_check.audit_script(project)
            report["projectId"] = project_id
            return report

    @staticmethod
    def _extract_cover(ffmpeg: str, video: Path, target: Path, size: tuple[int, int]) -> bool:
        width, height = size
        command = [
            ffmpeg,
            "-hide_banner",
            "-loglevel", "error",
            "-y",
            "-ss", "0.25",
            "-i", str(video),
            "-frames:v", "1",
            "-vf",
            f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height}",
            "-q:v", "2",
            str(target),
        ]
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=120,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired:
            return False
        return result.returncode == 0 and target.is_file()

    # ------------------------------------------------------------------
    # 5. publish package
    # ------------------------------------------------------------------
    def publish_texts(self, project: dict[str, Any]) -> dict[str, Any]:
        title = _clean_text(project.get("title"), 80) or "AI 短视频"
        caption = _clean_text(project.get("caption"), 1000)
        if not caption:
            caption = _clean_text(project.get("hook") or project.get("topic"), 160)
        hashtags = _normalize_hashtags(project.get("hashtags"))
        desc = caption
        if hashtags:
            desc = (desc + "\n\n" + " ".join(f"#{tag}" for tag in hashtags)).strip()
        douyin_text = clip_text(f"{caption} " + " ".join(f"#{tag}" for tag in hashtags), 1000)
        return {
            "title": title,
            "caption": caption,
            "description": desc,
            "tags": hashtags,
            "douyinText": douyin_text,
        }

    def prepare_publish(self, project_id: str) -> dict[str, Any]:
        with self.lock:
            project = self._load(project_id)
            media_dir = self._media_dir(project_id)
            final = media_dir / str(project.get("finalFile") or "final.mp4")
            if not final.is_file():
                raise ValueError("还没有合成成片，先点「合成短片」")
            package_dir = media_dir / "publish"
            package_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(final, package_dir / "video.mp4")
            for name in ("cover.jpg", "cover_bili.jpg", "subtitles.srt", "onscreen.srt"):
                source = media_dir / name
                if source.is_file():
                    shutil.copy2(source, package_dir / name)
            texts = self.publish_texts(project)
            (package_dir / "title.txt").write_text(texts["title"] + "\n", encoding="utf-8")
            (package_dir / "caption.txt").write_text(texts["caption"] + "\n", encoding="utf-8")
            (package_dir / "tags.txt").write_text("\n".join(texts["tags"]) + "\n", encoding="utf-8")
            files = {
                "final": (package_dir / "video.mp4").is_file(),
                "cover": (package_dir / "cover.jpg").is_file(),
                "coverBili": (package_dir / "cover_bili.jpg").is_file(),
                "subtitles": (package_dir / "subtitles.srt").is_file() or bool(project.get("subtitled")),
                "package": True,
            }
            delivery = shorts_check.audit_delivery(
                project, files, final_duration=float(project.get("finalDuration") or 0)
            )
            manifest_files = [
                {"name": path.name, "size": path.stat().st_size}
                for path in sorted(package_dir.glob("*"))
                if path.is_file() and path.name != "manifest.json"
            ]
            metadata = {
                "projectId": project["id"],
                "title": texts["title"],
                "caption": texts["caption"],
                "description": texts["description"],
                "tags": texts["tags"],
                "douyinText": texts["douyinText"],
                "ratio": project["ratio"],
                "duration": project.get("finalDuration"),
                "audio": project.get("audio") or {},
                "musicApplied": bool(project.get("musicApplied")),
                "preflight": {
                    "ok": delivery["ok"],
                    "counts": delivery["counts"],
                    "issues": delivery["issues"],
                },
                "files": manifest_files,
                "shots": [
                    {
                        "id": shot.get("id"),
                        "duration": shot.get("duration"),
                        "narration": shot.get("narration"),
                        "onScreenText": shot.get("onScreenText"),
                        "videoId": shot.get("videoId"),
                        "takes": len(shot.get("takes") or []),
                    }
                    for shot in project.get("shots", [])
                ],
                "generatedAt": _iso_now(),
                "source": "Banzhuan Short Video Pipeline",
            }
            atomic_write_json(package_dir / "metadata.json", metadata)
            atomic_write_json(
                package_dir / "manifest.json",
                {
                    "projectId": project["id"],
                    "title": texts["title"],
                    "ratio": project["ratio"],
                    "duration": project.get("finalDuration"),
                    "audio": project.get("audio") or {},
                    "musicApplied": bool(project.get("musicApplied")),
                    "preflight": metadata["preflight"],
                    "files": manifest_files,
                    "generatedAt": _iso_now(),
                },
            )
            project["publish"] = project.get("publish") if isinstance(project.get("publish"), dict) else {}
            project["publish"]["package"] = {
                "path": str(package_dir),
                "preparedAt": _iso_now(),
            }
            project["status"] = "ready" if project.get("status") == "composed" else project.get("status")
            self._save(project)
            result = self._public(self._load(project_id))
            result["package"] = {
                "path": str(package_dir),
                "video": str(package_dir / "video.mp4"),
                "cover": str(package_dir / "cover.jpg") if (package_dir / "cover.jpg").is_file() else "",
                "coverBili": str(package_dir / "cover_bili.jpg") if (package_dir / "cover_bili.jpg").is_file() else "",
                "metadata": str(package_dir / "metadata.json"),
                "manifest": str(package_dir / "manifest.json"),
                "texts": texts,
            }
            result["preflight"] = delivery
            return result

    def record_publish(self, project_id: str, platform: str, record: dict[str, Any]) -> None:
        with self.lock:
            project = self._load(project_id)
            publish = project.get("publish") if isinstance(project.get("publish"), dict) else {}
            publish[platform] = record
            project["publish"] = publish
            if record.get("ok"):
                project["status"] = "published"
            self._save(project)

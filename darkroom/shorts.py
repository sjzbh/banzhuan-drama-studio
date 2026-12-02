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

from .config import Config
from .errors import ProviderError
from .looks import look_text
from .providers import ArkClient, DeepSeekClient, ImageGenerationService, VideoTaskService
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
2. 每镜时长 4-10 秒，镜头数按目标总时长分配；镜头之间是连续的短片，不是 PPT。
3. narration 是旁白/台词，口语、短句，念出来自然；没有旁白就留空。
4. onScreenText 是画面上的大字（不超过 14 个字），没有就留空；不要和旁白重复。
5. imagePrompt 只写「这一帧里看得见的东西」：主体、动作、环境、光线、景别、构图。不写画风词（系统会统一追加画风），不写镜头运动，不写心理活动，不写文字/水印。
6. videoPrompt 写「从这一帧开始怎么动」：人物动作、镜头运动、节奏、环境变化；不要换场景、不要切镜、不要新增人物。
7. shot 的 imagePrompt 和 videoPrompt 必须能独立成立；不要互相引用「同上」。
8. 不要出现真实名人、真实品牌、可识别的地标；不要写平台审核敏感内容。
9. hashtags 给 3-6 个，不带 # 也可以，系统会补。
10. caption 是发布文案，120 字以内，口语，不要标题党式惊叹号堆叠。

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
    return tags[:6]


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
    ) -> None:
        self.config = config
        self.library = library
        self.images = image_service or ImageGenerationService(library, config)
        self.videos = video_service or VideoTaskService(library, config)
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

    # ------------------------------------------------------------------
    # normalization / public view
    # ------------------------------------------------------------------
    def _normalize_project(self, raw: dict[str, Any]) -> dict[str, Any]:
        project = dict(raw)
        project_id = str(project.get("id") or "")
        if not PROJECT_ID_RE.match(project_id):
            raise ValueError("短视频项目编号无效")
        project["id"] = project_id
        project["title"] = _clean_text(project.get("title"), 60) or _default_title(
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
        project["caption"] = _clean_text(project.get("caption"), 600)
        project["hashtags"] = _normalize_hashtags(project.get("hashtags"))
        project["platforms"] = [
            item for item in split_list(project.get("platforms"))
            if item in PLATFORM_LABELS
        ] or ["bilibili", "douyin"]
        project["generateAudio"] = parse_bool(project.get("generateAudio"), True)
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
        status = str(shot.get("status") or "pending")
        shot["status"] = status if status in {
            "pending", "image", "queued", "running", "succeeded", "failed"
        } else "pending"
        return shot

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
        return item

    def _public(self, project: dict[str, Any]) -> dict[str, Any]:
        data = dict(project)
        data["cast"] = [self._cast_public(member) for member in project.get("cast", [])]
        data["shots"] = [self._shot_public(project, shot) for shot in project.get("shots", [])]
        duration = sum(int(shot.get("duration") or 5) for shot in project.get("shots", []))
        video_seconds = sum(
            int(shot.get("duration") or 5)
            for shot in project.get("shots", [])
            if shot.get("status") == "succeeded"
        )
        data["stats"] = {
            "shots": len(project.get("shots", [])),
            "plannedSeconds": duration,
            "videoSeconds": video_seconds,
            "images": sum(1 for shot in project.get("shots", []) if shot.get("imageId")),
            "videos": sum(1 for shot in project.get("shots", []) if shot.get("videoId")),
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
                "title": _clean_text(data.get("title"), 60) or _default_title(topic),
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
            for key, limit in (("title", 60), ("topic", 500), ("hook", 200), ("caption", 600)):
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
        if str(settings.get("text_provider") or "deepseek") == "ark":
            return ArkClient(self.config), model or str(settings["text_model"]), "ark"
        return DeepSeekClient(self.config), model or str(settings["deepseek_model"]), "deepseek"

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
                    "status": "pending",
                    "error": "",
                }
            )
        if len(shots) < 2:
            raise ValueError("文本模型只返回了 1 个镜头，短视频至少需要 2 个镜头")
        title = _clean_text(data.get("title"), 60) or project.get("title") or _default_title(project.get("topic", ""))
        hook = _clean_text(data.get("hook"), 200)
        caption = _clean_text(data.get("caption"), 600)
        if not caption:
            caption = clip_text(hook or title, 120)
        return {
            "title": title,
            "hook": hook,
            "caption": caption,
            "hashtags": _normalize_hashtags(data.get("hashtags")),
            "shots": shots,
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
        prompt += "\n画面中不要出现任何文字、字幕、水印、边框或 UI。"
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

    def generate_shot_image(self, project_id: str, shot_id: str) -> dict[str, Any]:
        with self.lock:
            project = self._load(project_id)
            shot = self._find_shot(project, shot_id)
            settings = self.config.load_settings()
            ratio = RATIOS[project["ratio"]]
            title = f"{project['title']} · {shot['id']}"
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
            images = result.get("images") or []
            if not images:
                raise ProviderError("出图通道没有返回可保存的图片。", status=502)
            image = images[0]
            shot["imageId"] = str(image.get("id") or "")
            shot["taskId"] = ""
            shot["videoId"] = ""
            shot["videoFile"] = ""
            shot["status"] = "image"
            shot["error"] = ""
            project["status"] = "frames"
            project["finalFile"] = ""
            project["coverFile"] = ""
            project["coverBiliFile"] = ""
            project["subtitled"] = False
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
            shot["taskId"] = str(result.get("id") or "")
            shot["videoId"] = ""
            shot["videoFile"] = ""
            shot["status"] = "queued" if str(result.get("status")) in {"queued", "pending"} else str(result.get("status") or "queued")
            shot["error"] = ""
            project["status"] = "videos"
            project["finalFile"] = ""
            self._save(project)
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

    def _subtitle_tracks(
        self, shots: list[dict[str, Any]], durations: list[float]
    ) -> tuple[str, str]:
        narration_lines: list[str] = []
        onscreen_lines: list[str] = []
        cursor = 0.0
        for index, (shot, duration) in enumerate(zip(shots, durations), start=1):
            actual = max(0.4, float(duration))
            narration = self._subtitle_text(shot.get("narration"))
            on_screen = self._subtitle_text(shot.get("onScreenText"))
            if narration:
                narration_lines.append(
                    f"{len(narration_lines) + 1}\n"
                    f"{self._srt_time(cursor)} --> {self._srt_time(cursor + max(0.4, actual - 0.12))}\n"
                    f"{self._wrap_subtitle(narration, 16)}\n"
                )
            if on_screen:
                onscreen_lines.append(
                    f"{len(onscreen_lines) + 1}\n"
                    f"{self._srt_time(cursor)} --> {self._srt_time(cursor + min(actual, 4.5))}\n"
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
                map_args = ["-map", "[outv]", "-map", "[outa]", "-c:a", "aac", "-b:a", "192k"]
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
            project["finalHasAudio"] = bool(any_audio)
            project["subtitled"] = subtitled
            project["subtitleError"] = subtitle_error
            project["composeError"] = ""
            project["coverFile"] = "cover.jpg" if cover else ""
            project["coverBiliFile"] = "cover_bili.jpg" if cover_bili else ""
            project["status"] = "composed"
            self._save(project)
            return self._public(self._load(project_id))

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
            metadata = {
                "projectId": project["id"],
                "title": texts["title"],
                "caption": texts["caption"],
                "description": texts["description"],
                "tags": texts["tags"],
                "douyinText": texts["douyinText"],
                "ratio": project["ratio"],
                "duration": project.get("finalDuration"),
                "shots": [
                    {
                        "id": shot.get("id"),
                        "duration": shot.get("duration"),
                        "narration": shot.get("narration"),
                        "onScreenText": shot.get("onScreenText"),
                    }
                    for shot in project.get("shots", [])
                ],
                "generatedAt": _iso_now(),
                "source": "Banzhuan Short Video Pipeline",
            }
            atomic_write_json(package_dir / "metadata.json", metadata)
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
                "texts": texts,
            }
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

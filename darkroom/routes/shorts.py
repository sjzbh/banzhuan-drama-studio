"""Route handler: shorts.
Generated from the original monolithic dispatch; add new routes here, never in http_api.py.
"""




import base64
import binascii
import json
import logging
import math
import os
import re
import subprocess
import time
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

from .. import APP_NAME, __version__
from ..documents import DocumentError, SUPPORTED_EXTENSIONS, extract_document
from ..lab import PARAMETER_GROUPS, DEFAULTS, PRESETS, compose_fields, default_name, normalize_params, prompt_suffix
from ..automation import AutomationService
from ..bible import CharacterBibleService, EXPRESSION_SLOTS, OUTFIT_SLOTS, VIEW_SLOTS
from ..lora import LoraService
from ..comfy import ComfyClient
from ..poses import PoseService
from ..director import RULES, action_plan_for_beat, rules_for
from ..narrative import STRATEGIES, NarrativeService
from ..onboarding import OnboardingService
from ..profile import ProfileService
from ..quality import DeliveryService, QualityGateService
from ..style_bible import StyleBibleService
from ..taste import TasteStore
from ..pipeline import EpisodeService
from ..shorts import KINDS, RATIOS, ShortVideoService
from ..publish import BilibiliPublisher, DouyinPublisher
from ..assets import AssetService
from ..packs import PackService
from ..looks import face_hair_body_text, look_text
from ..wardrobe import design_look, scene_catalog
from ..registry import Registry
from ..season import SeasonService
from .. import tone as tone_layer
from .. import voice as voice_layer
from .. import director_styles as director_style_layer
from ..styles import (
    DEFAULT_STYLE_KEY,
    PROPORTION_FULL,
    img2img_style_options,
    load_user_styles,
    normalize_style_key,
    resolve_style,
    strip_composition,
    strip_style_words,
    style_options,
    style_revision,
    style_visual_line,
    style_words_in,
)
from ..providers import ImageGenerationService, ProviderError, VideoTaskService
from ..jobs import JobStore, JobWorker
from ..search import SearchService
from ..store import Character, Library
from ..utils import clip_text, now_iso, parse_bool, read_json, split_list
from .util import open_local_path, open_url

LOGGER = logging.getLogger("darkroom.routes.shorts")


def handle(self, method: str, route: list[str], query: dict[str, list[str]]) -> bool:
    """Handle this domain's routes. Return True when a response was written."""
    if route == ["shorts", "meta"] and method == "GET":
        self._json(
            {
                "kinds": [
                    {"key": key, "label": value["label"], "guide": value["guide"]}
                    for key, value in KINDS.items()
                ],
                "ratios": [
                    {
                        "key": key,
                        "label": value["label"],
                        "imageSize": value["imageSize"],
                        "width": value["width"],
                        "height": value["height"],
                    }
                    for key, value in RATIOS.items()
                ],
                "styles": style_options(),
                "platforms": [
                    {"key": "bilibili", "label": "B 站"},
                    {"key": "douyin", "label": "抖音"},
                ],
                "defaults": {
                    "kind": "drama",
                    "ratio": "9:16",
                    "targetDuration": 30,
                    "styleKey": DEFAULT_STYLE_KEY,
                },
            }
        )
        return True

    if route == ["shorts", "music"] and method == "GET":
        self._json({"items": self.app.shorts.music_options()})
        return True

    if route == ["shorts"]:
        if method == "GET":
            self._json({"items": self.app.shorts.list()})
            return True
        if method == "POST":
            data = self._read_json()
            project = self.app.shorts.create(data)
            self._json({"project": project}, status=201)
            return True

    if len(route) >= 2 and route[0] == "shorts":
        project_id = route[1]
        if len(route) == 2:
            if method == "GET":
                self._json({"project": self.app.shorts.get(project_id)})
                return True
            if method == "PUT":
                data = self._read_json()
                self._json({"project": self.app.shorts.update(project_id, data)})
                return True
            if method == "DELETE":
                self._json(self.app.shorts.delete(project_id))
                return True
        if len(route) == 3 and route[2] == "script" and method == "POST":
            data = self._read_json()
            project = self.app.shorts.generate_script(
                project_id,
                model=str(data.get("model") or ""),
                force=parse_bool(data.get("force"), False),
            )
            self._json({"project": project})
            return True
        if len(route) == 3 and route[2] == "check" and method == "POST":
            data = self._read_json()
            self._json(self.app.shorts.check(project_id, str(data.get("stage") or "script")))
            return True
        if len(route) == 3 and route[2] == "costs" and method == "GET":
            self._json(self.app.shorts.cost_summary(project_id))
            return True
        if len(route) == 3 and route[2] == "poll" and method == "POST":
            self._json({"project": self.app.shorts.poll(project_id)})
            return True
        if len(route) == 3 and route[2] == "compose" and method == "POST":
            data = self._read_json()
            project = self.app.shorts.compose(
                project_id, subtitles=parse_bool(data.get("subtitles"), True)
            )
            self._json({"project": project})
            return True
        if len(route) == 3 and route[2] == "cast" and method == "POST":
            data = self._read_json()
            self._json({"project": self.app.shorts.add_cast_member(project_id, data)}, status=201)
            return True
        if (
            len(route) == 4
            and route[2] == "cast"
            and method == "DELETE"
        ):
            self._json({"project": self.app.shorts.remove_cast_member(project_id, route[3])})
            return True
        if (
            len(route) == 5
            and route[2] == "cast"
            and route[4] == "references"
            and method == "POST"
        ):
            data = self._read_json()
            self._json(
                {
                    "project": self.app.shorts.update_cast_references(
                        project_id, route[3], data.get("referenceImageIds") or []
                    )
                }
            )
            return True
        if (
            len(route) == 5
            and route[2] == "cast"
            and route[4] == "candidates"
            and method == "POST"
        ):
            data = self._read_json()
            project = self.app.shorts.generate_cast_candidates(
                project_id, route[3], count=int(data.get("count") or 4)
            )
            self._json({"project": project})
            return True
        if (
            len(route) == 5
            and route[2] == "cast"
            and route[4] == "select"
            and method == "POST"
        ):
            data = self._read_json()
            project = self.app.shorts.select_cast_candidate(
                project_id, route[3], str(data.get("imageId") or "")
            )
            self._json({"project": project})
            return True
        if (
            len(route) == 5
            and route[2] == "shots"
            and route[4] == "review"
            and method == "POST"
        ):
            self._json({"project": self.app.shorts.review_shot_image(project_id, route[3])})
            return True
        if (
            len(route) == 6
            and route[2] == "shots"
            and route[4] == "review"
            and route[5] == "approve"
            and method == "POST"
        ):
            self._json({"project": self.app.shorts.approve_shot_review(project_id, route[3])})
            return True
        if (
            len(route) == 5
            and route[2] == "shots"
            and route[4] == "image"
            and method == "POST"
        ):
            data = self._read_json()
            project = self.app.shorts.generate_shot_image(
                project_id, route[3], count=int(data.get("count") or 1)
            )
            self._json({"project": project})
            return True
        if (
            len(route) == 5
            and route[2] == "shots"
            and route[4] == "select-image"
            and method == "POST"
        ):
            data = self._read_json()
            project = self.app.shorts.select_shot_image(
                project_id, route[3], str(data.get("imageId") or "")
            )
            self._json({"project": project})
            return True
        if (
            len(route) == 6
            and route[2] == "shots"
            and route[4] == "takes"
            and method == "POST"
        ):
            data = self._read_json()
            take_id = str(data.get("takeId") or "")
            action = route[5]
            if action == "trash":
                project = self.app.shorts.trash_take(project_id, route[3], take_id)
            elif action == "restore":
                project = self.app.shorts.restore_take(project_id, route[3], take_id)
            elif action == "primary":
                project = self.app.shorts.set_primary_take(project_id, route[3], take_id)
            else:
                raise ValueError(f"未知的 Take 操作：{action}")
            self._json({"project": project})
            return True
        if (
            len(route) == 5
            and route[2] == "shots"
            and route[4] == "video"
            and method == "POST"
        ):
            project = self.app.shorts.start_shot_video(project_id, route[3])
            self._json({"project": project})
            return True
        if len(route) == 4 and route[2] == "publish" and route[3] == "prepare" and method == "POST":
            self._json(self.app.shorts.prepare_publish(project_id))
            return True
        if len(route) == 4 and route[2] == "publish" and route[3] == "bilibili" and method == "POST":
            data = self._read_json()
            if not parse_bool(data.get("confirm"), False):
                raise ValueError("投稿前请确认：这是用当前 B 站账号发布到公开投稿。")
            project = self.app.shorts.get(project_id)
            if not project.get("finalUrl"):
                raise ValueError("还没有合成成片")
            media_dir = self.app.config.shorts_dir / project_id
            final = media_dir / str(project.get("finalFile") or "final.mp4")
            if not final.is_file():
                raise ValueError("成片文件不存在，请重新合成")
            cover = media_dir / str(project.get("coverBiliFile") or "cover_bili.jpg")
            if not cover.is_file():
                candidate = media_dir / str(project.get("coverFile") or "cover.jpg")
                cover = candidate if candidate.is_file() else None
            texts = self.app.shorts.publish_texts(project)
            title = str(data.get("title") or texts["title"]).strip()
            description = str(data.get("description") or texts["description"]).strip()
            tags = split_list(data.get("tags")) or list(texts["tags"])
            result = self.app.bilibili.upload(
                video=final,
                title=title,
                description=description,
                tags=tags,
                cover=cover,
                tid=int(data.get("tid") or 0),
            )
            self.app.shorts.record_publish(project_id, "bilibili", result)
            self._json({"ok": True, "result": result, "project": self.app.shorts.get(project_id)})
            return True
        if len(route) == 4 and route[2] == "publish" and route[3] == "douyin" and method == "POST":
            data = self._read_json()
            if not parse_bool(data.get("confirm"), False):
                raise ValueError("发布前请确认：这是用当前抖音开放平台应用发布作品。")
            prepared = self.app.shorts.prepare_publish(project_id)
            package = prepared.get("package") if isinstance(prepared.get("package"), dict) else {}
            video = str(package.get("video") or "")
            if not video:
                raise ValueError("发布包还没有生成")
            texts = package.get("texts") if isinstance(package.get("texts"), dict) else {}
            text = str(data.get("text") or texts.get("douyinText") or texts.get("caption") or "")
            result = self.app.douyin.publish(video=Path(video), text=text)
            self.app.shorts.record_publish(project_id, "douyin", result)
            self._json({"ok": True, "result": result, "project": self.app.shorts.get(project_id)})
            return True
        if len(route) == 4 and route[2] == "publish" and route[3] == "open-folder" and method == "POST":
            project = self.app.shorts.get(project_id)
            folder = Path(str(project.get("packagePath") or ""))
            root = (self.app.config.shorts_dir / project_id).resolve()
            if not folder or not folder.is_dir():
                raise ValueError("发布包还没有生成")
            if root not in folder.resolve().parents and folder.resolve() != root:
                raise ValueError("发布包路径不在项目目录内")
            open_local_path(folder)
            self._json({"ok": True, "path": str(folder)})
            return True

    return False

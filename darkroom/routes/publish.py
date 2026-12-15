"""Route handler: publish.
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

LOGGER = logging.getLogger("darkroom.routes.publish")


def handle(self, method: str, route: list[str], query: dict[str, list[str]]) -> bool:
    """Handle this domain's routes. Return True when a response was written."""
    if route == ["publish", "status"] and method == "GET":
        self._json(
            {
                "bilibili": self.app.bilibili.status(),
                "douyin": self.app.douyin.status(),
                "pages": {
                    "bilibili": "https://member.bilibili.com/platform/upload/video/frame",
                    "douyin": "https://creator.douyin.com/creator-micro/content/upload",
                },
            }
        )
        return True

    if route == ["publish", "bilibili", "login", "start"] and method == "POST":
        self._json(self.app.bilibili.login_start())
        return True

    if route == ["publish", "bilibili", "login", "poll"] and method == "POST":
        data = self._read_json()
        self._json(self.app.bilibili.login_poll(str(data.get("key") or "")))
        return True

    if route == ["publish", "bilibili", "logout"] and method == "POST":
        self._json(self.app.bilibili.clear_login())
        return True

    if route == ["publish", "douyin"] and method == "PUT":
        data = self._read_json()
        self._json(
            self.app.douyin.save_credentials(
                str(data.get("accessToken") or ""), str(data.get("openId") or "")
            )
        )
        return True

    if route == ["publish", "douyin", "logout"] and method == "POST":
        self._json(self.app.douyin.clear_credentials())
        return True

    if route == ["publish", "open-page"] and method == "POST":
        data = self._read_json()
        platform = str(data.get("platform") or "")
        pages = {
            "bilibili": "https://member.bilibili.com/platform/upload/video/frame",
            "douyin": "https://creator.douyin.com/creator-micro/content/upload",
        }
        url = pages.get(platform)
        if not url:
            raise ValueError("不支持的发布平台")
        open_url(url)
        self._json({"ok": True, "url": url})
        return True

    return False

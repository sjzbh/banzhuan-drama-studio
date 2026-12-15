"""Route handler: core.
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

LOGGER = logging.getLogger("darkroom.routes.core")


def handle(self, method: str, route: list[str], query: dict[str, list[str]]) -> bool:
    """Handle this domain's routes. Return True when a response was written."""
    if method == "GET" and route == ["health"]:
        self._json({"ok": True, "app": APP_NAME, "version": __version__, "time": time.time()})
        return True

    if method == "GET" and route == ["bootstrap"]:
        self._json(self.app.bootstrap())
        return True

    if method == "GET" and route == ["jobs"]:
        status = str(self._query(query, "status", "")).strip().lower()
        kind = str(self._query(query, "kind", "")).strip()
        limit = self._int_query(query, "limit", 50, 1, 200)
        self._json(
            {
                "jobs": self.app.jobs.list(status=status, kind=kind, limit=limit),
                "summary": self.app.jobs.summary(),
            }
        )
        return True

    if len(route) == 2 and route[0] == "jobs" and method == "GET":
        job = self.app.jobs.get(route[1])
        if not job:
            raise KeyError("任务不存在")
        self._json({"job": job})
        return True

    if len(route) == 3 and route[0] == "jobs" and route[2] == "cancel" and method == "POST":
        self._json({"job": self.app.jobs.cancel(route[1])})
        return True

    if method == "GET" and route == ["taxonomy"]:
        self._json(self.app.library.taxonomy_with_usage())
        return True

    if method == "GET" and route == ["tones"]:
        self._json({"tones": tone_layer.options()})
        return True

    if method == "GET" and route == ["wardrobe", "scenes"]:
        self._json(scene_catalog())
        return True

    if method == "GET" and route == ["stats"]:
        self._json(self.app.library.stats())
        return True

    if route == ["settings"]:
        if method == "GET":
            self._json(self.app.config.public_settings())
            return True
        if method == "PUT":
            self._update_settings()
            return True

    if method == "POST" and route == ["reindex"]:
        self.app.library.reload(force=True)
        self._json({"ok": True, "stats": self.app.library.stats()})
        return True

    return False

"""Route handler: voice.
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

LOGGER = logging.getLogger("darkroom.routes.voice")


def handle(self, method: str, route: list[str], query: dict[str, list[str]]) -> bool:
    """Handle this domain's routes. Return True when a response was written."""
    if route and route[0] == "voice" and len(route) >= 2 and route[1] == "local-engines":
        if len(route) == 2 and method == "GET":
            self._json(voice_layer.local_engine_status(self.app.config))
            return True
        if len(route) == 4 and route[3] == "install" and method == "POST":
            self._json({"job": voice_layer.start_local_install(self.app.config, route[2])}, status=202)
            return True
        if len(route) == 4 and route[3] == "job" and method == "GET":
            self._json({"job": voice_layer.local_install_job(route[2])})
            return True
        if len(route) == 4 and route[3] == "probe" and method == "POST":
            self._json({"job": voice_layer.start_local_probe(self.app.config, route[2])}, status=202)
            return True
        if len(route) == 4 and route[3] == "probe" and method == "GET":
            self._json({"job": voice_layer.local_probe_job(route[2])})
            return True

    if route == ["voices"]:
        if method == "GET":
            self._json({"voices": voice_layer.list_cards(self.app.config)})
            return True

    if route == ["voice-presets"] and method == "GET":
        self._json({"presets": voice_layer.preset_list()})
        return True

    if len(route) == 3 and route[0] == "voices" and route[2] == "ref" and method == "GET":
        card = voice_layer.load_card(self.app.config, route[1])
        target = voice_layer.resolve_ref_audio(
            self.app.config, str((card or {}).get("refAudio") or "")
        )
        if not target:
            self._serve_404()
            return True
        self._send_file(target, content_type="audio/wav", no_store=True)
        return True

    if len(route) == 2 and route[0] == "voices":
        character_id = route[1]
        if method == "GET":
            card = voice_layer.load_card(self.app.config, character_id)
            self._json({"voice": card})
            return True
        if method in {"PUT", "PATCH", "POST"}:
            data = self._read_json()
            # 读-改-写：界面只发它管理的字段，别把 home/range/notes 清空。
            card = voice_layer.patch_card(self.app.config, character_id, data)
            self._json({"voice": card})
            return True

    return False

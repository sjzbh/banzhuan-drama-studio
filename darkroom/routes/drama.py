"""Route handler: drama.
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
from ..previs import PrevisUnavailable
from .. import previs_video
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

LOGGER = logging.getLogger("darkroom.routes.drama")


def _text_list(value: Any) -> list[str] | None:
    if isinstance(value, str):
        items = re.split(r"[\r\n]+", value)
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        return None
    result: list[str] = []
    for item in items:
        text = str(item or "").strip()[:240]
        if text and text not in result:
            result.append(text)
        if len(result) >= 8:
            break
    return result


def _opt_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("参数必须是整数") from exc


def _opt_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("参数必须是数字") from exc


def handle(self, method: str, route: list[str], query: dict[str, list[str]]) -> bool:
    """Handle this domain's routes. Return True when a response was written."""
    if route == ["episodes"] and method == "GET":
        self._json({"episodes": self.app.episodes.list_episodes()})
        return True

    if len(route) == 3 and route[0] == "episodes" and route[2] == "assets" and method == "GET":
        self._episode_assets(route[1])
        return True

    if len(route) == 3 and route[0] == "episodes" and route[2] == "animatic":
        if method == "GET":
            self._json({"animatic": self.app.episodes.animatic_state(route[1])})
            return True
        if method == "POST":
            data = self._read_json()
            result = self.app.episodes.animatic(
                route[1],
                ffmpeg=str(data.get("ffmpeg") or "").strip() or None,
                use_ffmpeg=not parse_bool(data.get("noVideo")),
            )
            self._json(
                {
                    "animatic": self.app.episodes.animatic_state(route[1]),
                    "result": result,
                },
                status=201,
            )
            return True

    if len(route) == 4 and route[0] == "episodes" and route[2] == "animatic" and route[3] == "confirm":
        if method == "POST":
            data = self._read_json()
            digest = str(data.get("digest") or "").strip() or None
            self._json({"animatic": self.app.episodes.confirm_animatic(route[1], digest=digest)})
            return True
        if method == "DELETE":
            self._read_json()
            self._json({"animatic": self.app.episodes.clear_animatic_confirm(route[1])})
            return True

    if len(route) == 4 and route[0] == "episodes" and route[2] == "animatic" and route[3] == "timeline":
        if method in {"PUT", "POST"}:
            data = self._read_json()
            current = self.app.episodes.update_animatic_timeline(
                route[1],
                durations=data.get("durations") if isinstance(data.get("durations"), dict) else None,
                moves=data.get("moves") if isinstance(data.get("moves"), dict) else None,
                transitions=data.get("transitions") if isinstance(data.get("transitions"), dict) else None,
            )
            self._json({"animatic": current})
            return True

    if len(route) == 4 and route[0] == "episodes" and route[2] == "animatic" and route[3] == "comments":
        if method == "POST":
            data = self._read_json()
            result = self.app.episodes.add_animatic_comment(
                route[1],
                scene_id=str(data.get("sceneId") or ""),
                time=data.get("time", 0),
                text=str(data.get("text") or ""),
                author=str(data.get("author") or ""),
            )
            self._json(result, status=201)
            return True

    if len(route) == 5 and route[0] == "episodes" and route[2] == "animatic" and route[3] == "comments":
        if method == "DELETE":
            self._read_json()
            current = self.app.episodes.delete_animatic_comment(route[1], route[4])
            self._json({"animatic": current})
            return True

    if len(route) == 4 and route[0] == "episodes" and route[2] == "animatic" and route[3] == "review":
        if method == "POST":
            data = self._read_json()
            current = self.app.episodes.review_animatic(
                route[1],
                str(data.get("decision") or ""),
                note=str(data.get("note") or ""),
                reviewer=str(data.get("reviewer") or ""),
            )
            self._json({"animatic": current})
            return True

    if len(route) == 4 and route[0] == "episodes" and route[2] == "animatic" and route[3] == "export":
        if method == "POST":
            self._read_json()
            result = self.app.episodes.export_animatic(route[1])
            self._json(result)
            return True

    if len(route) == 3 and route[0] == "episodes" and route[2] == "previs":
        if method == "GET":
            self._json({"previs": self.app.previs.state(route[1])})
            return True
        if method == "POST":
            data = self._read_json()
            force = parse_bool(data.get("force"))
            try:
                current = self.app.previs.open_stage(route[1], force=force)
            except PrevisUnavailable as exc:
                self._json({"error": str(exc), "previs": self.app.previs.state(route[1])}, status=503)
                return True
            self._json({"previs": current, "build": current.get("build")}, status=201)
            return True

    if len(route) == 4 and route[0] == "episodes" and route[2] == "previs" and route[3] == "rebuild":
        if method == "POST":
            self._read_json()
            try:
                current = self.app.previs.open_stage(route[1], force=True)
            except PrevisUnavailable as exc:
                self._json({"error": str(exc), "previs": self.app.previs.state(route[1])}, status=503)
                return True
            self._json({"previs": current, "build": current.get("build")})
            return True

    if len(route) == 4 and route[0] == "episodes" and route[2] == "previs" and route[3] == "stop":
        if method == "POST":
            self._read_json()
            self._json({"previs": self.app.previs.stop_stage(route[1])})
            return True

    if len(route) == 4 and route[0] == "episodes" and route[2] == "previs" and route[3] == "world":
        if method == "POST":
            data = self._read_json()
            force = parse_bool(data.get("force"))
            try:
                current = self.app.previs.open_stage(route[1], force=force, mode="chapter-world")
            except PrevisUnavailable as exc:
                self._json({"error": str(exc), "previs": self.app.previs.state(route[1])}, status=503)
                return True
            self._json({"previs": current, "build": current.get("build")}, status=201)
            return True

    if len(route) == 5 and route[0] == "episodes" and route[2] == "previs" and route[3] == "world" and route[4] == "rebuild":
        if method == "POST":
            self._read_json()
            try:
                current = self.app.previs.open_stage(route[1], force=True, mode="chapter-world")
            except PrevisUnavailable as exc:
                self._json({"error": str(exc), "previs": self.app.previs.state(route[1])}, status=503)
                return True
            self._json({"previs": current, "build": current.get("build")})
            return True

    if len(route) == 5 and route[0] == "episodes" and route[2] == "previs" and route[3] == "world" and route[4] == "stop":
        if method == "POST":
            self._read_json()
            self._json({"previs": self.app.previs.stop_stage(route[1], mode="chapter-world")})
            return True

    if len(route) == 5 and route[0] == "episodes" and route[2] == "previs" and route[3] == "world" and route[4] == "video":
        episode_id = route[1]
        if method == "GET":
            self.app.episodes.get(episode_id)
            self._json({"video": self.app.world_video.state(episode_id)})
            return True
        if method == "POST":
            data = self._read_json()
            self.app.episodes.get(episode_id)
            world = self.app.previs.state(episode_id).get("world") or {}
            if not world.get("available"):
                raise ValueError("当前集还没有章节原文或节拍，无法生成原文世界白模视频")
            captions = parse_bool(data.get("captions"), True)
            max_seconds = data.get("maxSeconds", 0.0)
            timeout = data.get("timeout")
            if timeout is None:
                timeout = previs_video.DEFAULT_TIMEOUT
            current, started = self.app.world_video.start(
                episode_id,
                captions=captions,
                max_seconds=max_seconds if max_seconds is not None else 0.0,
                timeout=timeout,
            )
            self._json({"video": current, "started": started}, status=202 if started else 200)
            return True

    if len(route) == 6 and route[0] == "episodes" and route[2] == "previs" and route[3] == "world" and route[4] == "video" and route[5] == "stop":
        if method == "POST":
            self._read_json()
            self.app.episodes.get(route[1])
            self._json({"video": self.app.world_video.cancel(route[1])})
            return True

    if route == ["narrative-kb"] and method == "GET":
        self._json(
            {
                "strategies": [{"id": key, "label": value} for key, value in STRATEGIES.items()],
                "rules": [
                    "每个节拍恰好出现一次，不能丢节拍",
                    "回忆组内部顺序不变",
                    "不改台词、不改事件结果",
                    "mixed 节拍先拆再排，不强行移动",
                    "回忆线和现在线要有可区分的视觉处理",
                ],
            }
        )
        return True

    if len(route) == 3 and route[0] == "episodes" and route[2] == "narrative-plan" and method == "POST":
        data = self._read_json()
        plan = self.app.narrative.plan(route[1], str(data.get("strategy") or "auto"))
        self._json({"plan": plan})
        return True

    if len(route) == 3 and route[0] == "episodes" and route[2] == "narrative-apply" and method == "POST":
        data = self._read_json()
        order = data.get("order") if isinstance(data.get("order"), list) else None
        result = self.app.narrative.apply(
            route[1],
            strategy=str(data.get("strategy") or "auto"),
            order=[int(value) for value in order] if order else None,
        )
        self._json(result, status=201)
        return True

    if len(route) == 3 and route[0] == "episodes" and route[2] == "narrative-auto" and method == "POST":
        self._read_json()
        self._json(self.app.narrative.auto_apply(route[1]), status=201)
        return True

    if route == ["automation", "run"] and method == "POST":
        data = self._read_json()
        episode_id = str(data.get("episodeId") or "").strip()
        if not episode_id:
            raise ValueError("缺少 episodeId")
        stages = data.get("stages") if isinstance(data.get("stages"), list) else None
        result = self.app.automation.run(
            episode_id,
            stages=[str(stage) for stage in (stages or [])] or None,
            allow_paid=parse_bool(data.get("allowPaid")),
            max_paid_actions=int(data.get("maxPaidActions") or 0),
            delivery=parse_bool(data.get("delivery")),
        )
        self._json(result, status=200 if result.get("ok") else 422)
        return True

    if route == ["costs"] and method == "GET":
        self._json(self.app.episodes.costs.summary(self._query(query, "episodeId")))
        return True

    if len(route) == 3 and route[0] == "episodes" and route[2] == "costs" and method == "GET":
        self._json(self.app.episodes.cost_report(route[1]))
        return True

    if route == ["profile"] and method == "GET":
        self._json(self.app.profile.summary())
        return True

    if route == ["onboarding"] and method == "GET":
        self._json(self.app.onboarding.summary())
        return True

    if route == ["onboarding"] and method == "POST":
        self._read_json()
        self._json(self.app.onboarding.complete())
        return True

    if route == ["gallery", "stats"] and method == "GET":
        self._json(self.app.episodes.gallery.stats())
        return True

    if route == ["gallery", "search"] and method == "GET":
        gallery = self.app.episodes.gallery
        try:
            limit = max(1, min(50, int(self._query(query, "limit") or 12)))
        except ValueError:
            limit = 12
        hits = gallery.search(
            self._query(query, "q"),
            band=self._query(query, "band"),
            gender=self._query(query, "gender"),
            people=self._query(query, "people"),
            limit=limit,
        )
        self._json({"items": hits, "stats": gallery.stats()})
        return True

    if route == ["director-kb"] and method == "GET":
        mode = self._query(query, "mode")
        q = self._query(query, "q")
        limit = int(self._query(query, "limit") or 8)
        beat = {"productionMode": mode, "summary": q, "title": q}
        rules = rules_for(beat, mode=mode, limit=max(1, min(12, limit)))
        self._json({"rules": rules, "total": len(RULES), "mode": mode})
        return True

    if (
        len(route) == 5
        and route[0] == "episodes"
        and route[2] == "beats"
        and route[4] == "action-plan"
        and method == "GET"
    ):
        episode = self.app.episodes.get(route[1])
        beat = next(
            (
                item for item in (episode.get("beats") or [])
                if str(item.get("index")) == str(route[3])
            ),
            None,
        )
        if not beat:
            raise KeyError("节拍不存在")
        plan = beat.get("actionPlan") or action_plan_for_beat(beat)
        self._json(
            {
                "beat": {"index": beat.get("index"), "title": beat.get("title")},
                "plan": plan,
                "rules": rules_for(beat, limit=12),
            }
        )
        return True

    if len(route) == 3 and route[0] == "episodes" and route[2] == "quality":
        if method == "GET":
            self._json({"report": self.app.quality.last(route[1])})
            return True
        if method == "POST":
            data = self._read_json()
            report = self.app.quality.audit(route[1], str(data.get("mode") or "preflight"))
            self._json({"report": report}, status=200 if report["ready"] else 422)
            return True

    if len(route) == 3 and route[0] == "episodes" and route[2] == "contracts" and method == "GET":
        stage = str((query.get("stage") or ["preflight"])[0] or "preflight")
        self._json({"state": self.app.episodes.shot_contract_state(route[1], stage=stage)})
        return True

    if (
        len(route) == 4
        and route[0] == "episodes"
        and route[2] == "contracts"
        and route[3] == "validate"
        and method == "POST"
    ):
        data = self._read_json()
        state = self.app.episodes.validate_shot_contracts(
            route[1],
            stage=str(data.get("stage") or "preflight"),
            refresh_ledger=bool(data.get("refreshLedger")),
        )
        summary = state.get("summary") or {}
        self._json(
            {"state": state},
            status=200 if int(summary.get("errors") or 0) == 0 else 422,
        )
        return True

    if (
        len(route) == 5
        and route[0] == "episodes"
        and route[2] == "scenes"
        and route[4] == "contract"
        and method in {"PUT", "POST", "DELETE"}
    ):
        if method == "DELETE":
            episode = self.app.episodes.update_scene_contract(route[1], route[3], None)
        else:
            data = self._read_json()
            episode = self.app.episodes.update_scene_contract(route[1], route[3], data)
        self._json({"episode": episode})
        return True

    if (
        len(route) == 5
        and route[0] == "episodes"
        and route[2] == "scenes"
        and route[4] == "previs"
        and method in {"GET", "PUT", "POST", "DELETE"}
    ):
        if method == "GET":
            self._json(self.app.episodes.scene_previs(route[1], route[3]))
            return True
        if method == "DELETE":
            result = self.app.episodes.update_scene_previs(route[1], route[3], None)
        else:
            data = self._read_json()
            result = self.app.episodes.update_scene_previs(route[1], route[3], data)
        self._json(result)
        return True

    if len(route) == 3 and route[0] == "episodes" and route[2] == "delivery" and method == "POST":
        self._read_json()
        result = self.app.delivery.build(route[1])
        self._json(result, status=201)
        return True

    if len(route) == 3 and route[0] == "episodes" and route[2] == "keyframes" and method == "GET":
        listing = self.app.episodes.list_keyframes(route[1])
        episode = self.app.episodes.get(route[1])
        self._json(
            {
                "episodeId": route[1],
                "keyframes": listing.get("keyframes") or [],
                "scenes": [
                    {
                        "id": scene.get("id"),
                        "title": scene.get("title"),
                        "index": scene.get("index"),
                        "keyframes": scene.get("keyframes") or [],
                        "keyframeCandidates": scene.get("keyframeCandidates") or [],
                        "lastFrameCandidates": scene.get("lastFrameCandidates") or [],
                        "keyframeImageId": scene.get("keyframeImageId") or "",
                        "firstFrameImageId": scene.get("firstFrameImageId") or "",
                        "lastFrameImageId": scene.get("lastFrameImageId") or "",
                        "keyframePrompt": scene.get("keyframePrompt") or "",
                        "lastFramePrompt": scene.get("lastFramePrompt") or "",
                        "needsLastFrame": bool(scene.get("needsLastFrame")),
                        "frameMode": self.app.episodes._frame_mode(scene),
                        "firstFrameSource": scene.get("firstFrameSource") or "",
                        "firstFrameKind": scene.get("firstFrameKind") or "",
                        "firstFrameFromSceneId": scene.get("firstFrameFromSceneId") or "",
                        "chainFromExitState": scene.get("chainFromExitState") or "",
                        "keyframeStatus": scene.get("keyframeStatus") or "none",
                        "lastFrameStatus": scene.get("lastFrameStatus") or "none",
                        "referencePack": scene.get("referencePack") or None,
                        "referencePacks": scene.get("referencePacks") or {},
                        "referencePackUpdatedAt": scene.get("referencePackUpdatedAt") or "",
                        "candidateReviews": scene.get("candidateReviews") or {},
                        "candidateReview": scene.get("candidateReview") or None,
                        "candidateUsage": scene.get("candidateUsage") or None,
                        "selectionHistory": scene.get("selectionHistory") or [],
                        "lastReroll": scene.get("lastReroll") or None,
                        "rerollHistory": scene.get("rerollHistory") or [],
                        "keyframeRetry": scene.get("keyframeRetry") or None,
                    }
                    for scene in (episode.get("scenes") or [])
                    if isinstance(scene, dict) and not scene.get("trashed")
                ],
            }
        )
        return True

    if len(route) == 4 and route[0] == "episodes" and route[2] == "keyframes" and route[3] == "generate" and method == "POST":
        data = self._read_json()
        scene_ids = data.get("sceneIds") if isinstance(data.get("sceneIds"), list) else None
        result = self.app.episodes.generate_keyframes(
            route[1],
            scene_ids=[str(value) for value in (scene_ids or [])] or None,
            count=int(data.get("count") or 4),
            size=str(data.get("size") or ""),
            model=str(data.get("model") or ""),
            role=str(data.get("role") or "first"),
            use_prev_last=parse_bool(data.get("usePrevLast")),
        )
        self._json(result, status=201)
        return True

    if (
        len(route) == 5
        and route[0] == "episodes"
        and route[2] == "locations"
        and route[4] == "scene-image"
        and method == "POST"
    ):
        data = self._read_json()
        self._json(
            self.app.episodes.generate_location_scene(
                route[1],
                int(route[3]),
                model=str(data.get("model") or ""),
                size=str(data.get("size") or ""),
                style_key=str(data.get("styleKey") or ""),
                force=bool(data.get("force", True)),
            ),
            status=201,
        )
        return True

    if (
        len(route) == 5
        and route[0] == "episodes"
        and route[2] == "scenes"
        and route[4] == "pose"
        and method == "POST"
    ):
        # 给一镜挂骨架；generate=true 就顺手按这个姿态出首帧并挂上。
        data = self._read_json()
        pose_id = str(data.get("poseId") or "")
        episode = self.app.episodes.set_scene_pose(route[1], route[3], pose_id)
        result: dict[str, Any] = {"episode": episode}
        if parse_bool(data.get("generate")):
            scene = next(
                (item for item in (episode.get("scenes") or []) if str(item.get("id")) == str(route[3])),
                None,
            )
            prompt = str(data.get("prompt") or "").strip()
            if not prompt and scene:
                prompt = str(scene.get("videoPrompt") or scene.get("prompt") or "").strip()
            if not prompt:
                raise ValueError("这一镜没有提示词，先补一句再出图")
            payload = dict(data)
            payload["poseId"] = pose_id
            rendered = self._pose_two_stage(payload, prompt=prompt)
            cloud_images = (rendered.get("cloud") or {}).get("images") or []
            if cloud_images:
                episode = self.app.episodes.set_keyframe(
                    route[1], route[3], str(cloud_images[0]["id"]), role="first", event=""
                )
                rendered["episode"] = episode
            result = rendered
        self._json(result, status=201)
        return True

    if (
        len(route) == 5
        and route[0] == "episodes"
        and route[2] == "scenes"
        and route[4] == "frame-consistency"
        and method == "GET"
    ):
        # 首尾帧一致性：本地像素比较，不花钱
        self._json(self.app.episodes.frame_consistency(route[1], route[3]))
        return True

    if (
        len(route) == 5
        and route[0] == "episodes"
        and route[2] == "scenes"
        and route[4] == "window"
        and method in {"PUT", "POST", "DELETE"}
    ):
        # 剪辑窗口：生成 4–15 秒素材，成片里只播 useWindow 这一截；DELETE 清除。
        if method == "DELETE":
            episode = self.app.episodes.set_scene_window(route[1], route[3])
        else:
            data = self._read_json()
            episode = self.app.episodes.set_scene_window(
                route[1], route[3], start=data.get("start"), end=data.get("end")
            )
        self._json({"episode": episode})
        return True

    if (
        len(route) == 5
        and route[0] == "episodes"
        and route[2] == "scenes"
        and route[4] == "segments"
    ):
        # 关键帧链分段：一镜多段，相邻段共享关键帧（FB 同时是上一段尾帧/下一段首帧）。
        if method == "GET":
            self._json(self.app.episodes.list_segments(route[1], route[3]))
            return True
        if method in {"PUT", "POST"}:
            payload = self._read_json()
            if method == "PUT" and "segments" in payload:
                episode = self.app.episodes.set_segments(route[1], route[3], payload)
            elif method == "PUT" and isinstance(payload, list):
                episode = self.app.episodes.set_segments(route[1], route[3], payload)
            else:
                episode = self.app.episodes.upsert_segment(route[1], route[3], payload)
            self._json({"episode": episode})
            return True

    if (
        len(route) == 6
        and route[0] == "episodes"
        and route[2] == "scenes"
        and route[4] == "segments"
        and route[5] == "generate"
        and method == "POST"
    ):
        data = self._read_json()
        self._json(
            {
                "episode": self.app.episodes.generate_scene_segments(
                    route[1], route[3], force=parse_bool(data.get("force"))
                )
            }
        )
        return True

    if (
        len(route) == 6
        and route[0] == "episodes"
        and route[2] == "scenes"
        and route[4] == "segments"
        and method == "DELETE"
    ):
        self._json({"episode": self.app.episodes.delete_segment(route[1], route[3], route[5])})
        return True

    if len(route) == 3 and route[0] == "episodes" and route[2] == "ledger":
        # 局面账本：每场一行（地点/在场/谁占上风/已完成/还悬着/性质/上一场衔接）。
        if method == "GET":
            beat = self._query(query, "beat").strip()
            self._json(self.app.episodes.situation_ledger(route[1], beat=beat or None))
            return True
        if method in {"PUT", "POST"}:
            payload = self._read_json()
            if method == "PUT" and "entries" in payload:
                episode = self.app.episodes.set_situation_ledger(route[1], payload)
            else:
                episode = self.app.episodes.upsert_situation_entry(route[1], payload)
            self._json({"episode": episode})
            return True

    if (
        len(route) == 4
        and route[0] == "episodes"
        and route[2] == "ledger"
        and method == "DELETE"
    ):
        episode = self.app.episodes.delete_situation_entry(route[1], route[3])
        self._json({"episode": episode})
        return True

    if (
        len(route) == 6
        and route[0] == "episodes"
        and route[2] == "scenes"
        and route[4] == "frame-candidates"
        and route[5] == "clear"
        and method == "POST"
    ):
        data = self._read_json()
        self._json(
            {
                "episode": self.app.episodes.clear_frame_candidates(
                    route[1],
                    route[3],
                    str(data.get("role") or "first"),
                    lock_only=parse_bool(data.get("lockOnly")),
                )
            }
        )
        return True

    if (
        len(route) == 7
        and route[0] == "episodes"
        and route[2] == "scenes"
        and route[4] == "frame-candidates"
        and method == "DELETE"
    ):
        self._json(
            {
                "episode": self.app.episodes.delete_frame_candidate(
                    route[1], route[3], route[6], route[5]
                )
            }
        )
        return True

    if (
        len(route) == 6
        and route[0] == "episodes"
        and route[2] == "scenes"
        and route[4] == "first-frame"
        and route[5] == "from-prev-last"
        and method == "POST"
    ):
        # 长镜头首尾相连：直接把上一镜的尾帧接成这一镜的首帧（不花出图钱）
        self._json({"episode": self.app.episodes.link_prev_last_frame(route[1], route[3])})
        return True

    if (
        len(route) == 5
        and route[0] == "episodes"
        and route[2] == "scenes"
        and route[4] == "reference-pack"
        and method in {"GET", "PUT", "POST"}
    ):
        if method == "GET":
            role = self._query(query, "role", "first").strip() or "first"
            result = self.app.episodes.scene_reference_pack(
                route[1], route[3], role=role, refresh=False
            )
            self._json(result)
            return True
        data = self._read_json()
        role = str(data.get("role") or self._query(query, "role", "first") or "first").strip() or "first"
        result = self.app.episodes.scene_reference_pack(
            route[1], route[3], role=role, refresh=True
        )
        self._json(result)
        return True

    if (
        len(route) == 6
        and route[0] == "episodes"
        and route[2] == "scenes"
        and route[4] == "reference-pack"
        and route[5] == "review"
        and method == "POST"
    ):
        data = self._read_json()
        role = str(data.get("role") or "first").strip() or "first"
        result = self.app.episodes.review_scene_candidates(
            route[1],
            route[3],
            role=role,
            run_vlm=parse_bool(data.get("runVlm"), True),
            force=parse_bool(data.get("force")),
            max_images=_opt_int(data.get("maxImages")),
            max_rerolls=_opt_int(data.get("maxRerolls")),
            limit_yuan=_opt_float(data.get("limitYuan")),
        )
        self._json(result)
        return True

    if (
        len(route) == 6
        and route[0] == "episodes"
        and route[2] == "scenes"
        and route[4] == "reference-pack"
        and route[5] == "reroll"
        and method == "POST"
    ):
        data = self._read_json()
        role = str(data.get("role") or "first").strip() or "first"
        count = _opt_int(data.get("count"))
        result = self.app.episodes.reroll_scene_candidates(
            route[1],
            route[3],
            role=role,
            count=2 if count is None else count,
            problems=_text_list(data.get("problems")),
            corrections=_text_list(data.get("corrections")),
            force=parse_bool(data.get("force")),
            run_vlm=parse_bool(data.get("runVlm"), True),
            max_images=_opt_int(data.get("maxImages")),
            max_rerolls=_opt_int(data.get("maxRerolls")),
            limit_yuan=_opt_float(data.get("limitYuan")),
            model=str(data.get("model") or ""),
            size=str(data.get("size") or ""),
        )
        self._json(result, status=201)
        return True

    if (
        len(route) == 5
        and route[0] == "episodes"
        and route[2] == "scenes"
        and route[4] == "keyframe"
        and method == "POST"
    ):
        data = self._read_json()
        source = str(data.get("source") or "human").strip().lower()[:24] or "human"
        if not re.match(r"^[a-z][a-z0-9_-]{0,23}$", source):
            raise ValueError("source 只能是 human / auto / reroll / review 等短标识")
        episode = self.app.episodes.set_keyframe(
            route[1],
            route[3],
            str(data.get("imageId") or ""),
            str(data.get("role") or "first"),
            str(data.get("event") or ""),
            source=source,
        )
        self._json({"episode": episode})
        return True

    if (
        len(route) == 6
        and route[0] == "episodes"
        and route[2] == "scenes"
        and route[4] == "keyframes"
        and route[5] == "reorder"
        and method == "POST"
    ):
        data = self._read_json()
        raw_ids = data.get("keyframeIds") if isinstance(data.get("keyframeIds"), list) else []
        self._json(
            self.app.episodes.reorder_keyframes(
                route[1], route[3], [str(value) for value in raw_ids]
            )
        )
        return True

    if (
        len(route) == 5
        and route[0] == "episodes"
        and route[2] == "scenes"
        and route[4] == "keyframes"
        and method == "POST"
    ):
        data = self._read_json()
        result = self.app.episodes.add_keyframe(
            route[1],
            route[3],
            image_id=str(data.get("imageId") or ""),
            role=str(data.get("role") or "event"),
            event=str(data.get("event") or ""),
            prompt=str(data.get("prompt") or ""),
            frame_seconds=data.get("frameSeconds"),
        )
        self._json(result, status=201)
        return True

    if (
        len(route) == 5
        and route[0] == "episodes"
        and route[2] == "keyframes"
        and route[4] == "generate"
        and method == "POST"
    ):
        data = self._read_json()
        self._json(
            self.app.episodes.generate_keyframe_asset(
                route[1],
                route[3],
                count=int(data.get("count") or 1),
                size=str(data.get("size") or ""),
                model=str(data.get("model") or ""),
            ),
            status=201,
        )
        return True

    if (
        len(route) == 4
        and route[0] == "episodes"
        and route[2] == "keyframes"
        and route[3] not in {"generate"}
        and method in {"PUT", "DELETE"}
    ):
        if method == "DELETE":
            self._json(self.app.episodes.delete_keyframe(route[1], route[3]))
            return True
        data = self._read_json()
        self._json(self.app.episodes.update_keyframe(route[1], route[3], data))
        return True

    if route == ["episodes", "analyze"] and method == "POST":
        data = self._read_json()
        episode = self.app.episodes.analyze(
            title=str(data.get("title") or ""),
            chapter=str(data.get("chapter") or ""),
            novel_title=str(data.get("novelTitle") or ""),
            target_seconds=int(
                data.get("targetSeconds")
                or (int(data.get("sceneCount") or 0) * 5 if data.get("sceneCount") else 0)
                or 120
            ),
            duration=int(data.get("duration") or 5),
            ratio=str(data.get("ratio") or "16:9"),
            style=str(data.get("style") or ""),
            style_key=str(data.get("styleKey") or ""),
            generate_audio=parse_bool(data.get("generateAudio")),
            gag_enabled=parse_bool(data.get("gagEnabled")),
            tone_key=str(data.get("toneKey") or ""),
            tone=data.get("tone") if isinstance(data.get("tone"), dict) else None,
            notes=str(data.get("notes") or ""),
            chapters=data.get("chapters") if isinstance(data.get("chapters"), list) else None,
        )
        self._json({"episode": episode}, status=201)
        return True

    if len(route) >= 2 and route[0] == "episodes":
        episode_id = route[1]
        if len(route) == 3 and route[2] == "chapter" and method == "GET":
            self._json({"chapter": self.app.episodes.chapter_text(episode_id)})
            return True
        if len(route) == 3 and route[2] == "restyle-impact" and method == "GET":
            # 只读：切换前算清楚能无缝切，还是要重做多少图/视频。
            self._json(
                self.app.episodes.restyle_impact(
                    episode_id,
                    self._query(query, "styleKey"),
                )
            )
            return True
        if len(route) == 3 and route[2] == "replan" and method == "POST":
            data = self._read_json()
            episode = self.app.episodes.replan(
                episode_id,
                title=str(data.get("title") or "") or None,
            )
            self._json({"episode": episode}, status=201)
            return True
        if len(route) == 3 and route[2] == "restyle" and method == "POST":
            # 唯一换画风入口：切设置 + 撤下旧视觉资产 + 清掉文本里的旧风格词。
            data = self._read_json()
            self._json(
                self.app.episodes.restyle_apply(
                    episode_id,
                    str(data.get("styleKey") or ""),
                )
            )
            return True
        if len(route) == 3 and route[2] == "replan-in-place" and method == "POST":
            data = self._read_json()
            episode = self.app.episodes.replan_in_place(
                episode_id,
                force=parse_bool(data.get("force")),
            )
            self._json({"episode": episode}, status=201)
            return True
        if len(route) == 3 and route[2] == "split" and method == "POST":
            data = self._read_json()
            beat_ranges = data.get("beatRanges")
            self._json(
                self.app.episodes.split_episode(
                    episode_id,
                    episodes=int(data.get("episodes") or 0),
                    beat_ranges=beat_ranges if isinstance(beat_ranges, list) else None,
                    titles=data.get("titles") if isinstance(data.get("titles"), list) else None,
                    series_title=str(data.get("seriesTitle") or ""),
                ),
                status=201,
            )
            return True
        if len(route) == 4 and route[2] == "voice" and method == "POST":
            data = self._read_json()
            if route[3] == "plan":
                self._json({"episode": self.app.episodes.voice_plan(episode_id)}, status=201)
                return True
            if route[3] == "synthesize":
                job = self.app.episodes.voice_synthesize(
                    episode_id,
                    engine=str(data.get("engine") or ""),
                    only_missing=parse_bool(data.get("onlyMissing", True)),
                )
                self._json({"job": job}, status=202)
                return True
            if route[3] == "stop":
                self._json({"job": self.app.episodes.voice_stop(episode_id)}, status=202)
                return True
            if route[3] == "pacing":
                self._json(
                    {
                        "episode": self.app.episodes.voice_pacing(
                            episode_id,
                            scene_ids=data.get("sceneIds") if isinstance(data.get("sceneIds"), list) else None,
                            force=parse_bool(data.get("force")),
                        )
                    },
                    status=201,
                )
                return True
            if route[3] == "lock":
                self._json(
                    {
                        "episode": self.app.episodes.voice_lock(
                            episode_id,
                            locked=parse_bool(data.get("locked", True)),
                            force=parse_bool(data.get("force")),
                        )
                    },
                    status=201,
                )
                return True
            if route[3] == "infer":
                result = self.app.episodes.voice_infer(
                    episode_id,
                    names=data.get("names") if isinstance(data.get("names"), list) else None,
                    force=parse_bool(data.get("force")),
                    rebuild=parse_bool(data.get("rebuild", True)),
                )
                self._json(result, status=201)
                return True
            if route[3] == "cast":
                self._json(self.app.episodes.voice_cast_plan(episode_id), status=201)
                return True
            if route[3] == "preset":
                self._json(
                    self.app.episodes.voice_apply_preset(
                        episode_id,
                        str(data.get("characterId") or ""),
                        str(data.get("preset") or ""),
                    ),
                    status=201,
                )
                return True
            if route[3] == "design":
                self._json(
                    self.app.episodes.voice_design(
                        episode_id,
                        str(data.get("characterId") or ""),
                        sample_text=str(data.get("sampleText") or ""),
                    ),
                    status=201,
                )
                return True
            if route[3] == "fit":
                self._json(self.app.episodes.voice_fit(episode_id), status=201)
                return True
            if route[3] == "mode":
                self._json(
                    {"episode": self.app.episodes.voice_mode(episode_id, str(data.get("mode") or ""))},
                    status=201,
                )
                return True
            if route[3] == "performance":
                self._json(
                    {
                        "episode": self.app.episodes.voice_performance(
                            episode_id,
                            lines=data.get("lines") if isinstance(data.get("lines"), list) else [],
                        )
                    },
                    status=201,
                )
                return True
        if len(route) == 3 and route[2] == "stems" and method == "POST":
            data = self._read_json()
            scene_ids = data.get("sceneIds") if isinstance(data.get("sceneIds"), list) else None
            self._json(
                self.app.episodes.separate_stems(
                    episode_id,
                    scene_ids=scene_ids,
                    force=parse_bool(data.get("force", False)),
                ),
                status=201,
            )
            return True
        if len(route) == 4 and route[2] == "voice" and route[3] == "preview" and method == "POST":
            data = self._read_json()
            line_id = str(data.get("lineId") or "").strip()
            if not line_id:
                raise ValueError("缺少 lineId")
            self._json(
                self.app.episodes.voice_preview_line(
                    episode_id, line_id, split=parse_bool(data.get("split"))
                ),
                status=201,
            )
            return True
        if len(route) == 4 and route[2] == "voice" and method == "GET" and route[3] == "status":
            self._json(self.app.episodes.voice_status(episode_id))
            return True
        if len(route) == 4 and route[2] == "voice" and method == "GET" and route[3] == "audio":
            params = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            line_id = (params.get("line") or [""])[0]
            take_id = (params.get("take") or [""])[0]
            raw = str((params.get("raw") or ["0"])[0]).strip().lower() in {"1", "true", "yes"}
            target = self.app.episodes.voice_audio(
                episode_id, str(line_id), take_id=str(take_id), raw=raw
            )
            if not target:
                self._serve_404()
                return True
            self._send_file(target, content_type="audio/wav", no_store=True)
            return True
        if len(route) == 2:
            if method == "GET":
                self._json({"episode": self.app.episodes.get(episode_id)})
                return True
            if method == "PUT":
                data = self._read_json()
                updated = self.app.episodes.update(episode_id, data)
                # 换画风是最强的一条口味信号：记下来，下次默认就往这档走。
                if "styleKey" in data:
                    try:
                        self.app.taste.record_style(
                            str((updated.get("settings") or {}).get("styleKey") or "")
                        )
                    except Exception:
                        pass
                self._json({"episode": updated})
                return True
        if len(route) == 4 and route[2] == "scenes" and route[3] == "reorder" and method == "POST":
            data = self._read_json()
            ordered = data.get("sceneIds") if isinstance(data.get("sceneIds"), list) else []
            self._json({"episode": self.app.episodes.reorder_scenes(episode_id, ordered)})
            return True
        if len(route) == 5 and route[2] == "scenes" and route[4] in {"trash", "restore"} and method == "POST":
            self._read_json()
            episode = (
                self.app.episodes.trash_scene(episode_id, route[3])
                if route[4] == "trash"
                else self.app.episodes.restore_scene(episode_id, route[3])
            )
            self._json({"episode": episode})
            return True
        if len(route) == 5 and route[2] == "takes" and route[4] in {"map", "trash", "restore", "primary"} and method == "POST":
            data = self._read_json()
            if route[4] == "map":
                scene_id = str(data.get("sceneId") or "")
                if not scene_id:
                    self._json({"error": "缺少 sceneId"}, status=400)
                    return True
                episode = self.app.episodes.map_take(episode_id, route[3], scene_id)
            elif route[4] == "trash":
                episode = self.app.episodes.trash_take(episode_id, route[3])
            elif route[4] == "restore":
                episode = self.app.episodes.restore_take(episode_id, route[3])
            else:
                episode = self.app.episodes.primary_take(episode_id, route[3])
            self._json({"episode": episode})
            return True
        if len(route) == 3 and route[2] == "scan-sources" and method == "POST":
            self._read_json()
            self._json({"episode": self.app.episodes.scan_sources(episode_id)})
            return True
        if len(route) == 4 and route[2] == "beats" and method == "PUT":
            try:
                index = int(route[3])
            except ValueError:
                self._json({"error": "节拍序号无效"}, status=400)
                return True
            data = self._read_json()
            self._json({"episode": self.app.episodes.update_beat(episode_id, index, data)})
            return True
        if len(route) == 5 and route[2] == "chains" and route[4] == "generate" and method == "POST":
            self._read_json()
            self._json({"episode": self.app.episodes.generate_chain(episode_id, route[3])})
            return True
        if len(route) == 5 and route[2] == "beats" and route[4] == "triage" and method == "POST":
            try:
                index = int(route[3])
            except ValueError:
                self._json({"error": "节拍序号无效"}, status=400)
                return True
            data = self._read_json()
            self._json({
                "episode": self.app.episodes.triage_narration(
                    episode_id,
                    index,
                    force=parse_bool(data.get("force")),
                )
            })
            return True
        if len(route) == 5 and route[2] == "beats" and route[4] == "direct" and method == "POST":
            try:
                index = int(route[3])
            except ValueError:
                self._json({"error": "节拍序号无效"}, status=400)
                return True
            data = self._read_json()
            self._json({
                "episode": self.app.episodes.direct_beat(
                    episode_id,
                    index,
                    force=parse_bool(data.get("force")),
                )
            })
            return True
        if len(route) == 5 and route[2] == "beats" and route[4] == "breakdown" and method == "POST":
            try:
                index = int(route[3])
            except ValueError:
                self._json({"error": "节拍序号无效"}, status=400)
                return True
            data = self._read_json()
            self._json({
                "episode": self.app.episodes.breakdown_beat(
                    episode_id,
                    index,
                    force=parse_bool(data.get("force")),
                )
            })
            return True
        if len(route) == 3 and route[2] == "scriptify" and method == "POST":
            data = self._read_json()
            scene_ids = data.get("sceneIds")
            self._json({
                "episode": self.app.episodes.scriptify(
                    episode_id,
                    scene_ids if isinstance(scene_ids, list) else None,
                )
            })
            return True
        if len(route) == 3 and route[2] == "compose" and method == "POST":
            data = self._read_json()
            subtitles = data.get("subtitles")
            self._json({
                "episode": self.app.episodes.compose(
                    episode_id,
                    only_ready=parse_bool(data.get("onlyReady")),
                    subtitles=None if subtitles is None else parse_bool(subtitles),
                )
            })
            return True
        if len(route) == 5 and route[2] == "scenes" and route[4] == "graphic" and method == "GET":
            self._json(self.app.episodes.list_graphic_blocks(episode_id, route[3]))
            return True
        if len(route) == 5 and route[2] == "scenes" and route[4] == "graphic" and method == "POST":
            data = self._read_json() or {}
            block_index = data.get("blockIndex")
            self._json({
                "episode": self.app.episodes.attach_graphic_layer(
                    episode_id,
                    route[3],
                    block_index=int(block_index) if block_index is not None else None,
                    x=data.get("x"),
                    y=data.get("y"),
                    width=data.get("width"),
                    mode=data.get("mode") or None,
                    from_seconds=data.get("from"),
                    to_seconds=data.get("to"),
                )
            })
            return True
        if len(route) == 5 and route[2] == "scenes" and route[4] == "graphic" and method == "DELETE":
            self._json({"episode": self.app.episodes.detach_graphic_layer(episode_id, route[3])})
            return True
        if len(route) == 4 and route[2] == "scenes" and route[3] == "validate" and method == "POST":
            data = self._read_json()
            scene_ids = data.get("sceneIds")
            self._json(
                self.app.episodes.check_scenes(
                    episode_id,
                    scene_ids if isinstance(scene_ids, list) else None,
                )
            )
            return True
        if len(route) == 4 and route[2] == "scenes" and method == "POST":
            if route[3] == "generate":
                data = self._read_json()
                scene_ids = data.get("sceneIds")
                self._json(
                    {
                        "episode": self.app.episodes.generate_scenes(
                            episode_id,
                            scene_ids if isinstance(scene_ids, list) else None,
                            force=parse_bool(data.get("force")),
                            allow_missing_frames=parse_bool(data.get("allowMissingFrames")),
                        )
                    }
                )
                return True
            if route[3] == "poll":
                self._read_json()
                self._json({"episode": self.app.episodes.poll_scenes(episode_id)})
                return True
        if len(route) == 3 and route[2] == "cast" and method == "POST":
            data = self._read_json()
            self._json({"episode": self.app.episodes.add_cast_member(episode_id, data)})
            return True
        if len(route) == 4 and route[2] == "cast" and method == "DELETE":
            try:
                index = int(route[3])
            except ValueError as exc:
                raise ValueError("人物索引无效") from exc
            self._json({"episode": self.app.episodes.remove_cast_member(episode_id, index)})
            return True
        if len(route) == 5 and route[2] == "cast" and route[4] == "reference" and method == "POST":
            try:
                index = int(route[3])
            except ValueError as exc:
                raise ValueError("人物索引无效") from exc
            data = self._read_json()
            self._json({
                "episode": self.app.episodes.set_cast_reference(
                    episode_id, index, str(data.get("imageId") or "")
                )
            })
            return True
        if len(route) == 5 and route[2] == "cast" and route[4] == "character" and method == "POST":
            try:
                index = int(route[3])
            except ValueError as exc:
                raise ValueError("人物索引无效") from exc
            data = self._read_json()
            self._json({
                "episode": self.app.episodes.relink_cast_character(
                    episode_id, index, str(data.get("characterId") or "")
                )
            })
            return True
        if len(route) == 5 and route[2] == "cast" and route[4] == "prepare" and method == "POST":
            try:
                index = int(route[3])
            except ValueError as exc:
                raise ValueError("人物索引无效") from exc
            data = self._read_json()
            self._json(
                {
                    "episode": self.app.episodes.prepare_cast_member(
                        episode_id, index, force=parse_bool(data.get("force"))
                    )
                }
            )
            return True

    if route == ["feedback"] and method == "POST":
        # 人工参与的最小单位：一张图点 👍 / 👎（可带原因）。不阻塞任何流程。
        data = self._read_json()
        image_id = str(data.get("imageId") or "").strip()
        verdict = str(data.get("verdict") or "").strip().lower()
        if verdict not in {"like", "dislike"}:
            raise ValueError("verdict 只能是 like / dislike")
        reasons = [str(item).strip() for item in (data.get("reasons") or []) if str(item).strip()]
        image = self.app.library.get_image(image_id) if image_id else None
        style_key = str(getattr(image, "style_key", "") or "")
        scope = str(data.get("scope") or "").strip()
        episode_id = str(data.get("episodeId") or "").strip()
        if not scope and episode_id:
            try:
                scope = self.app.episodes._taste_scope(self.app.episodes.get(episode_id))
            except Exception:
                scope = ""
        try:
            self.app.taste.scoped(scope).record_feedback(
                verdict,
                reasons=reasons,
                style_key=style_key,
                note=str(data.get("note") or ""),
            )
        except Exception:
            pass
        try:
            from .decisions import log_decision

            log_decision(
                self.app.config,
                {
                    "kind": "feedback",
                    "imageId": image_id or None,
                    "verdict": verdict,
                    "reasons": reasons,
                    "note": str(data.get("note") or "")[:200] or None,
                    "styleKey": style_key or None,
                    "episode": str(data.get("episodeId") or "") or None,
                    "sceneId": str(data.get("sceneId") or "") or None,
                },
            )
        except Exception:
            pass
        self._json(
            {
                "imageId": image_id,
                "verdict": verdict,
                "taste": self.app.taste.scoped(
                    str(data.get("scope") or "")
                ).summary(),
            }
        )
        return True

    if route == ["taste"] and method == "GET":
        scope = self._query(query, "scope")
        self._json({"taste": self.app.taste.scoped(scope).summary()})
        return True

    if route == ["taste"] and method == "POST":
        # 人工参与是「点一下 / 改一句」，不是审批；清空也只是把这一档的偏好归零。
        data = self._read_json()
        store = self.app.taste.scoped(str(data.get("scope") or ""))
        if parse_bool(data.get("clear")):
            store.clear()
        self._json({"taste": store.summary()})
        return True

    if route == ["calibration"] and method == "GET":
        from .calibration import summary as calibration_summary

        self._json({"calibration": calibration_summary(self.app.config)})
        return True

    if route == ["calibration"] and method == "POST":
        from .calibration import fit as calibration_fit

        self._json({"calibration": calibration_fit(self.app.config)})
        return True

    return False

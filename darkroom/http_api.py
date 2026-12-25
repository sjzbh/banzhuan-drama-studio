"""HTTP API and static file server for Banzhuan Drama Studio."""

from __future__ import annotations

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

from . import APP_NAME, __version__
from .documents import DocumentError, SUPPORTED_EXTENSIONS, extract_document
from .lab import PARAMETER_GROUPS, DEFAULTS, PRESETS, compose_fields, default_name, normalize_params, prompt_suffix
from .automation import AutomationService
from .bible import CharacterBibleService, EXPRESSION_SLOTS, OUTFIT_SLOTS, VIEW_SLOTS
from .lora import LoraService
from .comfy import ComfyClient
from .poses import PoseService
from .director import RULES, action_plan_for_beat, rules_for
from .narrative import STRATEGIES, NarrativeService
from .onboarding import OnboardingService
from .profile import ProfileService
from .quality import DeliveryService, QualityGateService
from .style_bible import StyleBibleService
from .taste import TasteStore
from .pipeline import EpisodeService
from .previs import PrevisService
from .previs_video import WorldVideoService
from .shorts import KINDS, RATIOS, ShortVideoService
from .publish import BilibiliPublisher, DouyinPublisher
from .assets import AssetService
from .packs import PackService
from .looks import face_hair_body_text, look_text
from .wardrobe import design_look, scene_catalog
from .registry import Registry
from .season import SeasonService
from . import tone as tone_layer
from . import voice as voice_layer
from . import director_styles as director_style_layer
from .styles import (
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
from .providers import ImageGenerationService, ProviderError, VideoTaskService
from .jobs import JobStore, JobWorker
from .routes.manifest import ROUTES as ROUTE_MANIFEST
from .search import SearchService
from .store import Character, Library
from .utils import clip_text, now_iso, parse_bool, read_json, split_list

LOGGER = logging.getLogger("darkroom.http")
MAX_BODY_BYTES = 38 * 1024 * 1024
JSON_LIMIT = 2 * 1024 * 1024
STATIC_MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".json": "application/json; charset=utf-8",
    ".mp4": "video/mp4",
    ".srt": "text/plain; charset=utf-8",
}
def _open_local_path(path: Path) -> None:
    """在系统文件管理器里打开一个目录（只由本机用户主动触发）。"""
    if os.name == "nt":
        os.startfile(str(path))  # type: ignore[attr-defined]
        return
    subprocess.Popen(["xdg-open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _open_url(url: str) -> None:
    """用系统默认浏览器打开发布页；不要在应用窗口里塞一个投稿后台。"""
    if os.name == "nt":
        os.startfile(url)  # type: ignore[attr-defined]
        return
    subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


API_INDEX = {
    "name": APP_NAME,
    "version": __version__,
    "auth": "local only; API key is held server-side",
    # 路由表是唯一事实源；docs/API.md 的索引由 tools/check_api_docs.py 同步。
    "endpoints": [
        f"{'|'.join(item['methods'])} {item['path']}" for item in ROUTE_MANIFEST
    ],
}


class AppContext:
    def __init__(self, config, library: Library) -> None:
        self.config = config
        self.library = library
        # Persistent queue lives in the same registry.sqlite as the asset index.
        self.jobs = JobStore(config)
        self.job_worker: JobWorker | None = None
        # 素材包导入的画风预设：启动时登记一次，失败也不影响内置预设。
        try:
            load_user_styles(config)
        except Exception:  # noqa: BLE001
            pass
        self.profile = ProfileService(config)
        self.onboarding = OnboardingService(config)
        self.search = SearchService(library)
        self.image_generation = ImageGenerationService(library, config)
        self.video_tasks = VideoTaskService(library, config)
        self.video_tasks.jobs = self.jobs
        self.shorts = ShortVideoService(
            config, library, image_service=self.image_generation, video_service=self.video_tasks
        )
        self.shorts.jobs = self.jobs
        self.bilibili = BilibiliPublisher(config)
        self.douyin = DouyinPublisher(config)
        self.bibles = CharacterBibleService(config, library)
        self.loras = LoraService(config, library, bibles=self.bibles)
        self.poses = PoseService(config, library)
        self.style_bible = StyleBibleService(config)
        self.taste = TasteStore(config)
        self.episodes = EpisodeService(
            config, library, bibles=self.bibles, style_bible=self.style_bible, taste=self.taste
        )
        self.episodes.jobs = self.jobs
        self.previs = PrevisService(config, self.episodes)
        self.world_video = WorldVideoService(config, self.previs, self.episodes)
        self.narrative = NarrativeService(config, self.episodes)
        self.assets = AssetService(config)
        self.packs = PackService(config)
        self.registry = Registry(config)
        self.quality = QualityGateService(
            config, library, self.episodes, self.registry, self.style_bible
        )
        self.delivery = DeliveryService(config, self.quality, self.episodes)
        self.automation = AutomationService(
            config, self.episodes, self.narrative, self.quality, self.delivery
        )
        self.seasons = SeasonService(config, library, self.episodes)

    # ------------------------------------------------------------------
    # persistent job worker
    # ------------------------------------------------------------------
    def start_jobs(self) -> JobWorker | None:
        """Start the independent worker thread and reconcile unfinished work.

        ``BANZHUAN_JOB_WORKER=0`` disables it for deterministic API tests; the
        normal desktop/server entrypoint enables it.
        """
        if str(os.environ.get("BANZHUAN_JOB_WORKER", "1")).strip() == "0":
            return None
        if self.job_worker and self.job_worker.alive:
            return self.job_worker
        worker = JobWorker(self.jobs, poll_interval=2.0)
        worker.register("library_video", self._job_library_video)
        worker.register("episode_scene", self._job_episode_scene)
        worker.register("short_video", self._job_short_video)
        self._reconcile_pending_jobs()
        self.job_worker = worker
        worker.start()
        return worker

    def stop_jobs(self) -> None:
        if self.job_worker:
            self.job_worker.stop()

    def stop_previs(self) -> None:
        self.world_video.stop_all()
        self.previs.stop_all()

    def _reconcile_pending_jobs(self) -> int:
        """Recover tasks created before the job queue / before a restart."""
        enqueued = 0
        before = self.jobs.summary()["counts"]
        for task in self.library.list_tasks(limit=1000):
            if str(task.get("status") or "") not in {"queued", "running"}:
                continue
            task_id = str(task.get("id") or "")
            provider_task_id = str(task.get("providerTaskId") or "")
            if not task_id or not provider_task_id:
                continue
            self.jobs.enqueue(
                "library_video",
                {"taskId": task_id, "providerTaskId": provider_task_id},
                idempotency_key=f"library:{task_id}:{provider_task_id}",
                provider_task_id=provider_task_id,
            )
        for path in sorted(self.config.episodes_dir.glob("*.json")):
            try:
                episode = read_json(path, {})
            except Exception:  # noqa: BLE001
                continue
            if not isinstance(episode, dict):
                continue
            episode_id = str(episode.get("id") or "")
            for scene in episode.get("scenes") or []:
                if not isinstance(scene, dict) or scene.get("trashed"):
                    continue
                scene_id = str(scene.get("id") or "")
                segments = [
                    item for item in (scene.get("segments") or []) if isinstance(item, dict)
                ]
                if segments:
                    for segment in segments:
                        if str(segment.get("status") or "") not in {"queued", "running"}:
                            continue
                        seg_task = str(segment.get("providerTaskId") or "")
                        seg_id = str(segment.get("segmentId") or "")
                        if not (episode_id and scene_id and seg_id and seg_task):
                            continue
                        self.jobs.enqueue(
                            "episode_scene",
                            {"episodeId": episode_id, "sceneId": scene_id, "segmentId": seg_id},
                            idempotency_key=(
                                f"episode:{episode_id}:{scene_id}:{seg_id}:{seg_task}"
                            ),
                            provider_task_id=seg_task,
                        )
                    continue
                if str(scene.get("status") or "") not in {"queued", "running"}:
                    continue
                provider_task_id = str(scene.get("providerTaskId") or "")
                if not (episode_id and scene_id and provider_task_id):
                    continue
                self.jobs.enqueue(
                    "episode_scene",
                    {"episodeId": episode_id, "sceneId": scene_id},
                    idempotency_key=f"episode:{episode_id}:{scene_id}:{provider_task_id}",
                    provider_task_id=provider_task_id,
                )
        for path in sorted(self.config.shorts_dir.glob("sv*.json")):
            try:
                project = read_json(path, {})
            except Exception:  # noqa: BLE001
                continue
            if not isinstance(project, dict):
                continue
            project_id = str(project.get("id") or "")
            for shot in project.get("shots") or []:
                if not isinstance(shot, dict):
                    continue
                if str(shot.get("status") or "") not in {"queued", "running"}:
                    continue
                task_id = str(shot.get("taskId") or "")
                if not (project_id and task_id):
                    continue
                self.jobs.enqueue(
                    "short_video",
                    {"projectId": project_id, "taskId": task_id},
                    idempotency_key=f"shorts:{project_id}:{task_id}",
                    provider_task_id=task_id,
                )
        after = self.jobs.summary()["counts"]
        enqueued = max(0, sum(after.values()) - sum(before.values()))
        return enqueued

    def _job_library_video(self, job: dict[str, Any]) -> dict[str, Any]:
        task_id = str((job.get("payload") or {}).get("taskId") or "")
        if not task_id:
            return {"status": "failed", "error": "任务缺少 taskId", "error_code": "invalid_job"}
        task = self.video_tasks.refresh(task_id)
        state = str(task.get("status") or "queued")
        if state == "succeeded":
            return {"status": "succeeded", "result": {"taskId": task_id, "video": task.get("video")}}
        if state in {"failed", "expired"}:
            return {
                "status": "failed",
                "error": str(task.get("error") or "视频生成失败"),
                "error_code": "provider_task_failed",
                "result": {"taskId": task_id},
            }
        return {"status": "pending", "delay": 3.0, "result": {"taskId": task_id, "state": state}}

    def _job_episode_scene(self, job: dict[str, Any]) -> dict[str, Any]:
        payload = job.get("payload") or {}
        episode_id = str(payload.get("episodeId") or "")
        scene_id = str(payload.get("sceneId") or "")
        if not (episode_id and scene_id):
            return {"status": "failed", "error": "任务缺少 episodeId/sceneId", "error_code": "invalid_job"}
        self.episodes.poll_scenes(episode_id)
        episode = self.episodes.get(episode_id)
        scene = next(
            (
                item
                for item in (episode.get("scenes") or [])
                if isinstance(item, dict) and str(item.get("id")) == scene_id
            ),
            None,
        )
        if scene is None:
            return {"status": "succeeded", "result": {"episodeId": episode_id, "sceneId": scene_id, "skipped": True}}
        state = str(scene.get("status") or "queued")
        if state == "succeeded":
            return {
                "status": "succeeded",
                "result": {"episodeId": episode_id, "sceneId": scene_id, "takeId": scene.get("primaryTakeId")},
            }
        if state in {"failed", "expired"}:
            return {
                "status": "failed",
                "error": str(scene.get("error") or "分镜视频生成失败"),
                "error_code": "provider_task_failed",
                "result": {"episodeId": episode_id, "sceneId": scene_id},
            }
        return {
            "status": "pending",
            "delay": 3.0,
            "result": {"episodeId": episode_id, "sceneId": scene_id, "state": state},
        }

    def _job_short_video(self, job: dict[str, Any]) -> dict[str, Any]:
        payload = job.get("payload") or {}
        project_id = str(payload.get("projectId") or "")
        if not project_id:
            return {"status": "failed", "error": "任务缺少 projectId", "error_code": "invalid_job"}
        project = self.shorts.poll(project_id)
        shots = [item for item in (project.get("shots") or []) if isinstance(item, dict)]
        pending = [item for item in shots if str(item.get("status") or "") in {"queued", "running"}]
        if pending:
            return {
                "status": "pending",
                "delay": 3.0,
                "result": {"projectId": project_id, "pending": len(pending)},
            }
        failed = [item for item in shots if str(item.get("status") or "") in {"failed", "expired"}]
        if failed:
            return {
                "status": "failed",
                "error": str(failed[0].get("error") or "短视频镜头生成失败"),
                "error_code": "provider_task_failed",
                "result": {"projectId": project_id, "failed": len(failed)},
            }
        return {"status": "succeeded", "result": {"projectId": project_id, "shots": len(shots)}}

    def bootstrap(self) -> dict[str, Any]:
        director_library = director_style_layer.library_for(self.config)
        return {
            "app": {
                "name": APP_NAME,
                "version": __version__,
                "tagline": "为提示词留一间隔绝噪音的工作间。",
            },
            "stats": self.library.stats(),
            "taxonomy": self.library.taxonomy_with_usage(),
            "settings": self.config.public_settings(),
            "styles": style_options(),
            "directorStyles": director_library.options(),
            "directorStyleErrors": director_library.errors,
            "tones": tone_layer.options(),
            "voiceEngines": voice_layer.available_engines(self.config),
            "assets": self.assets.summary(),
            "registry": self.registry.stats(),
            "styleBible": self.style_bible.summary(),
            "profile": self.profile.summary(),
            "onboarding": self.onboarding.summary(),
            "sidebar": {
                "recentTasks": [
                    self.video_tasks.public(task) for task in self.library.list_tasks(limit=5)
                ]
            },
            "jobs": {
                "summary": self.jobs.summary(),
                "recent": self.jobs.list(limit=12),
            },
        }


class DarkroomHandler(BaseHTTPRequestHandler):
    server_version = f"BanzhuanStudio/{__version__}"
    protocol_version = "HTTP/1.1"
    context: AppContext

    # ------------------------------------------------------------------
    # plumbing
    # ------------------------------------------------------------------
    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        LOGGER.debug("%s - %s", self.address_string(), fmt % args)

    @property
    def app(self) -> AppContext:
        return self.server.context  # type: ignore[attr-defined]

    def do_HEAD(self) -> None:  # noqa: N802
        self._head_only = True
        self._dispatch("GET")

    def do_GET(self) -> None:  # noqa: N802
        self._head_only = False
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._head_only = False
        self._dispatch("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._head_only = False
        self._dispatch("PUT")

    def do_PATCH(self) -> None:  # noqa: N802
        self._head_only = False
        self._dispatch("PUT")

    def do_DELETE(self) -> None:  # noqa: N802
        self._head_only = False
        self._dispatch("DELETE")

    def _dispatch(self, method: str) -> None:
        # HTTP/1.1 keep-alive reuses this handler instance for every request on
        # the connection.  The body cache must be per-request, not per-socket.
        self._body_cache = None
        parsed = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(parsed.path)
        try:
            if path == "/api" or path.startswith("/api/"):
                self._handle_api(method, path, urllib.parse.parse_qs(parsed.query, keep_blank_values=True))
                return
            if path.startswith("/animatic-media/"):
                if method in {"GET", "HEAD"}:
                    self._serve_animatic_media(path)
                else:
                    self._json({"error": "Method not allowed"}, status=405)
                return
            if path.startswith("/previs-media/"):
                if method in {"GET", "HEAD"}:
                    self._serve_previs_media(path)
                else:
                    self._json({"error": "Method not allowed"}, status=405)
                return
            if path.startswith("/media/"):
                if method == "GET":
                    self._serve_media(path)
                else:
                    self._json({"error": "Method not allowed"}, status=405)
                return
            if path.startswith("/shorts-media/"):
                if method == "GET":
                    self._serve_shorts_media(path)
                else:
                    self._json({"error": "Method not allowed"}, status=405)
                return
            self._serve_static(path, method)
        except ProviderError as exc:
            LOGGER.warning("provider error: %s", exc.message)
            self._json(exc.to_dict(), status=exc.status if 400 <= exc.status < 600 else 502)
        except KeyError as exc:
            message = str(exc.args[0]) if exc.args else "资源不存在"
            self._json({"error": message}, status=404)
        except ValueError as exc:
            self._json({"error": str(exc)}, status=400)
        except FileNotFoundError as exc:
            self._json({"error": str(exc) or "文件不存在"}, status=404)
        except BrokenPipeError:
            pass
        except Exception as exc:  # noqa: BLE001
            LOGGER.exception("unhandled request error")
            self._json({"error": "服务器处理请求时出错。", "detail": str(exc)[:300]}, status=500)

    def _json(self, data: Any, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._security_headers(api=True)
        self.end_headers()
        if not getattr(self, "_head_only", False):
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _security_headers(self, api: bool = False) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store" if api else "no-cache")
        if not api:
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; "
                "style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; "
                "frame-src http://127.0.0.1:*; "
                "font-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'",
            )

    def _read_body_bytes(self) -> bytes:
        """Read the request body once.

        Every API handler may call this, but some routes (``bilibili/login/start``
        and friends) don't need the JSON at all.  Those routes still have to
        drain the body, otherwise HTTP/1.1 keep-alive reuses the socket with
        ``{}`` still in front of the next request line and the server reports
        ``Unsupported method ('{}POST')``.
        """
        cached = getattr(self, "_body_cache", None)
        if cached is not None:
            return cached
        transfer = str(self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in transfer:
            chunks: list[bytes] = []
            total = 0
            while True:
                line = self.rfile.readline(65537)
                if not line:
                    break
                try:
                    size = int(line.split(b";", 1)[0].strip() or b"0", 16)
                except ValueError as exc:
                    raise ValueError("分块请求体格式无效") from exc
                if size <= 0:
                    # Consume trailers up to the blank line.
                    while True:
                        trailer = self.rfile.readline(65537)
                        if trailer in {b"", b"\r\n", b"\n"}:
                            break
                    break
                total += size
                if total > MAX_BODY_BYTES:
                    raise ValueError("请求体过大（上限 38 MB）")
                chunks.append(self.rfile.read(size))
                self.rfile.read(2)  # trailing CRLF
            body = b"".join(chunks)
            self._body_cache = body
            return body
        raw_length = self.headers.get("Content-Length") or "0"
        try:
            length = int(raw_length)
        except ValueError as exc:
            raise ValueError("请求长度无效") from exc
        if length <= 0:
            self._body_cache = b""
            return b""
        if length > MAX_BODY_BYTES:
            raise ValueError("请求体过大（上限 38 MB）")
        body = self.rfile.read(length)
        self._body_cache = body
        return body

    def _read_json(self) -> dict[str, Any]:
        body = self._read_body_bytes()
        if not body:
            return {}
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("请求体不是有效的 JSON") from exc
        if not isinstance(data, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return data

    def _query(self, query: dict[str, list[str]], name: str, default: str = "") -> str:
        values = query.get(name)
        return values[0] if values else default

    def _int_query(self, query: dict[str, list[str]], name: str, default: int, low: int, high: int) -> int:
        try:
            value = int(self._query(query, name, str(default)))
        except (TypeError, ValueError):
            value = default
        return max(low, min(high, value))

    # ------------------------------------------------------------------
    # static + media
    # ------------------------------------------------------------------
    def _serve_static(self, path: str, method: str) -> None:
        if method not in {"GET", "HEAD"}:
            self._json({"error": "Method not allowed"}, status=405)
            return
        if path in {"/", "/index.html"}:
            target = self.app.config.web_root / "index.html"
        elif path in {"/shorts", "/shorts/", "/shorts.html"}:
            target = self.app.config.web_root / "shorts.html"
        elif path == "/favicon.svg":
            target = self.app.config.web_root / "favicon.svg"
        elif path.startswith("/assets/"):
            name = path[len("/assets/") :]
            target = (self.app.config.web_root / "assets" / name).resolve()
            assets_root = (self.app.config.web_root / "assets").resolve()
            if assets_root not in target.parents:
                target = assets_root / "__missing__"
        else:
            self._serve_404()
            return
        if not target.is_file():
            self._serve_404()
            return
        self._send_file(target, content_type=STATIC_MIME.get(target.suffix.lower(), "application/octet-stream"))

    def _serve_media(self, path: str) -> None:
        prefix = "/media/"
        relative = path[len(prefix) :]
        if relative.startswith("pack/"):
            self._serve_pack_media(relative[len("pack/") :])
            return
        parts = relative.split("/", 1)
        if len(parts) != 2 or not parts[0] or not parts[1]:
            self._serve_404()
            return
        kind, filename = parts
        target = self.app.library.media_path(kind, filename)
        if not target:
            self._serve_404()
            return
        mime = STATIC_MIME.get(target.suffix.lower(), "application/octet-stream")
        if target.suffix.lower() == ".mp4":
            self._send_video(target)
        else:
            self._send_file(target, content_type=mime)

    def _serve_pack_media(self, relative: str) -> None:
        """Serve one entry out of a compressed character pack.

        The bytes are read by offset from the zip — nothing is unpacked to
        disk, so a 2.4 GB collection still answers a single image instantly.
        """
        parts = relative.split("/", 1)
        if len(parts) != 2 or not parts[0] or not parts[1]:
            self._serve_404()
            return
        pack_id, name = parts
        found = self.app.packs.blob(pack_id, name)
        if not found:
            self._serve_404()
            return
        data, mime = found
        etag = '"%x-%x"' % (binascii.crc32(data) & 0xFFFFFFFF, len(data))
        if self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "public, max-age=86400")
        self.send_header("ETag", etag)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        if not getattr(self, "_head_only", False):
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _serve_shorts_media(self, path: str) -> None:
        prefix = "/shorts-media/"
        relative = path[len(prefix):]
        parts = relative.split("/", 2)
        if len(parts) != 2 or not parts[0] or not parts[1]:
            self._serve_404()
            return
        project_id, filename = parts
        if not re.match(r"^sv\d{4,}$", project_id) or "/" in filename or "\\" in filename:
            self._serve_404()
            return
        root = (self.app.config.shorts_dir / project_id).resolve()
        target = (root / filename).resolve()
        if root not in target.parents or not target.is_file():
            self._serve_404()
            return
        if target.suffix.lower() == ".mp4":
            self._send_video(target)
        elif target.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".srt"}:
            self._send_file(target, content_type=STATIC_MIME.get(target.suffix.lower(), "application/octet-stream"))
        else:
            self._serve_404()

    def _serve_previs_media(self, path: str) -> None:
        """只提供原文世界白模的当前成片 ``previs/<slug>/world/video.mp4``。"""
        prefix = "/previs-media/"
        relative = path[len(prefix):]
        parts = relative.split("/", 1)
        if len(parts) != 2 or not parts[0] or not parts[1]:
            self._serve_404()
            return
        slug, filename = parts
        if not re.match(r"^[A-Za-z0-9._-]{1,80}$", slug) or slug in {".", ".."}:
            self._serve_404()
            return
        if filename != "video.mp4" or ".." in filename or "\\" in filename:
            self._serve_404()
            return
        root = (self.app.config.previs_dir / slug / "world").resolve()
        target = (root / filename).resolve()
        if root not in target.parents or not target.is_file():
            self._serve_404()
            return
        self._send_video(target)

    def _serve_animatic_media(self, path: str) -> None:
        """Serve vault/animatic/<episodeSlug>/* (preview.html / preview.mp4 / cards / manifest)."""
        prefix = "/animatic-media/"
        relative = path[len(prefix):]
        parts = relative.split("/", 1)
        if len(parts) != 2 or not parts[0] or not parts[1]:
            self._serve_404()
            return
        slug, filename = parts
        if not re.match(r"^[A-Za-z0-9_-]{1,60}$", slug):
            self._serve_404()
            return
        if not re.match(
            r"^(?:preview\.(?:html|mp4)|animatic\.json|audio\.wav|timeline\.(?:otio|fcpxml|edl)|shotlist\.csv|cards/[A-Za-z0-9_.-]+\.png)$",
            filename,
        ):
            self._serve_404()
            return
        if ".." in filename or "\\" in filename:
            self._serve_404()
            return
        root = (self.app.config.animatic_dir / slug).resolve()
        target = (root / filename).resolve()
        if root not in target.parents or not target.is_file():
            self._serve_404()
            return
        suffix = target.suffix.lower()
        if suffix == ".mp4":
            self._send_video(target)
        elif suffix == ".html":
            self._send_animatic_html(target)
        elif suffix == ".png":
            self._send_file(target, content_type="image/png", no_store=True)
        elif suffix == ".json":
            self._send_file(target, content_type="application/json; charset=utf-8", no_store=True)
        elif suffix == ".wav":
            self._send_file(target, content_type="audio/wav", no_store=True)
        elif suffix in {".otio", ".fcpxml", ".edl", ".csv"}:
            from .animatic import EXPORT_MEDIA_TYPES

            self._send_file(
                target,
                content_type=EXPORT_MEDIA_TYPES.get(suffix, "application/octet-stream"),
                no_store=True,
            )
        else:
            self._serve_404()

    def _send_animatic_html(self, target: Path) -> None:
        """预演 HTML 是自包含离线幻灯片（内联 style/script），且需要在同源 iframe 中显示。

        这里单独下发最小 CSP：只允许内联样式/脚本和同源图片，禁止外部请求，
        frame-ancestors 只放开 self，不复用主站禁止内联脚本的策略。
        """
        try:
            data = target.read_bytes()
        except OSError:
            self._serve_404()
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; img-src 'self' data:; media-src 'self'; style-src 'unsafe-inline'; "
            "script-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'self'",
        )
        self.end_headers()
        if not getattr(self, "_head_only", False):
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _serve_404(self) -> None:
        body = b"404 / not found"
        self.send_response(404)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._security_headers()
        self.end_headers()
        if not getattr(self, "_head_only", False):
            self.wfile.write(body)

    def _send_file(self, target: Path, content_type: str, *, no_store: bool = False) -> None:
        try:
            data = target.read_bytes()
        except OSError:
            self._serve_404()
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        # 试听必须拿到刚重配的文件：浏览器缓存一小时的话，用户会以为没生效。
        self.send_header(
            "Cache-Control",
            "no-store, max-age=0" if no_store else "public, max-age=3600",
        )
        self._security_headers()
        self.end_headers()
        if not getattr(self, "_head_only", False):
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _send_video(self, target: Path) -> None:
        try:
            file_size = target.stat().st_size
        except OSError:
            self._serve_404()
            return
        range_header = self.headers.get("Range")
        start, end = 0, file_size - 1
        partial = False
        if range_header:
            match = re.match(r"bytes=(\d*)-(\d*)$", range_header.strip())
            if match:
                raw_start, raw_end = match.groups()
                if raw_start:
                    start = int(raw_start)
                if raw_end:
                    end = int(raw_end)
                if not raw_start and raw_end:
                    start = max(0, file_size - int(raw_end))
                    end = file_size - 1
                partial = True
            if start < 0 or end >= file_size or start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{file_size}")
                self.send_header("Content-Length", "0")
                self._security_headers()
                self.end_headers()
                return
        length = end - start + 1
        try:
            with target.open("rb") as handle:
                handle.seek(start)
                data = handle.read(length)
        except OSError:
            self._serve_404()
            return
        self.send_response(206 if partial else 200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "public, max-age=3600")
        if partial:
            self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
        self._security_headers()
        self.end_headers()
        if not getattr(self, "_head_only", False):
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

    # ------------------------------------------------------------------
    # API routing
    # ------------------------------------------------------------------
    def _handle_api(self, method: str, path: str, query: dict[str, list[str]]) -> None:
        # Drain the body before routing.  A route that doesn't parse JSON still
        # must consume what the client sent, or keep-alive gets out of sync.
        if method != "GET":
            self._read_body_bytes()
        if path == "/api" or path == "/api/":
            self._json(API_INDEX)
            return
        segments = [segment for segment in path.split("/") if segment]
        if not segments or segments[0] != "api":
            self._json({"error": "Not found"}, status=404)
            return
        route = segments[1:]


        # Domain modules own the route handlers; http_api.py only owns transport
        # and static files.  See darkroom/routes/__init__.py for the route table.
        from .routes import ROUTE_HANDLERS

        for route_handler in ROUTE_HANDLERS:
            if route_handler(self, method, route, query):
                return

        self._json({"error": f"接口不存在：{method} {path}"}, status=404)

    # ------------------------------------------------------------------
    # handlers
    # ------------------------------------------------------------------
    def _list_prompts(self, query: dict[str, list[str]]) -> None:
        q = self._query(query, "q")
        filters = query.get("f", [])
        sort = self._query(query, "sort", "relevance")
        if sort not in {"relevance", "newest", "oldest", "updated"}:
            sort = "relevance"
        limit = self._int_query(query, "limit", 80, 1, 300)
        offset = self._int_query(query, "offset", 0, 0, 100000)
        result = self.app.search.search_prompts(
            query=q,
            filters=filters,
            sort=sort,
            limit=limit,
            offset=offset,
            favorite_only=parse_bool(self._query(query, "favorite")),
            has_image=parse_bool(self._query(query, "hasImage")),
        )
        result["settings"] = self.app.config.public_settings()
        self._json(result)

    def _asset_public(self, item: dict[str, Any]) -> dict[str, Any]:
        data = json.loads(json.dumps(item, ensure_ascii=False))
        images = []
        for image_id in item.get("imageIds") or []:
            image = self.app.library.get_image(str(image_id))
            if not image:
                continue
            images.append(
                {
                    "id": image.id,
                    "title": image.title,
                    "url": f"/media/images/{urllib.parse.quote(image.file)}",
                    "thumbUrl": f"/media/thumbs/{urllib.parse.quote(image.thumb)}",
                }
            )
        data["images"] = images
        data["coverUrl"] = images[0]["thumbUrl"] if images else None
        return data

    def _pose_two_stage(self, data: dict[str, Any], prompt: str = "") -> dict[str, Any]:
        """两段式出图：本地骨架保姿势 → 云端重绘保画质 → 两段都量一次姿态分。

        localCount > 1 时先在本地多出几张（免费），挑姿态分最高的那张再去云端（花钱）。
        """
        pose_id = str(data.get("poseId") or "")
        text = str(prompt or data.get("prompt") or "").strip()
        if not text:
            raise ValueError("提示词不能为空")
        settings = self.app.config.load_settings()
        local_count = max(1, min(4, int(data.get("localCount") or 1)))
        base_seed = int(data.get("seed") or 0)
        local_runs: list[dict[str, Any]] = []
        for index in range(local_count):
            local = self.app.poses.generate(
                pose_id=pose_id,
                prompt=text,
                negative=str(data.get("negative") or ""),
                seed=(base_seed + index) if base_seed else 0,
                steps=int(data.get("steps") or 28),
                cfg=float(data.get("cfg") or 6.5),
                strength=float(data.get("strength") or 1.0),
                title="两段式·本地",
                ckpt=str(data.get("ckpt") or ""),
            )
            images = local.get("images") or []
            if not images:
                continue
            local_runs.append({"image": images[0], "score": self.app.poses.score(images[0]["id"], pose_id)})
        if not local_runs:
            raise ValueError("本地出图失败")
        local_runs.sort(key=lambda row: row["score"].get("score") or 0, reverse=True)
        best = local_runs[0]
        cloud = self.app.image_generation.generate(
            prompt=text,
            prompt_id=None,
            model=str(data.get("model") or settings["image_model"]),
            size=str(data.get("size") or settings["default_image_size"]),
            watermark=False,
            character_id=str(data.get("characterId") or "") or None,
            reference_image_ids=[best["image"]["id"]],
            title_suffix="两段式·云端",
            extra_tags=["两段式", pose_id],
        )
        cloud_images = cloud.get("images") or []
        cloud_score = self.app.poses.score(cloud_images[0]["id"], pose_id) if cloud_images else {}
        self._record_image_cost(len(cloud_images), model=str(data.get("model") or ""), label="pose-2stage")
        return {
            "poseId": pose_id,
            "local": {
                "images": [row["image"] for row in local_runs],
                "scores": [row["score"] for row in local_runs],
                "score": best["score"],
                "picked": best["image"]["id"],
            },
            "cloud": {"images": cloud_images, "score": cloud_score},
        }

    def _lora_for(self, item: dict[str, Any]) -> dict[str, Any] | None:
        return self.app.loras.public_record(
            str(item.get("loraId") or ""), float(item.get("loraStrength") or 0.8)
        )

    def _list_characters(self, query: dict[str, list[str]]) -> None:
        q = self._query(query, "q")
        people = query.get("people", [])
        limit = self._int_query(query, "limit", 200, 1, 500)
        result = self.app.library.search_characters(query=q, people=people, limit=limit)
        for item in result.get("items") or []:
            item["lora"] = self._lora_for(item)
        self._json(result)

    def _workbench(self) -> None:
        """资产库工作台：一次拿齐人物 / 场景 / 道具的就绪度。"""
        library = self.app.library
        loras = self.app.loras
        config = self.app.config
        quoted = urllib.parse.quote

        cast: list[dict[str, Any]] = []
        result = library.search_characters(query="", limit=500)
        for item in result.get("items") or []:
            character = library.get_character(str(item.get("id") or ""))
            if not character:
                continue
            dataset_dir = config.lora_datasets_dir / character.id
            manifest = read_json(dataset_dir / "manifest.json", {}) if dataset_dir.is_dir() else {}
            manifest = manifest if isinstance(manifest, dict) else {}
            item["lora"] = loras.resolve(character)
            item["dataset"] = {
                "exists": bool(manifest),
                "count": int(manifest.get("count") or 0),
                "trigger": str(manifest.get("trigger") or ""),
                "folder": str(dataset_dir),
            }
            cast.append(item)

        def asset_cards(category: str) -> list[dict[str, Any]]:
            cards = []
            for asset in self.app.assets.list(category=category):
                images = [
                    library.get_image(str(image_id))
                    for image_id in (asset.get("imageIds") or [])
                ]
                images = [image for image in images if image]
                latest = images[-1] if images else None
                cards.append(
                    {
                        "id": str(asset.get("id") or ""),
                        "name": str(asset.get("name") or ""),
                        "summary": str(asset.get("summary") or ""),
                        "prompt": str(asset.get("prompt") or ""),
                        "imageCount": len(images),
                        "imageId": latest.id if latest else "",
                        "thumbUrl": f"/media/thumbs/{quoted(latest.thumb)}" if latest else "",
                        "imageUrl": f"/media/images/{quoted(latest.file)}" if latest else "",
                        "updated": str(asset.get("updated") or ""),
                    }
                )
            return cards

        scenes = asset_cards("scene")
        props = asset_cards("prop")
        lora_list = loras.list()
        self._json(
            {
                "cast": cast,
                "scenes": scenes,
                "props": props,
                "loras": lora_list.get("items") or [],
                "loraStats": lora_list.get("stats") or {},
                "trainer": loras.trainers(),
                "jobs": loras.jobs()[:6],
                "stats": {
                    "cast": len(cast),
                    "castWithLora": sum(1 for item in cast if item.get("lora")),
                    "castWithDataset": sum(1 for item in cast if item["dataset"]["exists"]),
                    "scenes": len(scenes),
                    "scenesWithImage": sum(1 for item in scenes if item["imageCount"]),
                    "props": len(props),
                    "propsWithImage": sum(1 for item in props if item["imageCount"]),
                },
            }
        )

    def _list_images(self, query: dict[str, list[str]]) -> None:
        q = self._query(query, "q")
        filters = query.get("f", [])
        sort = self._query(query, "sort", "relevance" if q.strip() else "newest")
        if sort not in {"relevance", "newest", "oldest", "updated"}:
            sort = "newest"
        limit = self._int_query(query, "limit", 80, 1, 300)
        offset = self._int_query(query, "offset", 0, 0, 100000)
        result = self.app.search.search_images(
            query=q,
            filters=filters,
            sort=sort,
            limit=limit,
            offset=offset,
            favorite_only=parse_bool(self._query(query, "favorite")),
            has_video=parse_bool(self._query(query, "hasVideo")),
        )
        self._json(result)

    def _upload_image(self) -> None:
        data = self._read_json()
        raw = data.get("dataUrl") or data.get("data") or ""
        if not isinstance(raw, str) or not raw:
            raise ValueError("缺少图片数据")
        if raw.startswith("data:"):
            header, _, encoded = raw.partition(",")
            if "base64" not in header:
                raise ValueError("仅支持 base64 图片数据")
        else:
            encoded = raw
        encoded = re.sub(r"\s+", "", encoded)
        if len(encoded) > MAX_BODY_BYTES:
            raise ValueError("图片数据过大")
        try:
            image_bytes = base64.b64decode(encoded, validate=False)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("图片 base64 数据无法解码") from exc
        if len(image_bytes) > 28 * 1024 * 1024:
            raise ValueError("图片超过 28 MB")
        prompt_id = str(data.get("promptId") or "").strip() or None
        prompt = self.app.library.get_prompt(prompt_id) if prompt_id else None
        categories = data.get("categories")
        tags = data.get("tags")
        if prompt:
            categories = prompt.categories if categories is None else categories
            tags = prompt.tags if tags is None else tags
        filename = str(data.get("filename") or "upload")
        title = str(data.get("title") or Path(filename).stem or "上传影像")
        image = self.app.library.add_image_bytes(
            image_bytes,
            title=title,
            prompt_id=prompt_id,
            categories=categories or {},
            tags=tags or [],
            source="upload",
            original_name=filename,
        )
        self._json({"image": image}, status=201)

    def _source_root(self):
        root = self.app.config.chapter_source_dir()
        if not root.exists() or not root.is_dir():
            raise ValueError(
                f"原文仓库文件夹不存在：{root}。请在设置 →「原文仓库」里改成实际存在的文件夹。"
            )
        return root

    def _source_target(self, root, relative: str):
        text = str(relative or "").strip().replace("\\", "/")
        target = (root / text).resolve() if text else root
        try:
            target.relative_to(root)
        except ValueError as exc:
            raise ValueError("原文仓库路径越界") from exc
        return target

    def _list_sources(self, query: dict[str, list[str]]) -> None:
        root = self._source_root()
        current = self._source_target(root, self._query(query, "path"))
        if not current.is_dir():
            raise ValueError("原文仓库路径不是文件夹")
        entries: list[dict[str, Any]] = []
        for child in sorted(
            current.iterdir(),
            key=lambda path: (not path.is_dir(), path.name.casefold()),
        ):
            name = child.name
            if name.startswith("."):
                continue
            try:
                stat = child.stat()
            except OSError:
                continue
            if child.is_dir():
                entries.append(
                    {
                        "name": name,
                        "path": child.relative_to(root).as_posix(),
                        "type": "dir",
                        "size": 0,
                        "modified": "",
                        "supported": True,
                    }
                )
            elif child.is_file() and child.suffix.lower() in SUPPORTED_EXTENSIONS:
                entries.append(
                    {
                        "name": name,
                        "path": child.relative_to(root).as_posix(),
                        "type": "file",
                        "size": stat.st_size,
                        "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(stat.st_mtime)),
                        "supported": True,
                    }
                )
        parent = ""
        if current != root:
            parent = current.parent.relative_to(root).as_posix()
            if parent == ".":
                parent = ""
        self._json(
            {
                "root": str(root),
                "current": current.relative_to(root).as_posix() if current != root else "",
                "parent": parent,
                "entries": entries,
            }
        )

    def _import_sources(self) -> None:
        data = self._read_json()
        raw_paths = data.get("paths")
        if not isinstance(raw_paths, list) or not raw_paths:
            raise ValueError("请选择要导入的章节文件")
        if len(raw_paths) > 20:
            raise ValueError("一次最多导入 20 个章节文件")
        root = self._source_root()
        documents: list[dict[str, Any]] = []
        for raw in raw_paths:
            target = self._source_target(root, str(raw or ""))
            if not target.is_file():
                raise ValueError(f"文件不存在：{raw}")
            if target.suffix.lower() not in SUPPORTED_EXTENSIONS:
                raise ValueError(f"暂不支持的文件格式：{target.name}")
            try:
                size = target.stat().st_size
            except OSError as exc:
                raise ValueError(f"无法读取文件：{target.name}") from exc
            if size > 20 * 1024 * 1024:
                raise ValueError(f"{target.name} 超过 20 MB，无法解析")
            result = extract_document(target.name, target.read_bytes())
            result["path"] = target.relative_to(root).as_posix()
            documents.append(result)
        self._json({"documents": documents}, status=201)

    def _generate_image(self) -> None:
        data = self._read_json()
        prompt_id = str(data.get("promptId") or "").strip() or None
        character_id = str(data.get("characterId") or "").strip() or None
        character = self.app.library.get_character(character_id) if character_id else None
        if character_id and not character:
            raise KeyError("人物卡不存在")
        reference_mode = parse_bool(data.get("referenceMode"))
        references = self._lab_references(data)
        if reference_mode and not references:
            raise ValueError("图生图需要至少一张参考图；先上传或选择参考图。")
        style_key = ""
        preset = None
        if character:
            style_key = normalize_style_key(
                str(data.get("styleKey") or character.style_key or DEFAULT_STYLE_KEY)
            )
            if style_key == "original" and not references:
                raise ValueError("「原图画风」需要至少一张参考图；先上传或选择参考图，再用这个画风。")
            preset = resolve_style(style_key)
            old_style = (
                normalize_style_key(character.style_key) if character.style_key else ""
            )
            if old_style and old_style != style_key:
                self.app.library.tag_character_untagged_images(character.id, old_style)
        prompt_text = str(data.get("prompt") or "").strip()
        if not prompt_text and prompt_id:
            prompt = self.app.library.get_prompt(prompt_id)
            if not prompt:
                raise KeyError("提示词不存在")
            prompt_text = prompt.prompt
        if not prompt_text and character and preset is not None:
            # 这里以前自己拼了一套（look + 守卫 + 画风 + 尾句 + 负向），
            # 和流水线那份各写各的，尾句与负向来源都不一样。
            # 现在只有一个 owner：EpisodeService._character_image_prompt /
            # _character_reference_prompt。改画风尾句时不用再想「还有没有第二处」。
            if reference_mode or references:
                prompt_text = self.app.episodes._character_reference_prompt(
                    character,
                    style_key,
                    reference_count=max(1, len(references)),
                )
            else:
                prompt_text = self.app.episodes._character_image_prompt(character, style_key)
        if not prompt_text:
            raise ValueError("提示词不能为空")
        if character:
            # 年龄/性别守卫只有一个 owner，就是这里：前端预览、手改过的提示词、
            # 图生图都可能缺这两句（人物卡面板拼的提示词以前就没有），
            # 缺哪句补哪句；已经有的不重复加。这是「男卡出女脸」「成年卡出娃娃」
            # 最后一道闸，不能只在某一条路径上生效。
            guards = "".join(
                part
                for part in (
                    self.app.episodes._age_guard(character),
                    self.app.episodes._gender_guard(character),
                )
                if part
            )
            if guards and guards not in prompt_text:
                prompt_text = self._insert_before_negative(prompt_text, guards)
        if (
            character
            and preset is not None
            and not reference_mode
            and str(preset["character"]) not in prompt_text
        ):
            # A hand-edited prompt must not silently escape the project's
            # style.  Re-append the lock and the negative words if the user
            # removed them（画风提示词被清空的预设不补，避免"画风锁定：。"）。
            # 锁用 style_visual_line（锚点+媒材），与关键帧同一串：画风段现在不再
            # 自带「不是实拍」，媒材锚点必须一起补回去，否则只剩材质词。
            lock_style = style_visual_line(style_key or character.style_key or "")
            lock_parts = []
            if lock_style:
                lock_parts.append(f"\n画风锁定：{lock_style}。")
            if str(preset.get("negative") or "").strip():
                lock_parts.append(f"\n反向约束（画面不要出现）：{preset['negative']}。")
            prompt_text += "".join(lock_parts)
        settings = self.app.config.load_settings()
        model = str(data.get("model") or settings["image_model"]).strip()
        size = str(data.get("size") or settings["default_image_size"]).strip()
        if not re.match(r"^(?:[1-4]K|\d{3,5}x\d{3,5})$", size):
            raise ValueError("图片尺寸格式应为 1K/2K/4K 或 宽x高")
        if "x" in size:
            width, height = (int(part) for part in size.lower().split("x", 1))
            if not (512 <= width <= 8192 and 512 <= height <= 8192):
                raise ValueError("图片宽高需在 512–8192 之间")
        result = self.app.image_generation.generate(
            prompt=prompt_text,
            prompt_id=prompt_id,
            model=model,
            size=size,
            watermark=parse_bool(data.get("watermark")),
            character_id=character_id,
            reference_image_ids=references,
            extra_tags=([f"画风:{preset['label']}"] if preset else []) + (["图生图"] if reference_mode else []),
            style_key=style_key,
        )
        if character and preset is not None:
            set_default = parse_bool(data.get("setDefault"))
            images = result.get("images") or []
            self._record_image_cost(len(images), model=str(data.get("model") or ""), label="manual-image")
            current = self.app.library.get_character(character.id)
            patch: dict[str, Any] = {}
            if current and (set_default or not current.style_key) and style_key != "original":
                patch["styleKey"] = style_key
            if images and (set_default or not (current.base_image_id if current else "")):
                patch["baseImageId"] = images[-1]["id"]
            if patch:
                result["character"] = self.app.library.update_character(character.id, patch)
            result["styleKey"] = style_key
            result["styleLabel"] = preset["label"]
            result["prompt"] = prompt_text
            result["referenceMode"] = reference_mode
        result["stats"] = self.app.library.stats()
        self._json(result)

    def _lab_base(self, data: dict[str, Any]) -> tuple[Character, dict[str, int], str]:
        base_id = str(data.get("baseCharacterId") or data.get("characterId") or "").strip()
        base = self.app.library.get_character(base_id) if base_id else None
        if base:
            values = normalize_params(data.get("params"))
            return base, values, str(data.get("name") or "").strip()
        if parse_bool(data.get("template")):
            name = str(data.get("name") or "新角色").strip() or "新角色"
            template = Character(
                id="",
                seq=0,
                name=name,
                people=split_list(data.get("people")) if isinstance(data.get("people"), list) else [],
                tags=split_list(data.get("tags")),
                style_key=normalize_style_key(str(data.get("styleKey") or DEFAULT_STYLE_KEY)),
            )
            values = normalize_params(data.get("params"))
            return template, values, name
        raise KeyError("参数工坊需要一张基础人物卡，或指定 template=true 从模板新建")

    def _lab_references(self, data: dict[str, Any]) -> list[str]:
        raw = data.get("referenceImageIds") or []
        if not isinstance(raw, list):
            return []
        refs: list[str] = []
        for image_id in raw:
            image = self.app.library.get_image(str(image_id))
            if image and image.id not in refs:
                refs.append(image.id)
        return refs[:4]

    def _lab_prompt(
        self,
        character: Character,
        style_key: str,
        references: list[str],
        *,
        extra_negative: str = "",
    ) -> str:
        if references:
            return self.app.episodes._character_reference_prompt(
                character,
                style_key,
                reference_count=len(references),
                extra_negative=extra_negative,
            )
        return self.app.episodes._character_image_prompt(character, style_key)

    def _lab_style_key(self, data: dict[str, Any], base: Character, references: list[str]) -> str:
        style_key = normalize_style_key(
            str(data.get("styleKey") or base.style_key or DEFAULT_STYLE_KEY)
        )
        if style_key == "original" and not references:
            raise ValueError("「原图画风」需要至少一张参考图；先上传或选择参考图，再用这个画风。")
        return style_key

    def _lab_preview(self) -> None:
        data = self._read_json()
        base, values, name = self._lab_base(data)
        fields = compose_fields(base, values, name or default_name(base, values))
        refs = self._lab_references(data)
        style_key = self._lab_style_key(data, base, refs)
        preset = resolve_style(style_key)
        temp = Character(
            id="preview",
            seq=0,
            name=fields["name"],
            people=fields["people"],
            tags=fields["tags"],
            face=fields["face"],
            hair=fields["hair"],
            body=fields["body"],
            outfit=fields["outfit"],
            outfit_top=fields["outfitTop"],
            outfit_bottom=fields["outfitBottom"],
            shoes=fields["shoes"],
            accessories=fields["accessories"],
            appearance=fields["appearance"],
            personality=fields["personality"],
            background=fields["background"],
            notes=fields["notes"],
            style_key=style_key,
            assets=fields.get("assets") or {},
        )
        prompt = self._lab_prompt(
            temp,
            style_key,
            refs,
            extra_negative=str(fields.get("negative") or ""),
        )
        if not refs:
            prompt += prompt_suffix(fields)
        self._json(
            {
                "prompt": prompt,
                "sourceLook": fields.get("appearance") or "",
                "fields": {key: value for key, value in fields.items() if key != "render"},
                "render": fields.get("render") or "",
                "params": values,
                "styleKey": style_key,
                "styleLabel": preset["label"],
                "references": refs,
            }
        )

    def _lab_generate(self) -> None:
        data = self._read_json()
        base, values, name = self._lab_base(data)
        fields = compose_fields(base, values, name or default_name(base, values))
        refs = self._lab_references(data)
        style_key = self._lab_style_key(data, base, refs)
        preset = resolve_style(style_key)
        # "原图画风" is a generation mode, not a reproducible project style.
        # Keep the new card's locked style on the base style so later text-only
        # generations still have a valid preset.
        card_style_key = base.style_key if style_key == "original" else style_key
        created = self.app.library.create_character(dict(fields))
        character = self.app.library.get_character(str(created["id"]))
        if not character:
            raise ValueError("参数卡创建失败")
        prompt = self._lab_prompt(
            character,
            style_key,
            refs,
            extra_negative=str(fields.get("negative") or ""),
        )
        if not refs:
            prompt += prompt_suffix(fields)
        if parse_bool(data.get("skipImage")):
            self._json(
                {
                    "character": created,
                    "image": None,
                    "prompt": prompt,
                    "sourceLook": fields.get("appearance") or "",
                    "fields": {key: value for key, value in fields.items() if key != "render"},
                    "render": fields.get("render") or "",
                    "params": values,
                    "styleKey": style_key,
                    "styleLabel": preset["label"],
                    "references": refs,
                },
                status=201,
            )
            return
        settings = self.app.config.load_settings()
        model = str(data.get("model") or settings["image_model"]).strip()
        size = str(data.get("size") or "2048x2048").strip()
        if not re.match(r"^(?:[1-4]K|\d{3,5}x\d{3,5})$", size):
            self.app.library.delete_character(character.id)
            raise ValueError("图片尺寸格式应为 1K/2K/4K 或 宽x高")
        try:
            result = ImageGenerationService(self.app.library, self.app.config).generate(
                prompt=prompt,
                prompt_id=None,
                model=model,
                size=size,
                watermark=False,
                character_id=character.id,
                reference_image_ids=refs,
                title_suffix="参数定妆",
                extra_tags=["LAB", "参数实验", f"画风:{preset['label']}"],
                style_key=style_key,
            )
            images = result.get("images") or []
            if not images:
                raise ValueError("参数卡图片生成失败")
            self._record_image_cost(len(images), model=str(data.get("model") or ""), label="lab-image")
            image = images[-1]
            updated = self.app.library.update_character(
                character.id,
                {
                    "imageIds": [image["id"]],
                    "baseImageId": image["id"],
                    "styleKey": card_style_key,
                },
            )
        except Exception:
            # Do not leave an empty card behind when the paid image call fails.
            try:
                self.app.library.delete_character(character.id)
            except Exception:
                pass
            raise
        self._json(
            {
                "character": updated,
                "image": image,
                "prompt": prompt,
                "sourceLook": fields.get("appearance") or "",
                "fields": {key: value for key, value in fields.items() if key != "render"},
                "render": fields.get("render") or "",
                "params": values,
                "styleKey": style_key,
                "styleLabel": preset["label"],
                "references": refs,
            },
            status=201,
        )

    @staticmethod
    def _insert_before_negative(prompt: str, extra: str) -> str:
        marker = "反向约束"
        index = prompt.find(marker)
        if index < 0:
            return f"{prompt}\n{extra}"
        return f"{prompt[:index]}{extra}\n{prompt[index:]}"

    def _vary_prompt(self, image: Any) -> str:
        """找这张图当初的出图提示词，让「照这张再来」不靠猜。

        顺序：关键帧 → 复用该镜头的提示词；人物图 → 用人物卡现拼；
        场景卡 → 复用场景卡描述 + 画风；最后才是标题（只有长得像提示词才用）。
        """
        tags = {str(tag) for tag in (getattr(image, "tags", None) or [])}
        # 1) 关键帧候选：镜头提示词最准
        for episode_stub in self.app.episodes.list_episodes():
            episode_id = str(episode_stub.get("id") or "")
            if not episode_id or episode_id not in tags:
                continue
            try:
                episode = self.app.episodes.get(episode_id)
            except Exception:
                continue
            for scene in episode.get("scenes") or []:
                if not isinstance(scene, dict):
                    continue
                if str(scene.get("id") or "") not in tags:
                    continue
                prompt = str(scene.get("keyframePrompt") or "").strip()
                if prompt:
                    return prompt
        # 2) 人物图：用人物卡按当前画风重拼（身份和服装才稳）
        meta = getattr(image, "provider_meta", None) or {}
        character_id = str(meta.get("characterId") or "").strip()
        if character_id:
            character = self.app.library.get_character(character_id)
            if character:
                return self.app.episodes._character_image_prompt(
                    character, str(getattr(image, "style_key", "") or "")
                )
        # 3) 场景卡：复用场景描述 + 画风串
        if "场景卡" in tags:
            for tag in tags:
                if not str(tag).startswith("SCENE-"):
                    continue
                asset = self.app.assets.get(tag)
                body = str((asset or {}).get("prompt") or (asset or {}).get("summary") or "").strip()
                if body:
                    return self.app.episodes._scene_asset_prompt(
                        body=body, style_key=str(getattr(image, "style_key", "") or "")
                    )
        # 4) 实在不知道：只在标题看起来像提示词时才用
        title = str(getattr(image, "title", "") or "").strip()
        return title if len(title) >= 40 and "，" in title else ""

    @staticmethod
    def _full_body_negative(preset: dict[str, Any]) -> str:
        terms = [
            term.strip()
            for term in re.split(r"[，,]", str(preset.get("negative") or ""))
            if term.strip() and term.strip() not in {"全身", "鞋子"}
        ]
        return "，".join(terms)

    def _record_image_cost(self, units: int, *, model: str = "", label: str = "") -> None:
        if int(units or 0) > 0:
            self.app.episodes.costs.record(
                "image",
                provider="ark",
                model=model,
                units=int(units),
                label=label,
            )

    def _episode_assets(self, episode_id: str) -> None:
        episode = self.app.episodes.get(episode_id)
        lut = self.app.style_bible.lut_path(episode_id)
        style_key = str((episode.get("settings") or {}).get("styleKey") or "")
        preset = resolve_style(style_key) if style_key else None
        self._json(
            {
                "episodeId": episode_id,
                "cast": [
                    {
                        "assetId": member.get("assetId"),
                        "name": member.get("name"),
                        "characterId": member.get("characterId"),
                        "lookId": member.get("referenceImageId"),
                        "referenceImageIds": member.get("referenceImageIds") or [],
                    }
                    for member in (episode.get("cast") or [])
                    if isinstance(member, dict)
                ],
                "locations": episode.get("locations") or [],
                "props": episode.get("props") or [],
                "style": {"id": style_key, "label": preset["label"] if preset else ""},
                "lut": {
                    "id": f"LUT-{lut.stem}" if lut else "",
                    "path": str(lut.relative_to(self.app.config.vault_dir)) if lut else "",
                    "ready": bool(lut),
                },
                "scenes": [
                    {
                        "id": scene.get("id"),
                        "title": scene.get("title"),
                        "sceneAssetId": scene.get("sceneAssetId") or "",
                        "propAssetIds": scene.get("propAssetIds") or [],
                        "castRefs": scene.get("castRefs") or [],
                        "styleId": scene.get("styleId") or "",
                        "lutId": scene.get("lutId") or "",
                    }
                    for scene in (episode.get("scenes") or [])
                    if isinstance(scene, dict) and not scene.get("trashed")
                ],
            }
        )

    def _style_bible_summary(self, project_id: str = "") -> dict[str, Any]:
        data = self.app.style_bible.summary(project_id)
        board_images = []
        for image_id in data.get("boardImageIds") or []:
            image = self.app.library.get_image(str(image_id))
            if not image:
                continue
            board_images.append(
                {
                    "id": image.id,
                    "title": image.title,
                    "thumbUrl": f"/media/thumbs/{quote(image.thumb)}",
                    "imageUrl": f"/media/images/{quote(image.file)}",
                }
            )
        data["boardImages"] = board_images
        return data

    def _bible_generate(self, character_id: str) -> None:
        data = self._read_json()
        character = self.app.library.get_character(character_id)
        if not character:
            raise KeyError("人物卡不存在")
        kind = str(data.get("kind") or "view").strip().lower()
        if kind not in {"view", "expression", "outfit"}:
            raise ValueError("Bible 类型只能是 view / expression / outfit")
        slots = {"view": VIEW_SLOTS, "expression": EXPRESSION_SLOTS, "outfit": OUTFIT_SLOTS}[kind]
        role = str(data.get("role") or "").strip()
        slot = next((item for item in slots if item["role"] == role), None)
        if not slot:
            role = slots[0]["role"]
            slot = slots[0]
        label = str(data.get("label") or "").strip() or slot["label"]
        style_key = normalize_style_key(
            str(data.get("styleKey") or character.style_key or DEFAULT_STYLE_KEY)
        )
        preset = resolve_style(style_key)
        look = look_text(character)
        age_guard = self.app.episodes._age_guard(character)
        gender_guard = self.app.episodes._gender_guard(character)
        style_suffix = self.app.style_bible.prompt_suffix()
        style_negative = self.app.style_bible.negative_suffix()
        full_body_negative = self._full_body_negative(preset)
        if style_negative:
            full_body_negative += "；" + style_negative
        if kind == "view":
            extra = (
                f"角色设定图，全身/七分身，白色背景，{label}视图；同一角色，保持脸型、五官比例、"
                "发型、发色、身材和固定服装一致；不要换脸、不要新增人物、不要改变服装。"
            )
            prompt = "\n".join(
                part for part in (
                    f"{look}。" if look else "",
                    age_guard,
                    gender_guard,
                    extra,
                    PROPORTION_FULL,
                    f"{style_suffix}。" if style_suffix else "",
                    f"{style_visual_line(style_key)}。",
                    f"反向约束（画面不要出现）：{full_body_negative}。",
                    "不要字幕、UI 文字或多余人物。",
                ) if part
            )
            default_size = "1728x2304"
        elif kind == "expression":
            extra = (
                f"同一角色的正面半身特写，表情：{label}；保持脸型、五官比例、发型、发色、"
                "体型和固定服装一致；不要换脸、不要新增人物。"
            )
            base = self.app.episodes._character_image_prompt(character, style_key)
            prompt = self._insert_before_negative(base, extra)
            default_size = "2048x2048"
        else:
            outfit = str(data.get("outfit") or "").strip()
            if not outfit and kind == "outfit":
                raise ValueError("生成服装视图需要填写 outfit")
            extra = (
                f"同一角色换装：{outfit}；保持脸型、五官比例、发型、发色、身材一致；"
                "全身/七分身，白色背景，角色设定图；不要换脸、不要新增人物。"
            )
            prompt = "\n".join(
                part for part in (
                    f"{look}。" if look else "",
                    age_guard,
                    gender_guard,
                    extra,
                    PROPORTION_FULL,
                    f"{style_suffix}。" if style_suffix else "",
                    f"{style_visual_line(style_key)}。",
                    f"反向约束（画面不要出现）：{full_body_negative}。",
                    "不要字幕、UI 文字或多余人物。",
                ) if part
            )
            default_size = "1728x2304"

        refs: list[str] = []
        for image_id in [
            *(data.get("referenceImageIds") or []),
            *self.app.bibles.reference_ids(character),
            *([character.base_image_id] if character.base_image_id else []),
        ]:
            value = str(image_id or "")
            if value and value in character.image_ids and value not in refs:
                refs.append(value)
        refs = refs[:4]
        if refs:
            prompt += (
                "\n参考组只锁定这个角色的脸型、发型、发色、身材与固定服装；"
                "不同视图/表情/服装之间不能变成另一个人。"
            )
        if parse_bool(data.get("dryRun")):
            self._json(
                {
                    "dryRun": True,
                    "prompt": prompt,
                    "referenceImageIds": refs,
                    "kind": kind,
                    "label": label,
                    "role": role,
                    "styleKey": style_key,
                    "styleLabel": preset["label"],
                }
            )
            return

        settings = self.app.config.load_settings()
        model = str(data.get("model") or settings["image_model"]).strip()
        size = str(data.get("size") or default_size).strip()
        if not re.match(r"^(?:[1-4]K|\d{3,5}x\d{3,5})$", size):
            raise ValueError("图片尺寸格式应为 1K/2K/4K 或 宽x高")
        result = ImageGenerationService(self.app.library, self.app.config).generate(
            prompt=prompt,
            prompt_id=None,
            model=model,
            size=size,
            watermark=False,
            character_id=character.id,
            reference_image_ids=refs,
            title_suffix=f"Bible·{label}",
            extra_tags=["Bible", f"Bible:{kind}", label],
            style_key=style_key,
        )
        images = result.get("images") or []
        if not images:
            raise ValueError("Bible 图片生成失败")
        self._record_image_cost(len(images), model=str(data.get("model") or ""), label="bible-image")
        image = images[-1]
        self.app.bibles.add_item(
            character,
            kind=kind,
            label=label,
            role=role,
            image_id=str(image["id"]),
            prompt=prompt,
            license="own",
        )
        self._json(
            {
                "bible": self.app.bibles.summary(self.app.library.get_character(character.id) or character),
                "image": image,
                "prompt": prompt,
                "kind": kind,
                "label": label,
                "role": role,
                "styleKey": style_key,
                "styleLabel": preset["label"],
            },
            status=201,
        )

    def _bible_canonical(self, character_id: str) -> None:
        data = self._read_json()
        character = self.app.library.get_character(character_id)
        if not character:
            raise KeyError("人物卡不存在")
        image_id = str(data.get("imageId") or "").strip()
        if not image_id:
            raise ValueError("缺少 imageId")
        self.app.bibles.set_canonical(character, image_id)
        self._json({"bible": self.app.bibles.summary(self.app.library.get_character(character_id) or character)})

    def _bible_export(self, character_id: str) -> None:
        character = self.app.library.get_character(character_id)
        if not character:
            raise KeyError("人物卡不存在")
        self._json({"export": self.app.bibles.export_lora(character)}, status=201)

    def _character_look_design(self, character_id: str) -> None:
        """Design (not generate) a scene look for the wardrobe form."""
        data = self._read_json()
        character = self.app.library.get_character(character_id)
        if not character:
            raise KeyError("人物卡不存在")
        design = design_look(
            character,
            scene_key=str(data.get("sceneKey") or "").strip(),
            scene_text=str(data.get("sceneText") or "").strip()[:120],
            era=str(data.get("era") or "").strip(),
            option=data.get("option") or 0,
        )
        self._json({"design": design})

    def _generate_character_look(self, character_id: str) -> None:
        data = self._read_json()
        character = self.app.library.get_character(character_id)
        if not character:
            raise KeyError("人物卡不存在")
        style_key = normalize_style_key(
            str(data.get("styleKey") or character.style_key or DEFAULT_STYLE_KEY)
        )
        preset = resolve_style(style_key)
        look_name = str(data.get("name") or "").strip()[:40] or "新造型"
        outfit = str(data.get("outfit") or "").strip()
        asset_ids = [
            str(item).strip() for item in (data.get("assetIds") or []) if str(item).strip()
        ][:6]
        asset_prompts = self.app.assets.describe_ids(asset_ids)
        if not outfit and asset_prompts:
            outfit = "；".join(asset_prompts)
        if not outfit:
            raise ValueError("请描述新的服装造型")
        accessories = str(data.get("accessories") or "").strip()[:600]
        hair_text = str(data.get("hair") or "").strip()[:300]
        scene_key = str(data.get("sceneKey") or "").strip()[:40]
        scene_label = str(data.get("sceneLabel") or "").strip()[:40]
        reference_ids = data.get("referenceImageIds") or []
        if not isinstance(reference_ids, list):
            reference_ids = []
        reference_ids = [str(item).strip() for item in reference_ids if str(item).strip()]
        reference_ids = [image_id for image_id in reference_ids if image_id in character.image_ids][:4]

        def same_style(image_id: str) -> bool:
            image = self.app.library.get_image(image_id)
            if not image:
                return False
            current_revision = style_revision(style_key)
            if image.style_key:
                return (
                    normalize_style_key(image.style_key) == style_key
                    and image.style_revision >= current_revision
                )
            # Legacy cards: untagged images belong to the card's locked style.
            # They predate revision tracking and stay usable until regenerated.
            card_style = normalize_style_key(character.style_key) if character.style_key else ""
            return not card_style or card_style == style_key

        reference_ids = [image_id for image_id in reference_ids if same_style(image_id)]
        if not reference_ids:
            for image_id in character.image_ids:
                image = self.app.library.get_image(image_id)
                if image and image.source != "placeholder" and same_style(image_id):
                    reference_ids = [image_id]
                    break
        if not reference_ids:
            raise ValueError(
                f"这张人物卡还没有「{preset['label']}」画风的定妆图。"
                "先在“生成角色图”里用这个画风出一张，再做变装；不要拿别的画风当身份参考。"
            )
        settings = self.app.config.load_settings()
        model = str(data.get("model") or settings["image_model"]).strip()
        size = str(data.get("size") or "1728x2304").strip()
        if not re.match(r"^(?:[1-4]K|\d{3,5}x\d{3,5})$", size):
            raise ValueError("图片尺寸格式应为 1K/2K/4K 或 宽x高")
        references = "、".join(f"图片{index}" for index in range(1, len(reference_ids) + 1))
        asset_text = self.app.assets.describe_character(character.assets)
        core_look = face_hair_body_text(character)
        prompt = "\n".join(
            [
                f"角色身份核心｜身份码 {character.identity_code}｜姓名「{character.name}」｜人群：{'、'.join(character.people) or '未标注'}。",
                f"必须保留：{core_look or character.one_liner or character.name}",
                self.app.episodes._age_guard(character),
                self.app.episodes._gender_guard(character),
                f"参考绑定：{references} 是同一个角色的身份参考，只锁定脸型、五官比例、年龄感、体型、基础发型/发色与画风；不要复制参考图中的服装、姿势、背景、构图、裁切或镜头距离。",
                f"资产设定：{asset_text}" if asset_text and not core_look else "",
                (
                    f"体型：{strip_style_words(character.body)}。"
                    if character.body
                    else "体型：按参考图保持正常的肩宽、颈长与躯干长度，肩背展开；不要窄肩、不要细长颈、不要把身体压缩成大头娃娃。"
                ),
                f"新造型「{look_name}」：服装：{strip_style_words(outfit)}。",
                f"发型：{strip_style_words(hair_text) or '保持参考图中的基础发型与发色'}。",
                f"发饰/配饰：{accessories or '不额外加配饰'}。",
                (
                    "发型只允许改变整理方式（束起/盘起/夹起/散开/被水打湿），"
                    "发色与基础发长必须与参考图一致。"
                    if hair_text
                    else ""
                ),
                "构图：全身或七分身站姿，从头顶到膝盖以下完整入画，头顶留约 8% 空白，人物垂直居中；不要半身大头特写。",
                PROPORTION_FULL,
                f"{strip_composition(preset['character'])}。",
                f"{self.app.style_bible.prompt_suffix()}。" if self.app.style_bible.prompt_suffix() else "",
                f"反向约束（画面不要出现）：{preset['negative']}"
                + (f"；{self.app.style_bible.negative_suffix()}" if self.app.style_bible.negative_suffix() else "")
                + "。",
                "要求：同一人物，脸和身体不能变化；服装、配饰以新造型为准；角色设定图，全身或七分身站姿，干净中性背景，柔和棚拍光，无文字、无水印、无多余人物。",
            ]
        )
        result = self.app.image_generation.generate(
            prompt=prompt,
            prompt_id=None,
            model=model,
            size=size,
            watermark=parse_bool(data.get("watermark")),
            character_id=character.id,
            reference_image_ids=reference_ids,
            title_suffix=look_name,
            extra_tags=[f"造型:{look_name}", f"画风:{preset['label']}", character.identity_code],
            style_key=style_key,
        )
        result["prompt"] = prompt
        result["styleKey"] = style_key
        result["styleLabel"] = preset["label"]
        if parse_bool(data.get("setDefault")) or not character.style_key:
            images = result.get("images") or []
            self._record_image_cost(len(images), model=str(data.get("model") or ""), label="cast-image")
            patch = {"styleKey": style_key}
            if images:
                patch["baseImageId"] = images[-1]["id"]
            self.app.library.update_character(character.id, patch)
        if parse_bool(data.get("attachAssets")) and asset_ids:
            assets = dict(character.assets or {})
            costumes = list(assets.get("costumes") or [])
            props = list(assets.get("props") or [])
            for asset_id in asset_ids:
                item = self.app.assets.get(asset_id)
                if not item:
                    continue
                if item.get("category") == "costume" and asset_id not in costumes:
                    costumes.append(asset_id)
                elif item.get("category") == "prop" and asset_id not in props:
                    props.append(asset_id)
            assets["costumes"] = costumes[:4]
            assets["props"] = props[:4]
            self.app.library.update_character(character.id, {"assets": assets})
        updated = self.app.library.get_character(character.id)
        if updated and result.get("images"):
            hair_code = ""
            costume_codes: list[str] = []
            for asset_id in asset_ids:
                item = self.app.assets.get(asset_id)
                if not item:
                    continue
                if item.get("category") == "hair":
                    hair_code = asset_id
                elif item.get("category") == "costume":
                    costume_codes.append(asset_id)
            hair_code = hair_code or str((updated.assets or {}).get("hair") or "H00")
            costume_codes = costume_codes or list((updated.assets or {}).get("costumes") or [])
            code = updated.variant_code(hair=hair_code, costumes=costume_codes)
            variant = {
                "code": code,
                "imageId": str(result["images"][-1].get("id") or ""),
                "name": look_name,
                "hair": hair_code,
                "hairText": hair_text,
                "costumes": costume_codes,
                "sceneKey": scene_key,
                "sceneLabel": scene_label,
                "created": now_iso(),
            }
            variants = [
                item
                for item in updated.variants
                if item.get("code") != code or item.get("name") != look_name
            ]
            variants.append(variant)
            refreshed = self.app.library.update_character(updated.id, {"variants": variants})
            result["variant"] = variant
            result["character"] = refreshed
        result["stats"] = self.app.library.stats()
        self._json(result)

    def _clean_character_style_words(self, character_id: str) -> None:
        character = self.app.library.get_character(character_id)
        if not character:
            raise KeyError("人物卡不存在")
        has_structured = bool(character.face or character.hair or character.body)
        removed = list(dict.fromkeys(
            style_words_in(character.face)
            + style_words_in(character.hair)
            + style_words_in(character.body)
            + ([] if has_structured else style_words_in(character.appearance))
            + style_words_in(character.outfit)
            + style_words_in(character.outfit_top)
            + style_words_in(character.outfit_bottom)
            + style_words_in(character.socks)
            + style_words_in(character.shoes)
            + style_words_in(character.accessories)
        ))
        if not removed:
            self._json({"character": self.app.library.character_detail(character), "removed": []})
            return
        updated = self.app.library.update_character(
            character.id,
            {
                "face": strip_style_words(character.face),
                "hair": strip_style_words(character.hair),
                "body": strip_style_words(character.body),
                "outfitTop": strip_style_words(character.outfit_top),
                "outfitBottom": strip_style_words(character.outfit_bottom),
                "socks": strip_style_words(character.socks),
                "shoes": strip_style_words(character.shoes),
                "accessories": strip_style_words(character.accessories),
                "appearance": (
                    strip_style_words(character.appearance)
                    if not has_structured
                    else character.appearance
                ),
                "outfit": strip_style_words(character.outfit),
            },
        )
        self._json({"character": updated, "removed": removed})

    def _generate_video(self) -> None:
        data = self._read_json()
        image_id = str(data.get("imageId") or "").strip()
        if not image_id:
            raise ValueError("请先选择一张首帧影像")
        prompt = str(data.get("prompt") or "").strip()
        if not prompt:
            raise ValueError("视频提示词不能为空")
        settings = self.app.config.load_settings()
        model = str(data.get("model") or settings["video_model"]).strip()
        resolution = str(data.get("resolution") or settings["default_video_resolution"]).strip()
        if resolution not in {"480p", "720p", "1080p"}:
            raise ValueError("视频分辨率仅支持 480p / 720p / 1080p")
        try:
            duration = int(data.get("duration") or settings["default_video_duration"])
        except (TypeError, ValueError) as exc:
            raise ValueError("时长必须是数字") from exc
        if duration not in {5, 10}:
            raise ValueError("视频时长暂支持 5 或 10 秒")
        ratio = str(data.get("ratio") or "adaptive").strip()
        if ratio not in {"adaptive", "16:9", "9:16", "1:1", "4:3", "3:4"}:
            raise ValueError("不支持的画幅比例")
        task = self.app.video_tasks.create(
            image_id=image_id,
            prompt=prompt,
            model=model,
            resolution=resolution,
            duration=duration,
            ratio=ratio,
            generate_audio=parse_bool(data.get("generateAudio")),
            watermark=parse_bool(data.get("watermark")),
            last_frame_image_id=str(data.get("lastFrameImageId") or "").strip(),
        )
        self._json({"task": task}, status=202)

    def _generate_character_video(self) -> None:
        data = self._read_json()
        character_id = str(data.get("characterId") or "").strip()
        if not character_id:
            raise ValueError("请选择一个人物卡")
        reference_ids = data.get("referenceImageIds") or []
        if not isinstance(reference_ids, list) or not reference_ids:
            raise ValueError("请至少选择一张人物卡参考图")
        reference_ids = [str(item).strip() for item in reference_ids if str(item).strip()]
        if len(reference_ids) > 8:
            raise ValueError("参考图最多 8 张")
        prompt = str(data.get("prompt") or "").strip()
        if not prompt:
            raise ValueError("视频提示词不能为空")
        settings = self.app.config.load_settings()
        model = str(data.get("model") or settings["video_model"]).strip()
        resolution = str(data.get("resolution") or settings["default_video_resolution"]).strip()
        if resolution not in {"480p", "720p", "1080p"}:
            raise ValueError("视频分辨率仅支持 480p / 720p / 1080p")
        try:
            duration = int(data.get("duration") or settings["default_video_duration"])
        except (TypeError, ValueError) as exc:
            raise ValueError("时长必须是数字") from exc
        if duration not in {5, 10}:
            raise ValueError("视频时长暂支持 5 或 10 秒")
        ratio = str(data.get("ratio") or "16:9").strip()
        if ratio not in {"16:9", "9:16", "1:1", "4:3", "3:4"}:
            raise ValueError("不支持的画幅比例")
        task = self.app.video_tasks.create_character_reference(
            character_id=character_id,
            reference_image_ids=reference_ids,
            prompt=prompt,
            model=model,
            resolution=resolution,
            duration=duration,
            ratio=ratio,
            generate_audio=parse_bool(data.get("generateAudio")),
            watermark=parse_bool(data.get("watermark")),
        )
        self._json({"task": task}, status=202)

    def _update_settings(self) -> None:
        data = self._read_json()
        incoming_ark = data.get("apiKey")
        incoming_deepseek = data.get("deepseekApiKey")
        incoming_plan = data.get("agentPlanApiKey")
        incoming_ark = incoming_ark.strip() if isinstance(incoming_ark, str) else ""
        incoming_deepseek = incoming_deepseek.strip() if isinstance(incoming_deepseek, str) else ""
        incoming_plan = incoming_plan.strip() if isinstance(incoming_plan, str) else ""
        ark_stored, _ = self.app.config.api_key()
        deepseek_stored, _ = self.app.config.deepseek_api_key()
        if incoming_ark and incoming_deepseek and incoming_ark == incoming_deepseek:
            raise ValueError("方舟 Key 和 DeepSeek Key 不能填成同一个；人物图/视频必须使用方舟 API Key。")
        if incoming_ark and deepseek_stored and incoming_ark == deepseek_stored:
            raise ValueError("这串是 DeepSeek Key，不是方舟 Key；请把方舟图像/视频 Key 填到 ARK API KEY 字段。")
        if incoming_deepseek and ark_stored and incoming_deepseek == ark_stored:
            raise ValueError("这串是方舟 Key，不是 DeepSeek Key；请把 DeepSeek 官方 Key 填到 DEEPSEEK API KEY 字段。")
        patch: dict[str, Any] = {}
        mapping = {
            "baseUrl": "base_url",
            "planBaseUrl": "plan_base_url",
            "preferPlan": "prefer_plan",
            "planImageModel": "plan_image_model",
            "planVideoModel": "plan_video_model",
            "imageModel": "image_model",
            "videoModel": "video_model",
            "textProvider": "text_provider",
            "textModel": "text_model",
            "deepseekBaseUrl": "deepseek_base_url",
            "deepseekModel": "deepseek_model",
            "defaultImageSize": "default_image_size",
            "defaultVideoResolution": "default_video_resolution",
            "defaultVideoDuration": "default_video_duration",
            "requestTimeout": "request_timeout",
            "chapterSourceDir": "chapter_source_dir",
            "promptMode": "prompt_mode",
            "networkProxy": "network_proxy",
            # 出图/出视频通道 + 本地 ComfyUI 参数（providers.provider_kind 读这两个）
            "imageProvider": "image_provider",
            "imageFallbackProvider": "image_fallback_provider",
            "videoProvider": "video_provider",
            "textFallbackProvider": "text_fallback_provider",
            "retryMaxAttempts": "retry_max_attempts",
            "retryBaseDelay": "retry_base_delay",
            "costPrices": "costPrices",
            "continuityAutoChain": "continuityAutoChain",
            "requireAnimaticConfirm": "requireAnimaticConfirm",
            "comfyHost": "comfy_host",
            "comfyCkpt": "comfy_ckpt",
            "comfyControlnet": "comfy_controlnet",
            "comfyInputDir": "comfy_input_dir",
            "comfyIpadapter": "comfy_ipadapter",
            "comfyClipVision": "comfy_clip_vision",
            "comfyIpadapterWeight": "comfy_ipadapter_weight",
            "comfyAutostart": "comfy_autostart",
            "comfyLaunchBat": "comfy_launch_bat",
            "comfyLaunchTimeout": "comfy_launch_timeout",
            "voiceRoot": "voiceRoot",
            "voiceEngine": "voiceEngine",
            "voicePython": "voicePython",
            "voicePythons": "voicePythons",
            "voiceModelRoot": "voiceModelRoot",
            "voiceWorkersDir": "voiceWorkersDir",
            "voiceServer": "voiceServer",
            "voiceServerTimeout": "voiceServerTimeout",
            "doubaoAudioModel": "doubaoAudioModel",
            "doubaoBaseUrl": "doubaoBaseUrl",
            "doubaoVoice": "doubaoVoice",
            "voiceTakes": "voiceTakes",
            "voiceLibrary": "voiceLibrary",
            "voiceSegmentMode": "voiceSegmentMode",
            "autoVoiceCasting": "autoVoiceCasting",
            "voiceMajorLines": "voiceMajorLines",
            "voicePoolReuse": "voicePoolReuse",
        }
        for source, target in mapping.items():
            if source in data:
                patch[target] = data[source]
        if patch:
            self.app.config.save_settings(patch)
        if data.get("clearApiKey"):
            self.app.config.clear_api_key()
        api_key = data.get("apiKey")
        if isinstance(api_key, str) and api_key.strip():
            self.app.config.save_api_key(api_key)
        if data.get("clearAgentPlanApiKey"):
            self.app.config.clear_agent_plan_api_key()
        plan_key = data.get("agentPlanApiKey")
        if isinstance(plan_key, str) and plan_key.strip():
            self.app.config.save_agent_plan_api_key(plan_key)
        if data.get("clearDeepseekApiKey"):
            self.app.config.clear_deepseek_api_key()
        deepseek_key = data.get("deepseekApiKey")
        if isinstance(deepseek_key, str) and deepseek_key.strip():
            self.app.config.save_deepseek_api_key(deepseek_key)
        self._json({"settings": self.app.config.public_settings()})


def make_handler(context: AppContext):
    class BoundHandler(DarkroomHandler):
        pass

    BoundHandler.context = context
    return BoundHandler

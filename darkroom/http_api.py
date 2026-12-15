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
    "endpoints": [
        "GET  /api/bootstrap",
        "GET  /api/workbench",
        "GET  /api/loras",
        "POST /api/loras/scan",
        "POST /api/loras/import",
        "GET|PUT /api/loras/settings",
        "GET  /api/loras/jobs",
        "GET|PUT|DELETE /api/loras/{id}",
        "POST|DELETE /api/characters/{id}/lora",
        "POST /api/characters/{id}/lora/dataset",
        "POST /api/characters/{id}/lora/train",
        "POST /api/documents/extract",
        "GET  /api/sources?path=",
        "POST /api/sources/import",
        "POST /api/episodes/analyze",
        "GET  /api/episodes/{id}/chapter",
        "GET  /api/episodes/{id}/assets",
        "GET  /api/episodes/{id}/keyframes",
        "POST /api/episodes/{id}/keyframes/generate",
        "POST /api/episodes/{id}/scenes/{sceneId}/frame-candidates/clear",
        "DELETE /api/episodes/{id}/scenes/{sceneId}/frame-candidates/{role}/{imageId}",
        "POST /api/episodes/{id}/scenes/{sceneId}/keyframe",
        "GET  /api/episodes/{id}/quality",
        "POST /api/episodes/{id}/quality",
        "POST /api/episodes/{id}/delivery",
        "GET  /api/costs",
        "GET  /api/profile",
        "GET  /api/onboarding",
        "POST /api/onboarding",
        "GET  /api/director-kb",
        "GET  /api/gallery/stats",
        "GET  /api/gallery/search?q=&band=&gender=&people=&limit=",
        "GET  /api/episodes/{id}/beats/{index}/action-plan",
        "GET  /api/narrative-kb",
        "POST /api/episodes/{id}/narrative-plan",
        "POST /api/episodes/{id}/narrative-apply",
        "POST /api/episodes/{id}/narrative-auto",
        "POST /api/automation/run",
        "POST /api/episodes/{id}/replan",
        "POST /api/episodes/{id}/chains/{chainId}/generate",
        "GET  /api/episodes",
        "GET|PUT /api/episodes/{id}",
        "POST /api/episodes/{id}/scan-sources",
        "PUT  /api/episodes/{id}/beats/{index}",
        "POST /api/episodes/{id}/scenes/reorder",
        "POST /api/episodes/{id}/scenes/{scene}/trash",
        "POST /api/episodes/{id}/scenes/{scene}/restore",
        "POST /api/episodes/{id}/takes/{take}/map",
        "POST /api/episodes/{id}/takes/{take}/primary",
        "POST /api/episodes/{id}/takes/{take}/trash",
        "POST /api/episodes/{id}/takes/{take}/restore",
        "POST /api/episodes/{id}/beats/{index}/triage",
        "POST /api/episodes/{id}/beats/{index}/direct",
        "POST /api/episodes/{id}/beats/{index}/breakdown",
        "POST /api/episodes/{id}/cast/{index}/prepare",
        "POST /api/episodes/{id}/cast/{index}/reference",
        "POST /api/episodes/{id}/cast/{index}/character",
        "POST /api/episodes/{id}/scriptify",
        "POST /api/episodes/{id}/scenes/generate",
        "POST /api/episodes/{id}/scenes/poll",
        "POST /api/episodes/{id}/compose",
        "GET  /api/shorts",
        "POST /api/shorts",
        "GET  /api/shorts/meta",
        "GET  /api/shorts/music",
        "GET|PUT|DELETE /api/shorts/{id}",
        "POST /api/shorts/{id}/script",
        "POST /api/shorts/{id}/check",
        "GET  /api/shorts/{id}/costs",
        "POST /api/shorts/{id}/cast",
        "DELETE /api/shorts/{id}/cast/{castId}",
        "POST /api/shorts/{id}/cast/{castId}/candidates",
        "POST /api/shorts/{id}/cast/{castId}/select",
        "POST /api/shorts/{id}/shots/{shotId}/image",
        "POST /api/shorts/{id}/shots/{shotId}/select-image",
        "POST /api/shorts/{id}/shots/{shotId}/takes/{action}",
        "POST /api/shorts/{id}/shots/{shotId}/video",
        "POST /api/shorts/{id}/poll",
        "POST /api/shorts/{id}/compose",
        "POST /api/shorts/{id}/publish/prepare",
        "POST /api/shorts/{id}/publish/bilibili",
        "POST /api/shorts/{id}/publish/douyin",
        "POST /api/shorts/{id}/publish/open-folder",
        "GET  /api/publish/status",
        "POST /api/publish/bilibili/login/start",
        "POST /api/publish/bilibili/login/poll",
        "POST /api/publish/bilibili/logout",
        "PUT  /api/publish/douyin",
        "POST /api/publish/douyin/logout",
        "POST /api/publish/open-page",
        "GET  /api/prompts?q=&f=人群:少女&sort=relevance&limit=80",
        "POST /api/prompts",
        "GET|PUT|DELETE /api/prompts/{id}",
        "GET  /api/prompts/{id}/related",
        "GET  /api/characters?q=&people=少女",
        "POST /api/characters",
        "GET|PUT|DELETE /api/characters/{id}",
        "POST /api/characters/{id}/looks",
        "POST /api/characters/{id}/looks/design",
        "GET  /api/wardrobe/scenes",
        "GET  /api/characters/{id}/bible",
        "POST /api/characters/{id}/bible/generate",
        "POST /api/characters/{id}/bible/canonical",
        "POST /api/characters/{id}/bible/export",
        "GET  /api/lab/parameters",
        "POST /api/lab/preview",
        "POST /api/lab/generate",
        "GET  /api/registry/stats",
        "GET  /api/registry/assets",
        "GET  /api/registry/assets/{id}",
        "POST /api/registry/import",
        "GET  /api/packs",
        "GET  /api/packs/{id}",
        "GET  /api/packs/{id}/items?group=&cat=&q=&offset=&limit=",
        "GET  /media/pack/{id}/full|thumb|prompt/{key}",
        "GET  /api/registry/export",
        "GET  /api/style-bible",
        "GET  /api/director-styles",
        "PUT  /api/style-bible",
        "POST /api/style-bible/upload-lut",
        "GET  /api/images?q=&f=画风:漫画风&hasVideo=1",
        "POST /api/images/upload",
        "GET|PATCH|DELETE /api/images/{id}",
        "POST /api/generate/image",
        "POST /api/generate/video",
        "POST /api/generate/character-video",
        "GET  /api/video/tasks/{id}",
        "GET  /api/rag?q=&limit=5",
        "GET|PUT /api/settings",
        "GET  /api/taxonomy",
        "POST /api/taxonomy/dimensions",
        "POST /api/taxonomy/values",
        "POST /api/reindex",
    ],
}


class AppContext:
    def __init__(self, config, library: Library) -> None:
        self.config = config
        self.library = library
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
        self.shorts = ShortVideoService(
            config, library, image_service=self.image_generation, video_service=self.video_tasks
        )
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

        if method == "GET" and route == ["health"]:
            self._json({"ok": True, "app": APP_NAME, "version": __version__, "time": time.time()})
            return
        if method == "GET" and route == ["bootstrap"]:
            self._json(self.app.bootstrap())
            return
        if method == "GET" and route == ["taxonomy"]:
            self._json(self.app.library.taxonomy_with_usage())
            return
        if method == "GET" and route == ["tones"]:
            self._json({"tones": tone_layer.options()})
            return
        if method == "GET" and route == ["wardrobe", "scenes"]:
            self._json(scene_catalog())
            return
        if method == "GET" and route == ["stats"]:
            self._json(self.app.library.stats())
            return
        if route == ["settings"]:
            if method == "GET":
                self._json(self.app.config.public_settings())
                return
            if method == "PUT":
                self._update_settings()
                return
        if method == "POST" and route == ["reindex"]:
            self.app.library.reload(force=True)
            self._json({"ok": True, "stats": self.app.library.stats()})
            return

        # ------------------------------------------------------------------
        # short-video pipeline
        # ------------------------------------------------------------------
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
            return
        if route == ["shorts", "music"] and method == "GET":
            self._json({"items": self.app.shorts.music_options()})
            return
        if route == ["shorts"]:
            if method == "GET":
                self._json({"items": self.app.shorts.list()})
                return
            if method == "POST":
                data = self._read_json()
                project = self.app.shorts.create(data)
                self._json({"project": project}, status=201)
                return
        if len(route) >= 2 and route[0] == "shorts":
            project_id = route[1]
            if len(route) == 2:
                if method == "GET":
                    self._json({"project": self.app.shorts.get(project_id)})
                    return
                if method == "PUT":
                    data = self._read_json()
                    self._json({"project": self.app.shorts.update(project_id, data)})
                    return
                if method == "DELETE":
                    self._json(self.app.shorts.delete(project_id))
                    return
            if len(route) == 3 and route[2] == "script" and method == "POST":
                data = self._read_json()
                project = self.app.shorts.generate_script(
                    project_id,
                    model=str(data.get("model") or ""),
                    force=parse_bool(data.get("force"), False),
                )
                self._json({"project": project})
                return
            if len(route) == 3 and route[2] == "check" and method == "POST":
                data = self._read_json()
                self._json(self.app.shorts.check(project_id, str(data.get("stage") or "script")))
                return
            if len(route) == 3 and route[2] == "costs" and method == "GET":
                self._json(self.app.shorts.cost_summary(project_id))
                return
            if len(route) == 3 and route[2] == "poll" and method == "POST":
                self._json({"project": self.app.shorts.poll(project_id)})
                return
            if len(route) == 3 and route[2] == "compose" and method == "POST":
                data = self._read_json()
                project = self.app.shorts.compose(
                    project_id, subtitles=parse_bool(data.get("subtitles"), True)
                )
                self._json({"project": project})
                return
            if len(route) == 3 and route[2] == "cast" and method == "POST":
                data = self._read_json()
                self._json({"project": self.app.shorts.add_cast_member(project_id, data)}, status=201)
                return
            if (
                len(route) == 4
                and route[2] == "cast"
                and method == "DELETE"
            ):
                self._json({"project": self.app.shorts.remove_cast_member(project_id, route[3])})
                return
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
                return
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
                return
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
                return
            if (
                len(route) == 5
                and route[2] == "shots"
                and route[4] == "review"
                and method == "POST"
            ):
                self._json({"project": self.app.shorts.review_shot_image(project_id, route[3])})
                return
            if (
                len(route) == 6
                and route[2] == "shots"
                and route[4] == "review"
                and route[5] == "approve"
                and method == "POST"
            ):
                self._json({"project": self.app.shorts.approve_shot_review(project_id, route[3])})
                return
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
                return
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
                return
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
                return
            if (
                len(route) == 5
                and route[2] == "shots"
                and route[4] == "video"
                and method == "POST"
            ):
                project = self.app.shorts.start_shot_video(project_id, route[3])
                self._json({"project": project})
                return
            if len(route) == 4 and route[2] == "publish" and route[3] == "prepare" and method == "POST":
                self._json(self.app.shorts.prepare_publish(project_id))
                return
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
                return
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
                return
            if len(route) == 4 and route[2] == "publish" and route[3] == "open-folder" and method == "POST":
                project = self.app.shorts.get(project_id)
                folder = Path(str(project.get("packagePath") or ""))
                root = (self.app.config.shorts_dir / project_id).resolve()
                if not folder or not folder.is_dir():
                    raise ValueError("发布包还没有生成")
                if root not in folder.resolve().parents and folder.resolve() != root:
                    raise ValueError("发布包路径不在项目目录内")
                _open_local_path(folder)
                self._json({"ok": True, "path": str(folder)})
                return

        # ------------------------------------------------------------------
        # publishing channels
        # ------------------------------------------------------------------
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
            return
        if route == ["publish", "bilibili", "login", "start"] and method == "POST":
            self._json(self.app.bilibili.login_start())
            return
        if route == ["publish", "bilibili", "login", "poll"] and method == "POST":
            data = self._read_json()
            self._json(self.app.bilibili.login_poll(str(data.get("key") or "")))
            return
        if route == ["publish", "bilibili", "logout"] and method == "POST":
            self._json(self.app.bilibili.clear_login())
            return
        if route == ["publish", "douyin"] and method == "PUT":
            data = self._read_json()
            self._json(
                self.app.douyin.save_credentials(
                    str(data.get("accessToken") or ""), str(data.get("openId") or "")
                )
            )
            return
        if route == ["publish", "douyin", "logout"] and method == "POST":
            self._json(self.app.douyin.clear_credentials())
            return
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
            _open_url(url)
            self._json({"ok": True, "url": url})
            return

        if route == ["prompts"]:
            if method == "GET":
                self._list_prompts(query)
                return
            if method == "POST":
                data = self._read_json()
                prompt = self.app.library.create_prompt(data)
                self._json({"prompt": prompt}, status=201)
                return
        if len(route) >= 2 and route[0] == "prompts":
            prompt_id = route[1]
            if len(route) == 3 and route[2] == "related" and method == "GET":
                limit = self._int_query(query, "limit", 5, 1, 12)
                self._json(self.app.search.related_prompts(prompt_id, limit=limit))
                return
            if len(route) == 2:
                if method == "GET":
                    prompt = self.app.library.get_prompt(prompt_id)
                    if not prompt:
                        raise KeyError("提示词不存在")
                    self._json({"prompt": self.app.library.prompt_detail(prompt)})
                    return
                if method == "PUT":
                    data = self._read_json()
                    before = self.app.library.get_prompt(prompt_id)
                    old_text = str(before.prompt) if before else ""
                    prompt = self.app.library.update_prompt(prompt_id, data)
                    # 人改的每一个词都是口味信号：加进去的算喜欢，删掉的算不喜欢。
                    if "prompt" in data:
                        try:
                            from .taste import diff_clauses

                            added, removed = diff_clauses(old_text, str(data.get("prompt") or ""))
                            if added or removed:
                                self.app.taste.record_terms(added=added, removed=removed)
                        except Exception:
                            pass
                    self._json({"prompt": prompt})
                    return
                if method == "DELETE":
                    self.app.library.delete_prompt(prompt_id)
                    self._json({"ok": True})
                    return

        if route == ["sources"] and method == "GET":
            self._list_sources(query)
            return
        if route == ["sources", "import"] and method == "POST":
            self._import_sources()
            return

        if route == ["documents", "extract"] and method == "POST":
            data = self._read_json()
            filename = str(data.get("filename") or "").strip()
            raw = data.get("data")
            if not isinstance(raw, str) or not raw.strip():
                raise DocumentError("缺少文件数据")
            if raw.lstrip().startswith("data:") and "," in raw:
                raw = raw.split(",", 1)[1]
            encoded = re.sub(r"\s+", "", raw)
            try:
                payload = base64.b64decode(encoded, validate=False)
            except (binascii.Error, ValueError) as exc:
                raise DocumentError("文件 base64 数据无法解码") from exc
            self._json(extract_document(filename, payload))
            return
        if route == ["library-search"] and method == "GET":
            text = self._query(query, "q").strip()
            groups: list[dict[str, Any]] = []
            if text:
                characters = self.app.library.search_characters(query=text, limit=6).get("items", [])
                if characters:
                    groups.append(
                        {
                            "key": "cast",
                            "label": "人物卡",
                            "items": [
                                {
                                    "id": item.get("id"),
                                    "title": item.get("name"),
                                    "subtitle": item.get("identityCode"),
                                    "thumb": (item.get("coverImage") or {}).get("thumbUrl"),
                                }
                                for item in characters
                            ],
                        }
                    )
                assets = self.app.assets.list(query=text)[:6]
                if assets:
                    groups.append(
                        {
                            "key": "assets",
                            "label": "资产卡",
                            "items": [
                                {
                                    "id": item.get("id"),
                                    "title": item.get("name"),
                                    "subtitle": f"{item.get('id')} · {item.get('category')}",
                                    "thumb": (self._asset_public(item).get("coverUrl")),
                                }
                                for item in assets
                            ],
                        }
                    )
                images = self.app.search.search_images(query=text, limit=6).get("items", [])
                if images:
                    groups.append(
                        {
                            "key": "archive",
                            "label": "图片库",
                            "items": [
                                {
                                    "id": item.get("id"),
                                    "title": item.get("title"),
                                    "subtitle": item.get("seq"),
                                    "thumb": item.get("thumbUrl"),
                                }
                                for item in images
                            ],
                        }
                    )
                prompts = self.app.search.search_prompts(query=text, limit=6).get("items", [])
                if prompts:
                    groups.append(
                        {
                            "key": "desk",
                            "label": "提示词",
                            "items": [
                                {
                                    "id": item.get("id"),
                                    "title": item.get("title"),
                                    "subtitle": item.get("excerpt"),
                                    "thumb": (item.get("primaryImage") or {}).get("thumbUrl"),
                                }
                                for item in prompts
                            ],
                        }
                    )
                seasons = [
                    item for item in self.app.seasons.list()
                    if text.casefold() in str(item.get("title") or "").casefold()
                ][:4]
                if seasons:
                    groups.append(
                        {
                            "key": "source",
                            "label": "原著文字库",
                            "items": [
                                {
                                    "id": item.get("id"),
                                    "title": item.get("title"),
                                    "subtitle": f"{item.get('chapterCount')} 章 · {item.get('status')}",
                                    "thumb": None,
                                }
                                for item in seasons
                            ],
                        }
                    )
                videos = [
                    video for video in self.app.library.image_snapshot()[2].values()
                    if text.casefold() in str(video.title or "").casefold()
                ][:4]
                if videos:
                    groups.append(
                        {
                            "key": "videos",
                            "label": "影像库",
                            "items": [
                                {
                                    "id": item.id,
                                    "title": item.title,
                                    "subtitle": f"{item.duration}s · {item.mode}",
                                    "thumb": None,
                                }
                                for item in videos
                            ],
                        }
                    )
            self._json({"q": text, "groups": groups})
            return
        if route == ["assets"] and method == "GET":
            self._json(
                {
                    "assets": [
                        self._asset_public(item)
                        for item in self.app.assets.list(
                            category=str(query.get("category", [""])[0] or ""),
                            query=str(query.get("q", [""])[0] or ""),
                        )
                    ],
                    "summary": self.app.assets.summary(),
                }
            )
            return
        if route == ["assets"] and method == "POST":
            data = self._read_json()
            item = self.app.assets.create(data)
            self._json({"asset": self._asset_public(item)}, status=201)
            return
        if len(route) == 3 and route[0] == "assets" and route[2] == "generate" and method == "POST":
            data = self._read_json()
            asset_id = route[1]
            item = self.app.assets.get(asset_id)
            if not item:
                raise KeyError("资产不存在")
            settings = self.app.config.load_settings()
            style_key = normalize_style_key(str(data.get("styleKey") or item.get("styleKey") or ""))
            preset = resolve_style(style_key)
            base_prompt = str(item.get("prompt") or "").strip()
            extra = str(data.get("prompt") or "").strip()
            prompt = f"{extra}。{base_prompt}" if extra else base_prompt
            prompt = self.app.episodes._scene_asset_prompt(
                body=prompt,
                style_key=style_key,
                preset=preset,
            )
            refs = [
                str(value)
                for value in (data.get("referenceImageIds") or [])
                if str(value).strip()
            ][:4]
            result = ImageGenerationService(self.app.library, self.app.config).generate(
                prompt=prompt,
                prompt_id=None,
                model=str(data.get("model") or settings["image_model"]),
                size=str(data.get("size") or settings.get("defaultImageSize") or "2048x1152"),
                watermark=False,
                character_id=None,
                reference_image_ids=refs,
                title_suffix=f"{str(item.get('code') or 'SCENE')} 场景图",
                extra_tags=["场景卡", str(item.get("code") or ""), f"画风:{preset['label']}"],
                style_key=style_key,
            )
            images = result.get("images") or []
            if not images:
                raise ValueError("场景图生成失败")
            image_ids = list(item.get("imageIds") or [])
            for image in images:
                value = str(image.get("id") or "")
                if value and value not in image_ids:
                    image_ids.append(value)
            updated = self.app.assets.update(
                asset_id,
                {
                    "imageIds": image_ids[-6:],
                    "prompt": base_prompt,
                },
            )
            self._record_image_cost(len(images), model=str(data.get("model") or ""), label="scene-image")
            self._json({"asset": self._asset_public(updated), "images": images}, status=201)
            return
        if len(route) == 2 and route[0] == "assets":
            asset_id = route[1]
            if method == "GET":
                item = self.app.assets.get(asset_id)
                if not item:
                    raise KeyError("资产不存在")
                self._json({"asset": self._asset_public(item)})
                return
            if method == "PUT":
                item = self.app.assets.update(asset_id, self._read_json())
                self._json({"asset": self._asset_public(item)})
                return
            if method == "DELETE":
                self.app.assets.delete(asset_id)
                self._json({"ok": True})
                return
        if route == ["seasons"] and method == "GET":
            self._json({"seasons": self.app.seasons.list()})
            return
        if route == ["seasons"] and method == "POST":
            data = self._read_json()
            chapters = data.get("chapters")
            if not isinstance(chapters, list) or not chapters:
                raise ValueError("请上传至少一章正文（chapters）")
            season = self.app.seasons.create(
                title=str(data.get("title") or ""),
                chapters=chapters,
                model=str(data.get("model") or ""),
                arc_size=int(data.get("arcSize") or 8),
                style_key=str(data.get("styleKey") or ""),
                gag_enabled=parse_bool(data.get("gagEnabled")),
                tone_key=str(data.get("toneKey") or ""),
                tone=data.get("tone") if isinstance(data.get("tone"), dict) else None,
            )
            self._json({"season": season}, status=201)
            return
        if len(route) >= 2 and route[0] == "seasons":
            season_id = route[1]
            if len(route) == 2 and method == "GET":
                self._json(
                    {"season": self.app.seasons.get(season_id, include_cards=False)}
                )
                return
            if len(route) == 2 and method == "DELETE":
                self.app.seasons.delete(season_id)
                self._json({"ok": True})
                return
            if len(route) == 2 and method in {"PUT", "PATCH"}:
                data = self._read_json()
                season = self.app.seasons.update(
                    season_id,
                    gag_enabled=parse_bool(data.get("gagEnabled")) if "gagEnabled" in data else None,
                    tone_key=str(data.get("toneKey") or "") if "toneKey" in data else None,
                    tone=data.get("tone") if isinstance(data.get("tone"), dict) else None,
                )
                self._json({"season": season})
                return
            if len(route) == 3 and route[2] == "cancel" and method == "POST":
                self._read_json()
                self._json({"season": self.app.seasons.cancel(season_id)})
                return
            if len(route) == 4 and route[2] == "chapters" and method == "GET":
                self._json({"chapter": self.app.seasons.chapter(season_id, route[3])})
                return
            if len(route) == 3 and route[2] == "build" and method == "POST":
                data = self._read_json()
                numbers = data.get("episodes")
                self._json(
                    {
                        "season": self.app.seasons.build(
                            season_id,
                            numbers=numbers if isinstance(numbers, list) else None,
                        )
                    }
                )
                return
        if route == ["episodes"] and method == "GET":
            self._json({"episodes": self.app.episodes.list_episodes()})
            return
        if len(route) == 3 and route[0] == "episodes" and route[2] == "assets" and method == "GET":
            self._episode_assets(route[1])
            return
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
            return
        if len(route) == 3 and route[0] == "episodes" and route[2] == "narrative-plan" and method == "POST":
            data = self._read_json()
            plan = self.app.narrative.plan(route[1], str(data.get("strategy") or "auto"))
            self._json({"plan": plan})
            return
        if len(route) == 3 and route[0] == "episodes" and route[2] == "narrative-apply" and method == "POST":
            data = self._read_json()
            order = data.get("order") if isinstance(data.get("order"), list) else None
            result = self.app.narrative.apply(
                route[1],
                strategy=str(data.get("strategy") or "auto"),
                order=[int(value) for value in order] if order else None,
            )
            self._json(result, status=201)
            return
        if len(route) == 3 and route[0] == "episodes" and route[2] == "narrative-auto" and method == "POST":
            self._read_json()
            self._json(self.app.narrative.auto_apply(route[1]), status=201)
            return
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
            return
        if route == ["costs"] and method == "GET":
            self._json(self.app.episodes.costs.summary(self._query(query, "episodeId")))
            return
        if route == ["profile"] and method == "GET":
            self._json(self.app.profile.summary())
            return
        if route == ["onboarding"] and method == "GET":
            self._json(self.app.onboarding.summary())
            return
        if route == ["onboarding"] and method == "POST":
            self._read_json()
            self._json(self.app.onboarding.complete())
            return
        if route == ["gallery", "stats"] and method == "GET":
            self._json(self.app.episodes.gallery.stats())
            return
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
            return
        if route == ["director-kb"] and method == "GET":
            mode = self._query(query, "mode")
            q = self._query(query, "q")
            limit = int(self._query(query, "limit") or 8)
            beat = {"productionMode": mode, "summary": q, "title": q}
            rules = rules_for(beat, mode=mode, limit=max(1, min(12, limit)))
            self._json({"rules": rules, "total": len(RULES), "mode": mode})
            return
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
            return
        if len(route) == 3 and route[0] == "episodes" and route[2] == "quality":
            if method == "GET":
                self._json({"report": self.app.quality.last(route[1])})
                return
            if method == "POST":
                data = self._read_json()
                report = self.app.quality.audit(route[1], str(data.get("mode") or "preflight"))
                self._json({"report": report}, status=200 if report["ready"] else 422)
                return
        if len(route) == 3 and route[0] == "episodes" and route[2] == "delivery" and method == "POST":
            self._read_json()
            result = self.app.delivery.build(route[1])
            self._json(result, status=201)
            return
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
                        }
                        for scene in (episode.get("scenes") or [])
                        if isinstance(scene, dict) and not scene.get("trashed")
                    ],
                }
            )
            return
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
            return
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
            return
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
            return
        if (
            len(route) == 5
            and route[0] == "episodes"
            and route[2] == "scenes"
            and route[4] == "frame-consistency"
            and method == "GET"
        ):
            # 首尾帧一致性：本地像素比较，不花钱
            self._json(self.app.episodes.frame_consistency(route[1], route[3]))
            return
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
            return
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
            return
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
            return
        if (
            len(route) == 5
            and route[0] == "episodes"
            and route[2] == "scenes"
            and route[4] == "keyframe"
            and method == "POST"
        ):
            data = self._read_json()
            episode = self.app.episodes.set_keyframe(
                route[1],
                route[3],
                str(data.get("imageId") or ""),
                str(data.get("role") or "first"),
                str(data.get("event") or ""),
            )
            self._json({"episode": episode})
            return
        # ---- keyframes 作为独立素材（映射到 sceneId） ----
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
            return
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
            )
            self._json(result, status=201)
            return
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
            return
        if (
            len(route) == 4
            and route[0] == "episodes"
            and route[2] == "keyframes"
            and route[3] not in {"generate"}
            and method in {"PUT", "DELETE"}
        ):
            if method == "DELETE":
                self._json(self.app.episodes.delete_keyframe(route[1], route[3]))
                return
            data = self._read_json()
            self._json(self.app.episodes.update_keyframe(route[1], route[3], data))
            return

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
            return
        if route and route[0] == "voice" and len(route) >= 2 and route[1] == "local-engines":
            if len(route) == 2 and method == "GET":
                self._json(voice_layer.local_engine_status(self.app.config))
                return
            if len(route) == 4 and route[3] == "install" and method == "POST":
                self._json({"job": voice_layer.start_local_install(self.app.config, route[2])}, status=202)
                return
            if len(route) == 4 and route[3] == "job" and method == "GET":
                self._json({"job": voice_layer.local_install_job(route[2])})
                return
            if len(route) == 4 and route[3] == "probe" and method == "POST":
                self._json({"job": voice_layer.start_local_probe(self.app.config, route[2])}, status=202)
                return
            if len(route) == 4 and route[3] == "probe" and method == "GET":
                self._json({"job": voice_layer.local_probe_job(route[2])})
                return
        if len(route) >= 2 and route[0] == "episodes":
            episode_id = route[1]
            if len(route) == 3 and route[2] == "chapter" and method == "GET":
                self._json({"chapter": self.app.episodes.chapter_text(episode_id)})
                return
            if len(route) == 3 and route[2] == "restyle-impact" and method == "GET":
                # 只读：切换前算清楚能无缝切，还是要重做多少图/视频。
                self._json(
                    self.app.episodes.restyle_impact(
                        episode_id,
                        self._query(query, "styleKey"),
                    )
                )
                return
            if len(route) == 3 and route[2] == "replan" and method == "POST":
                data = self._read_json()
                episode = self.app.episodes.replan(
                    episode_id,
                    title=str(data.get("title") or "") or None,
                )
                self._json({"episode": episode}, status=201)
                return
            if len(route) == 3 and route[2] == "restyle" and method == "POST":
                # 唯一换画风入口：切设置 + 撤下旧视觉资产 + 清掉文本里的旧风格词。
                data = self._read_json()
                self._json(
                    self.app.episodes.restyle_apply(
                        episode_id,
                        str(data.get("styleKey") or ""),
                    )
                )
                return
            if len(route) == 3 and route[2] == "replan-in-place" and method == "POST":
                data = self._read_json()
                episode = self.app.episodes.replan_in_place(
                    episode_id,
                    force=parse_bool(data.get("force")),
                )
                self._json({"episode": episode}, status=201)
                return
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
                return
            if len(route) == 4 and route[2] == "voice" and method == "POST":
                data = self._read_json()
                if route[3] == "plan":
                    self._json({"episode": self.app.episodes.voice_plan(episode_id)}, status=201)
                    return
                if route[3] == "synthesize":
                    job = self.app.episodes.voice_synthesize(
                        episode_id,
                        engine=str(data.get("engine") or ""),
                        only_missing=parse_bool(data.get("onlyMissing", True)),
                    )
                    self._json({"job": job}, status=202)
                    return
                if route[3] == "stop":
                    self._json({"job": self.app.episodes.voice_stop(episode_id)}, status=202)
                    return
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
                    return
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
                    return
                if route[3] == "infer":
                    result = self.app.episodes.voice_infer(
                        episode_id,
                        names=data.get("names") if isinstance(data.get("names"), list) else None,
                        force=parse_bool(data.get("force")),
                        rebuild=parse_bool(data.get("rebuild", True)),
                    )
                    self._json(result, status=201)
                    return
                if route[3] == "cast":
                    self._json(self.app.episodes.voice_cast_plan(episode_id), status=201)
                    return
                if route[3] == "preset":
                    self._json(
                        self.app.episodes.voice_apply_preset(
                            episode_id,
                            str(data.get("characterId") or ""),
                            str(data.get("preset") or ""),
                        ),
                        status=201,
                    )
                    return
                if route[3] == "design":
                    self._json(
                        self.app.episodes.voice_design(
                            episode_id,
                            str(data.get("characterId") or ""),
                            sample_text=str(data.get("sampleText") or ""),
                        ),
                        status=201,
                    )
                    return
                if route[3] == "fit":
                    self._json(self.app.episodes.voice_fit(episode_id), status=201)
                    return
                if route[3] == "mode":
                    self._json(
                        {"episode": self.app.episodes.voice_mode(episode_id, str(data.get("mode") or ""))},
                        status=201,
                    )
                    return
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
                    return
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
                return
            if len(route) == 4 and route[2] == "voice" and route[3] == "preview" and method == "POST":
                data = self._read_json()
                line_id = str(data.get("lineId") or "").strip()
                if not line_id:
                    raise ValueError("缺少 lineId")
                self._json(
                    self.app.episodes.voice_preview_line(episode_id, line_id),
                    status=201,
                )
                return
            if len(route) == 4 and route[2] == "voice" and method == "GET" and route[3] == "status":
                self._json(self.app.episodes.voice_status(episode_id))
                return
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
                    return
                self._send_file(target, content_type="audio/wav", no_store=True)
                return
            if len(route) == 2:
                if method == "GET":
                    self._json({"episode": self.app.episodes.get(episode_id)})
                    return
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
                    return
            if len(route) == 4 and route[2] == "scenes" and route[3] == "reorder" and method == "POST":
                data = self._read_json()
                ordered = data.get("sceneIds") if isinstance(data.get("sceneIds"), list) else []
                self._json({"episode": self.app.episodes.reorder_scenes(episode_id, ordered)})
                return
            if len(route) == 5 and route[2] == "scenes" and route[4] in {"trash", "restore"} and method == "POST":
                self._read_json()
                episode = (
                    self.app.episodes.trash_scene(episode_id, route[3])
                    if route[4] == "trash"
                    else self.app.episodes.restore_scene(episode_id, route[3])
                )
                self._json({"episode": episode})
                return
            if len(route) == 5 and route[2] == "takes" and route[4] in {"map", "trash", "restore", "primary"} and method == "POST":
                data = self._read_json()
                if route[4] == "map":
                    scene_id = str(data.get("sceneId") or "")
                    if not scene_id:
                        self._json({"error": "缺少 sceneId"}, status=400)
                        return
                    episode = self.app.episodes.map_take(episode_id, route[3], scene_id)
                elif route[4] == "trash":
                    episode = self.app.episodes.trash_take(episode_id, route[3])
                elif route[4] == "restore":
                    episode = self.app.episodes.restore_take(episode_id, route[3])
                else:
                    episode = self.app.episodes.primary_take(episode_id, route[3])
                self._json({"episode": episode})
                return
            if len(route) == 3 and route[2] == "scan-sources" and method == "POST":
                self._read_json()
                self._json({"episode": self.app.episodes.scan_sources(episode_id)})
                return
            if len(route) == 4 and route[2] == "beats" and method == "PUT":
                try:
                    index = int(route[3])
                except ValueError:
                    self._json({"error": "节拍序号无效"}, status=400)
                    return
                data = self._read_json()
                self._json({"episode": self.app.episodes.update_beat(episode_id, index, data)})
                return
            if len(route) == 5 and route[2] == "chains" and route[4] == "generate" and method == "POST":
                self._read_json()
                self._json({"episode": self.app.episodes.generate_chain(episode_id, route[3])})
                return
            if len(route) == 5 and route[2] == "beats" and route[4] == "triage" and method == "POST":
                try:
                    index = int(route[3])
                except ValueError:
                    self._json({"error": "节拍序号无效"}, status=400)
                    return
                data = self._read_json()
                self._json({
                    "episode": self.app.episodes.triage_narration(
                        episode_id,
                        index,
                        force=parse_bool(data.get("force")),
                    )
                })
                return
            if len(route) == 5 and route[2] == "beats" and route[4] == "direct" and method == "POST":
                try:
                    index = int(route[3])
                except ValueError:
                    self._json({"error": "节拍序号无效"}, status=400)
                    return
                data = self._read_json()
                self._json({
                    "episode": self.app.episodes.direct_beat(
                        episode_id,
                        index,
                        force=parse_bool(data.get("force")),
                    )
                })
                return
            if len(route) == 5 and route[2] == "beats" and route[4] == "breakdown" and method == "POST":
                try:
                    index = int(route[3])
                except ValueError:
                    self._json({"error": "节拍序号无效"}, status=400)
                    return
                data = self._read_json()
                self._json({
                    "episode": self.app.episodes.breakdown_beat(
                        episode_id,
                        index,
                        force=parse_bool(data.get("force")),
                    )
                })
                return
            if len(route) == 3 and route[2] == "scriptify" and method == "POST":
                data = self._read_json()
                scene_ids = data.get("sceneIds")
                self._json({
                    "episode": self.app.episodes.scriptify(
                        episode_id,
                        scene_ids if isinstance(scene_ids, list) else None,
                    )
                })
                return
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
                return
            if len(route) == 5 and route[2] == "scenes" and route[4] == "graphic" and method == "GET":
                self._json(self.app.episodes.list_graphic_blocks(episode_id, route[3]))
                return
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
                return
            if len(route) == 5 and route[2] == "scenes" and route[4] == "graphic" and method == "DELETE":
                self._json({"episode": self.app.episodes.detach_graphic_layer(episode_id, route[3])})
                return
            if len(route) == 4 and route[2] == "scenes" and route[3] == "validate" and method == "POST":
                data = self._read_json()
                scene_ids = data.get("sceneIds")
                self._json(
                    self.app.episodes.check_scenes(
                        episode_id,
                        scene_ids if isinstance(scene_ids, list) else None,
                    )
                )
                return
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
                    return
                if route[3] == "poll":
                    self._read_json()
                    self._json({"episode": self.app.episodes.poll_scenes(episode_id)})
                    return
            if len(route) == 3 and route[2] == "cast" and method == "POST":
                data = self._read_json()
                self._json({"episode": self.app.episodes.add_cast_member(episode_id, data)})
                return
            if len(route) == 4 and route[2] == "cast" and method == "DELETE":
                try:
                    index = int(route[3])
                except ValueError as exc:
                    raise ValueError("人物索引无效") from exc
                self._json({"episode": self.app.episodes.remove_cast_member(episode_id, index)})
                return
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
                return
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
                return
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
                return

        if route == ["voices"]:
            if method == "GET":
                self._json({"voices": voice_layer.list_cards(self.app.config)})
                return
        if route == ["voice-presets"] and method == "GET":
            self._json({"presets": voice_layer.preset_list()})
            return
        if len(route) == 3 and route[0] == "voices" and route[2] == "ref" and method == "GET":
            card = voice_layer.load_card(self.app.config, route[1])
            target = voice_layer.resolve_ref_audio(
                self.app.config, str((card or {}).get("refAudio") or "")
            )
            if not target:
                self._serve_404()
                return
            self._send_file(target, content_type="audio/wav", no_store=True)
            return
        if len(route) == 2 and route[0] == "voices":
            character_id = route[1]
            if method == "GET":
                card = voice_layer.load_card(self.app.config, character_id)
                self._json({"voice": card})
                return
            if method in {"PUT", "PATCH", "POST"}:
                data = self._read_json()
                # 读-改-写：界面只发它管理的字段，别把 home/range/notes 清空。
                card = voice_layer.patch_card(self.app.config, character_id, data)
                self._json({"voice": card})
                return

        # ---------------- LoRA：登记 / 绑定 / 数据集 / 训练 ----------------
        if route == ["loras"] and method == "GET":
            self._json(self.app.loras.list())
            return
        if route == ["loras", "scan"] and method == "POST":
            self._json(self.app.loras.scan())
            return
        if route == ["loras", "import"] and method == "POST":
            data = self._read_json()
            record = self.app.loras.import_file(
                str(data.get("path") or ""),
                name=str(data.get("name") or ""),
                character_id=str(data.get("characterId") or ""),
                trigger=str(data.get("trigger") or ""),
            )
            self._json({"lora": record}, status=201)
            return
        if route == ["loras", "settings"]:
            if method == "GET":
                self._json(self.app.loras.trainers())
                return
            if method in {"PUT", "POST"}:
                self._json(self.app.loras.save_trainer_settings(self._read_json()))
                return
        if route == ["loras", "jobs"] and method == "GET":
            self._json({"jobs": self.app.loras.jobs()})
            return
        if route == ["workbench"] and method == "GET":
            self._workbench()
            return
        if len(route) == 4 and route[0] == "characters" and route[2] == "lora" and method == "POST":
            data = self._read_json()
            if route[3] == "dataset":
                self._json({"dataset": self.app.loras.dataset(route[1], data)}, status=201)
                return
            if route[3] == "train":
                self._json({"job": self.app.loras.train(route[1], data)}, status=201)
                return
        if len(route) == 3 and route[0] == "characters" and route[2] == "lora":
            if method in {"POST", "PUT"}:
                data = self._read_json()
                self._json(
                    self.app.loras.bind(
                        route[1],
                        str(data.get("loraId") or data.get("id") or ""),
                        data.get("strength"),
                    )
                )
                return
            if method == "DELETE":
                self._json(self.app.loras.unbind(route[1]))
                return
        if len(route) == 2 and route[0] == "loras":
            lora_id = route[1]
            if method == "GET":
                record = self.app.loras.get(lora_id)
                if not record:
                    raise KeyError("LoRA 不存在")
                self._json({"lora": record})
                return
            if method in {"PUT", "PATCH"}:
                self._json({"lora": self.app.loras.update(lora_id, self._read_json())})
                return
            if method == "DELETE":
                remove_file = parse_bool(
                    (urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("file") or ["0"])[0]
                )
                self.app.loras.delete(lora_id, remove_file=remove_file)
                self._json({"ok": True})
                return

        # ---------------- 姿势库：骨架 / 出图 ----------------
        if route == ["poses"]:
            if method == "GET":
                self._json(
                    self.app.poses.list(
                        query=self._query(query, "q"),
                        limit=self._int_query(query, "limit", 600, 1, 2000),
                    )
                )
                return
            if method == "POST":
                data = self._read_json()
                pose = data.get("pose")
                if not isinstance(pose, dict):
                    raise ValueError("缺少 pose（关节坐标）")
                self._json(
                    {
                        "pose": self.app.poses.save(
                            name=str(data.get("name") or "手动姿势"),
                            pose={str(k): v for k, v in pose.items() if isinstance(v, list)},
                            tags=data.get("tags") if isinstance(data.get("tags"), list) else [],
                            source={"platform": "manual"},
                        )
                    },
                    status=201,
                )
                return
        if route == ["poses", "status"] and method == "GET":
            self._json({"comfy": self.app.poses.comfy_status()})
            return
        if route == ["comfy", "health"] and method == "GET":
            self._json({"comfy": ComfyClient(self.app.config).health()})
            return
        if route == ["comfy", "launch"] and method == "POST":
            # 探活；没跑就拉起并等就绪。body {"launch": false} 只探活不拉。
            data = self._read_json()
            client = ComfyClient(self.app.config)
            health = client.ensure_running(launch=bool(data.get("launch", True)))
            self._json({"comfy": health}, status=200 if health.get("available") else 503)
            return
        if route == ["poses", "generate"] and method == "POST":
            data = self._read_json()
            settings = self.app.config.load_settings()
            model = str(settings.get("comfy_ckpt") or "")
            result = self.app.poses.generate(
                pose_id=str(data.get("poseId") or ""),
                prompt=str(data.get("prompt") or ""),
                negative=str(data.get("negative") or ""),
                seed=int(data.get("seed") or 0),
                steps=int(data.get("steps") or 28),
                cfg=float(data.get("cfg") or 6.5),
                strength=float(data.get("strength") or 1.0),
                title=str(data.get("title") or "姿势出图"),
                ckpt=str(data.get("ckpt") or ""),
            )
            self._record_image_cost(len(result.get("images") or []), model=model, label="pose-image")
            self._json(result, status=201)
            return
        if (
            len(route) == 2
            and route[0] == "poses"
            and route[1] not in {"status", "models", "generate", "generate2stage", "score"}
        ):
            pose_id = route[1]
            if method == "GET":
                record = self.app.poses.get(pose_id)
                if not record:
                    raise KeyError("姿势不存在")
                self._json({"pose": record})
                return
            if method == "DELETE":
                self.app.poses.delete(pose_id)
                self._json({"ok": True})
                return

        if route == ["poses", "models"] and method == "GET":
            self._json(self.app.poses.models())
            return
        if route == ["poses", "generate2stage"] and method == "POST":
            self._json(self._pose_two_stage(self._read_json()), status=201)
            return
        if route == ["poses", "score"] and method == "POST":
            data = self._read_json()
            image_ids = [str(item) for item in (data.get("imageIds") or []) if str(item).strip()]
            pose_id = str(data.get("poseId") or "")
            if not image_ids:
                raise ValueError("缺少 imageIds")
            self._json({"ranking": self.app.poses.rank(image_ids, pose_id)})
            return

        if route == ["characters"]:
            if method == "GET":
                self._list_characters(query)
                return
            if method == "POST":
                data = self._read_json()
                character = self.app.library.create_character(data)
                lora = self.app.loras.public_record(
                    str(character.get("loraId") or ""), float(character.get("loraStrength") or 0.8)
                )
                character["lora"] = lora
                self._json({"character": character}, status=201)
                return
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
            return
        if (
            len(route) == 3
            and route[0] == "images"
            and route[2] == "vary"
            and method == "POST"
        ):
            # 「照这张再来」：拿这一张当参考图，再出一组同风格变体。
            data = self._read_json()
            image = self.app.library.get_image(route[1])
            if not image:
                raise KeyError("影像不存在")
            settings = self.app.config.load_settings()
            prompt = str(data.get("prompt") or "").strip() or self._vary_prompt(image)
            if not prompt:
                raise ValueError("找不到这张图对应的提示词，请手动补一句再生成")
            count = max(1, min(4, int(data.get("count") or 1)))
            model = str(data.get("model") or settings["image_model"]).strip()
            size = str(data.get("size") or "").strip()
            if not size and image.width and image.height:
                size = f"{image.width}x{image.height}"
            if not size:
                size = str(settings.get("default_image_size") or "2048x1152")
            images: list[dict[str, Any]] = []
            for _ in range(count):
                result = ImageGenerationService(self.app.library, self.app.config).generate(
                    prompt=prompt,
                    prompt_id=None,
                    model=model,
                    size=size,
                    watermark=False,
                    character_id=None,
                    reference_image_ids=[image.id],
                    title_suffix=f"变体·{str(image.title or image.id)[:16]}",
                    extra_tags=["变体", "照这张再来"],
                    style_key=str(getattr(image, "style_key", "") or ""),
                )
                images.extend(result.get("images") or [])
            self._record_image_cost(len(images), model=model, label="image-vary")
            try:
                # 「再来一张」本身就是一次正向信号：这类画面以后多出。
                scope = str(data.get("scope") or "").strip()
                self.app.taste.scoped(scope).record_feedback(
                    "like", style_key=str(getattr(image, "style_key", "") or "")
                )
            except Exception:
                pass
            self._json({"images": images, "prompt": prompt, "count": len(images)})
            return
        if (
            len(route) == 3
            and route[0] == "images"
            and route[2] == "regenerate"
            and method == "POST"
        ):
            # 「同种子重画」：只改提示词，采样参数沿用原图。本地通道才做得动。
            data = self._read_json()
            image = self.app.library.get_image(route[1])
            if not image:
                raise KeyError("影像不存在")
            prompt = str(data.get("prompt") or "").strip() or self._vary_prompt(image)
            if not prompt:
                raise ValueError("重画需要一句新的提示词")
            overrides = {
                key: data[key]
                for key in ("seed", "steps", "cfg", "control_strength",
                            "lora_name", "lora_weight", "negative")
                if data.get(key) not in (None, "")
            }
            service = ImageGenerationService(self.app.library, self.app.config)
            if not service.controls_from_image(image) and not overrides:
                raise ValueError(
                    "这张图是云端出的，没有记种子，没法按原样重画。"
                    "用「照这张再来」走参考图路线，或者先把出图通道切到本地 ComfyUI。"
                )
            result = service.regenerate_from(
                image.id,
                prompt=prompt,
                controls=overrides,
                model=str(data.get("model") or ""),
                size=str(data.get("size") or ""),
            )
            if result.get("provider") != "comfyui":
                self._record_image_cost(
                    int(result.get("count") or 0),
                    model=str(data.get("model") or ""),
                    label="image-regenerate",
                )
            self._json(result, status=201)
            return
        if route == ["images", "best"] and method == "POST":
            # 本地免费抽卡：渲 N 条 → 打分 → 取最好。云端默认只渲 1 条（省钱闸）。
            data = self._read_json()
            prompt = str(data.get("prompt") or "").strip()
            if not prompt:
                raise ValueError("提示词不能为空")
            settings = self.app.config.load_settings()
            pose_id = str(data.get("poseId") or "").strip()
            pose_record = self.app.poses.get(pose_id) if pose_id else None
            if pose_id and not pose_record:
                raise KeyError("姿势不存在")

            controls: dict[str, Any] = {}
            if pose_record:
                controls["control_pose"] = pose_record["pose"]
                controls["control_strength"] = float(data.get("strength") or 1.0)
            if data.get("steps"):
                controls["steps"] = int(data["steps"])
            if data.get("cfg"):
                controls["cfg"] = float(data["cfg"])
            if data.get("loraName"):
                controls["lora_name"] = str(data["loraName"])
                controls["lora_weight"] = float(data.get("loraWeight") or 1.0)

            score_fn = None
            if pose_record:

                def score_fn(image_id: str, _pose: str = pose_id) -> float:
                    payload = self.app.poses.score(image_id, _pose) or {}
                    return float(payload.get("score") or 0.0)

            character_id = data.get("characterId")
            refs = [
                str(value) for value in (data.get("referenceImageIds") or []) if str(value).strip()
            ][:4]
            result = ImageGenerationService(self.app.library, self.app.config).generate_best(
                rounds=int(data.get("rounds") or 8),
                threshold=float(data.get("threshold") or 0.85),
                seed=int(data["seed"]) if data.get("seed") else None,
                score_fn=score_fn,
                max_seconds=float(data["maxSeconds"]) if data.get("maxSeconds") else None,
                controls=controls,
                allow_paid_rounds=bool(data.get("allowPaidRounds")),
                prompt=prompt,
                prompt_id=None,
                model=str(data.get("model") or settings["image_model"]),
                size=str(data.get("size") or "768x1344"),
                watermark=False,
                character_id=str(character_id).strip() if character_id else None,
                reference_image_ids=refs,
                title_suffix="抽卡",
                extra_tags=["抽卡"],
                style_key=str(data.get("styleKey") or ""),
            )
            if result.get("provider") != "comfyui":
                self._record_image_cost(
                    int(result.get("rounds") or 0) or 1,
                    model=str(data.get("model") or ""),
                    label="image-best",
                )
            self._json(result, status=201)
            return
        if route == ["taste"] and method == "GET":
            scope = self._query(query, "scope")
            self._json({"taste": self.app.taste.scoped(scope).summary()})
            return
        if route == ["taste"] and method == "POST":
            # 人工参与是「点一下 / 改一句」，不是审批；清空也只是把这一档的偏好归零。
            data = self._read_json()
            store = self.app.taste.scoped(str(data.get("scope") or ""))
            if parse_bool(data.get("clear")):
                store.clear()
            self._json({"taste": store.summary()})
            return
        if route == ["calibration"] and method == "GET":
            from .calibration import summary as calibration_summary

            self._json({"calibration": calibration_summary(self.app.config)})
            return
        if route == ["calibration"] and method == "POST":
            from .calibration import fit as calibration_fit

            self._json({"calibration": calibration_fit(self.app.config)})
            return
        if route == ["director-styles"] and method == "GET":
            library = director_style_layer.library_for(self.app.config)
            self._json({"styles": library.options(), "errors": library.errors})
            return
        if route == ["style-bible"] and method == "GET":
            self._json({"bible": self._style_bible_summary(self._query(query, "projectId"))})
            return
        if route == ["style-bible"] and method == "PUT":
            data = self._read_json()
            project_id = str(data.get("projectId") or "").strip()
            payload = {key: value for key, value in data.items() if key not in {"projectId"}}
            saved = self.app.style_bible.save(payload, project_id)
            self._json({"bible": self._style_bible_summary(project_id), "saved": saved})
            return
        if route == ["style-bible", "upload-lut"] and method == "POST":
            data = self._read_json()
            project_id = str(data.get("projectId") or "").strip()
            result = self.app.style_bible.upload_lut(
                str(data.get("filename") or "style.cube"),
                data=str(data.get("dataUrl") or data.get("data") or ""),
                raw=str(data.get("raw") or ""),
                project_id=project_id,
            )
            result["bible"] = self._style_bible_summary(project_id)
            self._json(result, status=201)
            return

        if route == ["packs"] and method == "GET":
            self._json(self.app.packs.summary())
            return
        if len(route) == 2 and route[0] == "packs" and method == "GET":
            detail = self.app.packs.detail(route[1])
            if not detail:
                raise KeyError("人物素材包不存在")
            self._json({"pack": detail})
            return
        if len(route) == 3 and route[0] == "packs" and route[2] == "items" and method == "GET":
            data = self.app.packs.items(
                route[1],
                group=self._query(query, "group"),
                cat=self._query(query, "cat"),
                q=self._query(query, "q"),
                offset=int(self._query(query, "offset") or 0),
                limit=int(self._query(query, "limit") or 60),
            )
            if data is None:
                raise KeyError("人物素材包不存在")
            self._json(data)
            return

        if route == ["registry", "stats"] and method == "GET":
            self._json(self.app.registry.stats())
            return
        if route == ["registry", "assets"] and method == "GET":
            self._json(
                self.app.registry.list_assets(
                    type=self._query(query, "type"),
                    q=self._query(query, "q"),
                    license=self._query(query, "license"),
                    status=self._query(query, "status"),
                    limit=int(self._query(query, "limit") or 50),
                    offset=int(self._query(query, "offset") or 0),
                )
            )
            return
        if len(route) == 3 and route[:2] == ["registry", "assets"] and method == "GET":
            asset = self.app.registry.detail(route[2])
            if not asset:
                raise KeyError("资产不存在")
            self._json({"asset": asset})
            return
        if route == ["registry", "import"] and method == "POST":
            self._json(self.app.registry.import_vault(), status=201)
            return
        if route == ["registry", "export"] and method == "GET":
            manifest = self.app.registry.export_manifest()
            self._json({"path": manifest.get("path"), "stats": manifest.get("stats")})
            return

        if route == ["lab", "parameters"] and method == "GET":
            self._json(
                {
                    "groups": PARAMETER_GROUPS,
                    "defaults": DEFAULTS,
                    "presets": PRESETS,
                    "img2imgStyles": img2img_style_options(),
                }
            )
            return
        if route == ["lab", "preview"] and method == "POST":
            self._lab_preview()
            return
        if route == ["lab", "generate"] and method == "POST":
            self._lab_generate()
            return

        if len(route) == 3 and route[0] == "characters" and route[2] == "bible" and method == "GET":
            character = self.app.library.get_character(route[1])
            if not character:
                raise KeyError("人物卡不存在")
            self._json({"bible": self.app.bibles.summary(character)})
            return
        if (
            len(route) == 4
            and route[0] == "characters"
            and route[2] == "bible"
            and route[3] == "generate"
            and method == "POST"
        ):
            self._bible_generate(route[1])
            return
        if (
            len(route) == 4
            and route[0] == "characters"
            and route[2] == "bible"
            and route[3] == "canonical"
            and method == "POST"
        ):
            self._bible_canonical(route[1])
            return
        if (
            len(route) == 4
            and route[0] == "characters"
            and route[2] == "bible"
            and route[3] == "export"
            and method == "POST"
        ):
            self._bible_export(route[1])
            return
        if (
            len(route) == 4
            and route[0] == "characters"
            and route[2] == "looks"
            and route[3] == "design"
            and method == "POST"
        ):
            self._character_look_design(route[1])
            return
        if len(route) == 3 and route[0] == "characters" and route[2] == "looks" and method == "POST":
            self._generate_character_look(route[1])
            return
        if (
            len(route) == 3
            and route[0] == "characters"
            and route[2] == "clean-style-words"
            and method == "POST"
        ):
            self._clean_character_style_words(route[1])
            return
        if len(route) == 2 and route[0] == "characters":
            character_id = route[1]
            if method == "GET":
                character = self.app.library.get_character(character_id)
                if not character:
                    raise KeyError("人物卡不存在")
                detail = self.app.library.character_detail(character)
                detail["lora"] = self.app.loras.resolve(character)
                self._json({"character": detail})
                return
            if method == "PUT":
                data = self._read_json()
                character = self.app.library.update_character(character_id, data)
                character["lora"] = self.app.loras.public_record(
                    str(character.get("loraId") or ""), float(character.get("loraStrength") or 0.8)
                )
                self._json({"character": character})
                return
            if method == "DELETE":
                self.app.library.delete_character(character_id)
                self._json({"ok": True})
                return

        if (
            len(route) == 3
            and route[0] == "images"
            and route[2] == "describe-look"
            and method == "POST"
        ):
            image = self.app.library.get_image(route[1])
            if not image:
                raise KeyError("影像不存在")
            path = self.app.config.images_dir / image.file
            from .vision import VisualAuditor

            auditor = VisualAuditor(self.app.config)
            if not auditor.available():
                raise ValueError("没有配置 DeepSeek Key，无法解析参考图；先到设置里填 Key。")
            try:
                look = auditor.describe_look(path)
            except Exception as exc:  # noqa: BLE001 - 交给 HTTP 层转成可读错误
                raise ValueError(str(exc)) from exc
            self._json({"imageId": image.id, "look": look})
            return

        if route == ["images"]:
            if method == "GET":
                self._list_images(query)
                return
        if method == "POST" and route == ["images", "upload"]:
            self._upload_image()
            return
        if len(route) == 2 and route[0] == "images":
            image_id = route[1]
            if method == "GET":
                image = self.app.library.get_image(image_id)
                if not image:
                    raise KeyError("影像不存在")
                self._json({"image": self.app.library.image_detail(image)})
                return
            if method in {"PUT", "PATCH"}:
                data = self._read_json()
                image = self.app.library.update_image(image_id, data)
                self._json({"image": image})
                return
            if method == "DELETE":
                self.app.library.delete_image(image_id)
                self._json({"ok": True})
                return

        if route == ["videos"] and method == "GET":
            images, prompts, videos = self.app.library.image_snapshot()
            items = [video.to_summary() for video in sorted(videos.values(), key=lambda v: v.seq)]
            for episode in self.app.episodes.list_episodes():
                if not episode.get("finalVideoUrl"):
                    continue
                items.append(
                    {
                        "id": f"episode-{episode.get('id')}",
                        "seq": 0,
                        "title": f"{episode.get('title') or episode.get('id')} · 成片",
                        "duration": int(episode.get("finalDuration") or 0),
                        "resolution": "720p",
                        "mode": "episode",
                        "created": episode.get("updated") or "",
                        "videoUrl": episode["finalVideoUrl"],
                    }
                )
            self._json({"videos": items})
            return
        if route == ["tasks"] and method == "GET":
            self._json({"tasks": [self.app.video_tasks.public(task) for task in self.app.library.list_tasks(20)]})
            return
        if len(route) == 3 and route[:2] == ["video", "tasks"] and method == "GET":
            self._json({"task": self.app.video_tasks.refresh(route[2])})
            return

        if method == "POST" and route == ["generate", "image"]:
            self._generate_image()
            return
        if method == "POST" and route == ["generate", "video"]:
            self._generate_video()
            return
        if method == "POST" and route == ["generate", "character-video"]:
            self._generate_character_video()
            return

        if method == "GET" and route == ["rag"]:
            q = self._query(query, "q").strip()
            limit = self._int_query(query, "limit", 5, 1, 12)
            if not q:
                raise ValueError("缺少检索词 q")
            self._json(self.app.search.rag_context(q, limit=limit))
            return

        if method == "POST" and route == ["taxonomy", "dimensions"]:
            data = self._read_json()
            taxonomy = self.app.library.add_dimension(str(data.get("name") or ""), str(data.get("hint") or ""))
            self._json({"taxonomy": taxonomy})
            return
        if method == "POST" and route == ["taxonomy", "values"]:
            data = self._read_json()
            taxonomy = self.app.library.add_taxonomy_value(
                str(data.get("dimension") or ""),
                str(data.get("name") or ""),
                data.get("aliases") or [],
            )
            self._json({"taxonomy": taxonomy})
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
            "videoProvider": "video_provider",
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




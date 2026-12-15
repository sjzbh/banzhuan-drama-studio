"""Volcengine Ark providers: Seedream images and Seedance video tasks.

The browser never receives the API key.  Every upstream request is made here,
and every generated asset is copied into the local vault before it is shown.
"""

from __future__ import annotations

import base64
import http.client
import json
import logging
import mimetypes
import random
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from .comfy import ComfyClient
from .config import Config
from .errors import (
    AuthError,
    ContentBlocked,
    ProviderError,
    ProviderTimeout,
    QuotaExhausted,
    UpstreamUnavailable,
    classify_provider_error,
)
from .reroll import run_gate
from .store import Library
from .utils import clip_text, now_iso, split_list

LOGGER = logging.getLogger("darkroom.providers")

_OPENERS: dict[str, urllib.request.OpenerDirector] = {}
_OPENERS_LOCK = threading.Lock()


def _opener_for(proxy: str) -> urllib.request.OpenerDirector:
    """HTTP 会话：默认直连，不继承 Windows 的 IE / 系统代理。

    方舟和 DeepSeek 都是国内接口。Windows 上 Python 的 urllib 会读注册表里
    的 Internet 选项代理（常见是 Clash / V2Ray 的 127.0.0.1:7890）。那个代理
    没开的时候，所有请求都会在连接阶段被本机拒绝（WinError 10061），报出来
    就像"方舟连不上"。所以这里显式传 ProxyHandler({}) = 不走任何代理。
    确实要经代理时，在设置里填 network_proxy（如 http://127.0.0.1:7890）。
    """
    key = (proxy or "").strip()
    with _OPENERS_LOCK:
        opener = _OPENERS.get(key)
        if opener is None:
            if key:
                handler = urllib.request.ProxyHandler({"http": key, "https": key})
            else:
                handler = urllib.request.ProxyHandler({})
            opener = urllib.request.build_opener(handler)
            _OPENERS[key] = opener
        return opener


def _urlopen(
    request: urllib.request.Request,
    timeout: float,
    settings: dict[str, Any] | None = None,
):
    proxy = str((settings or {}).get("network_proxy") or "").strip()
    return _opener_for(proxy).open(request, timeout=timeout)


# ProviderError 现在住在 errors.py（comfy.py 也要用它），这里只做再导出，
# 所以 `from .providers import ProviderError` 的老写法继续有效。
__all__ = ["ArkClient", "DeepSeekClient", "ImageGenerationService",
           "ProviderError", "AuthError", "QuotaExhausted", "ContentBlocked",
           "ProviderTimeout", "UpstreamUnavailable", "VideoTaskService",
           "build_image_provider", "build_text_provider", "provider_kind"]


def _retry_policy(settings: dict[str, Any] | None) -> tuple[int, float]:
    """Read retry policy from settings. Tests can set base delay to 0."""
    settings = settings or {}
    try:
        attempts = int(settings.get("retry_max_attempts", 3))
    except (TypeError, ValueError):
        attempts = 3
    try:
        base_delay = float(settings.get("retry_base_delay", 0.8))
    except (TypeError, ValueError):
        base_delay = 0.8
    return max(1, min(6, attempts)), max(0.0, min(10.0, base_delay))


def with_backoff(
    fn,
    *,
    settings: dict[str, Any] | None = None,
    attempts: int | None = None,
):
    """Call ``fn``; retry retryable ProviderError with jittered exponential backoff.

    Only errors explicitly marked retryable (timeout / upstream unavailable)
    are retried. Quota, content block and auth errors fail fast so the caller
    can switch channel or tell the user to fix something.
    """
    policy_attempts, base_delay = _retry_policy(settings)
    total = max(1, min(6, int(attempts or policy_attempts)))
    last: ProviderError | None = None
    for index in range(total):
        try:
            return fn()
        except ProviderError as exc:
            last = exc
            if not exc.retryable or index + 1 >= total:
                raise
            delay = min(30.0, base_delay * (2 ** index))
            delay *= random.uniform(0.5, 1.5)
            LOGGER.warning(
                "上游可重试错误（%s），%.1fs 后第 %d/%d 次重试",
                exc.code,
                delay,
                index + 2,
                total,
            )
            if delay > 0:
                time.sleep(delay)
    assert last is not None
    raise last


def provider_kind(config: Config, slot: str = "image") -> str:
    """读设置里的通道选择；认不出的值一律退回云端的 ark。"""
    settings = config.load_settings()
    key = "video_provider" if slot == "video" else "image_provider"
    value = str(settings.get(key) or "ark").strip().lower()
    return value if value in {"ark", "comfy"} else "ark"


def _should_failover(exc: ProviderError) -> bool:
    """A backup channel is useful for transport/quota/auth/content failures.

    A malformed request (400) will fail on every provider, so keep it local.
    """
    return exc.code != "invalid_request"


class ImageProviderRouter:
    """Primary/backup image channel with automatic failover."""

    def __init__(self, primary: Any, backup: Any) -> None:
        self.primary = primary
        self.backup = backup
        self.name = str(getattr(primary, "name", "seedream") or "seedream")
        self.last_provider = self.name

    def generate_image(self, prompt: str, **kwargs: Any) -> list[dict[str, Any]]:
        try:
            result = self.primary.generate_image(prompt, **kwargs)
            self.last_provider = str(getattr(self.primary, "name", self.name))
            return result
        except ProviderError as exc:
            if not _should_failover(exc):
                raise
            LOGGER.warning(
                "生图主通道 %s 失败（%s），自动切换备通道：%s",
                self.name,
                exc.code,
                exc.message,
            )
            result = self.backup.generate_image(prompt, **kwargs)
            self.last_provider = str(getattr(self.backup, "name", "backup"))
            return result


class TextProviderRouter:
    """Primary/backup text channel with automatic failover."""

    name = "text-router"

    def __init__(self, routes: list[tuple[str, Any, str]]) -> None:
        self.routes = routes
        self.last_provider = routes[0][0] if routes else ""

    def chat_json(
        self,
        messages: list[dict[str, str]],
        *,
        model: str = "",
        temperature: float = 0.3,
        max_tokens: int = 5000,
    ) -> dict[str, Any]:
        last_error: ProviderError | None = None
        for index, (provider, client, default_model) in enumerate(self.routes):
            selected_model = model if (index == 0 and model) else default_model
            try:
                result = client.chat_json(
                    messages,
                    model=selected_model,
                    temperature=temperature,
                    max_tokens=max_tokens,
                )
                self.last_provider = provider
                return result
            except ProviderError as exc:
                last_error = exc
                is_last = index == len(self.routes) - 1
                if is_last or not _should_failover(exc):
                    raise
                LOGGER.warning(
                    "文本主通道 %s 失败（%s），自动切换备通道 %s：%s",
                    provider,
                    exc.code,
                    self.routes[index + 1][0],
                    exc.message,
                )
        assert last_error is not None
        raise last_error


def _text_route(config: Config, settings: dict[str, Any], provider: str) -> tuple[Any, str]:
    if provider == "ark":
        return ArkClient(config), str(settings.get("text_model") or "")
    return DeepSeekClient(config), str(settings.get("deepseek_model") or "")


def build_text_provider(
    config: Config, settings: dict[str, Any] | None = None
) -> tuple[Any, str, str]:
    """Return (client, model, provider-label) and enable configured failover."""
    settings = settings if isinstance(settings, dict) else config.load_settings()
    primary = str(settings.get("text_provider") or "deepseek").strip().lower()
    primary = "ark" if primary == "ark" else "deepseek"
    backup = str(settings.get("text_fallback_provider") or "").strip().lower()
    backup = backup if backup in {"ark", "deepseek"} and backup != primary else ""
    primary_client, primary_model = _text_route(config, settings, primary)
    if not backup:
        return primary_client, primary_model, primary
    backup_client, backup_model = _text_route(config, settings, backup)
    router = TextProviderRouter(
        [
            (primary, primary_client, primary_model),
            (backup, backup_client, backup_model),
        ]
    )
    return router, primary_model, primary


def build_image_provider(config: Config) -> Any:
    """按设置返回出图通道。默认 ark，所以不配就是不改变现有行为。"""
    settings = config.load_settings()
    primary = provider_kind(config, "image")
    primary_client: Any = ComfyClient(config) if primary == "comfy" else ArkClient(config)
    backup = str(settings.get("image_fallback_provider") or "").strip().lower()
    if backup not in {"ark", "comfy"} or backup == primary:
        return primary_client
    backup_client: Any = ComfyClient(config) if backup == "comfy" else ArkClient(config)
    return ImageProviderRouter(primary_client, backup_client)


class ArkClient:
    name = "seedream"

    def __init__(self, config: Config, timeout: int | None = None) -> None:
        self.config = config
        self.settings = config.load_settings()
        self.api_key, self.key_source = config.api_key()
        self.plan_key, self.plan_key_source = config.agent_plan_api_key()
        self.base_url = str(self.settings["base_url"]).rstrip("/")
        self.plan_base_url = str(self.settings["plan_base_url"]).rstrip("/")
        self.prefer_plan = bool(self.settings.get("prefer_plan", True))
        self.plan_image_model = str(self.settings.get("plan_image_model") or "").strip()
        self.plan_video_model = str(self.settings.get("plan_video_model") or "").strip()
        self.timeout = int(timeout or self.settings.get("request_timeout", 300))

    def _require_key(self) -> None:
        if not self.api_key:
            raise ProviderError("尚未配置方舟普通 API Key，请先在设置中填写。", status=400)

    def _url(self, path: str, *, base_url: str | None = None) -> str:
        base = (base_url or self.base_url).rstrip("/")
        return f"{base}{path if path.startswith('/') else '/' + path}"

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        timeout: int | None = None,
        auth: bool = True,
        base_url: str | None = None,
        api_key: str | None = None,
        channel: str = "ark",
    ) -> dict[str, Any]:
        headers = {
            "Accept": "application/json",
            "User-Agent": "BanzhuanStudio/0.1 (+local)",
        }
        data = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if auth:
            key = (api_key if api_key is not None else self.api_key).strip()
            if not key:
                label = "Agent Plan" if channel == "plan" else "方舟"
                raise ProviderError(f"尚未配置{label} API Key，请先在设置中填写。", status=400)
            headers["Authorization"] = f"Bearer {key}"
        request = urllib.request.Request(self._url(path, base_url=base_url), data=data, headers=headers, method=method)
        try:
            with _urlopen(request, timeout or self.timeout, self.settings) as response:
                body = response.read()
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            message, code = _upstream_error(raw)
            human = _human_http_error(exc.code, message)
            fallback = channel == "plan" and _plan_fallback_error(exc.code, message, code)
            upstream_detail = f"HTTP {exc.code}{(' · ' + code) if code else ''}"
            raise classify_provider_error(
                exc.code,
                human,
                detail=f"{upstream_detail} {message}".strip(),
                fallback=fallback,
                upstream_code=code,
            ) from exc
        except urllib.error.URLError as exc:
            reason = str(getattr(exc, "reason", exc))
            proxy_note = ""
            if "10061" in reason or "refused" in reason.lower():
                proxy_note = "（本机代理或端口拒绝连接；方舟是直连接口，可在设置里把网络代理留空）"
            raise classify_provider_error(
                504 if "timed out" in reason.lower() else 503,
                f"无法连接火山方舟接口，请检查网络或接口地址。{proxy_note}",
                detail=reason[:500],
            ) from exc
        except TimeoutError as exc:
            raise ProviderTimeout("上游请求超时，已自动重试。", status=504, detail=str(exc)) from exc
        try:
            parsed = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProviderError("上游返回了无法解析的响应。", status=502, detail=body[:300].decode("utf-8", "replace")) from exc
        if not isinstance(parsed, dict):
            raise ProviderError("上游响应格式异常。", status=502)
        if "error" in parsed and parsed.get("error"):
            error = parsed["error"]
            message = error.get("message") if isinstance(error, dict) else str(error)
            raise ProviderError(message or "上游接口返回错误。", status=502, detail=json.dumps(parsed, ensure_ascii=False)[:500])
        return parsed

    def _media_channels(self) -> list[tuple[str, str, str]]:
        """Ordered image/video channels: Agent Plan first, Ark fallback."""
        channels: list[tuple[str, str, str]] = []
        if self.plan_key and (self.prefer_plan or not self.api_key):
            channels.append(("plan", self.plan_base_url, self.plan_key))
        if self.api_key:
            channels.append(("ark", self.base_url, self.api_key))
        return channels

    def _request_media(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        timeout: int | None = None,
        plan_model: str = "",
    ) -> tuple[dict[str, Any], str]:
        channels = self._media_channels()
        if not channels:
            raise ProviderError(
                "尚未配置 Agent Plan Key 或方舟普通 API Key，请先在设置中填写图像/视频 Key。",
                status=400,
            )
        last_error: ProviderError | None = None
        for channel, base_url, key in channels:
            body = payload
            if channel == "plan" and plan_model and isinstance(payload, dict):
                body = dict(payload)
                body["model"] = plan_model
            try:
                response = with_backoff(
                    lambda: self._request(
                        method,
                        path,
                        body,
                        timeout=timeout,
                        base_url=base_url,
                        api_key=key,
                        channel=channel,
                    ),
                    settings=self.settings,
                )
                return response, channel
            except ProviderError as exc:
                if channel == "plan" and (exc.fallback or exc.retryable):
                    LOGGER.warning(
                        "Agent Plan 请求失败，自动回退普通方舟 Key：%s",
                        exc.message,
                    )
                    last_error = exc
                    continue
                raise
        if last_error is not None:
            raise last_error
        raise ProviderError("图像/视频 Key 未配置。", status=400)

    def download(self, url: str, *, max_bytes: int = 80 * 1024 * 1024, timeout: int = 180) -> bytes:
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in {"http", "https"}:
            raise ProviderError("上游返回了不支持的资源地址。", status=502)
        request = urllib.request.Request(
            url,
            headers={"User-Agent": "BanzhuanStudio/0.1 (+local)", "Accept": "*/*"},
            method="GET",
        )
        try:
            with _urlopen(request, timeout, self.settings) as response:
                declared = response.headers.get("Content-Length")
                if declared and int(declared) > max_bytes:
                    raise ProviderError("生成文件超出本地保存上限。", status=502)
                data = response.read(max_bytes + 1)
                if len(data) > max_bytes:
                    raise ProviderError("生成文件超出本地保存上限。", status=502)
                return data
        except urllib.error.HTTPError as exc:
            raise ProviderError(
                "生成结果下载失败。",
                status=502,
                detail=f"HTTP {exc.code}",
            ) from exc
        except urllib.error.URLError as exc:
            raise ProviderError("生成结果下载失败。", status=502, detail=str(exc.reason)[:300]) from exc

    # ------------------------------------------------------------------
    # Chat (storyboard analysis)
    # ------------------------------------------------------------------
    def chat_json(
        self,
        messages: list[dict[str, str]],
        *,
        model: str,
        temperature: float = 0.3,
        max_tokens: int = 5000,
    ) -> dict[str, Any]:
        self._require_key()
        payload = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": int(max_tokens),
        }
        response = self._request("POST", "/chat/completions", payload, timeout=max(120, self.timeout))
        choices = response.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ProviderError("文本模型没有返回结果。", status=502, detail=json.dumps(response, ensure_ascii=False)[:400])
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list):
            content = "".join(
                str(part.get("text", "")) if isinstance(part, dict) else str(part)
                for part in content
            )
        if not isinstance(content, str) or not content.strip():
            raise ProviderError("文本模型返回了空内容。", status=502)
        try:
            return _parse_json_object(content)
        except ValueError as exc:
            raise ProviderError(
                "文本模型没有返回有效 JSON，请重试或更换文本模型。",
                status=502,
                detail=str(exc)[:300],
            ) from exc

    # ------------------------------------------------------------------
    # Seedream
    # ------------------------------------------------------------------
    def generate_image(
        self,
        prompt: str,
        *,
        model: str,
        size: str,
        watermark: bool = False,
        reference_image_paths: list[Path] | None = None,
        **control: Any,
    ) -> list[dict[str, Any]]:
        """云端出图。``control`` 是本地通道才认的可控参数（seed/姿势/LoRA），
        方舟这边没有对应能力，收到就忽略——不静默当成另一回事，只记一条日志。
        """
        if control:
            logging.getLogger("darkroom").debug(
                "Ark 出图忽略本地可控参数：%s", ",".join(sorted(control))
            )
        prompt = str(prompt or "").strip()
        if not prompt:
            raise ProviderError("提示词不能为空。", status=400)
        if len(prompt) > 6000:
            raise ProviderError("提示词过长，请控制在 6000 字以内。", status=400)
        size = str(size or "2048x2048").strip()
        payload = {
            "model": model or self.settings["image_model"],
            "prompt": prompt,
            "size": size,
            "response_format": "url",
            "watermark": bool(watermark),
        }
        references = [path for path in (reference_image_paths or []) if path.exists()]
        if references:
            payload["image"] = [self._image_data_url(path) for path in references[:10]]
        response, channel = self._request_media(
            "POST",
            "/images/generations",
            payload,
            plan_model=self.plan_image_model,
        )
        items = response.get("data")
        if not isinstance(items, list) or not items:
            raise ProviderError("Seedream 没有返回图片。", status=502, detail=json.dumps(response, ensure_ascii=False)[:400])
        results: list[dict[str, Any]] = []
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            raw = b""
            if item.get("b64_json"):
                try:
                    raw = base64.b64decode(str(item["b64_json"]))
                except Exception as exc:
                    raise ProviderError("图片数据解码失败。", status=502) from exc
            elif item.get("url"):
                raw = self.download(str(item["url"]), max_bytes=80 * 1024 * 1024)
            if not raw:
                continue
            meta = {
                "provider": "volcengine-ark",
                "channel": channel,
                "requestedModel": model,
                "returnedModel": response.get("model") or model,
                "size": item.get("size") or size,
                "created": response.get("created"),
                "usage": response.get("usage") if isinstance(response.get("usage"), dict) else {},
                "index": index,
            }
            results.append({"bytes": raw, "meta": meta})
        if not results:
            raise ProviderError("Seedream 返回结果中没有可保存的图片。", status=502)
        return results

    # ------------------------------------------------------------------
    # Seedance
    # ------------------------------------------------------------------
    def _image_data_url(self, path: Path) -> str:
        mime = mimetypes.guess_type(path.name)[0] or "image/jpeg"
        if mime not in {"image/jpeg", "image/png", "image/webp"}:
            mime = "image/jpeg"
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        return f"data:{mime};base64,{encoded}"

    def create_video_task(
        self,
        prompt: str,
        *,
        model: str,
        image_path: Path | None = None,
        last_frame_path: Path | None = None,
        reference_image_paths: list[Path] | None = None,
        duration: int = 5,
        resolution: str = "720p",
        ratio: str = "adaptive",
        generate_audio: bool = False,
        watermark: bool = False,
    ) -> dict[str, Any]:
        prompt = str(prompt or "").strip()
        if not prompt:
            raise ProviderError("视频提示词不能为空。", status=400)
        references = [path for path in (reference_image_paths or []) if path.exists()]
        content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
        if image_path is not None:
            if not image_path.exists():
                raise ProviderError("首帧图片不存在。", status=400)
            content.append(
                {
                    "type": "image_url",
                    "image_url": {"url": self._image_data_url(image_path)},
                    "role": "first_frame",
                }
            )
        if last_frame_path is not None:
            if image_path is None:
                raise ProviderError("给尾帧时必须同时给首帧。", status=400)
            if last_frame_path.exists():
                content.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": self._image_data_url(last_frame_path)},
                        "role": "last_frame",
                    }
                )
        # Seedance 2.5：首帧/尾帧 与 参考图 不能在同一请求里混用
        # （first/last frame content cannot be mixed with reference media content）。
        # 首帧本身就是拿参考图生成的，身份已锁在图上；这里强制只发帧。
        if image_path is not None or last_frame_path is not None:
            references = []
        # Reference images describe identity/wardrobe and do not lock the opening frame.
        for path in references[:8]:
            content.append(
                {
                    "type": "image_url",
                    "image_url": {"url": self._image_data_url(path)},
                    "role": "reference_image",
                }
            )
        if len(content) == 1:
            raise ProviderError("至少需要一张首帧图或角色参考图。", status=400)
        payload = {
            "model": model or self.settings["video_model"],
            "content": content,
            "ratio": ratio,
            "duration": int(duration),
            "resolution": resolution,
            "generate_audio": bool(generate_audio),
            "watermark": bool(watermark),
        }
        if image_path is not None or last_frame_path is not None:
            # 有首帧/尾帧时，输出比例由图片决定；传具体比例会被上游拒绝
            # （The parameter ratio specified in the request is not valid）……
            payload["ratio"] = "adaptive"
        response, channel = self._request_media(
            "POST",
            "/contents/generations/tasks",
            payload,
            plan_model=self.plan_video_model,
        )
        task_id = str(response.get("id") or "").strip()
        if not task_id:
            raise ProviderError("Seedance 未返回任务编号。", status=502, detail=json.dumps(response, ensure_ascii=False)[:400])
        response["_channel"] = channel
        return response

    def get_video_task(self, provider_task_id: str, *, channel: str = "ark") -> dict[str, Any]:
        encoded = urllib.parse.quote(provider_task_id, safe="")
        use_plan = channel == "plan"
        base_url = self.plan_base_url if use_plan else self.base_url
        key = self.plan_key if use_plan else self.api_key
        if not key:
            label = "Agent Plan" if use_plan else "方舟普通"
            raise ProviderError(f"视频任务使用的{label} Key 已不存在，无法轮询。", status=400)
        return self._request(
            "GET",
            f"/contents/generations/tasks/{encoded}",
            base_url=base_url,
            api_key=key,
            channel="plan" if use_plan else "ark",
        )

    def download_video(self, url: str) -> bytes:
        return self.download(url, max_bytes=400 * 1024 * 1024, timeout=300)


def _parse_json_object(content: str) -> dict[str, Any]:
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    candidates = [text]
    first = text.find("{")
    last = text.rfind("}")
    if first >= 0 and last > first:
        candidates.append(text[first : last + 1])
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            return data
    raise ValueError("无法从模型输出中解析 JSON 对象")


def _upstream_error(raw: bytes) -> tuple[str, str]:
    try:
        payload = json.loads(raw.decode("utf-8"))
    except Exception:
        return raw[:400].decode("utf-8", "replace"), ""
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            return str(error.get("message") or error.get("code") or "上游错误")[:400], str(error.get("code") or "")
        if isinstance(error, str):
            return error[:400], ""
        for key in ("message", "msg", "detail"):
            if payload.get(key):
                return str(payload[key])[:400], str(payload.get("code") or "")
    return json.dumps(payload, ensure_ascii=False)[:400], ""


def _plan_fallback_error(code: int, upstream: str, upstream_code: str = "") -> bool:
    """Only fall back when Agent Plan auth/quota/rate limits the request."""
    lower = f"{upstream} {upstream_code}".lower()
    if code in {401, 402, 403, 404, 429}:
        return True
    if code == 400 and any(
        word in lower
        for word in (
            "quota", "insufficient", "balance", "exceeded", "limit",
            "额度", "配额", "余额", "欠费", "套餐", "用尽",
            "does not support", "not support", "agent plan", "model",
            "不支持", "模型",
        )
    ):
        return True
    return False


def _human_http_error(code: int, upstream: str) -> str:
    lower = upstream.lower()
    if "does not support the agent plan feature" in lower:
        message = (
            "当前 Agent Plan 套餐不支持这个模型。图像可用 doubao-seedream-5.5；"
            "Seedance 视频只有 Large/Max 套餐支持 `doubao-seedance-2.5`，"
            "Small/Medium 请回退普通方舟 Key 或升级套餐。"
        )
    elif "not activated" in lower or "modelnotopen" in lower:
        message = "当前火山方舟账号尚未开通这个模型；请先在方舟控制台开通对应模型，再重试。"
    elif code in {401, 403}:
        message = "API Key 无效，或当前账号没有该模型的权限。"
    elif code == 429:
        message = "请求过于频繁或额度不足，请稍后重试。"
    elif code == 404:
        message = "接口地址或模型不存在，请检查设置。"
    elif code >= 500:
        message = "火山方舟服务暂时不可用，请稍后重试。"
    else:
        message = "生成请求被上游拒绝。"
    if upstream:
        message += f" {upstream}"
    return clip_text(message, 380)


class DeepSeekClient:
    """Minimal OpenAI-compatible client for the official DeepSeek API.

    Only JSON storyboard analysis uses this client; images and videos continue
    through the Volcengine Ark client above.
    """

    def __init__(self, config: Config, timeout: int | None = None) -> None:
        self.config = config
        self.settings = config.load_settings()
        self.base_url = str(self.settings["deepseek_base_url"]).rstrip("/")
        self.key, self.key_source = config.deepseek_api_key()
        try:
            configured = int(self.settings["request_timeout"])
        except (TypeError, ValueError):
            configured = 300
        self.timeout = max(60, min(900, int(timeout or configured)))

    def _require_key(self) -> None:
        if not self.key:
            raise ProviderError(
                "还没有配置 DeepSeek API Key。打开设置 → TEXT / DEEPSEEK，填入官方 API Key 后再分析。",
                status=401,
            )

    # 推理型模型偶尔会吐出解析不了的 JSON（或空 content）。这是单次采样抖动，
    # 不是配置问题：同一条请求重发一次基本就好。只对这两类错误补一次，
    # 鉴权/额度/截断/连接超时一律不重试——重试它们只会让用户多等一遍。
    RETRYABLE_OUTPUT_ERRORS = ("没有返回有效 JSON", "返回了空内容")

    # 流式调用：只要上游还在出字，socket 就不会因为「连续 N 秒没有字节」被判超时。
    # 非流式时 read() 要等整段生成完成，request_timeout 实际是「总时长上限」，长输出必被杀；
    # 改成流式后它的含义变成「两次数据之间最多等多久」（空闲上限），单次生成可以跑很久。
    STREAM_IDLE_TIMEOUT = 180

    def chat_json(
        self,
        messages: list[dict[str, str]],
        *,
        model: str,
        temperature: float = 0.3,
        max_tokens: int = 5000,
    ) -> dict[str, Any]:
        for attempt in range(2):
            try:
                return with_backoff(
                    lambda: self._chat_json_attempt(
                        messages, model=model, temperature=temperature, max_tokens=max_tokens
                    ),
                    settings=self.settings,
                )
            except ProviderError as exc:
                if attempt or not any(word in str(exc) for word in self.RETRYABLE_OUTPUT_ERRORS):
                    raise
                LOGGER.warning("DeepSeek 这次没吐合法 JSON（%s），自动重试一次", exc)
        raise AssertionError("unreachable")

    def _chat_json_attempt(
        self,
        messages: list[dict[str, str]],
        *,
        model: str,
        temperature: float = 0.3,
        max_tokens: int = 5000,
    ) -> dict[str, Any]:
        self._require_key()
        payload = {
            "model": model or self.settings["deepseek_model"],
            "messages": messages,
            "temperature": temperature,
            "max_tokens": int(max_tokens),
            "stream": True,
            # 末帧带 usage：截断判断（finish_reason=length）和成本统计都靠它
            "stream_options": {"include_usage": True},
        }
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=data,
            method="POST",
            headers={
                "Authorization": f"Bearer {self.key}",
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
                "User-Agent": "BanzhuanStudio/0.1",
            },
        )
        idle = max(60, min(int(self.timeout), self.STREAM_IDLE_TIMEOUT))
        try:
            with _urlopen(request, idle, self.settings) as response:
                content_type = (response.headers.get("Content-Type") or "").lower()
                if "text/event-stream" in content_type:
                    content, finish_reason = _consume_sse(response)
                else:
                    # 个别代理会无视 stream 直接整包返回；这种回退照旧解析。
                    content, finish_reason = _consume_completion(response.read())
        except urllib.error.HTTPError as exc:
            try:
                upstream = exc.read().decode("utf-8", "replace")
            except Exception:
                upstream = ""
            message, _ = _upstream_error(upstream.encode("utf-8") if upstream else b"")
            raise classify_provider_error(
                exc.code,
                _human_deepseek_error(exc.code, message),
                detail=upstream[:400],
            ) from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException) as exc:
            reason = str(getattr(exc, "reason", exc))
            status = 504 if "timed out" in reason.lower() or "timeout" in reason.lower() else 503
            raise classify_provider_error(status, f"连接 DeepSeek 失败：{reason}", detail=reason) from exc
        if finish_reason == "length":
            raise ProviderError("DeepSeek 输出被截断：推理或 JSON 超出了 max_tokens。请重试，或缩短章节后再分析。", status=502)
        if not content.strip():
            raise ProviderError("DeepSeek 返回了空内容。", status=502)
        try:
            return _parse_json_object(content)
        except ValueError as exc:
            raise ProviderError(
                "DeepSeek 没有返回有效 JSON，请重试或更换文本模型。",
                status=502,
                detail=str(exc)[:300],
            ) from exc


def _consume_sse(response: Any) -> tuple[str, str | None]:
    """读完一条 SSE 流，拼出正文与 finish_reason。

    只取 ``delta.content``：``delta.reasoning_content`` 是模型的思考过程，
    混进来会把 JSON 弄坏。usage（`stream_options.include_usage`）出现在
    choices 为空的末帧里，这里不需要，忽略即可。
    """
    parts: list[str] = []
    finish_reason: str | None = None
    for raw in response:
        line = (raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw)).strip()
        # 空行是 SSE 事件分隔，冒号开头是 keep-alive 注释
        if not line or line.startswith(":") or not line.startswith("data:"):
            continue
        body = line[5:].strip()
        if body == "[DONE]":
            break
        try:
            frame = json.loads(body)
        except json.JSONDecodeError:
            continue
        choices = frame.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            continue
        choice = choices[0]
        delta = choice.get("delta")
        if isinstance(delta, dict):
            piece = delta.get("content")
            if isinstance(piece, str):
                parts.append(piece)
            elif isinstance(piece, list):
                parts.extend(str(item.get("text", "")) for item in piece if isinstance(item, dict))
        if choice.get("finish_reason"):
            finish_reason = str(choice["finish_reason"])
    return "".join(parts), finish_reason


def _consume_completion(raw: bytes) -> tuple[str, str | None]:
    """非流式回退：把整包 chat/completions 响应拆成 (content, finish_reason)。"""
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProviderError("DeepSeek 返回了无法解析的响应。", status=502) from exc
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ProviderError(
            "DeepSeek 没有返回可用结果。", status=502, detail=json.dumps(data, ensure_ascii=False)[:400]
        )
    choice = choices[0]
    message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
    content = message.get("content")
    if isinstance(content, list):
        content = "".join(
            str(part.get("text", "")) if isinstance(part, dict) else str(part) for part in content
        )
    finish_reason = str(choice["finish_reason"]) if choice.get("finish_reason") else None
    return (content if isinstance(content, str) else ""), finish_reason


def _human_deepseek_error(code: int, upstream: str) -> str:
    if code in {401, 403}:
        message = "DeepSeek API Key 无效，或当前账号没有权限。"
    elif code == 402:
        message = "DeepSeek 账户余额不足，请充值后重试。"
    elif code == 429:
        message = "DeepSeek 请求过于频繁，请稍后重试。"
    elif code == 404:
        message = "DeepSeek 模型或接口不存在，请检查模型名与接口地址。"
    elif code >= 500:
        message = "DeepSeek 服务暂时不可用，请稍后重试。"
    else:
        message = "DeepSeek 拒绝了本次请求。"
    if upstream:
        message += f" {upstream}"
    return clip_text(message, 380)


class ImageGenerationService:
    def __init__(self, library: Library, config: Config) -> None:
        self.library = library
        self.config = config

    def generate(
        self,
        *,
        prompt: str,
        prompt_id: str | None,
        model: str,
        size: str,
        watermark: bool = False,
        character_id: str | None = None,
        reference_image_ids: list[str] | None = None,
        reference_image_paths: list[Path] | None = None,
        title_suffix: str = "角色图",
        extra_tags: list[str] | None = None,
        style_key: str = "",
        title_override: str = "",
        controls: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        character = self.library.get_character(character_id) if character_id else None
        if character_id and not character:
            raise KeyError("人物卡不存在")
        reference_paths: list[Path] = []
        reference_ids: list[str] = []
        for image_id in reference_image_ids or []:
            image = self.library.get_image(image_id)
            if image and image_id not in reference_ids:
                path = self.config.images_dir / image.file
                if path.exists():
                    reference_paths.append(path)
                    reference_ids.append(image_id)
        # 素材库里的外部图片（不在 vault/images 里）也可以直接当参考图。
        for extra in reference_image_paths or []:
            path = Path(extra)
            if path.exists() and path not in reference_paths:
                reference_paths.append(path)
        client = build_image_provider(self.config)
        source_name = str(getattr(client, "name", "seedream") or "seedream")
        source_label = "本地出图" if source_name == "comfyui" else "Seedream"
        results = client.generate_image(
            prompt,
            model=model,
            size=size,
            watermark=watermark,
            reference_image_paths=reference_paths,
            **(controls or {}),
        )
        prompt_obj = self.library.get_prompt(prompt_id) if prompt_id else None
        if character:
            title_base = f"{character.name} · {title_suffix or '角色图'}"
        elif title_override.strip():
            # 场景空镜之类：用「地点名 · 场景空镜」当标题，资产库里才搜得到地点。
            title_base = title_override.strip()
        else:
            title_base = prompt_obj.title if prompt_obj else clip_text(prompt, 28) or "Seedream 影像"
        categories: dict[str, list[str]] = dict(prompt_obj.categories) if prompt_obj else {}
        if character:
            if character.people:
                categories["人群"] = list(character.people)
            categories.setdefault("用途", ["角色设定"])
        tags = []
        if prompt_obj:
            tags.extend(prompt_obj.tags)
        if character:
            tags.extend(character.tags)
        tags.extend(extra_tags or [])
        tags = list(dict.fromkeys(tags))
        saved = []
        for index, result in enumerate(results, start=1):
            suffix = f" · {index:02d}" if len(results) > 1 else ""
            provider_meta = dict(result["meta"])
            if character:
                provider_meta["characterId"] = character.id
                provider_meta["identityCode"] = character.identity_code
                if style_key:
                    provider_meta["styleKey"] = style_key
                if reference_ids:
                    provider_meta["referenceImageIds"] = reference_ids
            asset = self.library.add_image_bytes(
                result["bytes"],
                title=f"{title_base} · {source_label}{suffix}",
                prompt_id=prompt_id,
                categories=categories,
                tags=tags,
                source=source_name,
                model=str(result["meta"].get("returnedModel") or model),
                provider_meta=provider_meta,
                style_key=style_key,
            )
            saved.append(asset)
        character_data = None
        if character:
            character_data = self.library.append_character_images(
                character.id, [asset["id"] for asset in saved]
            )
        return {
            "images": saved,
            "count": len(saved),
            "provider": source_name,
            "model": results[0]["meta"].get("returnedModel") or model,
            "remaining": results[0]["meta"].get("usage", {}).get("output_tokens"),
            "character": character_data,
        }

    # ------------------------------------------------------------------
    # 种子复用：照着已有的一张重画，只改提示词
    # ------------------------------------------------------------------
    # provider_meta 里这些键能原样喂回 controls，构成"复现"的完整信息。
    _META_TO_CONTROL: tuple[tuple[str, str], ...] = (
        ("seed", "seed"),
        ("steps", "steps"),
        ("cfg", "cfg"),
        ("lora", "lora_name"),
        ("controlStrength", "control_strength"),
    )

    def controls_from_image(self, image: Any) -> dict[str, Any]:
        """从一张已出图的 provider_meta 里捞回可复现的采样参数。

        只有本地通道会记 ``seed``；云端出的图没有种子，这里返回空 dict，
        调用方据此决定是提示用户、还是走「参考图变体」那条路。
        """
        meta = getattr(image, "provider_meta", None) or {}
        if not isinstance(meta, dict):
            return {}
        controls: dict[str, Any] = {}
        for meta_key, control_key in self._META_TO_CONTROL:
            value = meta.get(meta_key)
            if value is None or value == "":
                continue
            if control_key == "control_strength" and not value:
                continue
            controls[control_key] = value
        return controls

    def regenerate_from(
        self,
        image_id: str,
        *,
        prompt: str,
        controls: dict[str, Any] | None = None,
        model: str = "",
        size: str = "",
    ) -> dict[str, Any]:
        """拿某张图的种子和采样参数重画一遍。

        用途是「这张脸基本对了，只把'红衣'改成'白衣'」——同一颗种子下，
        模型对提示词的改动会落在局部，而不是整张重抽。
        """
        image = self.library.get_image(image_id)
        if not image:
            raise KeyError("影像不存在")
        text = str(prompt or "").strip()
        if not text:
            raise ValueError("重画需要一句新的提示词")

        merged = self.controls_from_image(image)
        for key, value in (controls or {}).items():
            if value is None or value == "":
                continue
            merged[key] = value

        width = int(getattr(image, "width", 0) or 0)
        height = int(getattr(image, "height", 0) or 0)
        result = self.generate(
            prompt=text,
            prompt_id=getattr(image, "prompt_id", None),
            model=model or str(getattr(image, "model", "") or ""),
            size=size or (f"{width}x{height}" if width and height else ""),
            watermark=False,
            character_id=None,
            title_suffix=f"重画·{str(getattr(image, 'title', '') or image_id)[:16]}",
            extra_tags=["重画", "同种子"],
            style_key=str(getattr(image, "style_key", "") or ""),
            controls=merged,
        )
        result["sourceImageId"] = image.id
        result["controls"] = merged
        return result

    # ------------------------------------------------------------------
    # 本地免费抽卡
    # ------------------------------------------------------------------
    def generate_best(
        self,
        *,
        rounds: int = 8,
        threshold: float = 0.85,
        seed: int | None = None,
        score_fn: Any = None,
        max_seconds: float | None = None,
        controls: dict[str, Any] | None = None,
        allow_paid_rounds: bool = False,
        **generate_kwargs: Any,
    ) -> dict[str, Any]:
        """渲若干条、打分、取最好的那条（见 ``reroll.run_gate``）。

        **本地抽卡免费，云端抽卡烧钱**：通道是 ark 时默认只渲一条，
        除非调用方显式传 ``allow_paid_rounds=True``。这条闸是故意的——
        rounds=8 落在云端就是 8 倍账单。
        """
        local = provider_kind(self.config, "image") == "comfy"
        requested = max(1, min(24, int(rounds or 1)))
        if not local and requested > 1 and not allow_paid_rounds:
            logging.getLogger("darkroom").warning(
                "抽卡闸：当前是云端通道，%d 轮会按 %d 倍计费，已降为 1 轮"
                "（确实要抽请传 allow_paid_rounds=True）",
                requested,
                requested,
            )
            requested = 1

        base_seed = int(seed) if seed else int(time.time() * 1000) % 100000
        holder: dict[str, Any] = {}

        def _generate(round_seed: int) -> dict[str, Any]:
            merged = dict(controls or {})
            merged["seed"] = round_seed
            result = self.generate(controls=merged, **generate_kwargs)
            holder["last"] = result
            return result

        report = run_gate(
            _generate,
            score_fn,
            rounds=requested,
            threshold=float(threshold),
            base_seed=base_seed,
            max_seconds=max_seconds,
        )
        chosen = report.get("chosen") or {}
        image_id = str(chosen.get("imageId") or "")
        images: list[dict[str, Any]] = []
        if image_id:
            record = self.library.get_image(image_id)
            if record:
                images = [record.to_summary(self.library.videos)]
        report["images"] = images
        report["baseSeed"] = base_seed
        report["provider"] = provider_kind(self.config, "image")
        report["localFree"] = local
        return report


def _extract_video_url(payload: dict[str, Any]) -> str:
    content = payload.get("content")
    if isinstance(content, dict):
        for key in ("video_url", "url", "download_url"):
            if content.get(key):
                return str(content[key])
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict):
                for key in ("video_url", "url"):
                    if item.get(key):
                        return str(item[key])
    for key in ("video_url", "url", "download_url"):
        if payload.get(key):
            return str(payload[key])
    output = payload.get("output")
    if isinstance(output, dict):
        for key in ("video_url", "url"):
            if output.get(key):
                return str(output[key])
    return ""


def _normalize_status(payload: dict[str, Any]) -> str:
    raw = str(payload.get("status") or "").strip().lower()
    mapping = {
        "queued": "queued", "pending": "queued", "created": "queued",
        "running": "running", "processing": "running", "in_progress": "running",
        "succeeded": "succeeded", "success": "succeeded", "completed": "succeeded",
        "failed": "failed", "error": "failed", "cancelled": "failed", "canceled": "failed",
        "expired": "expired",
    }
    return mapping.get(raw, raw or "queued")


class VideoTaskService:
    def __init__(self, library: Library, config: Config) -> None:
        self.library = library
        self.config = config
        self._locks_guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}

    def _lock_for(self, task_id: str) -> threading.Lock:
        with self._locks_guard:
            if task_id not in self._locks:
                self._locks[task_id] = threading.Lock()
            return self._locks[task_id]

    def create(
        self,
        *,
        image_id: str,
        prompt: str,
        model: str,
        resolution: str = "720p",
        duration: int = 5,
        ratio: str = "adaptive",
        generate_audio: bool = False,
        watermark: bool = False,
        last_frame_image_id: str = "",
    ) -> dict[str, Any]:
        image = self.library.get_image(image_id)
        if not image:
            raise ProviderError("首帧影像不存在。", status=404)
        image_path = self.library.config.images_dir / image.file
        last_frame_id = str(last_frame_image_id or "").strip()
        last_frame_path = None
        if last_frame_id:
            last_image = self.library.get_image(last_frame_id)
            if not last_image:
                raise ProviderError("尾帧影像不存在。", status=404)
            candidate = self.library.config.images_dir / last_image.file
            if candidate.exists():
                last_frame_path = candidate
        client = ArkClient(self.config)
        provider = client.create_video_task(
            prompt,
            model=model,
            image_path=image_path,
            last_frame_path=last_frame_path,
            duration=int(duration),
            resolution=resolution,
            ratio=ratio,
            generate_audio=generate_audio,
            watermark=watermark,
        )
        local_id = self.library.new_task_id()
        now = now_iso()
        task = {
            "id": local_id,
            "providerTaskId": str(provider.get("id")),
            "providerChannel": str(provider.get("_channel") or "ark"),
            "status": _normalize_status(provider),
            "providerStatus": provider.get("status"),
            "created": now,
            "updated": now,
            "imageId": image_id,
            "lastFrameImageId": last_frame_id,
            "promptId": image.prompt_id,
            "prompt": prompt,
            "model": model,
            "options": {
                "resolution": resolution,
                "duration": int(duration),
                "ratio": ratio,
                "generateAudio": generate_audio,
                "watermark": watermark,
            },
            "error": "",
            "video": None,
        }
        self.library.save_task(task)
        self._enqueue_job(task)
        return self.public(task)

    def create_character_reference(
        self,
        *,
        character_id: str,
        reference_image_ids: list[str],
        prompt: str,
        model: str,
        resolution: str = "720p",
        duration: int = 5,
        ratio: str = "16:9",
        generate_audio: bool = False,
        watermark: bool = False,
    ) -> dict[str, Any]:
        character = self.library.get_character(character_id)
        if not character:
            raise ProviderError("人物卡不存在。", status=404)
        prompt = str(prompt or "").strip()
        if not prompt:
            raise ProviderError("视频提示词不能为空。", status=400)
        selected_ids = []
        for image_id in reference_image_ids:
            if image_id in character.image_ids and image_id not in selected_ids:
                selected_ids.append(image_id)
        if not selected_ids:
            raise ProviderError("请至少选择一张属于该人物卡的参考图。", status=400)
        reference_paths = []
        for image_id in selected_ids[:8]:
            image = self.library.get_image(image_id)
            if image:
                reference_paths.append(self.library.config.images_dir / image.file)
        if not reference_paths:
            raise ProviderError("人物卡参考图文件不存在。", status=400)
        client = ArkClient(self.config)
        provider = client.create_video_task(
            prompt,
            model=model,
            reference_image_paths=reference_paths,
            duration=int(duration),
            resolution=resolution,
            ratio=ratio,
            generate_audio=generate_audio,
            watermark=watermark,
        )
        local_id = self.library.new_task_id()
        now = now_iso()
        task = {
            "id": local_id,
            "providerTaskId": str(provider.get("id")),
            "providerChannel": str(provider.get("_channel") or "ark"),
            "mode": "character_reference",
            "status": _normalize_status(provider),
            "providerStatus": provider.get("status"),
            "created": now,
            "updated": now,
            "imageId": None,
            "promptId": None,
            "characterId": character.id,
            "characterName": character.name,
            "referenceImageIds": selected_ids,
            "prompt": prompt,
            "model": model,
            "options": {
                "resolution": resolution,
                "duration": int(duration),
                "ratio": ratio,
                "generateAudio": generate_audio,
                "watermark": watermark,
            },
            "error": "",
            "video": None,
        }
        self.library.save_task(task)
        self._enqueue_job(task)
        return self.public(task)

    def _enqueue_job(self, task: dict[str, Any]) -> None:
        jobs = getattr(self, "jobs", None)
        task_id = str(task.get("id") or "")
        provider_task_id = str(task.get("providerTaskId") or "")
        if jobs is None or not (task_id and provider_task_id):
            return
        jobs.enqueue(
            "library_video",
            {"taskId": task_id, "providerTaskId": provider_task_id},
            idempotency_key=f"library:{task_id}:{provider_task_id}",
            provider_task_id=provider_task_id,
        )

    def refresh(self, task_id: str) -> dict[str, Any]:
        lock = self._lock_for(task_id)
        with lock:
            task = self.library.get_task(task_id)
            if not task:
                raise ProviderError("视频任务不存在。", status=404)
            if task.get("status") in {"succeeded", "failed", "expired"}:
                return self.public(task)
            provider_task_id = str(task.get("providerTaskId") or "")
            if not provider_task_id:
                task["status"] = "failed"
                task["error"] = "任务缺少上游编号。"
                self.library.save_task(task)
                return self.public(task)
            client = ArkClient(self.config)
            try:
                payload = client.get_video_task(
                    provider_task_id,
                    channel=str(task.get("providerChannel") or "ark"),
                )
            except ProviderError:
                raise
            status = _normalize_status(payload)
            task["status"] = status
            task["providerStatus"] = payload.get("status")
            task["providerRaw"] = {
                key: payload.get(key)
                for key in ("id", "status", "created_at", "updated_at", "error", "usage")
                if key in payload
            }
            if status == "succeeded":
                url = _extract_video_url(payload)
                if not url:
                    task["status"] = "failed"
                    task["error"] = "上游已完成，但没有返回视频地址。"
                else:
                    try:
                        data = client.download_video(url)
                        if task.get("mode") == "character_reference":
                            character = self.library.get_character(str(task.get("characterId") or ""))
                            character_name = character.name if character else str(task.get("characterName") or "角色")
                            title = f"{character_name} · 场景片段"
                            video = self.library.add_video_bytes(
                                data,
                                title=title,
                                character_id=character.id if character else str(task.get("characterId") or "") or None,
                                reference_image_ids=split_list(task.get("referenceImageIds")),
                                mode="character_reference",
                                source="seedance",
                                model=str(task.get("model") or ""),
                                duration=int(task.get("options", {}).get("duration") or 5),
                                resolution=str(task.get("options", {}).get("resolution") or "720p"),
                                ratio=str(task.get("options", {}).get("ratio") or "16:9"),
                                has_audio=bool(task.get("options", {}).get("generateAudio")),
                                task_id=task_id,
                            )
                        else:
                            image = self.library.get_image(str(task.get("imageId") or ""))
                            title = f"{(image.title if image else '影像').replace(' · Seedream', '')} · 动态"
                            video = self.library.add_video_bytes(
                                data,
                                title=title,
                                image_id=str(task.get("imageId") or "") or None,
                                prompt_id=task.get("promptId"),
                                mode="first_frame",
                                source="seedance",
                                model=str(task.get("model") or ""),
                                duration=int(task.get("options", {}).get("duration") or 5),
                                resolution=str(task.get("options", {}).get("resolution") or "720p"),
                                ratio=str(task.get("options", {}).get("ratio") or "adaptive"),
                                has_audio=bool(task.get("options", {}).get("generateAudio")),
                                task_id=task_id,
                            )
                        task["video"] = video
                        task["error"] = ""
                    except Exception as exc:
                        task["status"] = "failed"
                        task["error"] = f"视频已生成，但保存到本地失败：{exc}"
            elif status in {"failed", "expired"}:
                error = payload.get("error")
                if isinstance(error, dict):
                    error = error.get("message") or error.get("code")
                task["error"] = str(error or "视频生成失败。")[:600]
            self.library.save_task(task)
            return self.public(task)

    def public(self, task: dict[str, Any]) -> dict[str, Any]:
        data = {
            "id": task.get("id"),
            "status": task.get("status"),
            "providerStatus": task.get("providerStatus"),
            "providerTaskId": task.get("providerTaskId"),
            "providerChannel": task.get("providerChannel", "ark"),
            "created": task.get("created"),
            "updated": task.get("updated"),
            "mode": task.get("mode", "first_frame"),
            "imageId": task.get("imageId"),
            "lastFrameImageId": task.get("lastFrameImageId", ""),
            "promptId": task.get("promptId"),
            "characterId": task.get("characterId"),
            "referenceImageIds": task.get("referenceImageIds", []),
            "prompt": task.get("prompt"),
            "model": task.get("model"),
            "options": task.get("options", {}),
            "error": task.get("error", ""),
            "video": task.get("video"),
        }
        return data

    def get_or_refresh(self, task_id: str) -> dict[str, Any]:
        return self.refresh(task_id)

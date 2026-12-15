"""发布通道：B 站扫码登录 + 网页投稿；抖音发布包 + 开放平台 API。

这里没有引入第三方 SDK：

* **B 站**走自己账号的网页投稿接口（扫码登录后保存 Cookie）。
  接口来自 B 站创作中心的公开 Web API：预上传 → 分片上传 → 结束上传 →
  投递稿件。只有用户本人在本机点「投稿」时才会调用。
* **抖音**个人号没有可直接调用的「代替用户发布」接口（2024 年起该能力只对
  党政机关/事业单位开放）。所以默认走**发布包 + 创作者中心**：视频、封面、
  标题、文案、标签都准备好，用户在自己的浏览器里完成最后一步。
  如果账号确实有开放平台 ``video.create.bind`` 权限，也可以在设置里填
  access_token / open_id，直接调上传 + 创建视频接口。

Cookie 与 access_token 只写进 ``vault/.secrets.json``，不会经 API 返回给
浏览器；状态接口只告诉前端「已登录 / 未登录」。
"""

from __future__ import annotations

import base64
import http.cookiejar
import json
import mimetypes
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from .config import Config
from .errors import ProviderError
from .utils import atomic_write_json, clip_text, now_iso, read_json

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

BILIBILI_WEB = "https://www.bilibili.com/"
BILIBILI_UPLOAD_REFERER = "https://member.bilibili.com/platform/upload/video/frame"
DOUYIN_UPLOAD_SCOPE_NOTE = (
    "抖音开放平台「代替用户发布内容到抖音」能力目前只对党政机关/事业单位的"
    "网站应用开放；普通个人号请用「发布包 + 创作者中心」。"
)


def _proxy_from(config: Config) -> str:
    try:
        return str(config.load_settings().get("network_proxy") or "").strip()
    except Exception:
        return ""


def _opener_for(config: Config, jar: http.cookiejar.CookieJar) -> urllib.request.OpenerDirector:
    proxy = _proxy_from(config)
    handler = (
        urllib.request.ProxyHandler({"http": proxy, "https": proxy})
        if proxy
        else urllib.request.ProxyHandler({})
    )
    return urllib.request.build_opener(handler, urllib.request.HTTPCookieProcessor(jar))


def _cookie_value(jar: http.cookiejar.CookieJar, name: str) -> str:
    for cookie in jar:
        if cookie.name == name:
            return str(cookie.value or "")
    return ""


def _cookie_records(jar: http.cookiejar.CookieJar) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for cookie in jar:
        records.append(
            {
                "name": cookie.name,
                "value": cookie.value,
                "domain": cookie.domain,
                "path": cookie.path,
                "secure": bool(cookie.secure),
                "expires": int(cookie.expires) if cookie.expires else None,
            }
        )
    return records


def _jar_from_records(records: Any) -> http.cookiejar.CookieJar:
    jar = http.cookiejar.CookieJar()
    if not isinstance(records, list):
        return jar
    for item in records:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        value = str(item.get("value") or "")
        if not name:
            continue
        domain = str(item.get("domain") or ".bilibili.com")
        try:
            expires = int(item["expires"]) if item.get("expires") else None
        except (TypeError, ValueError):
            expires = None
        cookie = http.cookiejar.Cookie(
            version=0,
            name=name,
            value=value,
            port=None,
            port_specified=False,
            domain=domain,
            domain_specified=bool(domain),
            domain_initial_dot=domain.startswith("."),
            path=str(item.get("path") or "/"),
            path_specified=True,
            secure=bool(item.get("secure", True)),
            expires=expires,
            discard=False,
            comment=None,
            comment_url=None,
            rest={},
            rfc2109=False,
        )
        jar.set_cookie(cookie)
    return jar


def _safe_header_value(value: Any) -> str:
    return str(value or "").replace("\r", " ").replace("\n", " ").replace('"', "'")


def _code_ok(value: Any) -> bool:
    return value is None or str(value).strip() in {"0", "0.0"}


def _multipart(fields: dict[str, str], file_field: str, file_name: str, data: bytes, content_type: str) -> tuple[bytes, str]:
    boundary = "----Banzhuan" + base64.urlsafe_b64encode(os.urandom(12)).decode("ascii").rstrip("=")
    chunks: list[bytes] = []
    for key, value in fields.items():
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(f'Content-Disposition: form-data; name="{_safe_header_value(key)}"\r\n\r\n'.encode("utf-8"))
        chunks.append(str(value).encode("utf-8"))
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}\r\n".encode("utf-8"))
    chunks.append(
        (
            f'Content-Disposition: form-data; name="{_safe_header_value(file_field)}"; '
            f'filename="{_safe_header_value(file_name)}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode("utf-8")
    )
    chunks.append(data)
    chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


class BilibiliPublisher:
    """Web 投稿 + 扫码登录。所有现场请求都在本机发起。"""

    PASSPORT = "https://passport.bilibili.com"
    API = "https://api.bilibili.com"
    MEMBER = "https://member.bilibili.com"

    def __init__(self, config: Config, endpoints: dict[str, str] | None = None) -> None:
        self.config = config
        for key in ("PASSPORT", "API", "MEMBER"):
            if endpoints and endpoints.get(key):
                setattr(self, key, str(endpoints[key]).rstrip("/"))
        self._sessions: dict[str, tuple[http.cookiejar.CookieJar, float]] = {}

    # ------------------------------------------------------------------
    # secrets / cookies
    # ------------------------------------------------------------------
    def _secrets(self) -> dict[str, Any]:
        raw = read_json(self.config.secrets_file, {})
        return dict(raw) if isinstance(raw, dict) else {}

    def _write_secrets(self, data: dict[str, Any]) -> None:
        atomic_write_json(self.config.secrets_file, data)
        try:
            os.chmod(self.config.secrets_file, 0o600)
        except OSError:
            pass

    def _jar(self) -> http.cookiejar.CookieJar:
        return _jar_from_records(self._secrets().get("bilibiliCookies"))

    def _save_cookies(self, jar: http.cookiejar.CookieJar) -> None:
        data = self._secrets()
        data["bilibiliCookies"] = _cookie_records(jar)
        data["bilibiliSavedAt"] = now_iso()
        self._write_secrets(data)

    def clear_login(self) -> dict[str, Any]:
        data = self._secrets()
        data.pop("bilibiliCookies", None)
        data.pop("bilibiliSavedAt", None)
        self._write_secrets(data)
        self._sessions.clear()
        return {"ok": True, "loggedIn": False}

    def has_cookies(self) -> bool:
        return bool(self._secrets().get("bilibiliCookies"))

    # ------------------------------------------------------------------
    # HTTP helpers
    # ------------------------------------------------------------------
    def _request(
        self,
        opener: urllib.request.OpenerDirector,
        url: str,
        *,
        method: str = "GET",
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout: float = 60,
        allow_error: bool = False,
    ) -> tuple[int, Any, bytes]:
        request_headers = {
            "User-Agent": UA,
            "Accept": "application/json, text/plain, */*",
            "Referer": BILIBILI_WEB,
            **(headers or {}),
        }
        if data is not None and not any(key.lower() == "content-type" for key in request_headers):
            request_headers["Content-Type"] = "application/x-www-form-urlencoded"
        request = urllib.request.Request(url, data=data, method=method, headers=request_headers)
        try:
            with opener.open(request, timeout=timeout) as response:
                return int(response.status), response.headers, response.read()
        except urllib.error.HTTPError as exc:
            body = b""
            try:
                body = exc.read()
            except Exception:
                pass
            if allow_error:
                return int(exc.code), exc.headers, body
            raise ProviderError(
                f"B 站接口返回 HTTP {exc.code}：{clip_text(body.decode('utf-8', 'replace'), 300)}",
                status=502,
            ) from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            raise ProviderError(f"连接 B 站失败：{exc}", status=502) from exc

    def _json(
        self,
        opener: urllib.request.OpenerDirector,
        url: str,
        *,
        method: str = "GET",
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout: float = 60,
    ) -> dict[str, Any]:
        _, _, body = self._request(
            opener, url, method=method, data=data, headers=headers, timeout=timeout
        )
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProviderError("B 站返回了无法解析的响应。", status=502) from exc
        if not isinstance(payload, dict):
            raise ProviderError("B 站返回了意外的响应格式。", status=502)
        return payload

    # ------------------------------------------------------------------
    # login
    # ------------------------------------------------------------------
    def login_start(self) -> dict[str, Any]:
        jar = http.cookiejar.CookieJar()
        opener = _opener_for(self.config, jar)
        payload = self._json(
            opener,
            f"{self.PASSPORT}/x/passport-login/web/qrcode/generate?source=main-fe-header",
            headers={"Referer": BILIBILI_WEB},
        )
        if not _code_ok(payload.get("code")):
            raise ProviderError(
                f"B 站登录二维码生成失败：{payload.get('message') or payload.get('code')}",
                status=502,
            )
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        key = str(data.get("qrcode_key") or "")
        url = str(data.get("url") or "")
        if not key or not url:
            raise ProviderError("B 站没有返回二维码参数。", status=502)
        now = time.time()
        for stale_key, (_, expires) in list(self._sessions.items()):
            if expires < now:
                self._sessions.pop(stale_key, None)
        self._sessions[key] = (jar, now + 600)
        return {"key": key, "url": url, "expiresIn": 180}

    def login_poll(self, key: str) -> dict[str, Any]:
        session = self._sessions.get(str(key))
        if not session:
            raise ProviderError("登录会话已过期，请重新生成二维码。", status=400)
        jar, expires = session
        if time.time() > expires:
            self._sessions.pop(str(key), None)
            raise ProviderError("登录会话已过期，请重新生成二维码。", status=400)
        opener = _opener_for(self.config, jar)
        payload = self._json(
            opener,
            f"{self.PASSPORT}/x/passport-login/web/qrcode/poll?"
            + urllib.parse.urlencode({"qrcode_key": key}),
            headers={"Referer": BILIBILI_WEB},
        )
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        code_raw = data.get("code")
        code = int(code_raw) if str(code_raw).strip().isdigit() else code_raw
        if code == 0:
            self._save_cookies(jar)
            self._sessions.pop(str(key), None)
            try:
                info = self.nav_info(jar)
            except ProviderError:
                info = {}
            return {
                "status": "ok",
                "loggedIn": True,
                "name": info.get("uname", ""),
                "mid": info.get("mid", ""),
                "face": info.get("face", ""),
            }
        if code == 86090:
            return {"status": "scanned", "loggedIn": False}
        if code == 86038:
            self._sessions.pop(str(key), None)
            return {"status": "expired", "loggedIn": False}
        if not _code_ok(payload.get("code")):
            raise ProviderError(
                f"B 站登录轮询失败：{payload.get('message') or payload.get('code')}",
                status=502,
            )
        return {"status": "waiting", "loggedIn": False}

    def nav_info(self, jar: http.cookiejar.CookieJar | None = None) -> dict[str, Any]:
        jar = jar or self._jar()
        opener = _opener_for(self.config, jar)
        payload = self._json(opener, f"{self.API}/x/web-interface/nav", headers={"Referer": BILIBILI_WEB})
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        return data

    def status(self) -> dict[str, Any]:
        if not self.has_cookies():
            return {"loggedIn": False, "name": "", "reason": "还没有登录 B 站"}
        try:
            data = self.nav_info()
        except ProviderError as exc:
            return {"loggedIn": False, "name": "", "reason": exc.message}
        if not data.get("isLogin"):
            return {"loggedIn": False, "name": "", "reason": "B 站登录已过期，请重新扫码"}
        return {
            "loggedIn": True,
            "name": str(data.get("uname") or ""),
            "mid": data.get("mid"),
            "face": str(data.get("face") or ""),
            "vip": bool((data.get("vipStatus") or 0)),
        }

    # ------------------------------------------------------------------
    # upload
    # ------------------------------------------------------------------
    def _predict_tid(self, opener, jar, filename: str, title: str) -> int:
        csrf = _cookie_value(jar, "bili_jct")
        if not csrf:
            raise ProviderError("B 站 Cookie 里没有 bili_jct，请重新扫码登录。", status=401)
        boundary = "----Banzhuan" + base64.urlsafe_b64encode(os.urandom(12)).decode("ascii").rstrip("=")
        chunks = b""
        for key, value in (("filename", filename), ("title", title)):
            chunks += (
                f"--{boundary}\r\nContent-Disposition: form-data; "
                f"name=\"{_safe_header_value(key)}\"\r\n\r\n"
                f"{_safe_header_value(value)}\r\n"
            ).encode("utf-8")
        chunks += f"--{boundary}--\r\n".encode("utf-8")
        content_type = f"multipart/form-data; boundary={boundary}"
        url = f"{self.MEMBER}/x/vupre/web/archive/types/predict?" + urllib.parse.urlencode(
            {"csrf": csrf, "t": str(int(time.time() * 1000))}
        )
        payload = self._json(
            opener,
            url,
            method="POST",
            data=chunks,
            headers={
                "Content-Type": content_type,
                "Referer": BILIBILI_UPLOAD_REFERER,
                "Origin": self.MEMBER,
            },
        )
        data = payload.get("data")
        if _code_ok(payload.get("code")) and isinstance(data, list) and data:
            first = data[0] if isinstance(data[0], dict) else {}
            try:
                return int(first.get("id") or 0)
            except (TypeError, ValueError):
                return 0
        return 0

    def _upload_cover(self, opener, jar, cover: Path) -> str:
        if not cover.is_file():
            return ""
        csrf = _cookie_value(jar, "bili_jct")
        mime = mimetypes.guess_type(cover.name)[0] or "image/jpeg"
        if mime not in {"image/jpeg", "image/png"}:
            mime = "image/jpeg"
        encoded = base64.b64encode(cover.read_bytes()).decode("ascii")
        body = urllib.parse.urlencode(
            {"csrf": csrf, "cover": f"data:{mime};base64,{encoded}"}
        ).encode("utf-8")
        url = f"{self.MEMBER}/x/vu/web/cover/up?ts={int(time.time() * 1000)}"
        payload = self._json(
            opener,
            url,
            method="POST",
            data=body,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Referer": BILIBILI_UPLOAD_REFERER,
                "Origin": self.MEMBER,
            },
            timeout=120,
        )
        if not _code_ok(payload.get("code")):
            raise ProviderError(
                f"B 站封面上传失败：{payload.get('message') or payload.get('code')}",
                status=502,
            )
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        return str(data.get("url") or "")

    def upload(
        self,
        *,
        video: Path,
        title: str,
        description: str,
        tags: list[str],
        cover: Path | None = None,
        tid: int = 0,
    ) -> dict[str, Any]:
        video = Path(video)
        if not video.is_file():
            raise ValueError(f"视频文件不存在：{video}")
        size = video.stat().st_size
        if size <= 0:
            raise ValueError("视频文件是空的")
        title = re.sub(r"[\x00-\x1f]+", " ", str(title or "")).strip()[:80]
        if not title:
            raise ValueError("B 站标题不能为空")
        tags = [str(tag).strip().lstrip("#") for tag in tags if str(tag).strip()]
        tags = [tag[:20] for tag in tags][:10] or ["AI短片"]
        description = str(description or "").strip()[:2000]
        jar = self._jar()
        if not any(cookie.name == "SESSDATA" for cookie in jar):
            raise ProviderError("还没有登录 B 站，先扫码登录。", status=401)
        opener = _opener_for(self.config, jar)
        nav = self.nav_info(jar)
        if not nav.get("isLogin"):
            raise ProviderError("B 站登录已过期，请重新扫码登录。", status=401)
        csrf = _cookie_value(jar, "bili_jct")
        if not csrf:
            raise ProviderError("B 站登录 Cookie 缺少 bili_jct，请重新扫码登录。", status=401)

        # 1) preupload
        params = {
            "name": video.name,
            "size": str(size),
            "r": "upos",
            "profile": "ugcfx/bup",
            "ssl": "0",
            "version": "2.14.0.0",
            "build": "2140000",
            "webVersion": "2.14.0",
            "probe_version": "20250923",
            "upcdn": "txa",
            "zone": "cs",
        }
        pre_url = f"{self.MEMBER}/preupload?" + urllib.parse.urlencode(params)
        pre = self._json(
            opener,
            pre_url,
            headers={"Referer": BILIBILI_UPLOAD_REFERER, "Origin": self.MEMBER},
            timeout=120,
        )
        if not pre.get("OK"):
            code = pre.get("code")
            message = pre.get("message") or pre.get("msg") or ""
            if code == 601 or "上传视频过快" in str(message):
                raise ProviderError("B 站提示「您上传视频过快」，请休息几分钟再试。", status=429)
            raise ProviderError(f"B 站预上传失败：{message or code}", status=502)
        auth = str(pre.get("auth") or "")
        endpoint = str(pre.get("endpoint") or "")
        upos_uri = str(pre.get("upos_uri") or "")
        biz_id = pre.get("biz_id")
        try:
            chunk_size = int(pre.get("chunk_size") or 10 * 1024 * 1024)
        except (TypeError, ValueError):
            chunk_size = 10 * 1024 * 1024
        chunk_size = 1024 * 1024  # 慢上行：1MB 分片，避免 10MB 单请求超时
        if not auth or not endpoint or not upos_uri or not biz_id:
            raise ProviderError("B 站预上传返回参数不完整。", status=502)
        path = upos_uri.replace("upos:/", "", 1)
        if endpoint.startswith("http://") or endpoint.startswith("https://"):
            # 测试/私有部署可给绝对地址；线上 B 站给的是 //upos-xxx。
            upload_base = endpoint.rstrip("/") + path
        else:
            upload_base = "https:" + endpoint.rstrip("/") + path
        filename = Path(path).name.split(".")[0] or video.stem

        # 2) upload meta
        meta_url = upload_base + "?" + urllib.parse.urlencode(
            {
                "uploads": "",
                "output": "json",
                "profile": "ugcfx/bup",
                "filesize": size,
                "partsize": chunk_size,
                "biz_id": biz_id,
            }
        )
        meta = self._json(
            opener,
            meta_url,
            method="POST",
            data=b"",
            headers={
                "X-Upos-Auth": auth,
                "Content-Type": "application/octet-stream",
                "Referer": BILIBILI_UPLOAD_REFERER,
            },
            timeout=120,
        )
        upload_id = str(meta.get("upload_id") or "")
        if not upload_id:
            raise ProviderError(f"B 站上传初始化失败：{meta}", status=502)

        # 3) chunks
        total_chunks = max(1, (size + chunk_size - 1) // chunk_size)
        parts: list[dict[str, Any]] = []
        with video.open("rb") as handle:
            for index in range(total_chunks):
                chunk = handle.read(chunk_size)
                start = index * chunk_size
                end = start + len(chunk)
                query = {
                    "partNumber": index + 1,
                    "uploadId": upload_id,
                    "chunk": index,
                    "chunks": total_chunks,
                    "size": len(chunk),
                    "start": start,
                    "end": end,
                    "total": size,
                }
                status, headers, body = self._request(
                    opener,
                    upload_base + "?" + urllib.parse.urlencode(query),
                    method="PUT",
                    data=chunk,
                    headers={
                        "X-Upos-Auth": auth,
                        "Content-Type": "application/octet-stream",
                        "Referer": BILIBILI_UPLOAD_REFERER,
                    },
                    timeout=300,
                )
                if status >= 400:
                    raise ProviderError(
                        f"B 站分片上传失败（{index + 1}/{total_chunks}）："
                        f"{clip_text(body.decode('utf-8', 'replace'), 200)}",
                        status=502,
                    )
                etag = headers.get("ETag") if headers is not None else ""
                parts.append({"partNumber": index + 1, "eTag": str(etag or "etag").strip('"')})

        # 4) finish
        finish_url = upload_base + "?" + urllib.parse.urlencode(
            {
                "output": "json",
                "name": video.name,
                "profile": "ugcfx/bup",
                "uploadId": upload_id,
                "biz_id": biz_id,
            }
        )
        finish = self._json(
            opener,
            finish_url,
            method="POST",
            data=json.dumps({"parts": parts}, ensure_ascii=False).encode("utf-8"),
            headers={
                "X-Upos-Auth": auth,
                "Content-Type": "application/json; charset=UTF-8",
                "Referer": BILIBILI_UPLOAD_REFERER,
            },
            timeout=180,
        )
        if finish.get("OK") not in (1, True, "1"):
            raise ProviderError(f"B 站结束上传失败：{finish}", status=502)

        cover_url = ""
        if cover is not None and Path(cover).is_file():
            try:
                cover_url = self._upload_cover(opener, jar, Path(cover))
            except ProviderError:
                cover_url = ""

        # 5) partition prediction (best effort)
        if not tid:
            try:
                tid = self._predict_tid(opener, jar, filename, title)
            except ProviderError:
                tid = 0
        if not tid or tid <= 0:
            tid = 21  # 生活 / 日常

        # 6) add archive
        payload = {
            "videos": [
                {
                    "filename": filename,
                    "title": title,
                    "desc": "",
                    "cid": biz_id,
                }
            ],
            "title": title,
            "copyright": 1,
            "tid": tid,
            "tag": ",".join(tags),
            "desc_format_id": 9999,
            "desc": description,
            "recreate": -1,
            "dynamic": "",
            "interactive": 0,
            "act_reserve_create": 0,
            "no_disturbance": 0,
            "no_reprint": 1,
            "subtitle": {"open": 0, "lan": ""},
            "dolby": 0,
            "lossless_music": 0,
            "up_selection_reply": False,
            "up_close_reply": False,
            "up_close_danmu": False,
            "web_os": 3,
            "is_only_self": 0,
            "csrf": csrf,
        }
        if cover_url:
            payload["cover"] = cover_url
            payload["cover43"] = ""
        add_url = f"{self.MEMBER}/x/vu/web/add/v3?" + urllib.parse.urlencode(
            {"ts": str(int(time.time() * 1000)), "csrf": csrf}
        )
        result = self._json(
            opener,
            add_url,
            method="POST",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "Referer": BILIBILI_UPLOAD_REFERER,
                "Origin": self.MEMBER,
            },
            timeout=180,
        )
        if not _code_ok(result.get("code")):
            raise ProviderError(
                f"B 站投稿失败：{result.get('message') or result.get('code')}",
                status=502,
            )
        data = result.get("data") if isinstance(result.get("data"), dict) else {}
        return {
            "ok": True,
            "platform": "bilibili",
            "bvid": str(data.get("bvid") or ""),
            "aid": data.get("aid"),
            "tid": tid,
            "title": title,
            "publishedAt": now_iso(),
            "url": f"https://www.bilibili.com/video/{data.get('bvid')}" if data.get("bvid") else "",
        }


class DouyinPublisher:
    """抖音发布：默认只生成发布包；有开放平台权限时可调 API。"""

    BASE = "https://open.douyin.com"

    def __init__(self, config: Config, endpoints: dict[str, str] | None = None) -> None:
        self.config = config
        if endpoints and endpoints.get("BASE"):
            self.BASE = str(endpoints["BASE"]).rstrip("/")

    def _secrets(self) -> dict[str, Any]:
        raw = read_json(self.config.secrets_file, {})
        return dict(raw) if isinstance(raw, dict) else {}

    def _write_secrets(self, data: dict[str, Any]) -> None:
        atomic_write_json(self.config.secrets_file, data)
        try:
            os.chmod(self.config.secrets_file, 0o600)
        except OSError:
            pass

    def credentials(self) -> tuple[str, str]:
        data = self._secrets()
        token = str(data.get("douyinAccessToken") or "").strip()
        open_id = str(data.get("douyinOpenId") or "").strip()
        return token, open_id

    def save_credentials(self, token: str, open_id: str) -> dict[str, Any]:
        token = str(token or "").strip()
        open_id = str(open_id or "").strip()
        data = self._secrets()
        if token:
            data["douyinAccessToken"] = token
        else:
            data.pop("douyinAccessToken", None)
        if open_id:
            data["douyinOpenId"] = open_id
        else:
            data.pop("douyinOpenId", None)
        self._write_secrets(data)
        return self.status()

    def clear_credentials(self) -> dict[str, Any]:
        data = self._secrets()
        data.pop("douyinAccessToken", None)
        data.pop("douyinOpenId", None)
        self._write_secrets(data)
        return self.status()

    def status(self) -> dict[str, Any]:
        token, open_id = self.credentials()
        return {
            "configured": bool(token and open_id),
            "hasToken": bool(token),
            "openId": open_id[-6:] if open_id else "",
            "note": DOUYIN_UPLOAD_SCOPE_NOTE,
        }

    def _request(self, url: str, *, method: str, data: bytes | None, headers: dict[str, str], timeout: float = 120) -> dict[str, Any]:
        opener = _opener_for(self.config, http.cookiejar.CookieJar())
        request = urllib.request.Request(
            url,
            data=data,
            method=method,
            headers={
                "User-Agent": UA,
                "Accept": "application/json, text/plain, */*",
                **headers,
            },
        )
        try:
            with opener.open(request, timeout=timeout) as response:
                body = response.read()
        except urllib.error.HTTPError as exc:
            body = b""
            try:
                body = exc.read()
            except Exception:
                pass
            raise ProviderError(
                f"抖音开放平台返回 HTTP {exc.code}：{clip_text(body.decode('utf-8', 'replace'), 300)}",
                status=502,
            ) from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            raise ProviderError(f"连接抖音开放平台失败：{exc}", status=502) from exc
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProviderError("抖音开放平台返回了无法解析的响应。", status=502) from exc
        if not isinstance(payload, dict):
            raise ProviderError("抖音开放平台返回了意外的响应格式。", status=502)
        return payload

    def _check(self, payload: dict[str, Any], action: str) -> dict[str, Any]:
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        code = data.get("error_code")
        if code is not None and str(code) not in {"0", "0.0"}:
            message = data.get("description") or payload.get("message") or code
            raise ProviderError(f"抖音{action}失败（{code}）：{message}", status=502)
        return data

    def publish(self, *, video: Path, text: str) -> dict[str, Any]:
        token, open_id = self.credentials()
        if not token or not open_id:
            raise ProviderError(
                "抖音没有配置开放平台 access_token / open_id。个人号请用「发布包 + 创作者中心」；"
                "有 video.create.bind 权限的机构应用才走 API。",
                status=400,
            )
        video = Path(video)
        if not video.is_file():
            raise ValueError(f"视频文件不存在：{video}")
        size = video.stat().st_size
        if size > 300 * 1024 * 1024:
            raise ValueError("抖音开放平台单次上传上限 300 MB；请压缩后再试。")
        data = video.read_bytes()
        body, content_type = _multipart({}, "video", video.name, data, "video/mp4")
        query = urllib.parse.urlencode({"open_id": open_id})
        upload_url = f"{self.BASE}/api/douyin/v1/video/upload_video/?{query}"
        upload = self._request(
            upload_url,
            method="POST",
            data=body,
            headers={"access-token": token, "Content-Type": content_type},
            timeout=300,
        )
        upload_data = self._check(upload, "上传视频")
        inner = upload_data.get("video") if isinstance(upload_data.get("video"), dict) else {}
        video_id = str(inner.get("video_id") or "")
        if not video_id:
            raise ProviderError("抖音上传成功但没有返回 video_id。", status=502)
        create_url = f"{self.BASE}/api/douyin/v1/video/create_video/?{query}"
        create = self._request(
            create_url,
            method="POST",
            data=json.dumps(
                {
                    "video_id": video_id,
                    "text": str(text or "")[:1000],
                    "private_status": 0,
                    "download_type": 0,
                },
                ensure_ascii=False,
            ).encode("utf-8"),
            headers={"access-token": token, "Content-Type": "application/json"},
            timeout=180,
        )
        create_data = self._check(create, "创建视频")
        item_id = str(create_data.get("item_id") or "")
        return {
            "ok": True,
            "platform": "douyin",
            "videoId": video_id,
            "itemId": item_id,
            "title": str(text or "")[:100],
            "publishedAt": now_iso(),
            "url": "",
        }

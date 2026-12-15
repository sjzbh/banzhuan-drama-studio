"""跨通道共用的错误类型。

单独一个模块，是为了让「方舟传输层」(providers.py) 和「本地 ComfyUI 通道」
(comfy.py) 抛同一种异常，同时避免两边互相 import 成环。

providers.py 仍然 ``from .errors import ProviderError`` 再导出，
所以 ``from .providers import ProviderError`` 的老写法继续有效。
"""

from __future__ import annotations

from typing import Any


ERROR_CODES = (
    "quota_exhausted",
    "content_blocked",
    "timeout",
    "auth_error",
    "upstream_unavailable",
    "invalid_request",
    "provider_error",
)


class ProviderError(Exception):
    code = "provider_error"
    retryable = False

    def __init__(
        self,
        message: str,
        *,
        status: int = 502,
        detail: str = "",
        fallback: bool = False,
        code: str | None = None,
        retryable: bool | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.detail = detail
        # A plan-channel auth/quota error may safely retry with the fallback key.
        self.fallback = bool(fallback)
        if code:
            self.code = code
        if retryable is not None:
            self.retryable = bool(retryable)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"error": self.message, "code": self.code}
        if self.detail:
            data["detail"] = self.detail
        return data


class QuotaExhausted(ProviderError):
    code = "quota_exhausted"
    retryable = False


class ContentBlocked(ProviderError):
    code = "content_blocked"
    retryable = False


class ProviderTimeout(ProviderError):
    code = "timeout"
    retryable = True


class AuthError(ProviderError):
    code = "auth_error"
    retryable = False


class UpstreamUnavailable(ProviderError):
    code = "upstream_unavailable"
    retryable = True


def classify_provider_error(
    status: int,
    message: str,
    *,
    detail: str = "",
    fallback: bool = False,
    upstream_code: str = "",
) -> ProviderError:
    """把 HTTP 状态和上游文案归一成可编程处理的错误类型。

    Worker、Provider Router 和界面都靠 ``code`` 判断「该重试、该换通道，
    还是该让人改提示词」，不再各自猜中文字符串。
    """
    text = f"{message} {detail} {upstream_code}".casefold()
    quota_words = (
        "exceeded the monthly usage quota",
        "insufficient_quota",
        "quota exceeded",
        "quota_exhausted",
        "insufficient balance",
        "account balance",
        "额度",
        "配额",
        "余额不足",
        "欠费",
        "用尽",
        "usage quota",
    )
    blocked_words = (
        "content policy",
        "content_policy",
        "content filter",
        "content_filter",
        "copyright",
        "sensitive",
        "blocked by",
        "审核未通过",
        "内容审核",
        "版权",
        "敏感",
        "违规",
        "被拦截",
    )
    timeout_words = (
        "timed out",
        "timeout",
        "ssl",
        "connection reset",
        "connection aborted",
        "remote end closed",
        "读取超时",
        "连接被重置",
    )
    if status in {401, 403} or upstream_code.casefold() in {
        "authenticationerror",
        "invalid_api_key",
        "unauthorized",
        "invalidapikey",
    }:
        return AuthError(message, status=status, detail=detail, fallback=fallback)
    if status == 429 or any(word in text for word in quota_words):
        return QuotaExhausted(message, status=status, detail=detail, fallback=fallback)
    if any(word in text for word in blocked_words):
        return ContentBlocked(message, status=status, detail=detail, fallback=fallback)
    if status in {408, 504} or any(word in text for word in timeout_words):
        return ProviderTimeout(message, status=status, detail=detail, fallback=fallback)
    if status >= 500:
        return UpstreamUnavailable(message, status=status, detail=detail, fallback=fallback)
    if status == 400:
        return ProviderError(
            message,
            status=status,
            detail=detail,
            fallback=fallback,
            code="invalid_request",
        )
    return ProviderError(message, status=status, detail=detail, fallback=fallback)

"""跨通道共用的错误类型。

单独一个模块，是为了让「方舟传输层」(providers.py) 和「本地 ComfyUI 通道」
(comfy.py) 抛同一种异常，同时避免两边互相 import 成环。

providers.py 仍然 ``from .errors import ProviderError`` 再导出，
所以 ``from .providers import ProviderError`` 的老写法继续有效。
"""

from __future__ import annotations

from typing import Any


class ProviderError(Exception):
    def __init__(
        self,
        message: str,
        *,
        status: int = 502,
        detail: str = "",
        fallback: bool = False,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.detail = detail
        # A plan-channel auth/quota error may safely retry with the fallback key.
        self.fallback = bool(fallback)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"error": self.message}
        if self.detail:
            data["detail"] = self.detail
        return data

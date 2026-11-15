"""上游图片适配器 Protocol 与未配置占位实现。

边界：

* 本模块没有任何网络/HTTP 客户端 import、没有凭据读取、没有假图片或样例结果；
* :class:`UpstreamImageAdapter` 只声明 ``generate``/``edit``：入参是**已验证**的
  目录契约、32 位十六进制本地账号 ID 与超时秒数，返回 :class:`ImageResult`；
* 真实实现是 :class:`app.upstream.adapter.ChatGPTImageAdapter`（ChatGPT 网页图片
  链路），由 :class:`app.upstream.gateway.ImageGateway` 负责选号与落盘；
  :class:`UnconfiguredImageAdapter` 只是未接线/测试用的占位，调用固定抛出
  ``UpstreamNotConfigured``（映射 ``upstream_not_configured``/503）；
* 测试用 fake 只允许出现在 test 文件里，生产包不输出任何假图。
"""

from __future__ import annotations

import re
from typing import Final, Protocol, runtime_checkable

from app.api.errors import UPSTREAM_NOT_CONFIGURED
from app.images.catalog import ResolvedEdit, ResolvedGeneration
from app.images.models import ImageResult

__all__ = [
    "LOCAL_ACCOUNT_ID_PATTERN",
    "MAX_TIMEOUT_SECONDS",
    "UPSTREAM_NOT_CONFIGURED",
    "UnconfiguredImageAdapter",
    "UpstreamImageAdapter",
    "UpstreamNotConfigured",
    "is_local_account_id",
    "is_valid_timeout",
]

# 本地账号主键固定为 32 位小写十六进制；不是上游账号标识。
LOCAL_ACCOUNT_ID_PATTERN: Final = re.compile(r"\A[0-9a-f]{32}\Z")
MAX_TIMEOUT_SECONDS: Final = 300.0


class UpstreamNotConfigured(RuntimeError):
    """固定未配置错误：消息与 repr 都只有固定码。"""

    code: Final = UPSTREAM_NOT_CONFIGURED

    def __init__(self) -> None:
        super().__init__(UPSTREAM_NOT_CONFIGURED)

    def __repr__(self) -> str:
        return f"UpstreamNotConfigured(code={UPSTREAM_NOT_CONFIGURED!r})"


def is_local_account_id(value: object) -> bool:
    return isinstance(value, str) and LOCAL_ACCOUNT_ID_PATTERN.fullmatch(value) is not None


def is_valid_timeout(value: object) -> bool:
    """超时必须是正数秒（bool 与 NaN/Inf 都不接受）。"""
    if type(value) not in (int, float):
        return False
    return 0 < value <= MAX_TIMEOUT_SECONDS


@runtime_checkable
class UpstreamImageAdapter(Protocol):
    """上游图片适配器协议（只声明契约，不提供传输实现）。"""

    def generate(
        self,
        contract: ResolvedGeneration,
        /,
        *,
        account_id: str,
        timeout: float,
    ) -> ImageResult: ...

    def edit(
        self,
        contract: ResolvedEdit,
        /,
        *,
        account_id: str,
        timeout: float,
    ) -> ImageResult: ...


class UnconfiguredImageAdapter:
    """未配置占位：任何调用都固定失败，不联网、不产出图片。"""

    def generate(
        self,
        contract: ResolvedGeneration,
        /,
        *,
        account_id: str,
        timeout: float,
    ) -> ImageResult:
        raise UpstreamNotConfigured()

    def edit(
        self,
        contract: ResolvedEdit,
        /,
        *,
        account_id: str,
        timeout: float,
    ) -> ImageResult:
        raise UpstreamNotConfigured()

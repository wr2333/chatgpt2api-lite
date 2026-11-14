"""请求头凭据解析与安全认证桥接（纯标准库，无 HTTP/DB/加密实现）。

契约：

* 只认 ``Authorization: Bearer <token>`` 与 ``x-api-key``；header 名大小写无关，
  其余 header 一律忽略；
* 相关 header 重复时：值完全相同允许，值不同一律固定拒绝；
* 两个相关 header 同时出现时，token 必须相同；
* 拒绝空值、控制字符、非可见 ASCII、空 Bearer、非法 scheme 与超长 token；
  :class:`PresentedCredential` 直接构造时同样执行这套 token 校验，因此无法绕过
  header 解析注入非法 token；
* :func:`authenticate` 只按鸭子类型调用 ``service.verify``，所有异常统一折叠成
  固定 ``authentication_failed``，异常链被抑制，绝不回显或记录 token；
* ``headers`` 同样是鸭子类型：自定义 ``__iter__``/``__len__``/元组解包抛出的
  普通 ``Exception`` 在 :func:`parse_credential` 内折叠成同一固定错误
  （``from None``，不泄露异常内容），``BaseException`` 不吞。
"""

from __future__ import annotations

import hmac
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Final, Protocol, runtime_checkable

from app.api.errors import AUTHENTICATION_FAILED

__all__ = [
    "API_KEY_HEADER",
    "AUTHENTICATION_FAILED",
    "AUTHORIZATION_HEADER",
    "AuthError",
    "MAX_CREDENTIAL_BYTES",
    "PresentedCredential",
    "Verifier",
    "authenticate",
    "parse_credential",
]

AUTHORIZATION_HEADER: Final = "authorization"
API_KEY_HEADER: Final = "x-api-key"
MAX_CREDENTIAL_BYTES: Final = 512

_RELEVANT_HEADERS: Final = frozenset({AUTHORIZATION_HEADER, API_KEY_HEADER})
_HEADER_NAME_RE = re.compile(r"\A[A-Za-z0-9!#$%&'*+.^_`|~-]+\Z")
_BEARER_SCHEME: Final = "bearer"
# 可见 ASCII、无空格/控制字符/FDEL/非 ASCII。
_CREDENTIAL_RE = re.compile(r"\A[\x21-\x7e]+\Z")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_PAIR_TYPES: Final = (tuple,)


class AuthError(Exception):
    """固定认证失败错误：消息与 repr 都只有固定码，不含任何凭据。"""

    code: Final = AUTHENTICATION_FAILED

    def __init__(self) -> None:
        super().__init__(AUTHENTICATION_FAILED)

    def __repr__(self) -> str:
        return f"AuthError(code={AUTHENTICATION_FAILED!r})"


@dataclass(frozen=True, slots=True)
class PresentedCredential:
    """已解析出的明文凭据；``repr`` 隐藏 token。

    直接构造与 :func:`parse_credential` 共用同一套 token 校验：非 ``str``、空串、
    含非可见 ASCII 字符或超过 :data:`MAX_CREDENTIAL_BYTES` 一律固定 ``AuthError``
    （消息与 ``repr`` 都不含 token）。
    """

    token: str = field(repr=False)

    def __post_init__(self) -> None:
        # 复用解析路径的校验，避免直接构造绕过 header 解析。
        _check_credential(self.token)

    def __repr__(self) -> str:
        return "PresentedCredential(token=<hidden>)"


@runtime_checkable
class Verifier(Protocol):
    """认证桥接只要求这一个方法的鸭子类型。"""

    def verify(self, presented: object) -> object: ...


def _reject() -> AuthError:
    return AuthError()


def _check_header_name(name: object) -> str:
    if not isinstance(name, str) or _CONTROL_RE.search(name):
        raise _reject()
    if _HEADER_NAME_RE.fullmatch(name) is None:
        raise _reject()
    return name.lower()


def _check_credential(token: object) -> str:
    if not isinstance(token, str):
        raise _reject()
    if len(token) > MAX_CREDENTIAL_BYTES:
        raise _reject()
    if _CREDENTIAL_RE.fullmatch(token) is None:
        raise _reject()
    return token


def _parse_bearer(value: str) -> str:
    scheme, separator, token = value.partition(" ")
    if not separator or scheme.lower() != _BEARER_SCHEME:
        raise _reject()
    # 多个空格、首尾空白、控制字符都会让 token 不满足可见 ASCII 规则。
    return _check_credential(token)


def _iter_pairs(headers: object) -> Iterable[tuple[str, str]]:
    if isinstance(headers, (str, bytes, bytearray)) or isinstance(headers, dict):
        raise _reject()
    if not isinstance(headers, Iterable):
        raise _reject()
    for pair in headers:
        if not isinstance(pair, _PAIR_TYPES) or len(pair) != 2:
            raise _reject()
        name, value = pair
        if not isinstance(name, str) or not isinstance(value, str):
            raise _reject()
        if _CONTROL_RE.search(value):
            raise _reject()
        yield _check_header_name(name), value


def parse_credential(headers: object) -> PresentedCredential:
    """从 header 对序列解析出唯一凭据；任何异常形态都固定拒绝。

    ``headers`` 是鸭子类型：自定义 ``__iter__`` / ``__len__`` / 元组解包等抛出的
    任何普通 :class:`Exception` 都折叠成固定 :class:`AuthError`（``from None``，
    不回显异常内容）。``BaseException``（如 ``KeyboardInterrupt``）不吞。
    """
    try:
        return _parse_pairs(headers)
    except AuthError:
        raise
    except Exception:
        raise _reject() from None


def _parse_pairs(headers: object) -> PresentedCredential:
    authorization: str | None = None
    api_key: str | None = None
    for name, value in _iter_pairs(headers):
        if name not in _RELEVANT_HEADERS:
            continue
        if name == AUTHORIZATION_HEADER:
            if authorization is None:
                authorization = value
            elif authorization != value:
                raise _reject()
        elif api_key is None:
            api_key = value
        elif api_key != value:
            raise _reject()

    from_authorization = _parse_bearer(authorization) if authorization is not None else None
    from_header = _check_credential(api_key) if api_key is not None else None

    if from_authorization is None and from_header is None:
        raise _reject()
    if from_authorization is not None and from_header is not None:
        if not hmac.compare_digest(from_authorization, from_header):
            raise _reject()
    token = from_authorization if from_authorization is not None else from_header
    return PresentedCredential(token=token)  # type: ignore[arg-type]


def authenticate(headers: object, service: object) -> object:
    """解析凭据后调用 ``service.verify``；所有失败折叠为固定认证错误。"""
    credential = parse_credential(headers)
    verify = getattr(service, "verify", None)
    if not callable(verify):
        raise _reject()
    try:
        return verify(credential.token)
    except Exception:
        raise _reject() from None

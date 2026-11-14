"""媒体签名纯函数：HMAC-SHA256 签名/验签、到期与路径约束。

边界：

* 只做字符串/字节计算：不注册任何读取端点、不读写媒体、不查询数据库、不生成
  图片记录、不派生 Host；
* 密钥固定 32 字节；签名绑定固定版本标签 + 图片 ID + ``exp``，输出 URL-safe
  base64（无填充）并用 :func:`hmac.compare_digest` 恒时比较；
* 图片 ID 必须是 32 位小写十六进制，路径前缀固定 ``/media/images/``，因此
  ``..``、``%2e``、绝对路径、额外查询参数与片段一律拒绝；
* 公网基址必须是 HTTPS，且拒绝 userinfo/query/fragment；显式端口只允许
  1..65535 的规范十进制写法；
* ``exp`` 是真正的正整数 ``int`` 且不超过 :data:`MAX_EXP`：该上限与
  :func:`parse_media_path` 的解析上限同源，保证任何可签的 ``exp`` 都可被解析；
  验签时的 ``now`` 同样必须是 ``0..MAX_EXP`` 内的真正 ``int``；
* 错误只带固定 code，不包含输入内容。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
from typing import Final

__all__ = [
    "EXPIRED",
    "INVALID_INPUT",
    "INVALID_SIGNATURE",
    "KEY_BYTES",
    "MAX_EXP",
    "MEDIA_PATH_PREFIX",
    "MediaSignatureError",
    "SIGNATURE_VERSION",
    "build_media_path",
    "build_media_url",
    "normalize_public_base_url",
    "parse_media_path",
    "sign_image_id",
    "verify_image_id",
    "verify_media_path",
]

KEY_BYTES: Final = 32
SIGNATURE_VERSION: Final = "media.image.v1"
MEDIA_PATH_PREFIX: Final = "/media/images/"

# 可签/可解析的 ``exp`` 上限（含）：19 位十进制整数。解析正则与签名校验共用
# 同一个上限，因此不存在“签得出、解不回”的 ``exp``。
MAX_EXP: Final = 10**19 - 1
_EXP_DIGITS: Final = len(str(MAX_EXP))

INVALID_INPUT: Final = "invalid_input"
INVALID_SIGNATURE: Final = "invalid_signature"
EXPIRED: Final = "expired"
ERROR_CODES: Final = frozenset({INVALID_INPUT, INVALID_SIGNATURE, EXPIRED})

_IMAGE_ID_RE = re.compile(r"\A[0-9a-f]{32}\Z")
_SIGNATURE_RE = re.compile(r"\A[A-Za-z0-9_-]{43}\Z")
_EXP_RE = re.compile(rf"\A[1-9][0-9]{{0,{_EXP_DIGITS - 1}}}\Z")
_HOST_RE = re.compile(
    r"\A[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::[0-9]{1,5})?\Z"
)
# 端口只接受规范十进制：无前导零、1..65535（范围在函数里再校验）。
_PORT_RE = re.compile(r"\A[1-9][0-9]{0,4}\Z")
_PORT_MIN: Final = 1
_PORT_MAX: Final = 65535
_SEGMENT_RE = re.compile(r"\A[A-Za-z0-9._~-]+\Z")
_UNSAFE_CHARS_RE = re.compile(r"[\x00-\x20\x7f]")


class MediaSignatureError(ValueError):
    """固定 code 的媒体签名错误；消息与 repr 只含 code。"""

    def __init__(self, code: str) -> None:
        resolved = code if code in ERROR_CODES else INVALID_INPUT
        self.code = resolved
        super().__init__(resolved)

    def __repr__(self) -> str:
        return f"MediaSignatureError(code={self.code!r})"


def _fail(code: str = INVALID_INPUT) -> MediaSignatureError:
    return MediaSignatureError(code)


def _require_key(key: object) -> bytes:
    if type(key) is not bytes or len(key) != KEY_BYTES:
        raise _fail()
    return key


def _require_image_id(value: object) -> str:
    if not isinstance(value, str) or _IMAGE_ID_RE.fullmatch(value) is None:
        raise _fail()
    return value


def _require_exp(value: object) -> int:
    # ``type(...) is int`` 排除 bool；上限与 :func:`parse_media_path` 同源。
    if type(value) is not int or value <= 0 or value > MAX_EXP:
        raise _fail()
    return value


def _is_valid_port(text: str) -> bool:
    if _PORT_RE.fullmatch(text) is None:
        return False
    return _PORT_MIN <= int(text) <= _PORT_MAX


def _signature_bytes(image_id: str, exp: int) -> bytes:
    return b"\x00".join(
        (
            SIGNATURE_VERSION.encode("ascii"),
            image_id.encode("ascii"),
            str(exp).encode("ascii"),
        )
    )


def sign_image_id(key: object, image_id: object, exp: object) -> str:
    clean_id = _require_image_id(image_id)
    clean_exp = _require_exp(exp)
    digest = hmac.new(
        _require_key(key), _signature_bytes(clean_id, clean_exp), hashlib.sha256
    ).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def verify_image_id(
    key: object,
    image_id: object,
    exp: object,
    signature: object,
) -> None:
    expected = sign_image_id(key, image_id, exp)
    if not isinstance(signature, str) or _SIGNATURE_RE.fullmatch(signature) is None:
        raise _fail(INVALID_SIGNATURE)
    if not hmac.compare_digest(expected, signature):
        raise _fail(INVALID_SIGNATURE)


def build_media_path(key: object, image_id: object, exp: object) -> str:
    """生成纯相对路径（不含主机名/协议，不派生 Host）。"""
    clean_id = _require_image_id(image_id)
    clean_exp = _require_exp(exp)
    signature = sign_image_id(key, clean_id, clean_exp)
    return f"{MEDIA_PATH_PREFIX}{clean_id}?exp={clean_exp}&sig={signature}"


def normalize_public_base_url(value: object) -> str:
    """校验并规范化 HTTPS 公网基址（拒绝 userinfo/query/fragment）。"""
    if not isinstance(value, str) or not value:
        raise _fail()
    if _UNSAFE_CHARS_RE.search(value) is not None:
        raise _fail()
    if not value.startswith("https://"):
        raise _fail()
    rest = value[len("https://") :]
    if not rest or "@" in rest or "?" in rest or "#" in rest:
        raise _fail()
    host, separator, path = rest.partition("/")
    if _HOST_RE.fullmatch(host) is None or ".." in host:
        raise _fail()
    _, colon, port_text = host.partition(":")
    if colon and not _is_valid_port(port_text):
        raise _fail()
    if separator:
        if not path:
            # 允许并规范化单个尾部斜杠。
            return f"https://{host.lower()}"
        for segment in path.split("/"):
            if _SEGMENT_RE.fullmatch(segment) is None:
                raise _fail()
            if segment in {".", ".."}:
                raise _fail()
        return f"https://{host.lower()}/{path}"
    return f"https://{host.lower()}"


def build_media_url(public_base_url: object, key: object, image_id: object, exp: object) -> str:
    base = normalize_public_base_url(public_base_url)
    return base + build_media_path(key, image_id, exp)


def parse_media_path(path: object) -> tuple[str, int, str]:
    """拆解签名路径；任何非固定形态（穿越/额外参数/非法 ID）都拒绝。"""
    if not isinstance(path, str) or not path:
        raise _fail()
    if _UNSAFE_CHARS_RE.search(path) is not None or "#" in path:
        raise _fail()
    location, separator, query = path.partition("?")
    if not separator or not location.startswith(MEDIA_PATH_PREFIX):
        raise _fail()
    image_id = location[len(MEDIA_PATH_PREFIX) :]
    if _IMAGE_ID_RE.fullmatch(image_id) is None:
        raise _fail()
    fields: dict[str, str] = {}
    for part in query.split("&"):
        name, equals, value = part.partition("=")
        if not equals or name in fields:
            raise _fail()
        fields[name] = value
    if set(fields) != {"exp", "sig"}:
        raise _fail()
    exp_text = fields["exp"]
    if _EXP_RE.fullmatch(exp_text) is None:
        raise _fail()
    if _SIGNATURE_RE.fullmatch(fields["sig"]) is None:
        raise _fail()
    return image_id, int(exp_text), fields["sig"]


def verify_media_path(key: object, path: object, *, now: object) -> str:
    """验签并检查到期；返回图片 ID。先验签再判到期。

    ``now`` 必须是真正的 ``int``（排 bool）且在 ``0..MAX_EXP`` 内：负值或超出
    ``MAX_EXP`` 的时刻无法与可签 ``exp`` 处于同一时间域，统一固定拒绝。
    """
    image_id, exp, signature = parse_media_path(path)
    verify_image_id(key, image_id, exp, signature)
    if type(now) is not int:
        raise _fail()
    seconds = int(now)  # type: ignore[call-overload]
    if seconds < 0 or seconds > MAX_EXP:
        raise _fail()
    if exp <= seconds:
        raise _fail(EXPIRED)
    return image_id

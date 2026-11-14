"""受限 ``multipart/form-data`` 解析（纯标准库，纯内存，无磁盘/网络/DB）。

边界：

* 只解析调用方**已完整读入内存**且已按 ``MAX_BODY_BYTES`` 限制过大小的请求体；
  不写 DB、不写磁盘、不做任何文件系统操作，也不保存临时文件；
* 只接受 ``Content-Type: multipart/form-data`` 且必须带显式 ``boundary``；
  boundary 缺省/重复/超长/含非可见 ASCII 字符一律固定拒绝；
* 分片头只接受单行 ``name: value``：禁止折行、重复头、非 ASCII 头名与控制
  字符值；``content-disposition`` 必须是 ``form-data`` 且带受限 ``name``；
* 分片体保持原始 ``bytes``，不在本模块解码文本、不校验图片内容、不打印任何
  文件名或内容；
* 空 ``filename=""``（浏览器未选择文件）归一化为文本分片，由调用方决定语义；
* 所有失败只抛固定 :class:`MultipartError`（``invalid_request``），消息与
  ``repr`` 都不含请求内容。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Final

from app.api.errors import INVALID_REQUEST

__all__ = [
    "FORM_DATA",
    "FormPart",
    "MAX_BOUNDARY_CHARS",
    "MAX_NAME_CHARS",
    "MAX_PARTS",
    "MultipartError",
    "parse_multipart",
]

FORM_DATA: Final = "multipart/form-data"
MAX_BOUNDARY_CHARS: Final = 70
MAX_NAME_CHARS: Final = 64
MAX_PARTS: Final = 64

_CONTROL_RE: Final = re.compile(r"[\x00-\x1f\x7f]")
_VISIBLE_ASCII_RE: Final = re.compile(r"\A[\x21-\x7e]+\Z")
_FIELD_NAME_RE: Final = re.compile(r"\A[\x21-\x7e]{1,%d}\Z" % MAX_NAME_CHARS)
_HEADER_NAME_RE: Final = re.compile(r"\A[A-Za-z0-9!#$%&'*+.^_`|~-]+\Z")


class MultipartError(ValueError):
    """固定 400 解析错误：消息与 ``repr`` 都只有固定 code。"""

    code: Final = INVALID_REQUEST

    def __init__(self) -> None:
        super().__init__(INVALID_REQUEST)

    def __repr__(self) -> str:
        return f"MultipartError(code={INVALID_REQUEST!r})"


def _reject() -> MultipartError:
    return MultipartError()


@dataclass(frozen=True, slots=True)
class FormPart:
    """一个已解析分片；文件名/内容不进入 ``repr``。"""

    name: str
    filename: str | None = field(default=None, repr=False)
    mime: str | None = field(default=None, repr=False)
    data: bytes = field(default=b"", repr=False)

    @property
    def is_file(self) -> bool:
        """带非空 ``filename`` 的分片才视为文件上传。"""
        return self.filename is not None

    def __repr__(self) -> str:
        return (
            f"FormPart(name={self.name!r}, is_file={self.is_file!r}, "
            f"size={len(self.data)!r})"
        )


def parse_multipart(
    content_type: object,
    body: object,
    *,
    max_parts: int = MAX_PARTS,
) -> tuple[FormPart, ...]:
    """解析 multipart 请求体；任何结构问题都固定 :class:`MultipartError`。"""
    media_type, params = _parse_parameters(content_type)
    if media_type.lower() != FORM_DATA:
        raise _reject()
    boundary = params.get("boundary")
    if boundary is None or not _VISIBLE_ASCII_RE.fullmatch(boundary):
        raise _reject()
    if len(boundary) > MAX_BOUNDARY_CHARS:
        raise _reject()
    if type(body) is not bytes:
        raise _reject()
    delimiter = b"--" + boundary.encode("ascii")
    if not body.startswith(delimiter):
        raise _reject()

    parts: list[FormPart] = []
    position = len(delimiter)
    while True:
        if body[position : position + 2] == b"--":
            return tuple(parts)
        if body[position : position + 2] != b"\r\n":
            raise _reject()
        position += 2
        end = body.find(b"\r\n" + delimiter, position)
        if end < 0:
            raise _reject()
        if len(parts) >= max_parts:
            raise _reject()
        parts.append(_parse_part(body[position:end]))
        position = end + 2 + len(delimiter)


def _parse_part(chunk: bytes) -> FormPart:
    if chunk.startswith(b"\r\n"):
        header_block, data = b"", chunk[2:]
    else:
        split_at = chunk.find(b"\r\n\r\n")
        if split_at < 0:
            raise _reject()
        header_block, data = chunk[:split_at], chunk[split_at + 4 :]
    headers = _parse_headers(header_block)
    disposition = headers.get("content-disposition")
    if disposition is None:
        raise _reject()
    disposition_type, params = _parse_parameters(disposition)
    if disposition_type.lower() != "form-data":
        raise _reject()
    name = params.get("name")
    if name is None or _FIELD_NAME_RE.fullmatch(name) is None:
        raise _reject()
    filename = params.get("filename")
    if filename is not None and _CONTROL_RE.search(filename) is not None:
        raise _reject()
    # 浏览器未选择文件时发送 ``filename=""``：归一化为文本分片。
    mime = headers.get("content-type")
    return FormPart(name=name, filename=filename or None, mime=mime, data=data)


def _parse_headers(block: bytes) -> dict[str, str]:
    headers: dict[str, str] = {}
    if not block:
        return headers
    for raw_line in block.split(b"\r\n"):
        if not raw_line or raw_line[:1] in (b" ", b"\t"):
            # 空头行与折行（obsolete folding）一律拒绝。
            raise _reject()
        name_bytes, separator, value_bytes = raw_line.partition(b":")
        if not separator:
            raise _reject()
        try:
            header_name = name_bytes.strip().decode("ascii").lower()
            header_value = value_bytes.strip().decode("latin-1")
        except UnicodeDecodeError:
            raise _reject() from None
        if _HEADER_NAME_RE.fullmatch(header_name) is None or header_name in headers:
            raise _reject()
        if _CONTROL_RE.search(header_value) is not None:
            raise _reject()
        headers[header_name] = header_value
    return headers


def _parse_parameters(value: object) -> tuple[str, dict[str, str]]:
    """解析 ``main; key=value; key="quoted"`` 形式；重复/畸形参数拒绝。"""
    if not isinstance(value, str):
        raise _reject()
    pieces = value.split(";")
    main = pieces[0].strip()
    if not main or _CONTROL_RE.search(main) is not None:
        raise _reject()
    params: dict[str, str] = {}
    for raw in pieces[1:]:
        text = raw.strip()
        if not text:
            continue
        key, separator, item = text.partition("=")
        if not separator:
            raise _reject()
        key = key.strip().lower()
        if not key or key in params:
            raise _reject()
        params[key] = _unquote(item.strip())
    return main, params


def _unquote(value: str) -> str:
    if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
        inner = value[1:-1]
        result: list[str] = []
        index = 0
        while index < len(inner):
            char = inner[index]
            if char == "\\" and index + 1 < len(inner):
                result.append(inner[index + 1])
                index += 2
                continue
            if char == '"':
                raise _reject()
            result.append(char)
            index += 1
        return "".join(result)
    if '"' in value:
        raise _reject()
    return value

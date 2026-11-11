"""签名无关的受限 JSON/TXT 解码与候选对象提取（零网络、零日志）。

硬约束：

* 只接受 UTF-8 / UTF-8-SIG；超过 ``max_bytes``、非法编码、非法 JSON、
  根不是 object/array 都转为固定 :class:`ImportFailure`（不携带原始异常）；
* 只从根对象/数组、固定封套键 ``accounts`` / ``items`` / ``data`` 中找记录，
  封套最多嵌套 ``max_depth`` 层；
* 只有含根 ``access_token`` / ``accessToken`` 或 object 型 ``credentials``
  的对象才算候选；**同一对象既是候选又含已知封套时，两者都保留**（先登记
  候选，再仅遍历这些已知封套），从而支持同文件混合；**绝不**递归未知键、
  绝不按任意字段猜 token；
* 候选数超过 ``max_candidates`` 是硬错误，不截断、不静默丢弃。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from app.imports.models import (
    ERROR_CANDIDATE_LIMIT_EXCEEDED,
    ERROR_DEPTH_EXCEEDED,
    ERROR_EMPTY_INPUT,
    ERROR_INVALID_ENCODING,
    ERROR_INVALID_JSON,
    ERROR_INVALID_ROOT,
    ERROR_TOO_LARGE,
    ImportFailure,
    ImportLimits,
    RawRecord,
    DEFAULT_LIMITS,
)

__all__ = [
    "CANDIDATE_MARKER_KEYS",
    "WRAPPER_KEYS",
    "ExtractionResult",
    "decode_json",
    "decode_text",
    "extract_json",
    "extract_records",
]

WRAPPER_KEYS: Final = ("accounts", "items", "data")
CANDIDATE_MARKER_KEYS: Final = ("access_token", "accessToken")

_UTF8_BOM: Final = b"\xef\xbb\xbf"


def _check_size(data: object, limits: ImportLimits) -> bytes:
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise ImportFailure(ERROR_INVALID_ENCODING)
    raw = bytes(data)
    if not raw:
        raise ImportFailure(ERROR_EMPTY_INPUT)
    if len(raw) > limits.max_bytes:
        raise ImportFailure(ERROR_TOO_LARGE)
    return raw


def _decode_utf8(raw: bytes) -> str:
    try:
        if raw.startswith(_UTF8_BOM):
            return raw.decode("utf-8-sig")
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ImportFailure(ERROR_INVALID_ENCODING) from None


def decode_text(data: object, limits: ImportLimits = DEFAULT_LIMITS) -> str:
    """仅 UTF-8 / UTF-8-SIG（TXT 用；空内容由调用方决定语义）。"""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise ImportFailure(ERROR_INVALID_ENCODING)
    raw = bytes(data)
    if len(raw) > limits.max_bytes:
        raise ImportFailure(ERROR_TOO_LARGE)
    return _decode_utf8(raw)


def decode_json(data: object, limits: ImportLimits = DEFAULT_LIMITS) -> object:
    """受限 JSON 解码；根必须是 object 或 array。"""
    raw = _check_size(data, limits)
    text = _decode_utf8(raw)
    try:
        value = json.loads(text)
    except (json.JSONDecodeError, ValueError, RecursionError):
        raise ImportFailure(ERROR_INVALID_JSON) from None
    if not isinstance(value, (Mapping, list)):
        raise ImportFailure(ERROR_INVALID_ROOT)
    return value


@dataclass(frozen=True, slots=True)
class ExtractionResult:
    """提取结果；不保存原始字节或真实文件路径。"""

    records: tuple[RawRecord, ...]
    skipped: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(self, "records", tuple(self.records))
        if type(self.skipped) is not int or self.skipped < 0:
            raise ValueError("skipped 必须是非负整数")


def _is_candidate(value: Mapping[str, Any]) -> bool:
    if any(key in value for key in CANDIDATE_MARKER_KEYS):
        return True
    credentials = value.get("credentials")
    return isinstance(credentials, Mapping)


class _Collector:
    __slots__ = ("limits", "records", "skipped")

    def __init__(self, limits: ImportLimits) -> None:
        self.limits = limits
        self.records: list[RawRecord] = []
        self.skipped = 0

    def _depth_ok(self, depth: int) -> None:
        if depth > self.limits.max_depth:
            raise ImportFailure(ERROR_DEPTH_EXCEEDED)

    def walk_root(self, value: object) -> None:
        if isinstance(value, Mapping):
            self._walk_object(value, depth=0, path="$")
        elif isinstance(value, list):
            self._walk_list(value, depth=0, path="$")
        else:  # decode_json 已保证；这里是防御性分支
            raise ImportFailure(ERROR_INVALID_ROOT)

    def _walk_list(self, values: list[Any], depth: int, path: str) -> None:
        self._depth_ok(depth)
        for index, item in enumerate(values):
            item_path = f"{path}[{index}]"
            if isinstance(item, Mapping):
                self._walk_object(item, depth=depth, path=item_path)
            elif isinstance(item, list):
                self._walk_list(item, depth=depth + 1, path=item_path)
            else:
                # 标量元素不是候选，也不做任何猜测。
                self.skipped += 1

    def _walk_object(self, value: Mapping[str, Any], depth: int, path: str) -> None:
        self._depth_ok(depth)
        is_candidate = _is_candidate(value)
        if is_candidate:
            if len(self.records) >= self.limits.max_candidates:
                # 硬错误：不截断、不返回部分结果。
                raise ImportFailure(ERROR_CANDIDATE_LIMIT_EXCEEDED)
            self.records.append(
                RawRecord(payload=value, index=len(self.records), path=path)
            )
        # 候选对象自身也保留封套遍历：同一文件混合封套与凭据时两边都生效。
        wrapper_found = False
        for key in WRAPPER_KEYS:
            if key not in value:
                continue
            wrapper_found = True
            child = value[key]
            child_path = f"{path}.{key}"
            if isinstance(child, Mapping):
                self._walk_object(child, depth=depth + 1, path=child_path)
            elif isinstance(child, list):
                self._walk_list(child, depth=depth + 1, path=child_path)
            else:
                self.skipped += 1
        if not wrapper_found and not is_candidate:
            # 未知键绝不递归；该对象只作为被忽略记录计数。
            self.skipped += 1


def extract_records(
    value: object, limits: ImportLimits = DEFAULT_LIMITS
) -> ExtractionResult:
    """从已解码的 JSON 值中受限提取候选对象。"""
    collector = _Collector(limits)
    collector.walk_root(value)
    return ExtractionResult(records=tuple(collector.records), skipped=collector.skipped)


def extract_json(
    data: object, limits: ImportLimits = DEFAULT_LIMITS
) -> ExtractionResult:
    """解码 + 提取（不保存原文）。"""
    return extract_records(decode_json(data, limits), limits)

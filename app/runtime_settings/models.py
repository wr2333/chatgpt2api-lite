"""运行参数（Phase 5A）固定白名单模型：7 键、严格类型、固定安全错误。

边界（本模块零 I/O）：
* 只有固定 7 个键，**不接受任意 key**、任意 JSON 结构或模型目录；
* 内置默认值即 Phase 5A 定格值，缺失行回落到默认；
* 已保存值按严格 JSON 类型解析：整型键只接受真实 JSON int（``bool`` 拒绝），
  比例键只接受有限 JSON number（解析为 ``Decimal``；``bool``/字符串/``null``/
  数组/对象/非有限值拒绝），越界一律固定 :class:`RuntimeSettingsError`；
* UI 表单文本只接受 ASCII 十进制数字（无空白、正负号、指数），比例必须是
  有限十进制小数且在范围内；
* 序列化输出规范化 JSON 数字（int 原样、Decimal 去尾零且不用指数）；
* ``RuntimeSettings`` / ``RuntimeSettingsSnapshot`` 的 ``repr`` 不包含任何
  运行参数值，错误消息也不携带值、SQL 或 JSON 原文。
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

__all__ = [
    "INVALID_RUNTIME_SETTINGS",
    "RUNTIME_FORM_FIELDS",
    "RUNTIME_SETTING_KEYS",
    "RUNTIME_SETTING_SPECS",
    "RuntimeSettingSpec",
    "RuntimeSettings",
    "RuntimeSettingsError",
    "RuntimeSettingsSnapshot",
    "decode_runtime_settings",
    "encode_runtime_settings",
    "encode_runtime_value",
    "format_runtime_values",
    "parse_form_settings",
    "utc_now",
]

# 唯一固定的安全错误文本：绝不包含任何原始值、SQL 或 JSON 片段。
INVALID_RUNTIME_SETTINGS = "设置值无效"


class RuntimeSettingsError(Exception):
    """运行参数固定安全错误（不携带值、不记录输入）。"""


@dataclass(frozen=True, slots=True)
class RuntimeSettingSpec:
    """单个白名单键的静态定义（默认/范围是公开的定格常量）。"""

    key: str
    form_name: str
    label: str
    kind: str  # "int" | "decimal" | "enum"
    default: int | Decimal | str
    minimum: int | Decimal | None = None
    maximum: int | Decimal | None = None
    choices: tuple[str, ...] = ()


RUNTIME_SETTING_SPECS: tuple[RuntimeSettingSpec, ...] = (
    RuntimeSettingSpec(
        key="queue.max_concurrency",
        form_name="queue_max_concurrency",
        label="队列并发",
        kind="int",
        default=1,
        minimum=1,
        maximum=4,
    ),
    RuntimeSettingSpec(
        key="queue.capacity",
        form_name="queue_capacity",
        label="队列容量",
        kind="int",
        default=10,
        minimum=1,
        maximum=10_000,
    ),
    RuntimeSettingSpec(
        key="queue.max_wait_seconds",
        form_name="queue_max_wait_seconds",
        label="最大等待（秒）",
        kind="int",
        default=300,
        minimum=1,
        maximum=86_400,
    ),
    RuntimeSettingSpec(
        key="queue.retry_after_seconds",
        form_name="queue_retry_after_seconds",
        label="重试等待（秒）",
        kind="int",
        default=5,
        minimum=1,
        maximum=3_600,
    ),
    RuntimeSettingSpec(
        key="media.retention_days",
        form_name="media_retention_days",
        label="结果保留（天）",
        kind="int",
        default=30,
        minimum=1,
        maximum=3_650,
    ),
    RuntimeSettingSpec(
        key="accounts.refresh_interval_minutes",
        form_name="refresh_interval_minutes",
        label="账号巡检间隔（分钟）",
        kind="int",
        default=30,
        minimum=0,
        maximum=1440,
    ),
    RuntimeSettingSpec(
        key="routing.strategy",
        form_name="routing_strategy",
        label="路由策略",
        kind="enum",
        default="round_robin",
        choices=("round_robin", "fill"),
    ),
)

RUNTIME_SETTING_KEYS: tuple[str, ...] = tuple(spec.key for spec in RUNTIME_SETTING_SPECS)
RUNTIME_FORM_FIELDS: tuple[str, ...] = tuple(
    spec.form_name for spec in RUNTIME_SETTING_SPECS
)

_SPECS_BY_KEY = {spec.key: spec for spec in RUNTIME_SETTING_SPECS}
_SPECS_BY_FORM = {spec.form_name: spec for spec in RUNTIME_SETTING_SPECS}

# UI 文本只接受 ASCII 十进制数字：无空白、正负号、小数点（整型）、指数或分隔符。
_INT_TEXT_RE = re.compile(r"[0-9]{1,20}")
_DECIMAL_TEXT_RE = re.compile(r"[0-9]{1,19}(?:\.[0-9]{1,19})?")


@dataclass(frozen=True, slots=True)
class RuntimeSettings:
    """已校验的运行参数值（``repr`` 不含任何值）。"""

    queue_max_concurrency: int
    queue_capacity: int
    queue_max_wait_seconds: int
    queue_retry_after_seconds: int
    media_retention_days: int
    refresh_interval_minutes: int = 30
    routing_strategy: str = "round_robin"

    def __repr__(self) -> str:  # pragma: no cover - 仅用于隐藏值
        return "RuntimeSettings()"


@dataclass(frozen=True, slots=True)
class RuntimeSettingsSnapshot:
    """解析结果 + 每个键的来源（``saved`` 表示来自 SQLite 行）。"""

    values: RuntimeSettings
    saved_keys: frozenset[str]

    def __repr__(self) -> str:  # pragma: no cover - 仅用于隐藏值
        return "RuntimeSettingsSnapshot()"


def utc_now() -> str:
    """UTC ISO-8601（微秒精度，``Z`` 结尾），用于 ``settings.updated_at``。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _fail() -> RuntimeSettingsError:
    return RuntimeSettingsError(INVALID_RUNTIME_SETTINGS)


def _check_int(spec: RuntimeSettingSpec, value: int) -> int:
    if not (spec.minimum <= value <= spec.maximum):
        raise _fail()
    return value


def _check_decimal(spec: RuntimeSettingSpec, value: Decimal) -> Decimal:
    if not value.is_finite():
        raise _fail()
    if not (spec.minimum <= value <= spec.maximum):
        raise _fail()
    return value


def _reject_constant(_token: str) -> Any:
    """拒绝 JSON 里的 NaN/Infinity/-Infinity 常量。"""
    raise ValueError("non-finite number")


def _coerce_json_value(spec: RuntimeSettingSpec, value: object) -> int | Decimal | str:
    if spec.kind == "enum":
        if not isinstance(value, str) or value not in spec.choices:
            raise _fail()
        return value
    if spec.kind == "int":
        # 严格类型：bool 是 int 子类，必须先排除；float/字符串等同样拒绝。
        if type(value) is not int:
            raise _fail()
        return _check_int(spec, value)
    if isinstance(value, bool):
        raise _fail()
    if isinstance(value, int):
        return _check_decimal(spec, Decimal(value))
    if isinstance(value, Decimal):
        return _check_decimal(spec, value)
    raise _fail()


def _decode_saved_value(spec: RuntimeSettingSpec, raw: str) -> int | Decimal:
    if not isinstance(raw, str):
        raise _fail()
    try:
        decoded = json.loads(
            raw, parse_float=Decimal, parse_constant=_reject_constant
        )
    except (ValueError, TypeError, InvalidOperation, RecursionError):
        raise _fail() from None
    return _coerce_json_value(spec, decoded)


def decode_runtime_settings(rows: Mapping[str, str]) -> RuntimeSettingsSnapshot:
    """缺失行用内置默认；已有行的非法 JSON/类型/范围一律 fail-closed。

    未知键不参与解析（repository 的固定 SELECT 也不会返回它们）。
    """
    if not isinstance(rows, Mapping):
        raise _fail()
    values: dict[str, object] = {}
    saved: set[str] = set()
    for spec in RUNTIME_SETTING_SPECS:
        raw = rows.get(spec.key)
        if spec.key not in rows:
            values[spec.form_name] = spec.default
            continue
        values[spec.form_name] = _decode_saved_value(spec, raw)  # type: ignore[arg-type]
        saved.add(spec.key)
    return RuntimeSettingsSnapshot(
        values=RuntimeSettings(**values),  # type: ignore[arg-type]
        saved_keys=frozenset(saved),
    )


def _format_decimal(value: Decimal) -> str:
    """规范化十进制文本：去尾零、不使用指数记法。"""
    text = format(value.normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def encode_runtime_value(key: str, value: object) -> str:
    """把已校验的值序列化为规范化 JSON 文本（只用于固定白名单键）。"""
    spec = _SPECS_BY_KEY.get(key)
    if spec is None:
        raise _fail()
    if spec.kind == "enum":
        if not isinstance(value, str) or value not in spec.choices:
            raise _fail()
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if spec.kind == "int":
        if type(value) is not int:
            raise _fail()
        return str(_check_int(spec, value))
    if not isinstance(value, Decimal) or isinstance(value, bool):
        raise _fail()
    return _format_decimal(_check_decimal(spec, value))


def encode_runtime_settings(values: RuntimeSettings) -> dict[str, str]:
    """把 7 个值编码为 ``settings.key -> value_json``（键顺序固定）。"""
    if not isinstance(values, RuntimeSettings):
        raise _fail()
    return {
        spec.key: encode_runtime_value(spec.key, getattr(values, spec.form_name))
        for spec in RUNTIME_SETTING_SPECS
    }


def format_runtime_values(values: RuntimeSettings) -> dict[str, str]:
    """把 7 个值格式化为规范化文本（用于 UI 回显，与 JSON 数字一致）。"""
    encoded = encode_runtime_settings(values)
    return {
        spec.form_name: (
            str(getattr(values, spec.form_name))
            if spec.kind == "enum"
            else encoded[spec.key]
        )
        for spec in RUNTIME_SETTING_SPECS
    }


def _parse_int_text(spec: RuntimeSettingSpec, raw: str) -> int:
    if _INT_TEXT_RE.fullmatch(raw) is None:
        raise _fail()
    return _check_int(spec, int(raw))


def _parse_decimal_text(spec: RuntimeSettingSpec, raw: str) -> Decimal:
    if _DECIMAL_TEXT_RE.fullmatch(raw) is None:
        raise _fail()
    try:
        value = Decimal(raw)
    except InvalidOperation:  # pragma: no cover - 正则已保证可解析
        raise _fail() from None
    return _check_decimal(spec, value)


def parse_form_settings(payload: Mapping[str, object]) -> RuntimeSettings:
    """严格解析管理表单的 7 个文本字段（先全字段校验，再由 service 写库）。

    缺字段、未知字段、非字符串值、空白/符号/指数/非 ASCII 数字、越界与非有限
    比例一律 :class:`RuntimeSettingsError`，绝不回显输入。
    """
    if not isinstance(payload, Mapping):
        raise _fail()
    for name in payload:
        if name not in _SPECS_BY_FORM:
            raise _fail()
    values: dict[str, object] = {}
    for spec in RUNTIME_SETTING_SPECS:
        if spec.form_name not in payload:
            raise _fail()
        raw = payload[spec.form_name]
        if not isinstance(raw, str):
            raise _fail()
        if spec.kind == "enum":
            if raw not in spec.choices:
                raise _fail()
            values[spec.form_name] = raw
        elif spec.kind == "int":
            values[spec.form_name] = _parse_int_text(spec, raw)
        else:
            values[spec.form_name] = _parse_decimal_text(spec, raw)
    return RuntimeSettings(**values)  # type: ignore[arg-type]

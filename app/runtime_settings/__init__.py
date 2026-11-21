"""运行参数安全包（Phase 5A）。

本包只提供既有 ``settings`` 表的固定白名单持久化内核，不含 HTTP 路由、
页面渲染、网络、上游请求、账号凭据读取、加密或日志：

* ``models``：固定 6 键定义、严格 JSON 类型/范围校验、UI 文本解析与规范化
  序列化、固定安全错误（``repr`` 与错误不携带值）；
* ``repository``：固定 SELECT/UPSERT，只访问 ``settings`` 表，不开事务；
* ``service``：只读解析 + 全字段校验后单事务/SAVEPOINT 原子写入 6 键。

持久化成功不等于已执行：队列/媒体尚未接入，本包不声称并发、排队、清理或
签名 TTL 已实际生效；也不新增迁移或 audit action。
"""

from __future__ import annotations

from app.runtime_settings.models import (
    INVALID_RUNTIME_SETTINGS,
    RUNTIME_FORM_FIELDS,
    RUNTIME_SETTING_KEYS,
    RUNTIME_SETTING_SPECS,
    RuntimeSettingSpec,
    RuntimeSettings,
    RuntimeSettingsError,
    RuntimeSettingsSnapshot,
    decode_runtime_settings,
    encode_runtime_settings,
    encode_runtime_value,
    format_runtime_values,
    parse_form_settings,
    utc_now,
)
from app.runtime_settings.service import RuntimeSettingsService

__all__ = [
    "INVALID_RUNTIME_SETTINGS",
    "RUNTIME_FORM_FIELDS",
    "RUNTIME_SETTING_KEYS",
    "RUNTIME_SETTING_SPECS",
    "RuntimeSettingSpec",
    "RuntimeSettings",
    "RuntimeSettingsError",
    "RuntimeSettingsService",
    "RuntimeSettingsSnapshot",
    "decode_runtime_settings",
    "encode_runtime_settings",
    "encode_runtime_value",
    "format_runtime_values",
    "parse_form_settings",
    "utc_now",
]

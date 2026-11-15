"""Phase 2 导入：受限模型、固定安全码与安全预览记录。

本模块只有值对象与白名单常量，不做 I/O、不发起网络请求：

* 导入格式/解析模式/上限全部显式枚举，未知值拒绝；
* 错误与警告只使用固定 code，消息不含原始内容、字段值或异常文本；
* :class:`AccountCandidate` 复用 ``app.accounts`` 的安全模型（敏感字段
  ``repr=False``），本模块的包装对象也**不**把凭据或原始 bytes/path 放进
  ``repr``/消息；
* 预览记录只含结构性索引、固定路径、来源、固定原因码与丢弃计数。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Final

from app.accounts.models import AccountCandidate, SourceType

__all__ = [
    "DEFAULT_LIMITS",
    "DEFAULT_STAGING_TTL_SECONDS",
    "ERROR_CANDIDATE_LIMIT_EXCEEDED",
    "ERROR_CODES",
    "ERROR_DEPTH_EXCEEDED",
    "ERROR_EMPTY_INPUT",
    "ERROR_INVALID_ACCESS_TOKEN",
    "ERROR_INVALID_ENCODING",
    "ERROR_INVALID_JSON",
    "ERROR_INVALID_RECORD",
    "ERROR_INVALID_ROOT",
    "ERROR_MISSING_ACCESS_TOKEN",
    "ERROR_STAGED_IO",
    "ERROR_STAGED_NOT_FOUND",
    "ERROR_STAGING_PATH_INVALID",
    "ERROR_TOO_LARGE",
    "ERROR_INVALID_OPAQUE_ID",
    "ERROR_PREPARED_INVALID",
    "ERROR_PREVIEW_EXPIRED",
    "ERROR_SELECTION_INVALID",
    "ERROR_DUPLICATE_CONFLICT",
    "ERROR_COMMIT_FAILED",
    "ERROR_COMMIT_CONTRACT",
    "ERROR_PREVIEW_FAILED",
    "ERROR_STAGED_DELETE_FAILED",
    "ERROR_STAGING_FULL",
    "ERROR_STAGING_REQUIRED",
    "DUPLICATE_REASONS",
    "PREVIEW_STATES",
    "ImportCommitFailure",
    "ImportCommitResult",
    "ImportFailure",
    "ImportKind",
    "ImportLimits",
    "ImportPreview",
    "ImportedCandidate",
    "InvalidRecord",
    "INVALID_RECORD_CODES",
    "MAX_CANDIDATES",
    "MAX_IMPORT_BYTES",
    "MAX_PARSE_DEPTH",
    "MAX_STAGING_TOTAL_BYTES",
    "MAX_STAGING_TTL_SECONDS",
    "ParseMode",
    "ParseResult",
    "PreparedEntry",
    "PreparedImport",
    "PreviewRecord",
    "RawRecord",
    "WARNING_ACCOUNT_ID_INVALID",
    "WARNING_CODES",
    "WARNING_CREDENTIALS_IGNORED",
    "WARNING_DISABLED_NOT_BOOL",
    "WARNING_EMAIL_INVALID",
    "WARNING_ID_TOKEN_INVALID",
    "WARNING_JWT_SUB_IGNORED",
    "WARNING_PASSWORD_INVALID",
    "WARNING_PLAN_TYPE_INVALID",
    "WARNING_PROXY_INVALID",
    "WARNING_REFRESH_TOKEN_INVALID",
    "WARNING_STATUS_IGNORED",
]

# 定格上限（Phase 2）：8 MiB / 4 层容器 / 1000 个候选。
MAX_IMPORT_BYTES: Final = 8 * 1024 * 1024
MAX_PARSE_DEPTH: Final = 4
MAX_CANDIDATES: Final = 1000
DEFAULT_STAGING_TTL_SECONDS: Final = 3600
MAX_STAGING_TTL_SECONDS: Final = 3600
# imports 暂存目录**总容量**硬上限（Master 定格 32 MiB）：只允许调小。
MAX_STAGING_TOTAL_BYTES: Final = 32 * 1024 * 1024

ERROR_EMPTY_INPUT: Final = "empty_input"
ERROR_TOO_LARGE: Final = "too_large"
ERROR_INVALID_ENCODING: Final = "invalid_encoding"
ERROR_INVALID_JSON: Final = "invalid_json"
ERROR_INVALID_ROOT: Final = "invalid_root"
ERROR_DEPTH_EXCEEDED: Final = "depth_exceeded"
ERROR_CANDIDATE_LIMIT_EXCEEDED: Final = "candidate_limit_exceeded"
ERROR_MISSING_ACCESS_TOKEN: Final = "missing_access_token"
ERROR_INVALID_ACCESS_TOKEN: Final = "invalid_access_token"
ERROR_INVALID_RECORD: Final = "invalid_record"
ERROR_INVALID_OPAQUE_ID: Final = "invalid_opaque_id"
ERROR_STAGED_NOT_FOUND: Final = "staged_not_found"
ERROR_STAGED_IO: Final = "staged_io_error"
ERROR_STAGING_PATH_INVALID: Final = "staging_path_invalid"

# 预览/确认阶段（imports service）固定错误码。
ERROR_PREPARED_INVALID: Final = "prepared_invalid"
ERROR_PREVIEW_EXPIRED: Final = "preview_expired"
ERROR_SELECTION_INVALID: Final = "selection_invalid"
ERROR_DUPLICATE_CONFLICT: Final = "duplicate_conflict"
ERROR_COMMIT_FAILED: Final = "commit_failed"
ERROR_STAGING_REQUIRED: Final = "staging_required"
# 入库已提交但账户层返回不符合契约：固定错误，**不**声称未写入。
ERROR_COMMIT_CONTRACT: Final = "commit_contract_error"
# 预览阶段（只读查重/密码器）异常：固定安全失败，不含原始异常文本。
ERROR_PREVIEW_FAILED: Final = "preview_failed"
# 暂存目录总量超过硬上限（安全失败并删除半成品）。
ERROR_STAGING_FULL: Final = "staging_full"
# 已验证的暂存删除失败：不进入 DB 写入，固定安全错误。
ERROR_STAGED_DELETE_FAILED: Final = "staged_delete_failed"

ERROR_CODES: Final = frozenset(
    {
        ERROR_EMPTY_INPUT,
        ERROR_TOO_LARGE,
        ERROR_INVALID_ENCODING,
        ERROR_INVALID_JSON,
        ERROR_INVALID_ROOT,
        ERROR_DEPTH_EXCEEDED,
        ERROR_CANDIDATE_LIMIT_EXCEEDED,
        ERROR_MISSING_ACCESS_TOKEN,
        ERROR_INVALID_ACCESS_TOKEN,
        ERROR_INVALID_RECORD,
        ERROR_INVALID_OPAQUE_ID,
        ERROR_STAGED_NOT_FOUND,
        ERROR_STAGED_IO,
        ERROR_STAGING_PATH_INVALID,
        ERROR_PREPARED_INVALID,
        ERROR_PREVIEW_EXPIRED,
        ERROR_SELECTION_INVALID,
        ERROR_DUPLICATE_CONFLICT,
        ERROR_COMMIT_FAILED,
        ERROR_COMMIT_CONTRACT,
        ERROR_PREVIEW_FAILED,
        ERROR_STAGED_DELETE_FAILED,
        ERROR_STAGING_FULL,
        ERROR_STAGING_REQUIRED,
    }
)

# 预览状态：解析阶段只产生 valid/invalid，重复由 import service 补。
PREVIEW_STATES: Final = frozenset({"valid", "duplicate", "invalid"})

# 重复依据只用固定安全码（不回传值/数据库 ID）。
DUPLICATE_REASONS: Final = frozenset({"account_id", "jwt_sub", "email", "batch"})

# 记录级无效原因（固定，不含值）。
INVALID_RECORD_CODES: Final = frozenset(
    {
        ERROR_MISSING_ACCESS_TOKEN,
        ERROR_INVALID_ACCESS_TOKEN,
        ERROR_INVALID_RECORD,
    }
)

WARNING_REFRESH_TOKEN_INVALID: Final = "refresh_token_invalid"
WARNING_ID_TOKEN_INVALID: Final = "id_token_invalid"
WARNING_EMAIL_INVALID: Final = "email_invalid"
WARNING_PASSWORD_INVALID: Final = "password_invalid"
WARNING_ACCOUNT_ID_INVALID: Final = "account_id_invalid"
WARNING_PLAN_TYPE_INVALID: Final = "plan_type_invalid"
WARNING_PROXY_INVALID: Final = "proxy_invalid"
WARNING_DISABLED_NOT_BOOL: Final = "disabled_not_bool"
WARNING_STATUS_IGNORED: Final = "status_ignored"
WARNING_JWT_SUB_IGNORED: Final = "jwt_sub_ignored"
WARNING_CREDENTIALS_IGNORED: Final = "credentials_ignored"

WARNING_CODES: Final = frozenset(
    {
        WARNING_REFRESH_TOKEN_INVALID,
        WARNING_ID_TOKEN_INVALID,
        WARNING_EMAIL_INVALID,
        WARNING_PASSWORD_INVALID,
        WARNING_ACCOUNT_ID_INVALID,
        WARNING_PLAN_TYPE_INVALID,
        WARNING_PROXY_INVALID,
        WARNING_DISABLED_NOT_BOOL,
        WARNING_STATUS_IGNORED,
        WARNING_JWT_SUB_IGNORED,
        WARNING_CREDENTIALS_IGNORED,
    }
)

_SAFE_MESSAGES: Final[dict[str, str]] = {
    ERROR_EMPTY_INPUT: "导入内容为空",
    ERROR_TOO_LARGE: "导入内容超过大小上限",
    ERROR_INVALID_ENCODING: "导入内容不是 UTF-8 编码",
    ERROR_INVALID_JSON: "导入内容不是合法 JSON",
    ERROR_INVALID_ROOT: "JSON 根必须是对象或数组",
    ERROR_DEPTH_EXCEEDED: "数据结构层级超过上限",
    ERROR_CANDIDATE_LIMIT_EXCEEDED: "候选数量超过上限",
    ERROR_MISSING_ACCESS_TOKEN: "记录缺少 access token",
    ERROR_INVALID_ACCESS_TOKEN: "记录中的 access token 非法",
    ERROR_INVALID_RECORD: "记录无法安全规范化",
    ERROR_INVALID_OPAQUE_ID: "临时导入 ID 非法",
    ERROR_STAGED_NOT_FOUND: "临时导入不存在",
    ERROR_STAGED_IO: "临时导入读写失败",
    ERROR_STAGING_PATH_INVALID: "临时导入路径非法",
    ERROR_PREPARED_INVALID: "导入准备对象无效，请重新预览",
    ERROR_PREVIEW_EXPIRED: "预览已过期或绑定已变更，请重新预览",
    ERROR_SELECTION_INVALID: "所选记录不可导入，请重新选择",
    ERROR_DUPLICATE_CONFLICT: "预览后出现新的重复账号，请重新预览",
    ERROR_COMMIT_FAILED: "导入入库失败，未写入任何账号",
    ERROR_STAGING_REQUIRED: "该操作需要有效的暂存导入",
    ERROR_COMMIT_CONTRACT: "入库已完成但返回结果异常，请核对账号列表",
    ERROR_PREVIEW_FAILED: "导入预览失败，请重新准备",
    ERROR_STAGING_FULL: "导入暂存区容量已达上限",
    ERROR_STAGED_DELETE_FAILED: "暂存导入删除失败，未执行入库",
}

_SAFE_PATH_RE = re.compile(r"^\$(?:\.(?:accounts|items|data)|\[\d+\])*$")


class ImportFailure(Exception):
    """安全失败：只暴露固定 code 与固定消息，不携带原始异常/内容。"""

    def __init__(self, code: str) -> None:
        safe_code = code if code in ERROR_CODES else ERROR_INVALID_RECORD
        self.code = safe_code
        super().__init__(_SAFE_MESSAGES[safe_code])

    def __repr__(self) -> str:
        return f"ImportFailure(code={self.code!r})"


class ImportCommitFailure(ImportFailure):
    """确认/入库失败：只携带固定 code 与固定消息，无候选/路径/异常文本。"""

    def __repr__(self) -> str:
        return f"ImportCommitFailure(code={self.code!r})"


class ImportKind(str, Enum):
    CPA = "cpa"
    SUB2API = "sub2api"
    GENERIC_JSON = "generic_json"
    TXT = "txt"
    SESSION = "session"
    CODEX = "codex"

    @classmethod
    def parse(cls, value: object) -> "ImportKind":
        if isinstance(value, cls):
            return value
        try:
            return cls(value)
        except (TypeError, ValueError):
            raise ValueError("导入格式不在白名单") from None

    @property
    def default_source_type(self) -> SourceType:
        return _KIND_SOURCE_TYPES[self]


_KIND_SOURCE_TYPES: Final[dict[ImportKind, SourceType]] = {
    ImportKind.CPA: SourceType.CPA,
    ImportKind.SUB2API: SourceType.SUB2API,
    ImportKind.GENERIC_JSON: SourceType.GENERIC_JSON,
    ImportKind.TXT: SourceType.TXT,
    ImportKind.SESSION: SourceType.SESSION,
    ImportKind.CODEX: SourceType.CODEX,
}


class ParseMode(str, Enum):
    AUTO = "auto"
    CPA = "cpa"
    SUB2API = "sub2api"
    GENERIC_JSON = "generic_json"

    @classmethod
    def parse(cls, value: object) -> "ParseMode":
        if isinstance(value, cls):
            return value
        try:
            return cls(value)
        except (TypeError, ValueError):
            raise ValueError("解析模式不在白名单") from None


@dataclass(frozen=True, slots=True)
class ImportLimits:
    """导入硬上限：默认值 = 最大值，只允许调小以便测试/更严格的部署。"""

    max_bytes: int = MAX_IMPORT_BYTES
    max_depth: int = MAX_PARSE_DEPTH
    max_candidates: int = MAX_CANDIDATES

    def __post_init__(self) -> None:
        for name, value, upper in (
            ("max_bytes", self.max_bytes, MAX_IMPORT_BYTES),
            ("max_depth", self.max_depth, MAX_PARSE_DEPTH),
            ("max_candidates", self.max_candidates, MAX_CANDIDATES),
        ):
            if type(value) is not int or not 1 <= value <= upper:
                raise ValueError(f"{name} 必须是 1..{upper} 的整数")


DEFAULT_LIMITS: Final = ImportLimits()


@dataclass(frozen=True, slots=True)
class RawRecord:
    """extractor 的输出：原始记录只用于 adapter 内部消费。

    ``payload`` 的 ``repr`` 被隐藏，异常/调试输出不会带出凭据值；``path``
    只由固定封套键与数字索引组成。
    """

    payload: Mapping[str, Any] = field(repr=False)
    index: int
    path: str

    def __post_init__(self) -> None:
        if not isinstance(self.payload, Mapping):
            raise ValueError("RawRecord payload 必须是 object")
        if type(self.index) is not int or self.index < 0:
            raise ValueError("RawRecord index 必须是非负整数")
        if _SAFE_PATH_RE.fullmatch(self.path) is None:
            raise ValueError("RawRecord path 含非结构性内容")


@dataclass(frozen=True, slots=True)
class ImportedCandidate:
    """规范化候选 + 安全元数据；候选对象本身不出现在 ``repr``。"""

    candidate: AccountCandidate = field(repr=False)
    index: int
    path: str
    source_type: SourceType
    warnings: tuple[str, ...] = ()
    discarded_field_count: int = 0
    discarded_categories: tuple[str, ...] = ()
    unknown_discarded_count: int = 0

    def __post_init__(self) -> None:
        if type(self.index) is not int or self.index < 0:
            raise ValueError("候选 index 必须是非负整数")
        if _SAFE_PATH_RE.fullmatch(self.path) is None:
            raise ValueError("候选 path 含非结构性内容")
        source = SourceType.parse(self.source_type)
        object.__setattr__(self, "source_type", source)
        if source is not self.candidate.source_type:
            raise ValueError("候选来源类型不一致")
        warnings = tuple(dict.fromkeys(self.warnings))
        if any(code not in WARNING_CODES for code in warnings):
            raise ValueError("警告码不在白名单")
        object.__setattr__(self, "warnings", warnings)
        categories = tuple(sorted(set(self.discarded_categories)))
        object.__setattr__(self, "discarded_categories", categories)
        for name in ("discarded_field_count", "unknown_discarded_count"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} 必须是非负整数")

    @property
    def warning_count(self) -> int:
        return len(self.warnings)


@dataclass(frozen=True, slots=True)
class InvalidRecord:
    """安全无效记录：只有索引/路径/固定原因码。"""

    index: int
    path: str
    code: str

    def __post_init__(self) -> None:
        if type(self.index) is not int or self.index < 0:
            raise ValueError("无效记录 index 必须是非负整数")
        if _SAFE_PATH_RE.fullmatch(self.path) is None:
            raise ValueError("无效记录 path 含非结构性内容")
        if self.code not in INVALID_RECORD_CODES:
            raise ValueError("无效原因码不在白名单")


@dataclass(frozen=True, slots=True)
class PreviewRecord:
    """公开预览记录：绝不含凭据、原始内容或真实文件路径。

    状态只允许 ``valid`` / ``duplicate`` / ``invalid``；``duplicate`` 的
    ``reason`` 只用固定安全码（``account_id`` / ``jwt_sub`` / ``email`` /
    ``batch``），不回传数据库 ID、email 明文或 hash。
    """

    index: int
    path: str
    state: str
    source_type: SourceType
    reason: str | None
    warnings: tuple[str, ...]
    discarded_field_count: int

    def __post_init__(self) -> None:
        if type(self.index) is not int or self.index < 0:
            raise ValueError("预览记录 index 必须是非负整数")
        if _SAFE_PATH_RE.fullmatch(self.path) is None:
            raise ValueError("预览记录 path 含非结构性内容")
        if self.state not in PREVIEW_STATES:
            raise ValueError("预览状态不在白名单")
        object.__setattr__(self, "source_type", SourceType.parse(self.source_type))
        if self.state == "invalid":
            if self.reason not in INVALID_RECORD_CODES:
                raise ValueError("无效原因码不在白名单")
        elif self.state == "duplicate":
            if self.reason not in DUPLICATE_REASONS:
                raise ValueError("重复原因码不在白名单")
        elif self.reason is not None:
            raise ValueError("有效记录不应带原因码")
        if any(code not in WARNING_CODES for code in self.warnings):
            raise ValueError("警告码不在白名单")
        if type(self.discarded_field_count) is not int or self.discarded_field_count < 0:
            raise ValueError("discarded_field_count 必须是非负整数")

    @property
    def confirmable(self) -> bool:
        return self.state == "valid"


@dataclass(frozen=True, slots=True)
class ParseResult:
    """一次受限解析的完整结果（安全元数据）。"""

    kind: ImportKind
    mode: ParseMode
    candidates: tuple[ImportedCandidate, ...] = ()
    invalid: tuple[InvalidRecord, ...] = ()
    skipped: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(self, "kind", ImportKind.parse(self.kind))
        object.__setattr__(self, "mode", ParseMode.parse(self.mode))
        object.__setattr__(self, "candidates", tuple(self.candidates))
        object.__setattr__(self, "invalid", tuple(self.invalid))
        if type(self.skipped) is not int or self.skipped < 0:
            raise ValueError("skipped 必须是非负整数")

    @property
    def valid_count(self) -> int:
        return len(self.candidates)

    @property
    def invalid_count(self) -> int:
        return len(self.invalid)

    @property
    def total_count(self) -> int:
        return self.valid_count + self.invalid_count

    @property
    def source_type(self) -> SourceType:
        return self._source_type

    @property
    def preview_records(self) -> tuple[PreviewRecord, ...]:
        records: list[PreviewRecord] = [
            PreviewRecord(
                index=item.index,
                path=item.path,
                state="valid",
                source_type=item.source_type,
                reason=None,
                warnings=item.warnings,
                discarded_field_count=item.discarded_field_count,
            )
            for item in self.candidates
        ]
        records.extend(
            PreviewRecord(
                index=item.index,
                path=item.path,
                state="invalid",
                source_type=self._source_type,
                reason=item.code,
                warnings=(),
                discarded_field_count=0,
            )
            for item in self.invalid
        )
        records.sort(key=lambda record: record.index)
        return tuple(records)

    @property
    def _source_type(self) -> SourceType:
        # 来源标签由 adapter 统一决定；无效记录也显示同一来源。
        if self.kind in (ImportKind.TXT, ImportKind.SESSION, ImportKind.CODEX):
            return self.kind.default_source_type
        label = {
            ParseMode.CPA: SourceType.CPA,
            ParseMode.SUB2API: SourceType.SUB2API,
            ParseMode.GENERIC_JSON: SourceType.GENERIC_JSON,
        }.get(self.mode)
        if label is not None:
            return label
        return self.kind.default_source_type


_SAFE_DIGEST_RE: Final = re.compile(r"^[0-9a-f]{64}$")
_SAFE_OPAQUE_RE: Final = re.compile(r"^[0-9a-f]{32}$")


def _require_digest(value: object, name: str) -> str:
    if not isinstance(value, str) or _SAFE_DIGEST_RE.fullmatch(value) is None:
        raise ValueError(f"{name} 必须是 64 位小写十六进制摘要")
    return value


def _require_count(value: object, name: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} 必须是非负整数")
    return value


@dataclass(frozen=True, slots=True)
class ImportPreview:
    """公开导入预览：只有结构性索引、固定码与计数（无凭据/路径/明文）。

    ``confirmation_token`` 是 HMAC（不可逆、不含候选内容），只用于把后续
    ``confirm`` 绑定到这一次预览；它不出现在 ``repr`` 里。
    """

    source_type: SourceType
    kind: ImportKind
    mode: ParseMode
    total: int
    valid: int
    duplicate: int
    invalid: int
    records: tuple[PreviewRecord, ...] = ()
    confirmation_token: str = field(default="", repr=False)
    warnings: tuple[str, ...] = ()
    warning_count: int = 0
    discarded_field_count: int = 0
    unknown_discarded_count: int = 0
    skipped: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(self, "source_type", SourceType.parse(self.source_type))
        object.__setattr__(self, "kind", ImportKind.parse(self.kind))
        object.__setattr__(self, "mode", ParseMode.parse(self.mode))
        for name in (
            "total",
            "valid",
            "duplicate",
            "invalid",
            "warning_count",
            "discarded_field_count",
            "unknown_discarded_count",
            "skipped",
        ):
            _require_count(getattr(self, name), name)
        if self.total != self.valid + self.duplicate + self.invalid:
            raise ValueError("total 必须等于 valid + duplicate + invalid")
        records = tuple(self.records)
        if any(not isinstance(record, PreviewRecord) for record in records):
            raise ValueError("records 必须全部是 PreviewRecord")
        indexes = [record.index for record in records]
        if indexes != sorted(set(indexes)):
            raise ValueError("records 必须按唯一 index 升序")
        if len(records) != self.total:
            raise ValueError("records 数量必须等于 total")
        states = [record.state for record in records]
        if (
            states.count("valid") != self.valid
            or states.count("duplicate") != self.duplicate
            or states.count("invalid") != self.invalid
        ):
            raise ValueError("records 状态计数与汇总不一致")
        object.__setattr__(self, "records", records)
        warnings = tuple(self.warnings)
        if any(code not in WARNING_CODES for code in warnings):
            raise ValueError("警告码不在白名单")
        if tuple(sorted(set(warnings))) != warnings:
            raise ValueError("警告汇总必须去重且有序")
        object.__setattr__(self, "warnings", warnings)
        _require_digest(self.confirmation_token, "confirmation_token")

    @property
    def valid_indexes(self) -> tuple[int, ...]:
        return tuple(
            record.index for record in self.records if record.state == "valid"
        )

    def __repr__(self) -> str:
        return (
            f"ImportPreview(kind={self.kind.value!r}, mode={self.mode.value!r}, "
            f"total={self.total}, valid={self.valid}, "
            f"duplicate={self.duplicate}, invalid={self.invalid})"
        )


@dataclass(frozen=True, slots=True)
class PreparedEntry:
    """私有准备项：候选只在此处内部持有，``repr`` 不暴露。"""

    index: int
    state: str
    source_type: SourceType
    reason: str | None = None
    path: str = "$"
    candidate: AccountCandidate | None = field(default=None, repr=False)
    warnings: tuple[str, ...] = ()
    discarded_field_count: int = 0

    def __post_init__(self) -> None:
        if type(self.index) is not int or self.index < 0:
            raise ValueError("准备项 index 必须是非负整数")
        if _SAFE_PATH_RE.fullmatch(self.path) is None:
            raise ValueError("准备项 path 含非结构性内容")
        if self.state not in PREVIEW_STATES:
            raise ValueError("准备项状态不在白名单")
        object.__setattr__(self, "source_type", SourceType.parse(self.source_type))
        _require_count(self.discarded_field_count, "discarded_field_count")
        if any(code not in WARNING_CODES for code in self.warnings):
            raise ValueError("警告码不在白名单")
        if self.state == "invalid":
            if self.candidate is not None:
                raise ValueError("无效准备项不应携带候选")
            if self.reason not in INVALID_RECORD_CODES:
                raise ValueError("无效原因码不在白名单")
            return
        if not isinstance(self.candidate, AccountCandidate):
            raise ValueError("可导入准备项必须携带候选")
        if self.candidate.source_type is not self.source_type:
            raise ValueError("准备项来源类型与候选不一致")
        if self.state == "duplicate":
            if self.reason not in DUPLICATE_REASONS:
                raise ValueError("重复原因码不在白名单")
        elif self.reason is not None:
            raise ValueError("有效准备项不应带原因码")

    def __repr__(self) -> str:
        return (
            f"PreparedEntry(index={self.index}, state={self.state!r}, "
            f"reason={self.reason!r})"
        )


@dataclass(frozen=True, slots=True)
class PreparedImport:
    """私有准备结果：候选与绑定摘要仅内部使用，``repr`` 不输出。"""

    kind: ImportKind
    mode: ParseMode
    binding: str = field(repr=False)
    confirmation_token: str = field(repr=False)
    entries: tuple[PreparedEntry, ...] = ()
    staged_id: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "kind", ImportKind.parse(self.kind))
        object.__setattr__(self, "mode", ParseMode.parse(self.mode))
        _require_digest(self.binding, "binding")
        _require_digest(self.confirmation_token, "confirmation_token")
        entries = tuple(self.entries)
        if any(not isinstance(entry, PreparedEntry) for entry in entries):
            raise ValueError("entries 必须全部是 PreparedEntry")
        indexes = [entry.index for entry in entries]
        if indexes != sorted(set(indexes)):
            raise ValueError("entries 必须按唯一 index 升序")
        object.__setattr__(self, "entries", entries)
        if self.staged_id is not None and (
            not isinstance(self.staged_id, str)
            or _SAFE_OPAQUE_RE.fullmatch(self.staged_id) is None
        ):
            raise ValueError("staged_id 必须是 32 位小写十六进制")

    @property
    def valid_entries(self) -> tuple[PreparedEntry, ...]:
        return tuple(entry for entry in self.entries if entry.state == "valid")

    @property
    def duplicate_count(self) -> int:
        return sum(1 for entry in self.entries if entry.state == "duplicate")

    @property
    def invalid_count(self) -> int:
        return sum(1 for entry in self.entries if entry.state == "invalid")

    def __repr__(self) -> str:
        return (
            f"PreparedImport(kind={self.kind.value!r}, mode={self.mode.value!r}, "
            f"entries={len(self.entries)}, "
            f"staged={self.staged_id is not None})"
        )


@dataclass(frozen=True, slots=True)
class ImportCommitResult:
    """确认结果：只有安全计数与结构性索引，绝不含账号 ID/email/token。"""

    created: int
    selected: int
    created_indexes: tuple[int, ...] = ()
    skipped_duplicate: int = 0
    skipped_invalid: int = 0

    def __post_init__(self) -> None:
        for name in ("created", "selected", "skipped_duplicate", "skipped_invalid"):
            _require_count(getattr(self, name), name)
        indexes = tuple(self.created_indexes)
        if any(type(index) is not int or index < 0 for index in indexes):
            raise ValueError("created_indexes 必须是非负整数")
        if list(indexes) != sorted(set(indexes)):
            raise ValueError("created_indexes 必须去重且有序")
        if self.created != self.selected or len(indexes) != self.created:
            raise ValueError("created/selected/created_indexes 必须一致")
        object.__setattr__(self, "created_indexes", indexes)

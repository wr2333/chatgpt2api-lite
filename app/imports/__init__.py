"""Phase 2 本地导入（受限解析 + 本地暂存 + 预览/整批原子确认）。

本包不包含 HTTP/API/OAuth/网络调用，也不读取任何真实凭据样本：

* :mod:`app.imports.models`：格式/模式/上限、固定安全码、安全预览记录、
  预览/准备/确认结果对象；
* :mod:`app.imports.extractor`：UTF-8 JSON/TXT 解码与受限容器遍历；
* :mod:`app.imports.adapters`：CPA/Sub2API/Generic/txt/Session/Codex 白名单映射；
* :mod:`app.imports.staging`：``<media_tmp_dir>/imports`` 随机暂存与 TTL 清理；
* :mod:`app.imports.service`：预览（只读查重）/整批原子确认（无状态、无路由）。
"""

from app.imports.adapters import (
    ADAPTERS,
    parse_codex,
    parse_cpa,
    parse_generic_json,
    parse_import,
    parse_session,
    parse_sub2api,
    parse_txt,
    source_type_for,
)
from app.imports.models import (
    DEFAULT_LIMITS,
    DEFAULT_STAGING_TTL_SECONDS,
    DUPLICATE_REASONS,
    ERROR_CODES,
    MAX_CANDIDATES,
    MAX_IMPORT_BYTES,
    MAX_PARSE_DEPTH,
    MAX_STAGING_TOTAL_BYTES,
    PREVIEW_STATES,
    WARNING_CODES,
    ImportCommitFailure,
    ImportCommitResult,
    ImportFailure,
    ImportKind,
    ImportLimits,
    ImportPreview,
    ImportedCandidate,
    INVALID_RECORD_CODES,
    InvalidRecord,
    ParseMode,
    ParseResult,
    PreparedEntry,
    PreparedImport,
    PreviewRecord,
    RawRecord,
)
from app.imports.service import ImportService
from app.imports.staging import LocalImportStaging, StagedImport

__all__ = [
    "ADAPTERS",
    "DEFAULT_LIMITS",
    "DEFAULT_STAGING_TTL_SECONDS",
    "DUPLICATE_REASONS",
    "ERROR_CODES",
    "ImportCommitFailure",
    "ImportCommitResult",
    "ImportFailure",
    "ImportKind",
    "ImportLimits",
    "ImportPreview",
    "ImportService",
    "ImportedCandidate",
    "INVALID_RECORD_CODES",
    "InvalidRecord",
    "LocalImportStaging",
    "MAX_CANDIDATES",
    "MAX_IMPORT_BYTES",
    "MAX_PARSE_DEPTH",
    "MAX_STAGING_TOTAL_BYTES",
    "PREVIEW_STATES",
    "ParseMode",
    "ParseResult",
    "PreparedEntry",
    "PreparedImport",
    "PreviewRecord",
    "RawRecord",
    "StagedImport",
    "WARNING_CODES",
    "parse_codex",
    "parse_cpa",
    "parse_generic_json",
    "parse_import",
    "parse_session",
    "parse_sub2api",
    "parse_txt",
    "source_type_for",
]

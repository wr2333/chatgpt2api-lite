"""账号领域包（Phase 1）：模型、JWT 本地解析、仓储、服务。

本包**不得**引用 FastAPI/HTTP/socket/请求库；Phase 2 的 CPA/Sub2API 导入器
只依赖这里的安全服务边界，不直接操作 SQL 或密文。
"""

from app.accounts.models import (
    ALLOWED_TRANSITIONS,
    AUDIT_ACTIONS,
    AUDIT_ACTORS,
    SECRET_FIELDS,
    AccountCandidate,
    AccountError,
    AccountNotFound,
    AccountStatus,
    AccountView,
    DuplicateAccount,
    InvalidTransition,
    ManualRefreshResult,
    RefreshMetadata,
    SecretAccessError,
    SourceType,
    ValidationError,
    can_transition,
    canonical_quota_snapshot,
    normalize_email,
    normalize_totp_secret,
    utc_now,
)
from app.accounts.service import AccountService, FieldCipherLike

__all__ = [
    "ALLOWED_TRANSITIONS",
    "AUDIT_ACTIONS",
    "AUDIT_ACTORS",
    "SECRET_FIELDS",
    "AccountCandidate",
    "AccountError",
    "AccountNotFound",
    "AccountService",
    "AccountStatus",
    "AccountView",
    "DuplicateAccount",
    "FieldCipherLike",
    "InvalidTransition",
    "ManualRefreshResult",
    "RefreshMetadata",
    "SecretAccessError",
    "SourceType",
    "ValidationError",
    "can_transition",
    "canonical_quota_snapshot",
    "normalize_email",
    "normalize_totp_secret",
    "utc_now",
]

"""显式白名单 adapter：CPA / Sub2API / Generic / txt / Session / Codex。

所有 adapter 共用同一个受限 extractor 与同一份字段白名单：

* 根字段与 ``credentials{}``：``access_token``/``accessToken``、
  ``refresh_token``/``refreshToken``、``id_token``/``idToken``、
  ``account_id``/``chatgpt_account_id``、``email``、``password``、
  ``totp_secret``/``totpSecret``/``2fa``/``mfa_secret``/``mfaSecret``、
  ``plan_type``、``disabled``；
* ``credentials{}`` 覆盖同名字段的根值；``email`` 最后才 fallback
  ``extra.email``；
* 解析模式只决定来源标签，不改变规范化路径；CPA/Sub2API 的显式模式同样
  接受扁平对象、数组、封套与嵌套 ``credentials{}``；
* 不接受 ``status``/``jwt_sub``/``sub``/``token``/``auth``/``key``/``session``/
  cookie 等猜测字段；已知额外字段只按固定类别计数，**不保存值**。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any, Final

from app.accounts.models import (
    MAX_ACCOUNT_ID_LENGTH,
    MAX_PLAN_TYPE_LENGTH,
    MAX_SECRET_BYTES,
    AccountCandidate,
    SourceType,
    ValidationError,
    normalize_email,
    normalize_totp_secret,
)
from app.imports.extractor import decode_text, extract_json
from app.imports.models import (
    DEFAULT_LIMITS,
    ERROR_CANDIDATE_LIMIT_EXCEEDED,
    ERROR_INVALID_ACCESS_TOKEN,
    ERROR_INVALID_RECORD,
    ERROR_MISSING_ACCESS_TOKEN,
    ImportFailure,
    ImportedCandidate,
    ImportKind,
    ImportLimits,
    InvalidRecord,
    ParseMode,
    ParseResult,
    WARNING_ACCOUNT_ID_INVALID,
    WARNING_CREDENTIALS_IGNORED,
    WARNING_DISABLED_NOT_BOOL,
    WARNING_EMAIL_INVALID,
    WARNING_ID_TOKEN_INVALID,
    WARNING_JWT_SUB_IGNORED,
    WARNING_PASSWORD_INVALID,
    WARNING_PLAN_TYPE_INVALID,
    WARNING_REFRESH_TOKEN_INVALID,
    WARNING_STATUS_IGNORED,
    WARNING_TOTP_SECRET_INVALID,
)

__all__ = [
    "ADAPTERS",
    "CREDENTIALS_KEYS",
    "EXTRA_KEYS",
    "ROOT_KEYS",
    "parse_cpa",
    "parse_codex",
    "parse_generic_json",
    "parse_import",
    "parse_session",
    "parse_sub2api",
    "parse_txt",
    "source_type_for",
]

# 显式白名单：alias 顺序固定，先出现者胜出（同一容器内）。
_FIELD_ALIASES: Final[dict[str, tuple[str, ...]]] = {
    "access_token": ("access_token", "accessToken"),
    "refresh_token": ("refresh_token", "refreshToken"),
    "id_token": ("id_token", "idToken"),
    "account_id": ("account_id", "chatgpt_account_id"),
    "email": ("email",),
    "password": ("password",),
    "totp_secret": ("totp_secret", "totpSecret", "2fa", "mfa_secret", "mfaSecret"),
    "plan_type": ("plan_type",),
    "disabled": ("disabled",),
}

ROOT_KEYS: Final = frozenset(
    {
        *"credentials extra".split(),
        *(alias for aliases in _FIELD_ALIASES.values() for alias in aliases),
    }
)
CREDENTIALS_KEYS: Final = frozenset(
    alias for aliases in _FIELD_ALIASES.values() for alias in aliases
)
EXTRA_KEYS: Final = frozenset({"email"})

# 已知但明确丢弃的字段：只记录固定类别名/数量，绝不读取或保存值。
_ROOT_DISCARDED: Final[dict[str, str]] = {
    "expired": "expired",
    "last_refresh": "last_refresh",
    "high_quota": "high_quota",
    "type": "type",
    "email_client_id": "email_client_id",
    "email_refresh_token": "email_refresh_token",
    "name": "name",
    "platform": "platform",
    "concurrency": "concurrency",
    "priority": "priority",
    "proxies": "proxies",
    "proxy": "proxy",
    "proxy_url": "proxy_url",
    "proxyUrl": "proxyUrl",
    "exported_at": "exported_at",
}
_CREDENTIALS_DISCARDED: Final[dict[str, str]] = {
    "chatgpt_user_id": "chatgpt_user_id",
    "organization_id": "organization_id",
    "expires_at": "expires_at",
    "expires_in": "expires_in",
    "expired": "expired",
    "last_refresh": "last_refresh",
    "high_quota": "high_quota",
    "type": "type",
    "proxy": "proxy",
    "proxy_url": "proxy_url",
    "proxyUrl": "proxyUrl",
}
_EXTRA_DISCARDED: Final[dict[str, str]] = {
    "last_refresh": "last_refresh",
    "email_key": "email_key",
}

_IGNORED_STATUS_KEYS: Final = frozenset({"status"})
_IGNORED_SUB_KEYS: Final = frozenset({"sub", "jwt_sub"})
_WHITESPACE_RE: Final = re.compile(r"\s")


def _source_type(kind: ImportKind, mode: ParseMode) -> SourceType:
    """模式只影响 CPA/Sub2API/Generic 的来源标签；TXT/Session/Codex 固定。"""
    if kind in (ImportKind.TXT, ImportKind.SESSION, ImportKind.CODEX):
        return kind.default_source_type
    if mode is ParseMode.CPA:
        return SourceType.CPA
    if mode is ParseMode.SUB2API:
        return SourceType.SUB2API
    if mode is ParseMode.GENERIC_JSON:
        return SourceType.GENERIC_JSON
    return kind.default_source_type


def source_type_for(kind: ImportKind, mode: ParseMode = ParseMode.AUTO) -> SourceType:
    return _source_type(ImportKind.parse(kind), ParseMode.parse(mode))


def _present(container: Mapping[str, Any], aliases: tuple[str, ...]) -> tuple[bool, Any]:
    for alias in aliases:
        if alias in container:
            return True, container[alias]
    return False, None


def _resolve(
    credentials: Mapping[str, Any] | None,
    root: Mapping[str, Any],
    extra: Mapping[str, Any] | None,
    logical: str,
) -> tuple[bool, Any]:
    aliases = _FIELD_ALIASES[logical]
    if credentials is not None:
        found, value = _present(credentials, aliases)
        if found:
            return True, value
    found, value = _present(root, aliases)
    if found:
        return True, value
    if logical == "email" and extra is not None:
        return _present(extra, ("email",))
    return False, None


def _utf8_size(value: str) -> int | None:
    try:
        return len(value.encode("utf-8"))
    except UnicodeEncodeError:
        return None


def _required_access_token(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    token = value.strip()
    if not token:
        return None
    size = _utf8_size(token)
    if size is None or size > MAX_SECRET_BYTES:
        return None
    return token


def _optional_text(
    value: object, warning: str, warnings: set[str], max_bytes: int
) -> str | None:
    if not isinstance(value, str):
        warnings.add(warning)
        return None
    text = value.strip()
    if not text:
        warnings.add(warning)
        return None
    size = _utf8_size(text)
    if size is None or size > max_bytes:
        warnings.add(warning)
        return None
    return text


def _optional_email(value: object, warnings: set[str]) -> str | None:
    if not isinstance(value, str):
        warnings.add(WARNING_EMAIL_INVALID)
        return None
    try:
        return normalize_email(value)
    except (ValidationError, ValueError, UnicodeEncodeError):
        warnings.add(WARNING_EMAIL_INVALID)
        return None


def _scan_ignored_keys(container: Mapping[str, Any], warnings: set[str]) -> None:
    """只看键名，不读取 status/sub 的值。"""
    if any(key in container for key in _IGNORED_STATUS_KEYS):
        warnings.add(WARNING_STATUS_IGNORED)
    if any(key in container for key in _IGNORED_SUB_KEYS):
        warnings.add(WARNING_JWT_SUB_IGNORED)


def _scan_discards(
    container: Mapping[str, Any],
    allowed: frozenset[str],
    known: Mapping[str, str],
    categories: set[str],
) -> tuple[int, int]:
    """返回 (丢弃字段总数, 未知字段数)；只检查键名，不保存值。"""
    total = 0
    unknown = 0
    for key in container:
        if key in allowed:
            continue
        total += 1
        category = known.get(key)
        if category is None:
            unknown += 1
        else:
            categories.add(category)
    return total, unknown


def _alias_override_count(container: Mapping[str, Any] | None) -> int:
    """同一容器内同一逻辑字段的多个 alias 同时出现时的“被覆盖”个数。

    显式白名单允许新旧别名共存，但只有第一个被采用；其余值进来就丢弃，
    因此应计入丢弃数量（仍不保留任何值，也不放宽白名单）。
    """
    if container is None:
        return 0
    extra = 0
    for aliases in _FIELD_ALIASES.values():
        present = sum(1 for alias in aliases if alias in container)
        if present > 1:
            extra += present - 1
    return extra


def _normalize_record(
    payload: Mapping[str, Any],
    index: int,
    path: str,
    source: SourceType,
) -> ImportedCandidate | InvalidRecord:
    root = payload
    raw_credentials = root.get("credentials")
    credentials = raw_credentials if isinstance(raw_credentials, Mapping) else None
    raw_extra = root.get("extra")
    extra = raw_extra if isinstance(raw_extra, Mapping) else None

    warnings: set[str] = set()
    if "credentials" in root and credentials is None:
        warnings.add(WARNING_CREDENTIALS_IGNORED)

    found, raw_token = _resolve(credentials, root, extra, "access_token")
    if not found:
        return InvalidRecord(index=index, path=path, code=ERROR_MISSING_ACCESS_TOKEN)
    token = _required_access_token(raw_token)
    if token is None:
        return InvalidRecord(index=index, path=path, code=ERROR_INVALID_ACCESS_TOKEN)

    _scan_ignored_keys(root, warnings)
    if credentials is not None:
        _scan_ignored_keys(credentials, warnings)

    refresh_token = None
    found, raw_refresh = _resolve(credentials, root, extra, "refresh_token")
    if found:
        refresh_token = _optional_text(
            raw_refresh, WARNING_REFRESH_TOKEN_INVALID, warnings, MAX_SECRET_BYTES
        )

    id_token = None
    found, raw_id = _resolve(credentials, root, extra, "id_token")
    if found:
        id_token = _optional_text(
            raw_id, WARNING_ID_TOKEN_INVALID, warnings, MAX_SECRET_BYTES
        )

    email = None
    found, raw_email = _resolve(credentials, root, extra, "email")
    if found:
        email = _optional_email(raw_email, warnings)

    password = None
    found, raw_password = _resolve(credentials, root, extra, "password")
    if found:
        password = _optional_text(
            raw_password, WARNING_PASSWORD_INVALID, warnings, MAX_SECRET_BYTES
        )

    totp_secret = None
    found, raw_totp = _resolve(credentials, root, extra, "totp_secret")
    if found:
        try:
            totp_secret = normalize_totp_secret(raw_totp)
        except (ValidationError, ValueError):
            # 非法值只加固定 warning，不影响账号本身的有效性。
            warnings.add(WARNING_TOTP_SECRET_INVALID)

    account_id = None
    found, raw_account_id = _resolve(credentials, root, extra, "account_id")
    if found:
        account_id = _optional_text(
            raw_account_id,
            WARNING_ACCOUNT_ID_INVALID,
            warnings,
            MAX_ACCOUNT_ID_LENGTH,
        )

    plan_type = None
    found, raw_plan = _resolve(credentials, root, extra, "plan_type")
    if found:
        plan_type = _optional_text(
            raw_plan, WARNING_PLAN_TYPE_INVALID, warnings, MAX_PLAN_TYPE_LENGTH
        )


    disabled = False
    found, raw_disabled = _resolve(credentials, root, extra, "disabled")
    if found:
        if type(raw_disabled) is bool:
            disabled = raw_disabled
        else:
            warnings.add(WARNING_DISABLED_NOT_BOOL)

    categories: set[str] = set()
    total, unknown = _scan_discards(root, ROOT_KEYS, _ROOT_DISCARDED, categories)
    if credentials is not None:
        cred_total, cred_unknown = _scan_discards(
            credentials, CREDENTIALS_KEYS, _CREDENTIALS_DISCARDED, categories
        )
        total += cred_total
        unknown += cred_unknown
    if extra is not None:
        extra_total, extra_unknown = _scan_discards(
            extra, EXTRA_KEYS, _EXTRA_DISCARDED, categories
        )
        total += extra_total
        unknown += extra_unknown
    # 非 mapping 的 credentials/extra 值整块丢弃（不保留值），计入丢弃数量。
    for name, resolved in (("credentials", credentials), ("extra", extra)):
        if name in root and resolved is None:
            total += 1
            categories.add(name)
    # 同容器内被覆盖的 alias：值进来但未被采用，同样只计数不保留。
    overridden = sum(
        _alias_override_count(container)
        for container in (root, credentials, extra)
    )
    if overridden:
        total += overridden
        categories.add("duplicate_alias")

    try:
        candidate = AccountCandidate(
            source_type=source,
            access_token=token,
            refresh_token=refresh_token,
            id_token=id_token,
            email=email,
            password=password,
            totp_secret=totp_secret,
            account_id=account_id,
            plan_type=plan_type,
            disabled=disabled,
        )
    except (ValidationError, ValueError):
        # 防御性兜底：任何未预期的校验失败都只标无效，不回传异常文本。
        return InvalidRecord(index=index, path=path, code=ERROR_INVALID_RECORD)

    return ImportedCandidate(
        candidate=candidate,
        index=index,
        path=path,
        source_type=source,
        warnings=tuple(sorted(warnings)),
        discarded_field_count=total,
        discarded_categories=tuple(sorted(categories)),
        unknown_discarded_count=unknown,
    )


def _parse_json(
    data: object,
    kind: ImportKind,
    mode: ParseMode,
    limits: ImportLimits,
) -> ParseResult:
    extraction = extract_json(data, limits)
    source = _source_type(kind, mode)
    candidates: list[ImportedCandidate] = []
    invalid: list[InvalidRecord] = []
    for raw in extraction.records:
        normalized = _normalize_record(
            raw.payload, index=raw.index, path=raw.path, source=source
        )
        if isinstance(normalized, InvalidRecord):
            invalid.append(normalized)
        else:
            candidates.append(normalized)
    return ParseResult(
        kind=kind,
        mode=mode,
        candidates=tuple(candidates),
        invalid=tuple(invalid),
        skipped=extraction.skipped,
    )


def _parse_txt(data: object, mode: ParseMode, limits: ImportLimits) -> ParseResult:
    text = decode_text(data, limits)
    candidates: list[ImportedCandidate] = []
    invalid: list[InvalidRecord] = []
    skipped = 0
    index = 0
    for line in text.splitlines():
        token = line.strip()
        if not token:
            skipped += 1
            continue
        if index >= limits.max_candidates:
            raise ImportFailure(ERROR_CANDIDATE_LIMIT_EXCEEDED)
        path = f"$[{index}]"
        size = _utf8_size(token)
        if (
            _WHITESPACE_RE.search(token) is not None
            or size is None
            or size > MAX_SECRET_BYTES
        ):
            invalid.append(
                InvalidRecord(
                    index=index, path=path, code=ERROR_INVALID_ACCESS_TOKEN
                )
            )
        else:
            try:
                candidate = AccountCandidate(
                    source_type=SourceType.TXT, access_token=token
                )
            except (ValidationError, ValueError):
                invalid.append(
                    InvalidRecord(
                        index=index, path=path, code=ERROR_INVALID_ACCESS_TOKEN
                    )
                )
            else:
                candidates.append(
                    ImportedCandidate(
                        candidate=candidate,
                        index=index,
                        path=path,
                        source_type=SourceType.TXT,
                    )
                )
        index += 1
    return ParseResult(
        kind=ImportKind.TXT,
        mode=mode,
        candidates=tuple(candidates),
        invalid=tuple(invalid),
        skipped=skipped,
    )


def parse_import(
    data: object,
    kind: ImportKind,
    mode: ParseMode = ParseMode.AUTO,
    limits: ImportLimits = DEFAULT_LIMITS,
) -> ParseResult:
    """统一入口；只读内存 bytes，不做文件/网络 I/O。"""
    resolved_kind = ImportKind.parse(kind)
    resolved_mode = ParseMode.parse(mode)
    if not isinstance(limits, ImportLimits):
        raise ValueError("limits 必须是 ImportLimits")
    if resolved_kind is ImportKind.TXT:
        return _parse_txt(data, resolved_mode, limits)
    return _parse_json(data, resolved_kind, resolved_mode, limits)


def parse_cpa(
    data: object,
    mode: ParseMode = ParseMode.AUTO,
    limits: ImportLimits = DEFAULT_LIMITS,
) -> ParseResult:
    return parse_import(data, ImportKind.CPA, mode, limits)


def parse_sub2api(
    data: object,
    mode: ParseMode = ParseMode.AUTO,
    limits: ImportLimits = DEFAULT_LIMITS,
) -> ParseResult:
    return parse_import(data, ImportKind.SUB2API, mode, limits)


def parse_generic_json(
    data: object,
    mode: ParseMode = ParseMode.AUTO,
    limits: ImportLimits = DEFAULT_LIMITS,
) -> ParseResult:
    return parse_import(data, ImportKind.GENERIC_JSON, mode, limits)


def parse_txt(
    data: object,
    mode: ParseMode = ParseMode.AUTO,
    limits: ImportLimits = DEFAULT_LIMITS,
) -> ParseResult:
    return parse_import(data, ImportKind.TXT, mode, limits)


def parse_session(
    data: object,
    mode: ParseMode = ParseMode.AUTO,
    limits: ImportLimits = DEFAULT_LIMITS,
) -> ParseResult:
    return parse_import(data, ImportKind.SESSION, mode, limits)


def parse_codex(
    data: object,
    mode: ParseMode = ParseMode.AUTO,
    limits: ImportLimits = DEFAULT_LIMITS,
) -> ParseResult:
    return parse_import(data, ImportKind.CODEX, mode, limits)


ADAPTERS: Final[dict[ImportKind, Callable[..., ParseResult]]] = {
    ImportKind.CPA: parse_cpa,
    ImportKind.SUB2API: parse_sub2api,
    ImportKind.GENERIC_JSON: parse_generic_json,
    ImportKind.TXT: parse_txt,
    ImportKind.SESSION: parse_session,
    ImportKind.CODEX: parse_codex,
}

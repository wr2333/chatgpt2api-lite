"""从 CPA / Sub2API 管理端拉取账号（一次性或持久化来源共用）。

* 只接受 http(s) base_url，禁止 URL 内嵌账号密码；
* 超时 30 秒、响应上限 8 MiB；
* CPA：`Authorization: Bearer <secret>`；Sub2API：`x-api-key`；
* 拉取结果复用既有 ``parse_cpa`` / ``parse_sub2api`` 规范化，任何失败折叠为
  固定错误码（不包含远端原文/密钥）。
"""

from __future__ import annotations

import json
from urllib.parse import quote, urlsplit

from app.accounts.models import AccountCandidate, SourceType
from app.imports.adapters import parse_cpa, parse_sub2api
from app.imports.models import ParseMode
from app.upstream.http import HttpSession

__all__ = [
    "RemoteImportError",
    "fetch_cpa_candidates",
    "fetch_sub2api_candidates",
    "list_cpa_items",
    "list_sub2api_items",
]

_MAX_BYTES = 8 * 1024 * 1024
_TIMEOUT = 30.0
_MAX_CPA_FILES = 50
_MAX_SUB2API_ACCOUNTS = 200


class RemoteImportError(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _validate_base_url(value: str) -> str:
    text = str(value or "").strip().rstrip("/")
    if not text or len(text) > 512 or any(ch.isspace() for ch in text):
        raise RemoteImportError("invalid_base_url")
    parts = urlsplit(text)
    if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
        raise RemoteImportError("invalid_base_url")
    if parts.username or parts.password:
        raise RemoteImportError("invalid_base_url")
    return text


def _get_json(session: HttpSession, url: str, *, headers: dict[str, str]) -> dict:
    response = session.get(url, headers=headers, timeout=_TIMEOUT)
    if not 200 <= response.status_code < 300:
        raise RemoteImportError("remote_failed")
    payload = response.read_all()
    if not payload or len(payload) > _MAX_BYTES:
        raise RemoteImportError("remote_failed")
    try:
        data = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise RemoteImportError("remote_failed") from None
    if not isinstance(data, dict):
        raise RemoteImportError("remote_failed")
    return data


def _cpa_headers(secret_key: str) -> dict[str, str]:
    secret = str(secret_key or "").strip()
    if not secret:
        raise RemoteImportError("invalid_credentials")
    return {"Authorization": f"Bearer {secret}", "Accept": "application/json"}


def list_cpa_items(
    base_url: str, secret_key: str, *, proxy: str | None = None
) -> list[dict[str, str]]:
    base = _validate_base_url(base_url)
    session = HttpSession(proxy=proxy)
    try:
        payload = _get_json(
            session,
            f"{base}/v0/management/auth-files",
            headers=_cpa_headers(secret_key),
        )
        files = payload.get("files")
        if not isinstance(files, list):
            raise RemoteImportError("remote_failed")
        items: list[dict[str, str]] = []
        for item in files[:_MAX_CPA_FILES]:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            items.append(
                {
                    "id": name,
                    "name": name,
                    "email": str(item.get("email") or item.get("account") or "").strip(),
                    "plan": "",
                    "status": "",
                }
            )
        return items
    finally:
        session.close()


def fetch_cpa_candidates(
    base_url: str,
    secret_key: str,
    *,
    names: list[str] | None = None,
    proxy: str | None = None,
) -> list[AccountCandidate]:
    base = _validate_base_url(base_url)
    session = HttpSession(proxy=proxy)
    try:
        headers = _cpa_headers(secret_key)
        if names is None:
            items = list_cpa_items(base, secret_key, proxy=proxy)
            names = [item["name"] for item in items]
        candidates: list[AccountCandidate] = []
        for name in names[:_MAX_CPA_FILES]:
            clean = str(name or "").strip()
            if not clean:
                continue
            try:
                item = _get_json(
                    session,
                    f"{base}/v0/management/auth-files/download?name={quote(clean, safe='')}",
                    headers=headers,
                )
            except RemoteImportError:
                continue
            parsed = parse_cpa(
                json.dumps(item, ensure_ascii=False).encode("utf-8"), ParseMode.AUTO
            )
            if parsed.candidates:
                candidates.extend(entry.candidate for entry in parsed.candidates)
                continue
            access = str(item.get("access_token") or item.get("accessToken") or "").strip()
            if not access:
                continue
            try:
                candidates.append(
                    AccountCandidate(
                        source_type=SourceType.CPA,
                        access_token=access,
                        refresh_token=str(
                            item.get("refresh_token") or item.get("refreshToken") or ""
                        ).strip()
                        or None,
                        id_token=str(item.get("id_token") or "").strip() or None,
                        email=str(item.get("email") or "").strip() or None,
                        password=str(item.get("password") or "").strip() or None,
                        plan_type=str(item.get("plan_type") or "").strip() or None,
                    )
                )
            except Exception:
                continue
        return candidates
    finally:
        session.close()


def _sub2api_headers(api_key: str) -> dict[str, str]:
    key = str(api_key or "").strip()
    if not key:
        raise RemoteImportError("invalid_credentials")
    return {"x-api-key": key, "Accept": "application/json"}


def _sub2api_list_payload(payload: dict) -> tuple[list, int]:
    inner = payload.get("data") if isinstance(payload, dict) else None
    if isinstance(inner, dict):
        items = inner.get("items")
        total = inner.get("total")
        if isinstance(items, list):
            return items, int(total or len(items))
    items = payload.get("items")
    if isinstance(items, list):
        return items, int(payload.get("total") or len(items))
    return [], 0


def list_sub2api_items(
    base_url: str,
    api_key: str,
    *,
    group_id: str = "",
    proxy: str | None = None,
) -> list[dict[str, str]]:
    base = _validate_base_url(base_url)
    session = HttpSession(proxy=proxy)
    try:
        headers = _sub2api_headers(api_key)
        query = (
            f"{base}/api/v1/admin/accounts?platform=openai&type=oauth"
            f"&page=1&page_size={_MAX_SUB2API_ACCOUNTS}"
        )
        if group_id:
            query += f"&group={quote(str(group_id), safe='')}"
        payload = _get_json(session, query, headers=headers)
        items, _total = _sub2api_list_payload(payload)
        result: list[dict[str, str]] = []
        for item in items[:_MAX_SUB2API_ACCOUNTS]:
            if not isinstance(item, dict):
                continue
            account_id = item.get("id")
            if account_id is None:
                continue
            credentials = (
                item.get("credentials") if isinstance(item.get("credentials"), dict) else {}
            )
            result.append(
                {
                    "id": str(account_id),
                    "name": str(item.get("name") or ""),
                    "email": str(credentials.get("email") or item.get("name") or ""),
                    "plan": str(credentials.get("plan_type") or ""),
                    "status": str(item.get("status") or ""),
                }
            )
        return result
    finally:
        session.close()


def fetch_sub2api_candidates(
    base_url: str,
    api_key: str,
    *,
    ids: list[str] | None = None,
    group_id: str = "",
    proxy: str | None = None,
) -> list[AccountCandidate]:
    base = _validate_base_url(base_url)
    session = HttpSession(proxy=proxy)
    try:
        headers = _sub2api_headers(api_key)
        if ids is None:
            items = list_sub2api_items(
                base, api_key, group_id=group_id, proxy=proxy
            )
            ids = [item["id"] for item in items]
        clean_ids = [str(item) for item in ids if str(item).strip()][
            :_MAX_SUB2API_ACCOUNTS
        ]
        if not clean_ids:
            return []
        payload = _get_json(
            session,
            (
                f"{base}/api/v1/admin/accounts/data?ids="
                + ",".join(quote(item, safe="") for item in clean_ids)
                + "&timezone=Asia%2FShanghai"
            ),
            headers=headers,
        )
        inner = payload.get("data") if isinstance(payload, dict) else None
        accounts = inner.get("accounts") if isinstance(inner, dict) else None
        if not isinstance(accounts, list):
            raise RemoteImportError("remote_failed")
        parsed = parse_sub2api(
            json.dumps({"accounts": accounts}, ensure_ascii=False).encode("utf-8"),
            ParseMode.AUTO,
        )
        return [entry.candidate for entry in parsed.candidates]
    finally:
        session.close()

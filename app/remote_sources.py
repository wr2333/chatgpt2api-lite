"""CPA / Sub2API 持久化来源：加密保存服务器密钥、拉取列表、后台导入。

* 服务器密钥只用 ``FieldCipher`` 加密保存（AAD 绑定 source id）；
* 列表/导入时临时解密，不写日志、不进入页面/错误；
* 远端条目只缓存在进程内（用于勾选导入），重启后重新拉取；
* 导入在后台线程执行、单实例，进度只保留计数。
"""

from __future__ import annotations

import threading
import uuid
from datetime import datetime, timezone
from typing import Any

from app.accounts.models import AccountError, DuplicateAccount, ValidationError
from app.accounts.service import AccountService
from app.config import Paths, Settings
from app.db import connect
from app.imports.remote import (
    RemoteImportError,
    fetch_cpa_candidates,
    fetch_sub2api_candidates,
    list_cpa_items,
    list_sub2api_items,
)
from app.security.aead import EncryptedField

__all__ = [
    "RemoteSourceError",
    "SOURCE_IMPORT_JOB",
    "SOURCE_CACHE",
    "add_source",
    "decrypt_secret",
    "delete_source",
    "fetch_items",
    "get_source",
    "import_source",
    "list_sources",
]

_RECORD_TYPE = "remote_source"
_SECRET_FIELD = "secret_key"
_MAX_NAME = 64
_MAX_URL = 512
_MAX_GROUP = 64


class RemoteSourceError(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _clean(value: object, *, maximum: int, code: str) -> str:
    text = str(value or "").strip()
    if not text or len(text) > maximum or any(ch.isspace() for ch in text):
        raise RemoteSourceError(code)
    return text


def _validate_base_url(value: object) -> str:
    text = _clean(value, maximum=_MAX_URL, code="invalid_base_url")
    from urllib.parse import urlsplit

    parts = urlsplit(text)
    if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
        raise RemoteSourceError("invalid_base_url")
    if parts.username or parts.password:
        raise RemoteSourceError("invalid_base_url")
    return text.rstrip("/")


def _row_to_view(row: Any) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "kind": str(row["kind"]),
        "name": str(row["name"]),
        "base_url": str(row["base_url"]),
        "group_id": row["group_id"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "last_fetch_at": row["last_fetch_at"],
        "last_import_at": row["last_import_at"],
        "last_status": row["last_status"],
        "last_error": row["last_error"],
    }


def add_source(
    conn,
    cipher,
    *,
    kind: str,
    name: str,
    base_url: str,
    secret_key: str,
    group_id: str = "",
) -> dict[str, Any]:
    clean_kind = str(kind or "").strip()
    if clean_kind not in {"cpa", "sub2api"}:
        raise RemoteSourceError("invalid_kind")
    clean_name = _clean(name, maximum=_MAX_NAME, code="invalid_name")
    clean_url = _validate_base_url(base_url)
    secret = str(secret_key or "").strip()
    if not secret or len(secret.encode("utf-8")) > 8192:
        raise RemoteSourceError("invalid_secret")
    clean_group = (
        _clean(group_id, maximum=_MAX_GROUP, code="invalid_group")
        if str(group_id or "").strip()
        else None
    )
    source_id = uuid.uuid4().hex
    envelope = cipher.encrypt(
        secret,
        field=_SECRET_FIELD,
        record_type=_RECORD_TYPE,
        record_id=source_id,
    )
    now = _now()
    conn.execute(
        """
        INSERT INTO remote_sources (
            id, kind, name, base_url, group_id, secret_key_version,
            secret_nonce, secret_ciphertext, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            source_id,
            clean_kind,
            clean_name,
            clean_url,
            clean_group,
            envelope.key_version,
            envelope.nonce,
            envelope.ciphertext,
            now,
            now,
        ),
    )
    return {
        "id": source_id,
        "kind": clean_kind,
        "name": clean_name,
        "base_url": clean_url,
        "group_id": clean_group,
        "created_at": now,
        "updated_at": now,
        "last_fetch_at": None,
        "last_import_at": None,
        "last_status": None,
        "last_error": None,
    }


def list_sources(conn) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, kind, name, base_url, group_id, created_at, updated_at, "
        "last_fetch_at, last_import_at, last_status, last_error "
        "FROM remote_sources ORDER BY created_at DESC, id DESC"
    ).fetchall()
    return [_row_to_view(row) for row in rows]


def get_source(conn, source_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT id, kind, name, base_url, group_id, created_at, updated_at, "
        "last_fetch_at, last_import_at, last_status, last_error "
        "FROM remote_sources WHERE id = ?",
        (source_id,),
    ).fetchone()
    return None if row is None else _row_to_view(row)


def delete_source(conn, source_id: str) -> bool:
    cursor = conn.execute("DELETE FROM remote_sources WHERE id = ?", (source_id,))
    return cursor.rowcount == 1


def decrypt_secret(conn, cipher, source_id: str) -> str:
    row = conn.execute(
        "SELECT secret_key_version, secret_nonce, secret_ciphertext "
        "FROM remote_sources WHERE id = ?",
        (source_id,),
    ).fetchone()
    if row is None:
        raise RemoteSourceError("not_found")
    try:
        envelope = EncryptedField(
            key_version=int(row[0]),
            nonce=bytes(row[1]),
            ciphertext=bytes(row[2]),
        )
        return cipher.decrypt_text(
            envelope,
            field=_SECRET_FIELD,
            record_type=_RECORD_TYPE,
            record_id=source_id,
        )
    except Exception:
        raise RemoteSourceError("secret_failed") from None


def _set_status(conn, source_id: str, *, status: str, error: str = "") -> None:
    conn.execute(
        "UPDATE remote_sources SET last_status = ?, last_error = ?, updated_at = ? "
        "WHERE id = ?",
        (status, error or None, _now(), source_id),
    )


def fetch_items(
    conn, cipher, source_id: str, *, proxy: str | None = None
) -> list[dict[str, str]]:
    source = get_source(conn, source_id)
    if source is None:
        raise RemoteSourceError("not_found")
    secret = decrypt_secret(conn, cipher, source_id)
    try:
        if source["kind"] == "cpa":
            items = list_cpa_items(source["base_url"], secret, proxy=proxy)
        else:
            items = list_sub2api_items(
                source["base_url"],
                secret,
                group_id=str(source.get("group_id") or ""),
                proxy=proxy,
            )
    except RemoteImportError as exc:
        _set_status(conn, source_id, status="error", error=exc.code)
        raise RemoteSourceError(exc.code) from None
    except Exception:
        _set_status(conn, source_id, status="error", error="remote_failed")
        raise RemoteSourceError("remote_failed") from None
    _set_status(conn, source_id, status="success")
    conn.execute(
        "UPDATE remote_sources SET last_fetch_at = ? WHERE id = ?",
        (_now(), source_id),
    )
    SOURCE_CACHE.put(source_id, items)
    return items


class SourceCache:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: dict[str, list[dict[str, str]]] = {}

    def put(self, source_id: str, items: list[dict[str, str]]) -> None:
        with self._lock:
            self._items[source_id] = list(items)

    def get(self, source_id: str) -> list[dict[str, str]]:
        with self._lock:
            return list(self._items.get(source_id, ()))

    def clear(self, source_id: str) -> None:
        with self._lock:
            self._items.pop(source_id, None)


SOURCE_CACHE = SourceCache()


def import_source(
    paths: Paths,
    settings: Settings,
    source_id: str,
    selected: list[str],
) -> dict[str, int]:
    """导入选中条目（空 = 全部缓存条目）；返回计数。"""
    conn = connect(paths.db_path)
    try:
        source = get_source(conn, source_id)
        if source is None:
            raise RemoteSourceError("not_found")
        cipher = _open_cipher(paths)
        secret = decrypt_secret(conn, cipher, source_id)
        cached = SOURCE_CACHE.get(source_id)
        names = [str(item) for item in selected if str(item).strip()]
        if not names:
            names = [str(item.get("id") or "") for item in cached]
        names = [item for item in names if item]
        if not names:
            raise RemoteSourceError("no_items")
        try:
            if source["kind"] == "cpa":
                candidates = fetch_cpa_candidates(
                    source["base_url"],
                    secret,
                    names=names,
                    proxy=settings.upstream_proxy,
                )
            else:
                candidates = fetch_sub2api_candidates(
                    source["base_url"],
                    secret,
                    ids=names,
                    group_id=str(source.get("group_id") or ""),
                    proxy=settings.upstream_proxy,
                )
        except RemoteImportError as exc:
            _set_status(conn, source_id, status="error", error=exc.code)
            raise RemoteSourceError(exc.code) from None
        except Exception:
            _set_status(conn, source_id, status="error", error="remote_failed")
            raise RemoteSourceError("remote_failed") from None
        service = AccountService(conn, cipher)
        added = 0
        skipped = 0
        failed = 0
        for candidate in candidates:
            try:
                service.create_account(candidate, actor="admin")
                added += 1
            except DuplicateAccount:
                skipped += 1
            except (ValidationError, AccountError):
                failed += 1
            except Exception:
                failed += 1
        _set_status(conn, source_id, status="success" if failed == 0 else "error")
        conn.execute(
            "UPDATE remote_sources SET last_import_at = ? WHERE id = ?",
            (_now(), source_id),
        )
        return {"added": added, "skipped": skipped, "failed": failed}
    finally:
        conn.close()


def _open_cipher(paths: Paths):
    from app.security.aead import FieldCipher

    return FieldCipher.from_secrets_dir(paths.secrets_dir)


class SourceImportJob:
    """进程内单实例导入任务（计数 / 结果，不保存密钥或账号）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running = False
        self._source_id = ""
        self._total = 0
        self._done = 0
        self._added = 0
        self._skipped = 0
        self._failed = 0
        self._error = ""

    def start(
        self, paths: Paths, settings: Settings, source_id: str, selected: list[str]
    ) -> bool:
        with self._lock:
            if self._running:
                return False
            self._running = True
            self._source_id = source_id
            self._total = max(1, len(selected) if selected else len(SOURCE_CACHE.get(source_id)))
            self._done = 0
            self._added = 0
            self._skipped = 0
            self._failed = 0
            self._error = ""
        thread = threading.Thread(
            target=self._run,
            args=(paths, settings, source_id, list(selected)),
            name="remote-source-import",
            daemon=True,
        )
        thread.start()
        return True

    def _run(
        self, paths: Paths, settings: Settings, source_id: str, selected: list[str]
    ) -> None:
        try:
            result = import_source(paths, settings, source_id, selected)
            with self._lock:
                self._added = int(result.get("added") or 0)
                self._skipped = int(result.get("skipped") or 0)
                self._failed = int(result.get("failed") or 0)
                self._done = self._total
        except RemoteSourceError as exc:
            with self._lock:
                self._error = exc.code
                self._failed = self._total
                self._done = self._total
        except Exception:
            with self._lock:
                self._error = "import_failed"
                self._failed = self._total
                self._done = self._total
        finally:
            with self._lock:
                self._running = False

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "source_id": self._source_id,
                "running": self._running,
                "total": self._total,
                "done": self._done,
                "added": self._added,
                "skipped": self._skipped,
                "failed": self._failed,
                "error": self._error,
            }


SOURCE_IMPORT_JOB = SourceImportJob()

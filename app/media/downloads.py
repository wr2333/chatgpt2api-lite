"""一次性下载令牌服务（Phase 5C）。

边界：

* 明文令牌只用 :func:`app.media.models.new_download_token` 生成的 URL-safe
  随机值（32 字节熵），**只在一次 ``303 Location`` 查询串中出现**；数据库
  只保存调用方注入密码器的域隔离密钥化摘要（64 位小写十六进制）；
* 固定 300 秒有效期、一次性、绑定 ``image_id`` + 用途 ``download``；消费是
  **单条原子条件 UPDATE**（摘要 + 图片 + 用途 + 未消费 + 未过期），成功后
  令牌立即不可再用；
* 只对活跃未过期未删除图片签发（永久图始终有效）；图片不存在/已过期/
  已删除/已消费一律固定 ``not_found``（路由映射固定 404，不泄露原因）；
* 过期**或**已消费令牌在启动引导时清理一次；本模块不启动任何定时任务；
* 令牌生成/写入碰撞按固定次数重试，耗尽后固定 ``db_failed``；所有 SQLite
  异常都映射为固定 :class:`MediaStorageError` code；
* ``repr``、错误消息与日志都**不含**明文、摘要、记录 ID 或图片路径；
  本模块不记录日志、不写审计、不访问网络或账号凭据。
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

from app.media import repository
from app.media.models import (
    DB_FAILED,
    DOWNLOAD_TOKEN_PURPOSE,
    DOWNLOAD_TOKEN_TTL_SECONDS,
    INVALID_INPUT,
    NOT_FOUND,
    MediaStorageError,
    format_utc,
    is_download_token,
    is_image_id,
    media_error,
    new_download_token,
    new_image_id,
    require_download_token,
    require_image_id,
    require_sha256,
    utc_now,
)

__all__ = [
    "CONTENT_PATH_TEMPLATE",
    "DOWNLOAD_TOKEN_LABEL",
    "DownloadTokenService",
    "download_content_url",
    "purge_download_tokens",
]

# 域隔离标签：与其它 sealed_digest 用途（email 等）互不相同。
DOWNLOAD_TOKEN_LABEL = "admin.image_download"
# 固定令牌签发上限（碰撞时重新生成，不做无限重试）。
MAX_ISSUE_ATTEMPTS = 3
# 管理面内容路由的固定形态（明文令牌只拼进查询串一次）。
CONTENT_PATH_TEMPLATE = "/admin/images/{image_id}/content"


def _moment(value: datetime | None) -> datetime:
    if value is None:
        return utc_now()
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise media_error(INVALID_INPUT)
    return value


def download_content_url(image_id: object, raw_token: object) -> str:
    """固定内容 URL + 唯一 ``download`` 查询键；只接受合法 ID 与明文令牌。"""
    clean_id = require_image_id(image_id)
    token = require_download_token(raw_token)
    return CONTENT_PATH_TEMPLATE.format(image_id=clean_id) + "?download=" + token


def purge_download_tokens(
    conn: sqlite3.Connection, *, now: datetime | None = None
) -> int:
    """删除已消费或已过期令牌；任何 SQLite 异常固定 ``db_failed``。"""
    cutoff = format_utc(_moment(now))
    try:
        return repository.purge_download_tokens(conn, now=cutoff)
    except sqlite3.Error:
        raise media_error(DB_FAILED) from None


class DownloadTokenService:
    """签发/消费一次性下载令牌；每个请求构造一次，不复用连接。"""

    def __init__(self, conn: sqlite3.Connection, cipher: object) -> None:
        if conn is None:
            raise ValueError("conn 不能为空")
        if not callable(getattr(cipher, "sealed_digest", None)):
            raise ValueError("cipher 必须提供 sealed_digest")
        self._conn = conn
        self._cipher = cipher

    def __repr__(self) -> str:  # pragma: no cover - 仅用于隐藏细节
        return "DownloadTokenService()"

    # ---------------------------------------------------------------- 签发
    def issue(self, image_id: str, *, now: datetime | None = None) -> str:
        """为活跃未过期未删除图片签发一次性令牌，返回**明文**（仅一次使用）。"""
        clean_id = require_image_id(image_id)
        moment = _moment(now)
        cutoff = format_utc(moment)
        expires_at = format_utc(
            moment + timedelta(seconds=DOWNLOAD_TOKEN_TTL_SECONDS)
        )
        try:
            active = repository.get_active_image(
                self._conn, clean_id, now=cutoff
            )
        except sqlite3.Error:
            raise media_error(DB_FAILED) from None
        if active is None:
            raise media_error(NOT_FOUND)
        for _attempt in range(MAX_ISSUE_ATTEMPTS):
            raw_token = new_download_token()
            token_hash = self._digest(raw_token)
            token_id = new_image_id()
            try:
                repository.insert_download_token(
                    self._conn,
                    token_id=token_id,
                    image_id=clean_id,
                    token_hash=token_hash,
                    purpose=DOWNLOAD_TOKEN_PURPOSE,
                    created_at=cutoff,
                    expires_at=expires_at,
                )
            except sqlite3.IntegrityError:
                # 摘要/ID 唯一约束碰撞：重新生成，固定次数后放弃。
                continue
            except sqlite3.Error:
                raise media_error(DB_FAILED) from None
            return raw_token
        raise media_error(DB_FAILED)

    # ---------------------------------------------------------------- 消费
    def consume(
        self, raw_token: str, image_id: str, *, now: datetime | None = None
    ) -> bool:
        """原子条件消费：形态/绑定/未消费/未过期全部满足才返回 True。"""
        if not is_download_token(raw_token) or not is_image_id(image_id):
            return False
        try:
            token_hash = self._digest(raw_token)
        except MediaStorageError:
            return False
        cutoff = format_utc(_moment(now))
        try:
            return repository.consume_download_token(
                self._conn,
                token_hash=token_hash,
                image_id=image_id,  # type: ignore[arg-type]
                purpose=DOWNLOAD_TOKEN_PURPOSE,
                now=cutoff,
            )
        except sqlite3.Error:
            raise media_error(DB_FAILED) from None

    # ---------------------------------------------------------------- 清理
    def purge(self, *, now: datetime | None = None) -> int:
        return purge_download_tokens(self._conn, now=now)

    # ---------------------------------------------------------------- 内部
    def _digest(self, raw_token: str) -> str:
        try:
            digest = self._cipher.sealed_digest(raw_token, DOWNLOAD_TOKEN_LABEL)
        except Exception:
            raise media_error(INVALID_INPUT) from None
        return require_sha256(digest)

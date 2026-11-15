"""媒体结果服务（Phase 5B）：存储、软删除、到期清理、磁盘准入与签名 URL。

边界：

* ``store_result`` **只供未来 adapter 调用**；本阶段没有任何路由调用它，
  因此不会产生假图片运行时结果；
* 存储只接受魔数匹配的 PNG/JPEG/WebP，大小受 ``Settings.result_max_bytes`` 限制；
  随机 opaque 路径、``0600``、原子写 + ``fsync``、失败清理；
* 新图 ``expires_at = created_at + runtime retention_days``（默认 30 天）；
* 写入前**先**清理到期图、再清理崩溃遗留（严格 ``.tmp-*`` 与无 DB 记录的
  孤儿媒体文件），然后才按 runtime settings 判定磁盘水位；命中固定
  ``disk_low``，**不删除任何未过期或永久图**；
* 软删除先删文件再写 ``deleted_at``；文件缺失也可软删除；永久图
  （``expires_at IS NULL``）与未到期图永不被清理逻辑选中；系统时钟回拨时
  ``deleted_at`` 取 ``max(now, created_at)``，绝不早于 ``created_at``；
* 清理时机只有「bootstrap 一次」与「每次 ``store_result`` 前」，本模块
  不启动任何定时器/后台线程；
* 所有 SQLite 异常与文件异常都映射为固定 :class:`MediaStorageError` code
  （``db_failed``/``cleanup_failed``/``delete_failed``/``not_found`` 等），
  不向调用方泄露 SQL、真实路径、文件名或记录内容；
* 运行参数一律经 :class:`RuntimeSettingsService` 只读解析，非法已保存值
  fail-closed（原样抛出固定 ``RuntimeSettingsError``）；
* 错误只带固定 code；``repr`` 不含字节、路径或摘要；不记日志。
"""

from __future__ import annotations

import itertools
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterator

from app.images import signing
from app.media import repository, storage
from app.media.admin import (
    ADMIN_IMAGE_PAGE_SIZE,
    AdminImageListItem,
    AdminImagePage,
    ImageState,
    image_state_for,
    require_batch_ids,
)
from app.media.models import (
    DB_FAILED,
    DISK_LOW,
    EXTENSIONS,
    INVALID_FORMAT,
    INVALID_INPUT,
    MAX_URL_TTL_SECONDS,
    NOT_FOUND,
    WRITE_FAILED,
    MediaStorageError,
    StoredImage,
    detect_format,
    expires_at_for,
    format_utc,
    media_error,
    mime_for_format,
    new_image_id,
    parse_relative_path,
    relative_path,
    require_account_id,
    require_format,
    require_image_bytes,
    require_image_id,
    sha256_hex,
    utc_now,
)
from app.runtime_settings.service import RuntimeSettingsService

__all__ = ["MediaService", "cleanup_orphan_images", "purge_expired_images"]

_SAVEPOINT_SEQ = itertools.count(1)


@contextmanager
def _transaction(conn: sqlite3.Connection) -> Iterator[None]:
    """外层无事务时 ``BEGIN IMMEDIATE``；已有事务时用唯一 SAVEPOINT 嵌套。"""
    if conn.in_transaction:
        name = f"media_sp_{next(_SAVEPOINT_SEQ)}"
        conn.execute(f"SAVEPOINT {name}")
        try:
            yield
        except BaseException:
            try:
                conn.execute(f"ROLLBACK TO SAVEPOINT {name}")
            except sqlite3.Error:
                pass
            try:
                conn.execute(f"RELEASE SAVEPOINT {name}")
            except sqlite3.Error:
                pass
            raise
        else:
            conn.execute(f"RELEASE SAVEPOINT {name}")
        return

    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    else:
        conn.execute("COMMIT")


def _moment(value: datetime | None) -> datetime:
    if value is None:
        return utc_now()
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise media_error(INVALID_INPUT)
    return value


def purge_expired_images(
    conn: sqlite3.Connection,
    *,
    media_dir: str | Path,
    now: datetime | None = None,
) -> int:
    """删除**仅已过期且未删除**的图片文件并软删除；返回处理条数。

    永久图与未到期图不会被选中；文件缺失时仍完成软删除。任何文件/数据库
    失败都抛固定错误（调用方据此 fail-closed，例如 bootstrap 阻止启动）。
    ``deleted_at`` 取 ``max(now, created_at)``：系统时钟回拨时不写入早于
    ``created_at`` 的时间戳（也不会泄露 SQLite 原始异常）。
    """
    cutoff = format_utc(_moment(now))
    try:
        expired = repository.list_expired(conn, now=cutoff)
    except sqlite3.Error:
        raise media_error(DB_FAILED) from None
    removed = 0
    for image in expired:
        storage.delete_image(media_dir, image.path)
        deleted_at = max(cutoff, image.created_at)
        try:
            with _transaction(conn):
                repository.mark_deleted(conn, image.id, deleted_at=deleted_at)
        except sqlite3.Error:
            raise media_error(DB_FAILED) from None
        removed += 1
    return removed


def cleanup_orphan_images(
    conn: sqlite3.Connection,
    *,
    media_dir: str | Path,
) -> int:
    """清理 ``images/`` 内崩溃遗留：严格 ``.tmp-*`` 与无 DB 记录的孤儿文件。

    受保护集合是数据库里的**全部**路径（含永久/未到期/已软删除记录），
    因此已登记文件绝不被删除；数据库查询与文件操作失败都抛固定 code。
    """
    try:
        registered = repository.list_image_paths(conn)
    except sqlite3.Error:
        raise media_error(DB_FAILED) from None
    protected: set[str] = set()
    for path in registered:
        try:
            image_id, ext = parse_relative_path(path)
        except MediaStorageError:
            # 形态已由 0006 固定；意外形态不参与保护判定，也不会被清理命中
            continue
        protected.add(f"{image_id}.{ext}")
    return storage.cleanup_artifacts(media_dir, protected_names=frozenset(protected))


class MediaService:
    """媒体结果存储/读取/清理入口（每个调用方构造一次，不复用连接）。"""

    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        media_dir: str | Path,
        result_max_bytes: int,
        base_url: str,
        signing_key: bytes | None = None,
        secrets_dir: str | Path | None = None,
    ) -> None:
        if conn is None:
            raise ValueError("conn 不能为空")
        if type(result_max_bytes) is not int or result_max_bytes <= 0:
            raise ValueError("result_max_bytes 必须是正整数")
        if not isinstance(base_url, str) or not base_url:
            raise ValueError("base_url 不能为空")
        self._conn = conn
        self._media_dir = Path(media_dir)
        self._result_max_bytes = result_max_bytes
        self._base_url = base_url
        self._signing_key = signing_key
        self._secrets_dir = None if secrets_dir is None else Path(secrets_dir)

    # ---------------------------------------------------------------- 运行参数
    def settings(self):
        """只读解析 runtime settings；非法已保存值 fail-closed。"""
        return RuntimeSettingsService(self._conn).resolve()

    # ---------------------------------------------------------------- 清理
    def purge_expired(self, *, now: datetime | None = None) -> int:
        return purge_expired_images(self._conn, media_dir=self._media_dir, now=now)

    def cleanup_orphans(self) -> int:
        """清理崩溃遗留（严格 ``.tmp-*`` 与无 DB 记录的孤儿媒体文件）。"""
        return cleanup_orphan_images(self._conn, media_dir=self._media_dir)

    # ---------------------------------------------------------------- 写入
    def store_result(
        self,
        data: bytes,
        *,
        format: str | None = None,
        account_id: str | None = None,
        now: datetime | None = None,
    ) -> StoredImage:
        """存储一条媒体结果（仅未来 adapter 调用；当前无路由调用）。"""
        payload = require_image_bytes(data, limit=self._result_max_bytes)
        detected = detect_format(payload)
        fmt = detected if format is None else require_format(format)
        if fmt != detected:
            raise media_error(INVALID_FORMAT)
        account = require_account_id(account_id)
        settings = self.settings()
        moment = _moment(now)
        # 先清理到期图，再清理崩溃遗留，最后做磁盘水位判定；
        # 三步都不触碰有 DB 记录的未过期/永久图。
        self.purge_expired(now=moment)
        self.cleanup_orphans()
        free, total = storage.disk_usage_snapshot(self._media_dir)
        if not storage.disk_allows(
            free,
            total,
            min_free_bytes=settings.media_min_free_bytes,
            min_free_ratio=settings.media_min_free_ratio,
        ):
            raise media_error(DISK_LOW)

        image_id = new_image_id()
        rel = relative_path(image_id, fmt)
        created_at = format_utc(moment)
        expires_at = format_utc(expires_at_for(moment, settings.media_retention_days))
        digest = sha256_hex(payload)
        storage.write_image(
            self._media_dir, image_id=image_id, format=fmt, data=payload
        )
        try:
            with _transaction(self._conn):
                repository.insert_image(
                    self._conn,
                    image_id=image_id,
                    account_id=account,
                    format=fmt,
                    size_bytes=len(payload),
                    sha256=digest,
                    path=rel,
                    created_at=created_at,
                    expires_at=expires_at,
                )
        except sqlite3.Error:
            self._discard(rel)
            raise media_error(DB_FAILED) from None
        except BaseException:
            self._discard(rel)
            raise
        return StoredImage(
            id=image_id,
            account_id=account,
            format=fmt,
            bytes=len(payload),
            sha256=digest,
            path=rel,
            created_at=created_at,
            expires_at=expires_at,
            deleted_at=None,
        )

    # ---------------------------------------------------------------- 软删除
    def delete_result(
        self, image_id: str, *, now: datetime | None = None
    ) -> bool:
        """先删文件再软删除元数据；缺失文件也可软删除。

        ``deleted_at`` 取 ``max(now, created_at)``，系统时钟回拨时绝不早于
        ``created_at``；数据库异常一律固定 ``db_failed``（不泄露 SQL/路径）。
        """
        clean_id = require_image_id(image_id)
        moment = _moment(now)
        try:
            record = repository.get_image(self._conn, clean_id)
        except sqlite3.Error:
            raise media_error(DB_FAILED) from None
        if record is None or record.deleted_at is not None:
            return False
        storage.delete_image(self._media_dir, record.path)
        deleted_at = max(format_utc(moment), record.created_at)
        try:
            with _transaction(self._conn):
                repository.mark_deleted(
                    self._conn, clean_id, deleted_at=deleted_at
                )
        except sqlite3.Error:
            raise media_error(DB_FAILED) from None
        return True

    # ---------------------------------------------------------------- 管理面
    def list_images(
        self,
        *,
        page: int = 1,
        state: ImageState | str | None = None,
        format: str | None = None,
        tag: str | None = None,
        created_from: str | None = None,
        created_to: str | None = None,
        now: datetime | None = None,
    ) -> AdminImagePage:
        """管理面只读安全分页：固定 25/页，状态默认 ``active``。

        非法页码/状态/格式固定 ``invalid_input``（路由映射固定 400），不回显
        任何输入；返回项只包含掩码 ID 与公开元数据。
        """
        if type(page) is not int or page < 1:
            raise media_error(INVALID_INPUT)
        resolved = ImageState.ACTIVE if state is None else ImageState.parse(state)
        fmt = None if format is None else require_format(format)
        cutoff = format_utc(_moment(now))
        try:
            total = repository.count_admin_images(
                self._conn,
                state=resolved,
                format=fmt,
                now=cutoff,
                created_from=created_from,
                created_to=created_to,
                tag=tag,
            )
            total_pages = max(
                1, (total + ADMIN_IMAGE_PAGE_SIZE - 1) // ADMIN_IMAGE_PAGE_SIZE
            )
            if page > total_pages:
                raise media_error(INVALID_INPUT)
            items = repository.list_admin_images(
                self._conn,
                state=resolved,
                format=fmt,
                now=cutoff,
                limit=ADMIN_IMAGE_PAGE_SIZE,
                offset=(page - 1) * ADMIN_IMAGE_PAGE_SIZE,
                created_from=created_from,
                created_to=created_to,
                tag=tag,
            )
        except sqlite3.Error:
            raise media_error(DB_FAILED) from None
        return AdminImagePage(
            items=items, page=page, page_size=ADMIN_IMAGE_PAGE_SIZE, total=total
        )

    def image_summary(
        self, image_id: str, *, now: datetime | None = None
    ) -> AdminImageListItem | None:
        """单条安全视图（确认页）；不存在返回 None，畸形 ID 固定错误。"""
        clean_id = require_image_id(image_id)
        cutoff = format_utc(_moment(now))
        try:
            return repository.get_admin_image_summary(
                self._conn, clean_id, now=cutoff
            )
        except sqlite3.Error:
            raise media_error(DB_FAILED) from None

    def image_summaries(
        self, image_ids: object, *, now: datetime | None = None
    ) -> tuple[AdminImageListItem, ...]:
        """批量第一步的安全列表：所有 ID 必须存在且未删除，否则固定 not_found。"""
        clean_ids = require_batch_ids(image_ids)
        cutoff = format_utc(_moment(now))
        try:
            records = repository.get_images(self._conn, clean_ids)
        except sqlite3.Error:
            raise media_error(DB_FAILED) from None
        found = {record.id: record for record in records}
        if len(found) != len(clean_ids):
            raise media_error(NOT_FOUND)
        items: list[AdminImageListItem] = []
        for image_id in clean_ids:
            record = found[image_id]
            if record.deleted_at is not None:
                raise media_error(NOT_FOUND)
            items.append(
                AdminImageListItem(
                    id=record.id,
                    format=record.format,
                    bytes=record.bytes,
                    created_at=record.created_at,
                    expires_at=record.expires_at,
                    deleted_at=record.deleted_at,
                    state=image_state_for(
                        expires_at=record.expires_at,
                        deleted_at=record.deleted_at,
                        now=cutoff,
                    ),
                )
            )
        return tuple(items)

    # ---------------------------------------------------------------- 图片库运维
    def set_tags(
        self, image_id: str, tags: object, *, now: datetime | None = None
    ) -> AdminImageListItem:
        """覆盖设置标签（最多 10 个，自动去重/小写）；不存在或已删除固定 404。"""
        from app.media.admin import normalize_tags
        from app.media import library_repository

        clean_id = require_image_id(image_id)
        normalized = normalize_tags(tags)
        cutoff = format_utc(_moment(now))
        try:
            record = repository.get_image(self._conn, clean_id)
        except sqlite3.Error:
            raise media_error(DB_FAILED) from None
        if record is None or record.deleted_at is not None:
            raise media_error(NOT_FOUND)
        try:
            with _transaction(self._conn):
                if not library_repository.update_image_tags(
                    self._conn, image_id=clean_id, tags=normalized
                ):
                    raise media_error(NOT_FOUND)
        except sqlite3.Error:
            raise media_error(DB_FAILED) from None
        item = self.image_summary(clean_id, now=now)
        if item is None:  # pragma: no cover
            raise media_error(NOT_FOUND)
        return item

    def list_tags(self) -> tuple[str, ...]:
        from app.media import library_repository

        try:
            return library_repository.list_image_tags(self._conn)
        except sqlite3.Error:
            raise media_error(DB_FAILED) from None

    def stats(self, *, now: datetime | None = None) -> dict[str, int]:
        """图片数量/字节与磁盘空间（只读；失败固定 code）。"""
        from app.media import library_repository

        cutoff = format_utc(_moment(now))
        try:
            data = library_repository.image_stats(self._conn, now=cutoff)
        except sqlite3.Error:
            raise media_error(DB_FAILED) from None
        free, total = storage.disk_usage_snapshot(self._media_dir)
        data["disk_free_bytes"] = int(free)
        data["disk_total_bytes"] = int(total)
        return data

    def ensure_thumbnail(self, image_id: str) -> Path:
        """生成/复用 320px PNG 缩略图（只读原图；失败固定 write_failed）。"""
        clean_id = require_image_id(image_id)
        record, target = self.open_active_image(clean_id)
        thumb = storage.thumbnail_path(self._media_dir, clean_id)
        try:
            if thumb.is_file() and thumb.stat().st_mtime >= target.stat().st_mtime:
                return thumb
        except OSError:
            pass
        try:
            import io

            from PIL import Image, ImageOps

            with Image.open(target) as image:
                image = ImageOps.exif_transpose(image)
                if image.mode not in {"RGB", "RGBA"}:
                    image = image.convert("RGB")
                image.thumbnail((320, 320), Image.LANCZOS)
                buffer = io.BytesIO()
                image.save(buffer, format="PNG", optimize=True)
            return storage.write_thumbnail(
                self._media_dir, clean_id, buffer.getvalue()
            )
        except MediaStorageError:
            raise
        except Exception:
            raise media_error(WRITE_FAILED) from None

    def zip_images(self, image_ids: object) -> bytes:
        """把选中的活跃图片打包为 ZIP（字节）；单次上限 200 MB。"""
        import io
        import zipfile

        clean_ids = require_batch_ids(image_ids)
        buffer = io.BytesIO()
        added = 0
        total = 0
        used_names: set[str] = set()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for image_id in clean_ids:
                try:
                    record, target = self.open_active_image(image_id)
                except MediaStorageError:
                    continue
                try:
                    payload = target.read_bytes()
                except OSError:
                    continue
                total += len(payload)
                if total > 200 * 1024 * 1024:
                    raise media_error(INVALID_INPUT)
                name = f"{image_id}.{EXTENSIONS.get(record.format, 'png')}"
                if name in used_names:
                    continue
                used_names.add(name)
                archive.writestr(name, payload)
                added += 1
        if added == 0:
            raise media_error(NOT_FOUND)
        return buffer.getvalue()

    def compress_images(self) -> dict[str, int]:
        """重新压缩 PNG（Pillow optimize），仅在更小时替换并回写 bytes/sha256。"""
        import os

        from app.media import library_repository

        rows = self._conn.execute(
            "SELECT id, path FROM images WHERE deleted_at IS NULL AND format = 'png'"
        ).fetchall()
        compressed = 0
        saved = 0
        for row in rows:
            image_id = str(row[0])
            relative = str(row[1])
            try:
                target = storage.resolve_image_path(self._media_dir, relative)
            except MediaStorageError:
                continue
            try:
                original = target.stat().st_size
                from io import BytesIO

                from PIL import Image, ImageOps

                with Image.open(target) as image:
                    image = ImageOps.exif_transpose(image)
                    buffer = BytesIO()
                    image.save(buffer, format="PNG", optimize=True)
                payload = buffer.getvalue()
                if not payload or len(payload) >= original:
                    continue
                temp = target.with_name(target.name + ".tmp-compress")
                fd = os.open(
                    temp,
                    os.O_WRONLY
                    | os.O_CREAT
                    | os.O_TRUNC
                    | getattr(os, "O_BINARY", 0),
                    storage.FILE_MODE,
                )
                try:
                    os.write(fd, payload)
                    os.fsync(fd)
                finally:
                    os.close(fd)
                os.replace(temp, target)
            except Exception:
                try:
                    target.with_name(target.name + ".tmp-compress").unlink()
                except OSError:
                    pass
                continue
            try:
                with _transaction(self._conn):
                    library_repository.update_image_content(
                        self._conn,
                        image_id=image_id,
                        size_bytes=len(payload),
                        sha256=sha256_hex(payload),
                    )
            except sqlite3.Error:
                continue
            compressed += 1
            saved += original - len(payload)
            storage.delete_thumbnail(self._media_dir, image_id)
        return {"compressed": compressed, "saved_bytes": saved}

    def delete_to_target(
        self, target_free_bytes: int, *, now: datetime | None = None
    ) -> dict[str, int]:
        """删除最旧的活跃、非永久图片，直到可用空间达到目标（软删除）。"""
        from app.media import library_repository

        if type(target_free_bytes) is not int or target_free_bytes <= 0:
            raise media_error(INVALID_INPUT)
        cutoff = format_utc(_moment(now))
        free, _total = storage.disk_usage_snapshot(self._media_dir)
        removed = 0
        freed = 0
        try:
            candidates = library_repository.list_oldest_active(
                self._conn, now=cutoff, limit=5000
            )
        except sqlite3.Error:
            raise media_error(DB_FAILED) from None
        for image_id, relative in candidates:
            if free >= target_free_bytes:
                break
            if removed >= 500:
                break
            try:
                size = storage.resolve_image_path(
                    self._media_dir, relative
                ).stat().st_size
            except (MediaStorageError, OSError):
                size = 0
            try:
                storage.delete_image(self._media_dir, relative)
            except MediaStorageError:
                pass
            try:
                with _transaction(self._conn):
                    repository.mark_deleted(
                        self._conn, image_id, deleted_at=cutoff
                    )
            except sqlite3.Error:
                raise media_error(DB_FAILED) from None
            storage.delete_thumbnail(self._media_dir, image_id)
            removed += 1
            freed += size
            free += size
        return {"removed": removed, "freed_bytes": freed, "free_bytes": free}

    def batch_delete_results(
        self, image_ids: object, *, now: datetime | None = None
    ) -> int:
        """批量软删除：全部预校验通过后才开始文件操作，标记在单事务内完成。

        语义如实说明：先在一个大事务内按固定参数读取全部记录并校验
        （缺失/已删除一律固定 ``not_found``，此时**不发生任何文件删除或
        DB 写入**），再删除文件，最后在同一事务内逐条条件标记
        ``deleted_at`` 并提交。文件系统与数据库**不承诺全局原子性**：若中途
        文件删除失败，事务回滚、不写入任何 ``deleted_at``，但此前已删除的
        文件不会回来（后续读取为 404，启动清理不会恢复记录）。永久/未到期
        图可被管理员显式删除；自动清理的永久/未到期保护语义不变。
        """
        clean_ids = require_batch_ids(image_ids)
        moment = _moment(now)
        cutoff = format_utc(moment)
        try:
            with _transaction(self._conn):
                records = repository.get_images(self._conn, clean_ids)
                found = {record.id: record for record in records}
                if len(found) != len(clean_ids):
                    raise media_error(NOT_FOUND)
                for image_id in clean_ids:
                    if found[image_id].deleted_at is not None:
                        raise media_error(NOT_FOUND)
                # 预校验全部通过后才触碰文件；失败即回滚（不写 deleted_at）。
                for image_id in clean_ids:
                    storage.delete_image(self._media_dir, found[image_id].path)
                for image_id in clean_ids:
                    repository.mark_deleted(
                        self._conn,
                        image_id,
                        deleted_at=max(cutoff, found[image_id].created_at),
                    )
        except MediaStorageError:
            raise
        except sqlite3.Error:
            raise media_error(DB_FAILED) from None
        return len(clean_ids)

    # ---------------------------------------------------------------- 读取
    def open_active_image(
        self, image_id: str, *, now: datetime | None = None
    ) -> tuple[StoredImage, Path]:
        """返回活跃未过期记录与安全绝对路径；任何不满足条件都固定 not_found。

        返回路径前做交付前检查（媒体根/子目录/目标的 ``lstat``、``O_NOFOLLOW``
        打开与 inode 一致性）；调用方随后用 ``FileResponse`` 按路径重开，
        该重开窗口内的替换**不能**由当前实现消除。
        """
        clean_id = require_image_id(image_id)
        cutoff = format_utc(_moment(now))
        try:
            record = repository.get_active_image(self._conn, clean_id, now=cutoff)
        except sqlite3.Error:
            raise media_error(DB_FAILED) from None
        if record is None:
            raise media_error(NOT_FOUND)
        try:
            _, ext = parse_relative_path(record.path)
            mime_for_format(record.format)
            if EXTENSIONS[record.format] != ext:
                raise media_error(NOT_FOUND)
            # 交付前：lstat 拒绝符号链接/非普通文件，并用 O_NOFOLLOW 打开
            # 校验 inode；框架后续 FileResponse 按路径重开的窗口仍在。
            target = storage.verify_read_target(self._media_dir, record.path)
        except MediaStorageError:
            raise media_error(NOT_FOUND) from None
        return record, target

    # ---------------------------------------------------------------- 对外 URL
    def build_public_url(self, image_id: str) -> str:
        """稳定公开 URL（与参考项目一致）：随机 32hex ID 即能力凭据。

        不依赖签名/到期；``build_signed_url`` 仍保留给需要显式签名的场景。
        """
        clean_id = require_image_id(image_id)
        return f"{self._base_url.rstrip('/')}/media/images/{clean_id}"

    # ---------------------------------------------------------------- 签名 URL
    def build_signed_url(
        self,
        image_id: str,
        *,
        now: datetime | None = None,
        ttl_seconds: int | None = None,
    ) -> str:
        """生成对外签名 URL：``Settings.base_url`` + 媒体路径 + 运行时 TTL。

        TTL 受 runtime settings（60..3600）与 :data:`MAX_URL_TTL_SECONDS` 双重
        约束；绝不从请求 ``Host`` 推导基址。
        """
        clean_id = require_image_id(image_id)
        settings = self.settings()
        if ttl_seconds is None:
            ttl = int(settings.media_url_ttl_seconds)
        else:
            if (
                type(ttl_seconds) is not int
                or ttl_seconds <= 0
                or ttl_seconds > MAX_URL_TTL_SECONDS
            ):
                raise media_error(INVALID_INPUT)
            ttl = ttl_seconds
        if ttl <= 0 or ttl > MAX_URL_TTL_SECONDS:
            raise media_error(INVALID_INPUT)
        moment = _moment(now)
        exp = int(moment.timestamp()) + ttl
        try:
            return signing.build_media_url(
                self._base_url, self._require_signing_key(), clean_id, exp
            )
        except signing.MediaSignatureError:
            raise media_error(INVALID_INPUT) from None

    # ---------------------------------------------------------------- 内部
    def _require_signing_key(self) -> bytes:
        if self._signing_key is not None:
            return self._signing_key
        if self._secrets_dir is None:
            raise media_error(INVALID_INPUT)
        from app.security import keys as key_files

        try:
            return key_files.load_media_signing_key(self._secrets_dir)
        except Exception:
            raise media_error(INVALID_INPUT) from None

    def _discard(self, relative: str) -> None:
        try:
            storage.delete_image(self._media_dir, relative)
        except MediaStorageError:
            pass

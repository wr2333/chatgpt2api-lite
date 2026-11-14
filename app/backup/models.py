"""备份快照清单模型与严格路径/名称校验（纯逻辑，无文件 I/O）。

边界（Master 已批准的运维切片）：

* 清单只接受固定格式名/固定版本与**固定字段集**：未知字段、重复 JSON 键、
  错误类型（含把 ``bool`` 当整数）、越界大小/长度、未排序或重复的媒体条目
  一律 fail-closed（``BackupError`` 固定 code）；
* 媒体相对路径只允许 ``media/<安全段>[/<安全段>...]``：拒绝绝对路径、``..``、
  反斜杠、NUL、隐藏段、超长路径与 ``media/tmp``（导入暂存临时目录）；
* 快照名只允许 ``snapshot-<UTC>-<8hex>`` / ``rollback-<UTC>-<8hex>`` 单段形态，
  拒绝绝对路径与任何分隔符（路径穿越在解析前就被拒绝）；
* 本模块不读文件、不访问数据库/网络、不记录日志；错误消息只含固定 code，
  **不**携带数据库内容、媒体原文、凭据或绝对路径。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Final

__all__ = [
    "BackupError",
    "CREATED_AT_FORMAT",
    "DB_DIRNAME",
    "DB_FILENAME",
    "DB_SNAPSHOT_PATH",
    "DIR_MODE",
    "FILE_MODE",
    "FileEntry",
    "FORMAT_NAME",
    "FORMAT_VERSION",
    "IMAGES_DIRNAME",
    "MANIFEST_FILENAME",
    "MAX_MANIFEST_BYTES",
    "MAX_MEDIA_ENTRIES",
    "MAX_PATH_LENGTH",
    "MEDIA_DIRNAME",
    "Manifest",
    "SNAPSHOT_PREFIXES",
    "format_snapshot_stamp",
    "format_utc",
    "manifest_to_bytes",
    "parse_manifest",
    "require_snapshot_name",
    "validate_media_path",
    "validate_relative_path",
]

FORMAT_NAME: Final = "chatgpt2api-lite-backup"
FORMAT_VERSION: Final = 1
MANIFEST_FILENAME: Final = "manifest.json"
DB_DIRNAME: Final = "db"
DB_FILENAME: Final = "app.sqlite3"
DB_SNAPSHOT_PATH: Final = f"{DB_DIRNAME}/{DB_FILENAME}"
MEDIA_DIRNAME: Final = "media"
IMAGES_DIRNAME: Final = "images"
SNAPSHOT_PREFIXES: Final = ("snapshot", "rollback")

# 最小权限：快照目录 0700、快照文件 0600（媒体目标目录沿用 0750）。
DIR_MODE: Final = 0o700
FILE_MODE: Final = 0o600

MAX_MANIFEST_BYTES: Final = 8 * 1024 * 1024
MAX_MEDIA_ENTRIES: Final = 100_000
MAX_PATH_LENGTH: Final = 512
MAX_SCHEMA_VERSION: Final = 1_000_000

CREATED_AT_FORMAT: Final = "%Y-%m-%dT%H:%M:%SZ"
_STAMP_FORMAT: Final = "%Y%m%dT%H%M%SZ"

_SHA256_RE: Final = re.compile(r"\A[0-9a-f]{64}\Z")
_CREATED_AT_RE: Final = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z")
_SNAPSHOT_NAME_RE: Final = re.compile(
    r"\A(?:snapshot|rollback)-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}\Z"
)
_SEGMENT_RE: Final = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")

_MANIFEST_KEYS: Final = frozenset(
    {"format", "format_version", "schema_version", "created_at", "database", "media"}
)
_FILE_KEYS: Final = frozenset({"path", "size", "sha256"})


class BackupError(RuntimeError):
    """备份/恢复失败；消息只含固定 code（不含内容、路径或凭据）。"""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def format_utc(moment: datetime) -> str:
    """把 UTC 时间格式化为清单使用的时间串（调用方保证 aware）。"""
    return moment.astimezone(timezone.utc).strftime(CREATED_AT_FORMAT)


def format_snapshot_stamp(moment: datetime) -> str:
    """快照名使用的时间戳（仅 UTC、无分隔符）。"""
    return moment.astimezone(timezone.utc).strftime(_STAMP_FORMAT)


def require_snapshot_name(name: object) -> str:
    """校验快照名单段形态；不合法一律固定 ``invalid_snapshot_name``。"""
    if not isinstance(name, str):
        raise BackupError("invalid_snapshot_name")
    if not _SNAPSHOT_NAME_RE.match(name):
        raise BackupError("invalid_snapshot_name")
    return name


def validate_relative_path(relative: object) -> str:
    """校验快照内相对路径（无绝对路径/穿越/反斜杠/NUL/隐藏段）。"""
    if not isinstance(relative, str):
        raise BackupError("manifest_invalid")
    if not relative or len(relative) > MAX_PATH_LENGTH:
        raise BackupError("manifest_invalid")
    if "\x00" in relative or "\\" in relative or relative.startswith("/"):
        raise BackupError("manifest_invalid")
    parts = relative.split("/")
    if len(parts) < 2:
        raise BackupError("manifest_invalid")
    for part in parts:
        if _SEGMENT_RE.match(part) is None:
            raise BackupError("manifest_invalid")
    return relative


def validate_media_path(relative: object) -> str:
    """校验清单中的媒体相对路径（``media/...``，无穿越/tmp/隐藏段）。"""
    validate_relative_path(relative)
    parts = str(relative).split("/")
    if parts[0] != MEDIA_DIRNAME:
        raise BackupError("manifest_invalid")
    if parts[1] == "tmp":
        raise BackupError("manifest_invalid")
    return str(relative)


def _require_int(value: object, *, minimum: int, maximum: int) -> int:
    if type(value) is not int or value < minimum or value > maximum:
        raise BackupError("manifest_invalid")
    return int(value)


def _require_text(value: object, *, maximum: int) -> str:
    if not isinstance(value, str) or not value or len(value) > maximum:
        raise BackupError("manifest_invalid")
    return value


def _require_created_at(value: object) -> str:
    """创建时间必须是真实的 UTC ``YYYY-MM-DDTHH:MM:SSZ``。"""
    if not isinstance(value, str) or _CREATED_AT_RE.match(value) is None:
        raise BackupError("manifest_invalid")
    try:
        datetime.strptime(value, CREATED_AT_FORMAT)
    except ValueError:
        raise BackupError("manifest_invalid") from None
    return value


@dataclass(frozen=True, slots=True)
class FileEntry:
    """清单中的单个文件条目（相对路径 + 字节数 + SHA-256）。"""

    path: str
    size: int
    sha256: str

    def __post_init__(self) -> None:
        validate_relative_path(self.path)
        _require_int(self.size, minimum=0, maximum=2**62)
        if not isinstance(self.sha256, str) or _SHA256_RE.match(self.sha256) is None:
            raise BackupError("manifest_invalid")


@dataclass(frozen=True, slots=True)
class Manifest:
    """快照清单（固定格式版本 + 当前 schema + 数据库/媒体校验和）。"""

    format_version: int
    schema_version: int
    created_at: str
    database: FileEntry
    media: tuple[FileEntry, ...]

    def __post_init__(self) -> None:
        if type(self.format_version) is not int or self.format_version != FORMAT_VERSION:
            raise BackupError("manifest_invalid")
        _require_int(
            self.schema_version, minimum=1, maximum=MAX_SCHEMA_VERSION
        )
        _require_created_at(self.created_at)
        if not isinstance(self.database, FileEntry):
            raise BackupError("manifest_invalid")
        if self.database.path != DB_SNAPSHOT_PATH:
            raise BackupError("manifest_invalid")
        if not isinstance(self.media, tuple):
            raise BackupError("manifest_invalid")
        if len(self.media) > MAX_MEDIA_ENTRIES:
            raise BackupError("manifest_invalid")
        previous = ""
        for entry in self.media:
            if not isinstance(entry, FileEntry):
                raise BackupError("manifest_invalid")
            validate_media_path(entry.path)
            if entry.path <= previous:
                # 严格升序：既拒绝重复，也保证清单确定性。
                raise BackupError("manifest_invalid")
            previous = entry.path

    @property
    def media_count(self) -> int:
        return len(self.media)


def manifest_to_bytes(manifest: Manifest) -> bytes:
    """序列化清单（键排序、ASCII 转义、单行 + 换行）。"""
    if not isinstance(manifest, Manifest):
        raise BackupError("manifest_invalid")
    payload: dict[str, Any] = {
        "format": FORMAT_NAME,
        "format_version": manifest.format_version,
        "schema_version": manifest.schema_version,
        "created_at": manifest.created_at,
        "database": {
            "path": manifest.database.path,
            "size": manifest.database.size,
            "sha256": manifest.database.sha256,
        },
        "media": [
            {"path": entry.path, "size": entry.size, "sha256": entry.sha256}
            for entry in manifest.media
        ],
    }
    return (
        json.dumps(payload, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
        + "\n"
    ).encode("utf-8")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _parse_file_entry(raw: object) -> FileEntry:
    if not isinstance(raw, dict) or set(raw) != _FILE_KEYS:
        raise BackupError("manifest_invalid")
    path = _require_text(raw["path"], maximum=MAX_PATH_LENGTH)
    size = _require_int(raw["size"], minimum=0, maximum=2**62)
    sha = raw["sha256"]
    if not isinstance(sha, str):
        raise BackupError("manifest_invalid")
    return FileEntry(path=path, size=size, sha256=sha)


def parse_manifest(data: object) -> Manifest:
    """严格解析清单字节；任何未知/缺失/重复/类型错误都 fail-closed。"""
    if not isinstance(data, (bytes, bytearray)):
        raise BackupError("manifest_invalid")
    payload = bytes(data)
    if len(payload) > MAX_MANIFEST_BYTES:
        raise BackupError("manifest_invalid")
    try:
        text = payload.decode("utf-8")
        raw = json.loads(text, object_pairs_hook=_reject_duplicate_keys)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise BackupError("manifest_invalid") from None
    if not isinstance(raw, dict) or set(raw) != _MANIFEST_KEYS:
        raise BackupError("manifest_invalid")
    if raw["format"] != FORMAT_NAME:
        raise BackupError("manifest_invalid")
    format_version = _require_int(
        raw["format_version"], minimum=0, maximum=MAX_SCHEMA_VERSION
    )
    if format_version != FORMAT_VERSION:
        raise BackupError("unsupported_format_version")
    schema_version = _require_int(
        raw["schema_version"], minimum=1, maximum=MAX_SCHEMA_VERSION
    )
    created_at = _require_created_at(raw["created_at"])
    database = _parse_file_entry(raw["database"])
    media_raw = raw["media"]
    if not isinstance(media_raw, list):
        raise BackupError("manifest_invalid")
    if len(media_raw) > MAX_MEDIA_ENTRIES:
        raise BackupError("manifest_invalid")
    media = tuple(_parse_file_entry(item) for item in media_raw)
    return Manifest(
        format_version=FORMAT_VERSION,
        schema_version=schema_version,
        created_at=created_at,
        database=database,
        media=media,
    )

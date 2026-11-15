"""Phase 5B/5C 迁移：``0006_images.sql`` / ``0013_drop_image_download_tokens.sql``
链、schema、严格约束与 FK 级联。"""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from app import db, migrate

PNG_ID = "1" * 32
ACCOUNT_ID = "2" * 32
CREATED = "2026-01-01T00:00:00.000000Z"
EXPIRES = "2026-01-31T00:00:00.000000Z"
SHA = "a" * 64
PATH = f"images/{PNG_ID}.png"


def _table_names(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    return {str(row[0]) for row in rows}


def _index_names(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='images'"
    ).fetchall()
    return {
        str(row[0]) for row in rows if not str(row[0]).startswith("sqlite_")
    }


class ImagesMigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = Path(self._tmp.name) / "db" / "app.sqlite3"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    def _insert(
        self,
        conn: sqlite3.Connection,
        *,
        image_id: str = PNG_ID,
        account_id: str | None = None,
        format: str = "png",
        size_bytes: object = 128,
        sha256: str = SHA,
        path: str = PATH,
        created_at: str = CREATED,
        expires_at: str | None = EXPIRES,
        deleted_at: str | None = None,
    ) -> None:
        conn.execute(
            "INSERT INTO images (id, account_id, format, bytes, sha256, path,"
            " created_at, expires_at, deleted_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                image_id,
                account_id,
                format,
                size_bytes,
                sha256,
                path,
                created_at,
                expires_at,
                deleted_at,
            ),
        )

    def test_migrations_apply_in_order_and_are_idempotent(self) -> None:
        with db.open_db(self.db_path) as conn:
            first = migrate.run_migrations(conn)
            second = migrate.run_migrations(conn)
            state = migrate.state(conn)
            rows = conn.execute(
                "SELECT version, name FROM schema_migrations ORDER BY version"
            ).fetchall()
        self.assertEqual(first, (1, 2, 3, 4, 5, 6, 8, 9, 10, 11, 12, 13))
        self.assertEqual(second, ())
        self.assertEqual(state.current_version, 13)
        self.assertTrue(state.up_to_date)
        self.assertEqual(
            [(row[0], row[1]) for row in rows],
            [
                (1, "init"),
                (2, "accounts"),
                (3, "oauth_sessions"),
                (4, "api_keys"),
                (5, "admin"),
                (6, "images"),
                (8, "account_operations"),
                (9, "image_tags"),
                (10, "call_logs"),
                (11, "image_tasks"),
                (12, "remote_sources"),
                (13, "drop_image_download_tokens"),
            ],
        )

    def test_schema_columns_are_exact(self) -> None:
        with db.open_db(self.db_path) as conn:
            migrate.run_migrations(conn)
            columns = [
                (row[1], str(row[2]).upper(), int(row[3]))
                for row in conn.execute("PRAGMA table_info(images)")
            ]
        self.assertEqual(
            columns,
            [
                ("id", "TEXT", 1),
                ("account_id", "TEXT", 0),
                ("format", "TEXT", 1),
                ("bytes", "INTEGER", 1),
                ("sha256", "TEXT", 1),
                ("path", "TEXT", 1),
                ("created_at", "TEXT", 1),
                ("expires_at", "TEXT", 0),
                ("deleted_at", "TEXT", 0),
                ("tags", "TEXT", 0),
            ],
        )

    def test_effective_image_indexes_exist(self) -> None:
        with db.open_db(self.db_path) as conn:
            migrate.run_migrations(conn)
            names = _index_names(conn)
            expires_sql = conn.execute(
                "SELECT sql FROM sqlite_master WHERE name='idx_images_expires_at'"
            ).fetchone()[0]
        self.assertEqual(
            names,
            {
                "idx_images_account_id",
                "idx_images_deleted_at",
                "idx_images_expires_at",
            },
        )
        self.assertIn("deleted_at IS NULL", expires_sql)

    def test_0006_only_adds_images_objects(self) -> None:
        migrations_dir = Path(self._tmp.name) / "up_to_0005"
        migrations_dir.mkdir()
        for name in (
            "0001_init.sql",
            "0002_accounts.sql",
            "0003_oauth_sessions.sql",
            "0004_api_keys.sql",
            "0005_admin.sql",
        ):
            (migrations_dir / name).write_text(
                (migrate.MIGRATIONS_DIR / name).read_text(encoding="utf-8"),
                encoding="utf-8",
            )
        with db.open_db(self.db_path) as conn:
            migrate.run_migrations(conn, migrations_dir)
            before_tables = _table_names(conn)
            before_audit = conn.execute(
                "SELECT sql FROM sqlite_master WHERE name='audit_log'"
            ).fetchone()[0]
            (migrations_dir / "0006_images.sql").write_text(
                (migrate.MIGRATIONS_DIR / "0006_images.sql").read_text(
                    encoding="utf-8"
                ),
                encoding="utf-8",
            )
            migrate.run_migrations(conn, migrations_dir)
            after_tables = _table_names(conn)
            after_audit = conn.execute(
                "SELECT sql FROM sqlite_master WHERE name='audit_log'"
            ).fetchone()[0]
        self.assertEqual(after_tables - before_tables, {"images"})
        self.assertEqual(after_audit, before_audit)

    def test_account_delete_keeps_image_with_null_account(self) -> None:
        with db.open_db(self.db_path) as conn:
            migrate.run_migrations(conn)
            conn.execute(
                "INSERT INTO accounts (id, source_type, status) VALUES (?, 'cpa', 'active')",
                (ACCOUNT_ID,),
            )
            self._insert(conn, account_id=ACCOUNT_ID)
            conn.execute("DELETE FROM accounts WHERE id = ?", (ACCOUNT_ID,))
            row = conn.execute(
                "SELECT id, account_id FROM images WHERE id = ?", (PNG_ID,)
            ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row[0], PNG_ID)
        self.assertIsNone(row[1])

    def test_unknown_account_id_is_rejected_by_fk(self) -> None:
        with db.open_db(self.db_path) as conn:
            migrate.run_migrations(conn)
            with self.assertRaises(sqlite3.IntegrityError):
                self._insert(conn, account_id=ACCOUNT_ID)

    def test_invalid_rows_are_rejected(self) -> None:
        cases = (
            {"image_id": "NOT-HEX"},
            {"format": "gif"},
            {"size_bytes": 0},
            {"size_bytes": -5},
            {"sha256": "A" * 64},
            {"sha256": "a" * 63},
            {"path": "images/../evil.png"},
            {"path": "images/" + "1" * 32 + ".png/../x"},
            {"path": "/images/" + "1" * 32 + ".png"},
            {"path": "images/" + "1" * 32 + ".GIF"},
            {"created_at": ""},
            {"expires_at": CREATED},
            {"expires_at": "2025-01-01T00:00:00.000000Z"},
            {"deleted_at": "2025-01-01T00:00:00.000000Z"},
        )
        with db.open_db(self.db_path) as conn:
            migrate.run_migrations(conn)
            for case in cases:
                with self.subTest(case=case):
                    conn.execute("DELETE FROM images")
                    with self.assertRaises(sqlite3.IntegrityError):
                        self._insert(conn, **case)  # type: ignore[arg-type]

    def test_path_must_be_exactly_images_id_dot_ext(self) -> None:
        """路径与 id/format 逐字节绑定：多层、多余字符、扩展名失配一律拒绝。"""
        bad_paths = (
            # 多层/子目录
            f"images/sub/{PNG_ID}.png",
            f"images/{PNG_ID}/x.png",
            # 前缀/后缀额外字符
            f"preimages/{PNG_ID}.png",
            f"{PNG_ID}.png",
            f"images/{PNG_ID}.pngx",
            f"images/{PNG_ID}.png.png",
            f"images/{PNG_ID}.png/",
            f" images/{PNG_ID}.png",
            f"images/{PNG_ID}.png ",
            f"images//{PNG_ID}.png",
            # id 与路径不一致
            f"images/{'9' * 32}.png",
            f"images/{'A' * 32}.png",
            # 扩展名缺/_多分隔
            f"images/{PNG_ID}png",
            f"images/{PNG_ID}.",
            f"images/{PNG_ID}",
            # 穿越
            f"images/{PNG_ID}.png/../{PNG_ID}.png",
            f"images/./{PNG_ID}.png",
        )
        with db.open_db(self.db_path) as conn:
            migrate.run_migrations(conn)
            for bad in bad_paths:
                with self.subTest(path=bad):
                    conn.execute("DELETE FROM images")
                    with self.assertRaises(sqlite3.IntegrityError):
                        self._insert(conn, path=bad)

    def test_path_extension_must_match_format(self) -> None:
        mismatches = (
            ("png", f"images/{PNG_ID}.jpg"),
            ("png", f"images/{PNG_ID}.jpeg"),
            ("png", f"images/{PNG_ID}.webp"),
            ("jpeg", f"images/{PNG_ID}.png"),
            ("jpeg", f"images/{PNG_ID}.jpeg"),
            ("jpeg", f"images/{PNG_ID}.webp"),
            ("webp", f"images/{PNG_ID}.png"),
            ("webp", f"images/{PNG_ID}.jpg"),
        )
        with db.open_db(self.db_path) as conn:
            migrate.run_migrations(conn)
            for image_format, path in mismatches:
                with self.subTest(format=image_format, path=path):
                    conn.execute("DELETE FROM images")
                    with self.assertRaises(sqlite3.IntegrityError):
                        self._insert(conn, format=image_format, path=path)

    def test_path_extension_matches_format_for_all_three_formats(self) -> None:
        with db.open_db(self.db_path) as conn:
            migrate.run_migrations(conn)
            for image_format, ext in (("png", "png"), ("jpeg", "jpg"), ("webp", "webp")):
                image_id = {"png": "1", "jpeg": "2", "webp": "3"}[image_format] * 32
                with self.subTest(format=image_format):
                    self._insert(
                        conn,
                        image_id=image_id,
                        format=image_format,
                        path=f"images/{image_id}.{ext}",
                    )
            rows = conn.execute(
                "SELECT format, path FROM images ORDER BY format"
            ).fetchall()
        self.assertEqual(
            [(row[0], row[1]) for row in rows],
            [
                ("jpeg", f"images/{'2' * 32}.jpg"),
                ("png", f"images/{'1' * 32}.png"),
                ("webp", f"images/{'3' * 32}.webp"),
            ],
        )

    def test_permanent_and_soft_deleted_rows_are_allowed(self) -> None:
        with db.open_db(self.db_path) as conn:
            migrate.run_migrations(conn)
            self._insert(conn, expires_at=None)
            self._insert(
                conn,
                image_id="3" * 32,
                path=f"images/{'3' * 32}.png",
                deleted_at="2026-01-02T00:00:00.000000Z",
            )
            count = conn.execute("SELECT COUNT(*) FROM images").fetchone()[0]
        self.assertEqual(count, 2)

    def test_audit_action_whitelist_is_not_extended(self) -> None:
        with db.open_db(self.db_path) as conn:
            migrate.run_migrations(conn)
            sql = conn.execute(
                "SELECT sql FROM sqlite_master WHERE name='audit_log'"
            ).fetchone()[0]
        self.assertNotIn("image", sql.lower())
        self.assertNotIn("media", sql.lower())

    def test_migration_file_does_not_modify_old_objects(self) -> None:
        sql = (migrate.MIGRATIONS_DIR / "0006_images.sql").read_text(encoding="utf-8")
        self.assertNotIn("ALTER TABLE", sql)
        self.assertNotIn("DROP TABLE", sql)
        self.assertNotIn("INSERT INTO audit_log", sql)
        self.assertNotIn("size   ", sql)


class RetiredDownloadTokensMigrationTests(unittest.TestCase):
    """旧库已应用 0007 且表存在：0013 删除表，不因缺文件而阻塞。"""

    def test_legacy_token_table_is_dropped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "db" / "app.sqlite3"
            db_path.parent.mkdir(parents=True)
            legacy_dir = Path(tmp) / "up_to_0006"
            legacy_dir.mkdir()
            for name in (
                "0001_init.sql",
                "0002_accounts.sql",
                "0003_oauth_sessions.sql",
                "0004_api_keys.sql",
                "0005_admin.sql",
                "0006_images.sql",
            ):
                (legacy_dir / name).write_text(
                    (migrate.MIGRATIONS_DIR / name).read_text(encoding="utf-8"),
                    encoding="utf-8",
                )
            with db.open_db(db_path) as conn:
                migrate.run_migrations(conn, legacy_dir)
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("CREATE TABLE image_download_tokens (id TEXT PRIMARY KEY)")
                conn.execute(
                    "INSERT INTO schema_migrations (version, name, applied_at)"
                    " VALUES (7, 'image_download_tokens', '2026-01-01T00:00:00+00:00')"
                )
                conn.execute("COMMIT")
                self.assertIn("image_download_tokens", _table_names(conn))

                applied = migrate.run_migrations(conn)
                tables = _table_names(conn)
                versions = [row[0] for row in conn.execute(
                    "SELECT version FROM schema_migrations ORDER BY version"
                )]
        self.assertEqual(applied, (8, 9, 10, 11, 12, 13))
        self.assertNotIn("image_download_tokens", tables)
        self.assertEqual(versions, [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13])


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import db


class PragmaFailureCleanupTests(unittest.TestCase):
    def test_connect_closes_connection_when_pragma_fails(self) -> None:
        class FakeConnection:
            row_factory = None
            closed = False

            def execute(self, _pragma):
                raise sqlite3.OperationalError("sensitive pragma error")

            def close(self):
                self.closed = True

        conn = FakeConnection()
        with mock.patch.object(db.sqlite3, "connect", return_value=conn):
            with self.assertRaises(sqlite3.OperationalError):
                db.connect("db.sqlite3")
        self.assertTrue(conn.closed)

    def test_read_only_connect_closes_connection_when_pragma_fails(self) -> None:
        class FakeConnection:
            row_factory = None
            closed = False

            def execute(self, _pragma):
                raise sqlite3.OperationalError("sensitive pragma error")

            def close(self):
                self.closed = True

        conn = FakeConnection()
        with mock.patch.object(db.sqlite3, "connect", return_value=conn):
            with self.assertRaises(sqlite3.OperationalError):
                db.connect("db.sqlite3", read_only=True)
        self.assertTrue(conn.closed)


class ReadOnlyUriTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_encodes_space_question_and_hash(self) -> None:
        for name in ("a b.sqlite3", "a?b.sqlite3", "a#b.sqlite3", "a%b.sqlite3"):
            with self.subTest(name=name):
                uri = db.read_only_uri(self.root / "db" / name)
                self.assertTrue(uri.startswith("file:"), msg=uri)
                self.assertTrue(uri.endswith("?mode=ro"), msg=uri)
                self.assertNotIn(" ", uri)
                self.assertEqual(uri.count("?"), 1, msg=uri)
                self.assertNotIn("#", uri)

    def test_existing_path_with_space_opens_read_only(self) -> None:
        target = self.root / "db dir" / "app db.sqlite3"
        target.parent.mkdir()
        with db.open_db(target) as conn:
            conn.execute("CREATE TABLE t (x INTEGER)")
            conn.execute("INSERT INTO t (x) VALUES (1)")

        uri = db.read_only_uri(target)
        with db.open_db(target, read_only=True) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM t").fetchone()[0], 1)
        self.assertIn("%20", uri)

        with self.assertRaises(sqlite3.OperationalError):
            with db.open_db(target, read_only=True) as conn:
                conn.execute("INSERT INTO t (x) VALUES (2)")

    def test_relative_path_is_made_absolute(self) -> None:
        uri = db.read_only_uri(Path("relative") / "app.sqlite3")
        self.assertTrue(uri.startswith("file:///"), msg=uri)
        self.assertTrue(uri.endswith("?mode=ro"))


if __name__ == "__main__":
    unittest.main()

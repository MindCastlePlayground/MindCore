import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from agy_session import AgySession


class AgyReturnTests(unittest.TestCase):
    def test_native_compaction_only_changes_sqlite_writer_header(self):
        with tempfile.TemporaryDirectory(prefix="mindskiff-agy-header-") as temp:
            root = Path(temp)
            row = {"kind": "message", "role": "user", "text": "synthetic"}
            session, path = AgySession.import_rows(root / "home", root, [row], "header-case", "fixture")
            current = AgySession.snapshot(path)
            original = bytearray(current)
            for offset in (27, 95, 98, 99):
                original[offset] ^= 1
            original = bytes(original)
            self.assertTrue(AgySession.same_snapshot(original, current))
            for offset in (23, 28, 40, 60, 91, 100, len(current) - 1):
                changed = bytearray(current)
                changed[offset] ^= 1
                self.assertFalse(AgySession.same_snapshot(original, bytes(changed)))
            delta = [{"kind": "message", "role": "assistant", "text": "returned"}]
            AgySession.return_rows(path, original, session, delta, root)
            self.assertEqual((root / "original-antigravity.db").read_bytes(), current)
            appended = AgySession.snapshot(path)
            self.assertEqual([r["text"] for r in AgySession.parse(appended)[1]], ["synthetic", "returned"])
            AgySession.return_rows(path, original, session, delta, root)
            self.assertEqual(AgySession.snapshot(path), appended)

    def test_append_preserves_unknown_rows_checkpoint_and_conversation_id(self):
        with tempfile.TemporaryDirectory(prefix="mindskiff-agy-return-") as temp:
            root = Path(temp)
            home = root / "home"
            project = root / "project"
            project.mkdir()
            rows = [
                {"id": "u1", "kind": "message", "role": "user", "text": "原始问题"},
                {"id": "a1", "kind": "message", "role": "assistant", "text": "原始回答"},
                {"id": "c1", "kind": "compact", "role": None, "text": "已有检查点"},
            ]
            session, path = AgySession.import_rows(home, project, rows, "synthetic-agy", "fixture")
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("INSERT INTO steps(idx, step_type, status, metadata, step_payload, step_format) "
                           "VALUES (?, ?, ?, ?, ?, ?)", (4, 99, 7, b"private metadata", b"private payload", 9))
                db.execute("INSERT INTO gen_metadata(idx, data, size) VALUES (?, ?, ?)",
                           (4, b"private generation data", 23))
            snapshot = AgySession.snapshot(path)
            native, original_rows, _, _ = AgySession.parse(snapshot)
            returned = [
                {"id": "new-c", "kind": "compact", "role": None, "text": "新检查点"},
                {"id": "new-u", "kind": "message", "role": "user", "text": "回迁消息 Ω"},
                {"id": "new-a", "kind": "message", "role": "assistant", "text": "回迁回答 ✓"},
            ]
            backup = root / "backup"
            backup.mkdir()
            AgySession.return_rows(path, snapshot, session, returned, backup)

            self.assertEqual((backup / "original-antigravity.db").read_bytes(), snapshot)
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("SELECT cascade_id FROM trajectory_meta").fetchone()[0], session)
                self.assertEqual(db.execute("SELECT step_type, status, metadata, step_payload, step_format "
                                            "FROM steps WHERE idx=4").fetchone(),
                                 (99, 7, b"private metadata", b"private payload", 9))
                self.assertEqual(db.execute("SELECT data, size FROM gen_metadata WHERE idx=4").fetchone(),
                                 (b"private generation data", 23))
            current_native, current_rows, _, bad = AgySession.parse(AgySession.snapshot(path), session)
            self.assertEqual(current_native, native)
            self.assertEqual(current_rows[:len(original_rows)], original_rows)
            self.assertEqual([(r["kind"], r["role"], r["text"]) for r in current_rows[-len(returned):]],
                             [(r["kind"], r["role"], r["text"]) for r in returned])
            self.assertEqual(bad, [])
            AgySession.return_rows(path, snapshot, session, returned, backup)
            self.assertEqual([(r["kind"], r["role"], r["text"]) for r in
                              AgySession.parse(AgySession.snapshot(path), session)[1][-len(returned):]],
                             [(r["kind"], r["role"], r["text"]) for r in returned])
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("UPDATE steps SET status=8 WHERE idx=0")
            with self.assertRaisesRegex(ValueError, "original history or metadata changed"):
                AgySession.return_rows(path, snapshot, session, returned, backup)


if __name__ == "__main__":
    unittest.main()

"""Synthetic, isolated tests for VoidHistory; never reads a user profile."""

import hashlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from void_history import VoidHistory


def build_void_fixture(database: Path, *, session_id="void-synthetic", include_other=True):
    """Build a small Void-shaped SQLite profile and return (home, ID, raw thread)."""
    database = Path(database)
    database.parent.mkdir(parents=True, exist_ok=True)
    home = database.parent.parent.parent
    user = {"role": "user", "content": "Synthetic user message", "displayContent": "Synthetic user message",
            "selections": None, "state": {"stagingSelections": [], "isBeingEdited": False}}
    assistant = {"role": "assistant", "displayContent": "Synthetic assistant response",
                 "reasoning": "Synthetic private reasoning", "anthropicReasoning": None}
    thread = {"id": session_id, "createdAt": "2026-01-01T00:00:00.000Z",
              "lastModified": "2026-01-01T00:01:00.000Z", "messages": [user, assistant,
                  {"role": "tool", "type": "success", "content": "Synthetic tool record",
                   "name": "fixture_tool", "unknownField": {"preserve": True}}],
              "filesWithUserChanges": {},
              "state": {"currCheckpointIdx": None, "stagingSelections": [], "linksOfMessageIdx": {}},
              "futureThreadField": {"keep": "synthetic"}}
    raw_thread = json.dumps(thread, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    all_threads = {session_id: thread}
    if include_other:
        all_threads["unrelated-synthetic"] = {"id": "unrelated-synthetic", "messages": [
            {"role": "user", "content": "UNRELATED_FIXTURE_SENTINEL"}]}
    encoded = json.dumps(all_threads, ensure_ascii=False, separators=(",", ":"))
    connection = sqlite3.connect(database)
    try:
        connection.execute("CREATE TABLE ItemTable (key TEXT PRIMARY KEY, value TEXT)")
        connection.execute("INSERT INTO ItemTable (key, value) VALUES (?, ?)",
                           (VoidHistory._KEY, encoded))
        connection.execute("INSERT INTO ItemTable (key, value) VALUES (?, ?)", ("synthetic-unrelated-key", "fixture"))
        connection.commit()
    finally:
        connection.close()
    return home, session_id, raw_thread


class VoidHistoryTests(unittest.TestCase):
    def test_source_returns_exact_selected_thread_and_database_is_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "Void" / "User" / "globalStorage" / "state.vscdb"
            home, session, expected = build_void_fixture(db)
            before = hashlib.sha256(db.read_bytes()).digest()
            raw, project, title = VoidHistory.source(home, session)
            self.assertEqual(raw, expected)
            self.assertIsNone(project)
            self.assertIsNone(title)
            self.assertNotIn(b"UNRELATED_FIXTURE_SENTINEL", raw)
            self.assertEqual(hashlib.sha256(db.read_bytes()).digest(), before)
            identity, records, opaque, invalid = VoidHistory.parse(raw, session)
            self.assertEqual(identity, session)
            self.assertEqual([(r["role"], r["text"]) for r in records], [
                ("user", "Synthetic user message"), ("assistant", "Synthetic assistant response")])
            self.assertEqual(opaque, 2)
            self.assertEqual(invalid, [])
            self.assertNotIn("reasoning", json.dumps(records))

    def test_source_fails_for_missing_thread_and_parse_rejects_wrong_id(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "Void" / "User" / "globalStorage" / "state.vscdb"
            home, session, _ = build_void_fixture(db, include_other=False)
            with self.assertRaisesRegex(FileNotFoundError, "thread not found"):
                VoidHistory.source(home, "absent-synthetic")
            raw, _, _ = VoidHistory.source(home, session)
            with self.assertRaisesRegex(ValueError, "does not match"):
                VoidHistory.parse(raw, "wrong-synthetic")

    def test_parse_rejects_missing_thread_fields_and_empty_projection(self):
        with self.assertRaisesRegex(ValueError, "messages list"):
            VoidHistory.parse(b'{"id":"missing-fields"}')
        raw = b'{"id":"no-portable-messages","messages":[{"role":"tool","content":"x"}]}'
        with self.assertRaisesRegex(ValueError, "no portable"):
            VoidHistory.parse(raw)

    def test_import_into_empty_initialized_profile_and_preserve_other_rows(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            home = root / "Void"
            database = home / "User" / "globalStorage" / "state.vscdb"
            database.parent.mkdir(parents=True)
            with closing(sqlite3.connect(database)) as connection, connection:
                connection.execute("CREATE TABLE ItemTable (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
                connection.execute("INSERT INTO ItemTable VALUES (?, ?)", ("unrelated-key", b"preserve-me"))
            rows = [
                {"id": "u", "kind": "message", "role": "user", "text": "Imported question"},
                {"id": "empty", "kind": "compact", "role": None, "text": ""},
                {"id": "summary", "kind": "compact", "role": None, "text": "Imported summary"},
                {"id": "a", "kind": "message", "role": "assistant", "text": "Imported answer"},
            ]
            with closing(sqlite3.connect(database)) as connection:
                other_before = connection.execute("SELECT value FROM ItemTable WHERE key='unrelated-key'").fetchone()[0]
            session, path = VoidHistory.import_rows(home, root, rows, "synthetic-source", "Synthetic title")
            self.assertEqual(path, database)
            raw, _, _ = VoidHistory.source(home, session)
            identity, parsed, _, invalid = VoidHistory.parse(raw, session)
            self.assertEqual(identity, session)
            self.assertEqual([(row["kind"], row["role"], row["text"]) for row in parsed], [
                ("message", "user", "Imported question"),
                ("compact", None, ""),
                ("compact", None, "Imported summary"),
                ("message", "assistant", "Imported answer"),
            ])
            self.assertEqual(invalid, [])
            thread = json.loads(raw)
            self.assertTrue(all(message.get("mindcoreCompact") is True
                                for message in thread["messages"][1:3]))
            with closing(sqlite3.connect(database)) as connection:
                self.assertEqual(connection.execute(
                    "SELECT value FROM ItemTable WHERE key='unrelated-key'").fetchone()[0], other_before)
            before_retry = raw
            retry_session, retry_path = VoidHistory.import_rows(home, root, rows, "synthetic-source", "Synthetic title")
            self.assertEqual((retry_session, retry_path), (session, database))
            self.assertEqual(VoidHistory.source(home, session)[0], before_retry)

    def test_import_collision_forks_without_replacing_existing_thread(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            home = root / "Void"
            rows_a = [{"kind": "message", "role": "user", "text": "First import"}]
            rows_b = [{"kind": "message", "role": "user", "text": "Conflicting import"}]
            first, path = VoidHistory.import_rows(home, root, rows_a, "collision-source", "title")
            before = VoidHistory.source(home, first)[0]
            branch, _ = VoidHistory.import_rows(home, root, rows_b, "collision-source", "title")
            self.assertNotEqual(first, branch)
            self.assertEqual(VoidHistory.source(home, first)[0], before)
            self.assertEqual(VoidHistory.parse(VoidHistory.source(home, branch)[0])[1][0]["text"], "Conflicting import")

    def test_return_appends_idempotently_and_preserves_other_thread_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "Void" / "User" / "globalStorage" / "state.vscdb"
            home, session, _ = build_void_fixture(database)
            original, _, _ = VoidHistory.source(home, session)
            other_before, _, _ = VoidHistory.source(home, "unrelated-synthetic")
            rows = [
                {"id": "delta-u", "kind": "message", "role": "user", "text": "Returned question"},
                {"id": "delta-c", "kind": "compact", "role": None, "text": "Returned summary"},
                {"id": "delta-a", "kind": "message", "role": "assistant", "text": "Returned answer"},
            ]
            run = root / "run"
            run.mkdir()
            VoidHistory.return_rows(database, original, session, rows, run)
            after = VoidHistory.source(home, session)[0]
            VoidHistory.return_rows(database, original, session, rows, run)
            self.assertEqual(VoidHistory.source(home, session)[0], after)
            self.assertEqual(VoidHistory.source(home, "unrelated-synthetic")[0], other_before)
            updated_thread = json.loads(after)
            self.assertEqual(updated_thread["futureThreadField"], {"keep": "synthetic"})
            self.assertEqual(updated_thread["messages"][2]["unknownField"], {"preserve": True})
            parsed = VoidHistory.parse(after, session)[1]
            self.assertEqual([(row["kind"], row["role"], row["text"]) for row in parsed[-3:]], [
                ("message", "user", "Returned question"),
                ("compact", None, "Returned summary"),
                ("message", "assistant", "Returned answer"),
            ])
            self.assertEqual((run / "original-void-thread.json").read_bytes(), original)

    def test_return_refuses_conflicting_edits_and_preserves_database(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "Void" / "User" / "globalStorage" / "state.vscdb"
            home, session, _ = build_void_fixture(database)
            original, _, _ = VoidHistory.source(home, session)
            with closing(sqlite3.connect(database)) as connection:
                raw_map = json.loads(connection.execute(
                    "SELECT value FROM ItemTable WHERE key=?", (VoidHistory._KEY,)).fetchone()[0])
            raw_map[session]["messages"][0]["content"] = "Edited after snapshot"
            with closing(sqlite3.connect(database)) as connection, connection:
                connection.execute("UPDATE ItemTable SET value=? WHERE key=?",
                                   (json.dumps(raw_map), VoidHistory._KEY))
            before = hashlib.sha256(database.read_bytes()).digest()
            run = root / "run"
            run.mkdir()
            with self.assertRaisesRegex(ValueError, "changed since snapshot"):
                VoidHistory.return_rows(database, original, session,
                    [{"kind": "message", "role": "assistant", "text": "Returned answer"}], run)
            self.assertEqual(hashlib.sha256(database.read_bytes()).digest(), before)

    def test_write_refuses_void_code_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "Void" / "User" / "globalStorage" / "state.vscdb"
            home, _, _ = build_void_fixture(database)
            before = hashlib.sha256(database.read_bytes()).digest()
            (home / "code.lock").write_text("synthetic lock", encoding="utf-8")
            with self.assertRaisesRegex(PermissionError, "appears active"):
                VoidHistory.import_rows(home, root, [
                    {"kind": "message", "role": "user", "text": "Blocked synthetic import"}
                ], "lock-source", "title")
            self.assertEqual(hashlib.sha256(database.read_bytes()).digest(), before)

    def test_return_refuses_conflicting_tail_without_duplicate_append(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "Void" / "User" / "globalStorage" / "state.vscdb"
            home, session, _ = build_void_fixture(database)
            original, _, _ = VoidHistory.source(home, session)
            with closing(sqlite3.connect(database)) as connection:
                raw_map = json.loads(connection.execute(
                    "SELECT value FROM ItemTable WHERE key=?", (VoidHistory._KEY,)).fetchone()[0])
            raw_map[session]["messages"].append({
                "role": "assistant", "displayContent": "Competing synthetic update",
                "reasoning": "", "anthropicReasoning": None})
            with closing(sqlite3.connect(database)) as connection, connection:
                connection.execute("UPDATE ItemTable SET value=? WHERE key=?",
                                   (json.dumps(raw_map), VoidHistory._KEY))
            before = hashlib.sha256(database.read_bytes()).digest()
            run = root / "run"
            run.mkdir()
            with self.assertRaisesRegex(ValueError, "conflicting additions"):
                VoidHistory.return_rows(database, original, session, [
                    {"kind": "message", "role": "assistant", "text": "Returned answer"}
                ], run)
            self.assertEqual(hashlib.sha256(database.read_bytes()).digest(), before)

    def test_nonempty_compaction_is_represented_and_restored_exactly(self):
        row = {"kind": "compact", "role": None, "text": "summary line one\nline two"}
        message = VoidHistory._messages([row])[0]
        self.assertEqual(message["role"], "assistant")
        self.assertEqual(message["displayContent"], "[迁移前的上下文压缩点]\nsummary line one\nline two")
        thread = {"id": "compact-fixture", "messages": [message]}
        parsed = VoidHistory.parse(json.dumps(thread, ensure_ascii=False).encode())[1]
        self.assertEqual(parsed[0]["kind"], "compact")
        self.assertEqual(parsed[0]["text"], row["text"])
        message.update(role="user", content=message["displayContent"])
        self.assertEqual(VoidHistory.parse(json.dumps(thread).encode())[1], parsed)

    def test_existing_void_schema_version_survives_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "User" / "globalStorage" / "state.vscdb"
            home, _, _ = build_void_fixture(db)
            with sqlite3.connect(db) as connection:
                connection.execute("PRAGMA user_version = 37")
            connection.close()
            VoidHistory.import_rows(home, tmp, [{"kind": "message", "role": "user", "text": "hello"}], "source", "title")
            with sqlite3.connect(db) as connection:
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 37)
            connection.close()


if __name__ == "__main__":
    unittest.main()

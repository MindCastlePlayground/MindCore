"""Synthetic, isolated tests for VoidHistory; never reads a user profile."""

import hashlib
import json
import sqlite3
import tempfile
import unittest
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
              "lastModified": "2026-01-01T00:01:00.000Z", "messages": [user, assistant],
              "filesWithUserChanges": {},
              "state": {"currCheckpointIdx": None, "stagingSelections": [], "linksOfMessageIdx": {}}}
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
            self.assertEqual(opaque, 1)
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


if __name__ == "__main__":
    unittest.main()

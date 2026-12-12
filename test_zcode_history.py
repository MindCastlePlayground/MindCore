"""Synthetic, isolated tests for ZCodeHistory; never reads a user profile."""

import base64
import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from zcode_history import ZCodeHistory


def build_fixture(home: Path, *, question="Synthetic question"):
    database = home / "cli" / "db" / "db.sqlite"
    database.parent.mkdir(parents=True)
    connection = sqlite3.connect(database)
    connection.executescript("""
        CREATE TABLE session (
            id TEXT PRIMARY KEY, project_id TEXT, workspace_id TEXT, parent_id TEXT,
            slug TEXT, directory TEXT, path TEXT, title TEXT, version TEXT,
            time_created INTEGER, time_updated INTEGER, time_archived INTEGER
        );
        CREATE TABLE message (
            id TEXT PRIMARY KEY, session_id TEXT, data TEXT, sequence INTEGER
        );
        CREATE TABLE part (
            id TEXT PRIMARY KEY, message_id TEXT, session_id TEXT, data TEXT, sequence INTEGER
        );
        CREATE TABLE session_entry (
            id TEXT PRIMARY KEY, session_id TEXT, type TEXT, time_created INTEGER, data TEXT
        );
    """)
    connection.execute("INSERT INTO session VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       ("synthetic-session", "project-fixture", "workspace-fixture", None,
                        "synthetic", "C:/synthetic/project", "C:/synthetic/project", "Fixture title",
                        "test", 1, 2, None))
    connection.execute("INSERT INTO session VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       ("other-session", "other", "other", None, "other", "C:/other", "C:/other",
                        "Other title", "test", 1, 2, None))
    connection.executemany("INSERT INTO message VALUES (?, ?, ?, ?)", [
        ("m-user", "synthetic-session", json.dumps({"role": "user", "content": question}), 1),
        ("m-assistant", "synthetic-session", json.dumps({"role": "assistant"}), 2),
        ("m-other", "other-session", json.dumps({"role": "user", "content": "UNRELATED_FIXTURE_SENTINEL"}), 1),
    ])
    connection.executemany("INSERT INTO part VALUES (?, ?, ?, ?, ?)", [
        ("p-user", "m-user", "synthetic-session", json.dumps({"type": "text", "text": question}), 1),
        ("p-answer", "m-assistant", "synthetic-session", json.dumps({"type": "text", "text": "Synthetic answer"}), 1),
        ("p-tool", "m-assistant", "synthetic-session", json.dumps({"type": "tool", "tool": "fixture"}), 2),
        ("p-other", "m-other", "other-session", json.dumps({"type": "text", "text": "UNRELATED_FIXTURE_SENTINEL"}), 1),
    ])
    connection.execute("INSERT INTO session_entry VALUES (?, ?, ?, ?, ?)",
                       ("e-synthetic", "synthetic-session", "prompt", 1, '{"fixture":"entry"}'))
    connection.commit()
    connection.close()
    return database


class ZCodeHistoryTests(unittest.TestCase):
    def test_read_only_exact_id_snapshot_and_portable_projection(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / ".zcode"
            database = build_fixture(home)
            before = hashlib.sha256(database.read_bytes()).digest()
            raw, project, title = ZCodeHistory.source(home, "synthetic-session")
            self.assertEqual(project.as_posix(), "C:/synthetic/project")
            self.assertEqual(title, "Fixture title")
            self.assertNotIn(b"UNRELATED_FIXTURE_SENTINEL", raw)
            self.assertEqual(hashlib.sha256(database.read_bytes()).digest(), before)
            snapshot = json.loads(raw)
            self.assertEqual(snapshot["session"]["id"], "synthetic-session")
            self.assertEqual(len(snapshot["messages"]), 2)
            self.assertEqual(len(snapshot["parts"]), 3)
            self.assertEqual(len(snapshot["session_entries"]), 1)
            preserved = json.loads(base64.b64decode(snapshot["parts"][2]["data_b64"]))
            self.assertEqual(preserved["type"], "tool")
            identity, records, opaque, invalid = ZCodeHistory.parse(raw, "synthetic-session")
            self.assertEqual(identity, "synthetic-session")
            self.assertEqual([(r["role"], r["text"]) for r in records], [
                ("user", "Synthetic question"),
                ("assistant", "Synthetic answer"),
            ])
            self.assertEqual(opaque, 1)
            self.assertEqual(invalid, [])

    def test_missing_id_and_mismatched_hint_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / ".zcode"
            build_fixture(home)
            with self.assertRaisesRegex(FileNotFoundError, "session not found"):
                ZCodeHistory.source(home, "absent-session")
            raw, _, _ = ZCodeHistory.source(home, "synthetic-session")
            with self.assertRaisesRegex(ValueError, "does not match"):
                ZCodeHistory.parse(raw, "other-session")

    def test_parse_rejects_incomplete_snapshot(self):
        with self.assertRaisesRegex(ValueError, "no portable"):
            ZCodeHistory.parse(json.dumps({
                "format": ZCodeHistory._FORMAT, "version": 1,
                "session": {"id": "synthetic"}, "messages": [], "parts": [],
            }).encode())


if __name__ == "__main__":
    unittest.main()

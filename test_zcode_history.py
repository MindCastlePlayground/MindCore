"""Synthetic, isolated tests for ZCodeHistory; never reads a user profile."""

import base64
import hashlib
import json
import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path

from zcode_history import ZCodeHistory
from session_flow import SessionFlow
from test_zcode_store_fixture import init_zcode_home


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
    def test_runtime_reminders_are_preserved_but_never_forwarded(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            home = root / ".zcode"
            db = init_zcode_home(home)
            sid, _ = ZCodeHistory.import_rows(home, root, [
                dict(kind="message", role="user", text="ordinary text"),
                dict(kind="message", role="assistant", text="OK")], "test", "Test")
            hidden = {"role": "user", "synthetic": True, "visibility": "model-only",
                      "semantics": {"origin": "agent_runtime", "kind": "system_reminder",
                                    "uiVisibility": "hidden", "transcriptVisibility": "hidden"}}
            with closing(sqlite3.connect(db)) as conn, conn:
                for seq, (meta, text) in enumerate([
                        (hidden, "private runtime context"),
                        ({"role": "user", "semantics": {"transcriptVisibility": "hidden"}}, "hidden"),
                        ({"role": "user", "semantics": {"origin": "real_user"}}, "# Environment"),
                        ({"role": "user", "visibility": "model-only"}, "tools"),
                        ({"role": "assistant", "semantics": {"origin": "agent_runtime"}}, "response")], 2):
                    mid = f"msg-{seq}"
                    conn.execute("INSERT INTO message VALUES(?,?,?,?,?,?)", (mid, sid, 3, 3, json.dumps(meta), seq))
                    part = json.dumps({"type": "text", "text": text})
                    conn.execute("INSERT INTO part VALUES(?,?,?,?,?,?,?)", (f"part-{seq}", mid, sid, 3, 3, part, 0))
            raw = ZCodeHistory.source(home, sid)[0]
            old = root / "old" / "session.json"
            manifest = SessionFlow.capture_raw(raw, "zcode", old.parent)
            expected = ["ordinary text", "OK", "# Environment", "response"]
            self.assertEqual([r["text"] for r in SessionFlow.verify(old)["records"]], expected)
            self.assertEqual(manifest["opaque_record_count"], 3)
            self.assertEqual((old.parent / "native.json").read_bytes(), raw)
            _, records, opaque, _ = ZCodeHistory.parse(raw, sid, legacy=True)
            manifest.update(records=records, opaque_record_count=opaque)
            old.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "公开投影"):
                SessionFlow.verify(old)
            del manifest["zcode_projection"]
            old.write_text(json.dumps(manifest), encoding="utf-8")
            self.assertEqual(len(SessionFlow.verify(old)["records"]), 7)
            self.assertEqual([r["text"] for r in SessionFlow.transfer(old)["records"]], expected)
            ZCodeHistory.return_rows(db, raw, sid, [dict(kind="message", role="assistant", text="next")], root)
            updated = ZCodeHistory.source(home, sid)[0]
            end = root / "new" / "session.json"
            SessionFlow.capture_raw(updated, "zcode", end.parent)
            self.assertEqual([r["text"] for r in SessionFlow.transfer(old, old, end)["records"]], ["next"])
            messages = json.loads(updated)["messages"]
            self.assertEqual(messages[:-1], json.loads(raw)["messages"])
            self.assertEqual(ZCodeHistory._decode_record(messages[-1])["parentID"], "msg-4")

    def test_runtime_upgrade_project_owner_and_deleted_sessions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            home = root / ".zcode"
            db = init_zcode_home(home)
            rows = [dict(kind="message", role="user", text="sample")]
            old, _ = ZCodeHistory.import_rows(home, root, rows, "old", "Old")
            baseline = ZCodeHistory.source(home, old)[0]
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("ALTER TABLE session ADD COLUMN owner_project_path text")
                conn.execute("ALTER TABLE session ADD COLUMN time_deleted integer")
            self.assertEqual(ZCodeHistory.source(home, old)[0], baseline)
            ZCodeHistory.return_rows(db, baseline, old, rows, root)
            args = (home, root, rows, "new", "New")
            sid, _ = ZCodeHistory.import_rows(*args)
            raw = ZCodeHistory.source(home, sid)[0]
            self.assertEqual(json.loads(raw)["session"]["owner_project_path"], str(root))
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("UPDATE session SET owner_project_path=? WHERE id=?", (str(root.parent), sid))
            with self.assertRaisesRegex(ValueError, "所属项目"):
                ZCodeHistory.import_rows(*args)
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("UPDATE session SET time_deleted=1 WHERE id=?", (sid,))
            with self.assertRaises(FileNotFoundError):
                ZCodeHistory.source(home, sid)
            with self.assertRaises(FileNotFoundError):
                ZCodeHistory.return_rows(db, raw, sid, rows, root)
            with self.assertRaises(FileNotFoundError):
                ZCodeHistory.import_rows(*args)

    def assertProjection(self, actual, expected):
        def fields(rows):
            return [(r["kind"], r["role"], r["text"]) for r in rows]
        self.assertEqual(fields(actual), fields(expected))

    @staticmethod
    def rows(*items):
        return [dict(item) for item in items]

    def test_import_reuses_identity_and_rejects_conflicting_content(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / ".zcode"
            database = init_zcode_home(home)
            project = Path(directory) / "project"
            rows = self.rows(
                {"id": "u1", "kind": "message", "role": "user", "text": "question"},
                {"id": "a1", "kind": "message", "role": "assistant", "text": "answer"},
            )
            sid, first_path = ZCodeHistory.import_rows(home, project, rows, "stable-identity", "Fixture")
            repeated_sid, repeated_path = ZCodeHistory.import_rows(
                home, project, rows, "stable-identity", "Fixture")
            self.assertEqual((repeated_sid, repeated_path), (sid, first_path))
            changed = [*rows, {"id": "a2", "kind": "message", "role": "assistant", "text": "conflict"}]
            with self.assertRaises((ValueError, RuntimeError)):
                ZCodeHistory.import_rows(home, project, changed, "stable-identity", "Fixture")
            raw, _, _ = ZCodeHistory.source(home, sid)
            self.assertProjection(ZCodeHistory.parse(raw, sid)[1], rows)
            self.assertEqual(first_path, database)

    def test_does_not_replace_changed_model_or_edited_history(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / ".zcode"
            db = init_zcode_home(home)
            project = home.parent / "project"
            rows = [dict(kind="message", role="user", text="original")]
            args = (home, project, rows, "identity", "Synthetic", "local/test")
            sid, _ = ZCodeHistory.import_rows(*args)
            original = ZCodeHistory.source(home, sid)[0]
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("UPDATE session_entry SET data='{}' WHERE session_id=?", (sid,))
                conn.execute("UPDATE part SET data=? WHERE session_id=?",
                             (json.dumps({"type": "text", "text": "user edit"}), sid))
            with self.assertRaisesRegex(ValueError, "模型"):
                ZCodeHistory.import_rows(*args)
            with self.assertRaisesRegex(ValueError, "历史"):
                ZCodeHistory.return_rows(db, original, sid, rows, home.parent)
            self.assertEqual(ZCodeHistory.parse(ZCodeHistory.source(home, sid)[0])[1][0]["text"], "user edit")

    def test_return_is_idempotent_and_preserves_opaque_parts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            home = root / ".zcode"
            database = init_zcode_home(home)
            project = root / "project"
            original_rows = self.rows(
                {"id": "u1", "kind": "message", "role": "user", "text": "start"},
                {"id": "a1", "kind": "message", "role": "assistant", "text": "reply"},
            )
            sid, db_path = ZCodeHistory.import_rows(home, project, original_rows, "return-id", "Return")
            with closing(sqlite3.connect(database)) as connection, connection:
                assistant_id = next(
                    message_id for message_id, payload in connection.execute(
                        "SELECT id,data FROM message WHERE session_id=?", (sid,))
                    if json.loads(payload).get("role") == "assistant")
                connection.execute(
                    "INSERT INTO part (id,message_id,session_id,time_created,time_updated,data,sequence) "
                    "VALUES (?,?,?,?,?,?,?)",
                    ("opaque-tool", assistant_id, sid, 3, 3,
                     json.dumps({"type": "tool", "tool": "kept"}), 2),
                )
            original_bytes = ZCodeHistory.source(home, sid)[0]
            delta = self.rows(
                {"id": "u2", "kind": "message", "role": "user", "text": "continue"},
                {"id": "a2", "kind": "message", "role": "assistant", "text": "continued"},
            )
            run = root / "run"
            run.mkdir()
            ZCodeHistory.return_rows(db_path, original_bytes, sid, delta, run)
            after_first = ZCodeHistory.source(home, sid)[0]
            ZCodeHistory.return_rows(db_path, original_bytes, sid, delta, run)
            after_repeat = ZCodeHistory.source(home, sid)[0]
            self.assertEqual(after_repeat, after_first)
            _, observed, opaque, invalid = ZCodeHistory.parse(after_repeat, sid)
            self.assertProjection(observed, original_rows + delta)
            self.assertGreaterEqual(opaque, 1)
            self.assertEqual(invalid, [])
            self.assertIn(b"opaque-tool", after_repeat)
            next_run = root / "second"
            next_run.mkdir()
            more = self.rows(
                {"id": "u3", "kind": "message", "role": "user", "text": "more"},
                {"id": "a3", "kind": "message", "role": "assistant", "text": "done"},
            )
            changed = [{**delta[0], "text": "different"}, delta[1]]
            with self.assertRaisesRegex(ValueError, "其他变更"):
                ZCodeHistory.return_rows(db_path, original_bytes, sid, changed + more, next_run)
            ZCodeHistory.return_rows(db_path, original_bytes, sid, delta + more, next_run)
            second = ZCodeHistory.source(home, sid)[0]
            self.assertEqual((next_run / "original-zcode.json").read_bytes(), after_first)
            self.assertProjection(ZCodeHistory.parse(second, sid)[1], original_rows + delta + more)
            self.assertEqual(json.loads(second)["messages"][:4], json.loads(after_first)["messages"])
            self.assertIn(b"opaque-tool", second)
            ZCodeHistory.return_rows(db_path, original_bytes, sid, delta + more, next_run)
            self.assertEqual(ZCodeHistory.source(home, sid)[0], second)

    def test_compaction_is_distinct_from_same_text_message(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            home = root / ".zcode"
            init_zcode_home(home)
            text = "same visible text"
            rows = self.rows(
                {"id": "u1", "kind": "message", "role": "user", "text": text},
                {"id": "c1", "kind": "compact", "role": None, "text": text},
                {"id": "a1", "kind": "message", "role": "assistant", "text": "after compact"},
            )
            sid, _ = ZCodeHistory.import_rows(home, root / "project", rows, "compact-id", "Compact")
            raw, _, _ = ZCodeHistory.source(home, sid)
            _, observed, _, invalid = ZCodeHistory.parse(raw, sid)
            self.assertProjection(observed, rows)
            self.assertEqual(observed[1]["kind"], "compact")
            self.assertIsNone(observed[1]["role"])
            self.assertEqual(invalid, [])

    def test_import_refuses_residual_wal_without_changing_it(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            home = root / ".zcode"
            database = init_zcode_home(home)
            wal = Path(str(database) + "-wal")
            wal.write_bytes(b"stale synthetic WAL")
            before = hashlib.sha256(database.read_bytes()).digest()
            rows = self.rows(
                {"id": "u1", "kind": "message", "role": "user", "text": "question"},
                {"id": "a1", "kind": "message", "role": "assistant", "text": "answer"},
            )
            with self.assertRaises((ValueError, RuntimeError)):
                ZCodeHistory.import_rows(home, root / "project", rows, "wal-id", "WAL")
            self.assertEqual(hashlib.sha256(database.read_bytes()).digest(), before)
            self.assertEqual(wal.read_bytes(), b"stale synthetic WAL")

    def test_old_schema_remains_read_only(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / ".zcode"
            database = build_fixture(home)
            before = hashlib.sha256(database.read_bytes()).digest()
            raw, project, title = ZCodeHistory.source(home, "synthetic-session")
            self.assertEqual(project.as_posix(), "C:/synthetic/project")
            self.assertEqual(title, "Fixture title")
            self.assertEqual(hashlib.sha256(database.read_bytes()).digest(), before)
            self.assertEqual(ZCodeHistory.parse(raw, "synthetic-session")[0], "synthetic-session")
            self.assertFalse(ZCodeHistory.supports_return(home))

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

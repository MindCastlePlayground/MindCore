"""Offline return and branch coverage using synthetic Grok IDE state only."""
from contextlib import closing, redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

import test_cursor_archive
from cursor_archive import ASSET
from cursor_history import CursorHistory
from cursor_return import _extend_index, import_rows, return_original
from mindcore import Cli
from session_flow import SessionFlow


class CursorReturnTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "project"
        self.project.mkdir()
        self.home, self.db, self.session, self.blobs = test_cursor_archive.native_fixture(self.root)
        workspace = self.home / "User" / "workspaceStorage" / "workspace-fixture" / "workspace.json"
        workspace.write_text(json.dumps({"folder": self.project.as_uri()}), encoding="utf-8")
        self.backups = self.root / "backups"

    def capture(self):
        assets = {}
        raw, project, _ = CursorHistory.source(self.home, self.session, assets=assets)
        self.assertEqual(project.resolve(), self.project.resolve())
        folder = self.root / "baseline"
        SessionFlow.capture_raw(raw, "grok-ide", folder, owned_assets=assets)
        return folder / "session.json"

    @staticmethod
    def pair(number):
        return [SessionFlow.row(f"added-user-{number}", "user", f"question {number}"),
                SessionFlow.row(f"added-assistant-{number}", "assistant", f"answer {number}")]

    def cli(self, args):
        output = io.StringIO()
        with patch.object(sys, "argv", ["mindcore.py", *map(str, args)]), \
                redirect_stdout(output), redirect_stderr(output):
            return Cli.main(), output.getvalue()

    def transfer_to_aider(self):
        aider_home = self.root / "aider"
        result, output = self.cli([
            "transfer", "--from", "grok-ide", "--session", self.session,
            "--source-home", self.home, "--to", "aider", "--project", self.project,
            "--target-home", aider_home, "--backup-dir", self.backups,
        ])
        self.assertEqual(result, 0, output)
        migration = next(self.backups.glob("transfer-*"))
        receipt = json.loads((migration / "target.json").read_text(encoding="utf-8"))
        self.assertIn("returnPoint", receipt)
        return migration, Path(receipt["path"])

    @staticmethod
    def append_aider_turn(path, number):
        with path.open("a", encoding="utf-8") as stream:
            stream.write(f"\n#### question {number}\n\nanswer {number}\n")

    def test_formal_aider_transfer_and_two_batch_idempotent_return(self):
        migration, aider_file = self.transfer_to_aider()
        for number in (1, 2):
            self.append_aider_turn(aider_file, number)
            result, output = self.cli(["return", "--migration", migration,
                                      "--backup-dir", self.backups])
            self.assertEqual(result, 0, output)
            native, _, _ = CursorHistory.source(self.home, self.session)
            _, rows, _, invalid = CursorHistory.parse(native, self.session)
            self.assertEqual(invalid, [])
            self.assertEqual([row["text"] for row in rows[-2:]],
                             [f"question {number}", f"answer {number}"])
        before_retry = self.db.read_bytes()
        result, output = self.cli(["return", "--migration", migration,
                                  "--backup-dir", self.backups])
        self.assertEqual(result, 0, output)
        self.assertEqual(self.db.read_bytes(), before_retry)
        self.assertEqual(CursorHistory.source(self.home, self.session)[0], native)

    def test_return_rejects_partial_turns_compression_and_keeps_original(self):
        snapshot = self.capture()
        run = self.root / "run"
        run.mkdir()
        cases = ([SessionFlow.row("partial", "user", "question")],
                 [SessionFlow.row("compact", None, "summary", kind="compact")])
        for rows in cases:
            with self.subTest(rows=rows):
                before = self.db.read_bytes()
                with self.assertRaises(ValueError):
                    return_original(self.db, snapshot, self.session, rows, run)
                self.assertEqual(self.db.read_bytes(), before)

    def test_closed_profile_required_for_new_and_existing_ids(self):
        snapshot = self.capture()
        run = self.root / "run"
        run.mkdir()
        for lock in (self.home / "code.lock", self.home / "SingletonLock",
                     Path(str(self.db) + ".lock"), Path(str(self.db) + "-wal"),
                     Path(str(self.db) + "-journal")):
            with self.subTest(lock=lock.name):
                before = self.db.read_bytes()
                lock.write_bytes(b"active")
                try:
                    with self.assertRaisesRegex(ValueError, "仍在使用"):
                        return_original(self.db, snapshot, self.session, self.pair(1), run)
                    with self.assertRaisesRegex(ValueError, "仍在使用"):
                        import_rows(self.home, self.project, self.pair(1), "test", "title")
                    self.assertEqual(self.db.read_bytes(), before)
                finally:
                    lock.unlink()

    def test_raw_fragments_and_storage_type_survive_extension(self):
        prefix = b' { "opaque": [1e+04, {"conversationState":"private"}],\n'
        index = b' "fullConversationHeadersOnly" : [ { "bubbleId": "\\u0061" } '
        raw = prefix + index + b'], "conversationState": "old"  }\n'
        for value in (raw, raw.decode()):
            result = _extend_index(value, "~new", [{"bubbleId": "b"}])
            self.assertIs(type(value), type(result))
            self.assertTrue(result.startswith((prefix + index) if isinstance(value, bytes)
                                              else (prefix + index).decode()))
            self.assertEqual(json.loads(result)["fullConversationHeadersOnly"],
                             [{"bubbleId": "a"}, {"bubbleId": "b"}])
            self.assertEqual(json.loads(result)["conversationState"], "~new")

    def test_inbound_rejects_missing_or_ambiguous_project_and_unsupported_rows(self):
        before = self.db.read_bytes()
        with self.assertRaisesRegex(ValueError, "唯一匹配"):
            import_rows(self.home, self.root, self.pair(1), "test", "title")
        with self.assertRaisesRegex(ValueError, "完整交替"):
            import_rows(self.home, self.project, self.pair(1)[:1], "test", "title")
        duplicate = self.home / "User/workspaceStorage/duplicate"
        duplicate.mkdir()
        (duplicate / "workspace.json").write_text(json.dumps({"folder": self.project.as_uri()}))
        with self.assertRaisesRegex(ValueError, "唯一匹配"):
            import_rows(self.home, self.project, self.pair(1), "test", "title")
        self.assertEqual(self.db.read_bytes(), before)

    def test_inbound_rejects_compaction_before_charging(self):
        with patch("mindcore.Compaction.project", side_effect=AssertionError):
            for side in ("before", "after"):
                code, message = self.cli(["transfer", "--from", "dsh", "--session", "synthetic",
                                          "--to", "grok-ide", "--target-home", self.home,
                                          "--compact", side, "--project", self.project,
                                          "--backup-dir", self.backups])
                self.assertEqual(code, 1)
                self.assertIn("未调用摘要模型", message)

    def test_return_rejects_new_compression_event_and_keeps_original(self):
        snapshot = self.capture()
        run = self.root / "run"
        run.mkdir()
        rows = self.pair(1) + [{"id": "event", "kind": "compression_event",
                                "role": None, "text": "compressed"}]
        before = self.db.read_bytes()
        with self.assertRaises(ValueError):
            return_original(self.db, snapshot, self.session, rows, run)
        self.assertEqual(self.db.read_bytes(), before)

    def test_return_rejects_source_composer_or_private_bubble_changes(self):
        for mutation in ("composer", "bubble"):
            with self.subTest(mutation=mutation):
                temporary = tempfile.TemporaryDirectory(dir=self.root)
                self.addCleanup(temporary.cleanup)
                home, db_path, session, _ = test_cursor_archive.native_fixture(Path(temporary.name))
                project = Path(temporary.name) / "project"
                project.mkdir()
                workspace = home / "User" / "workspaceStorage" / "workspace-fixture" / "workspace.json"
                workspace.write_text(json.dumps({"folder": project.as_uri()}), encoding="utf-8")
                assets = {}
                raw, _, _ = CursorHistory.source(home, session, assets=assets)
                snapshot_dir = Path(temporary.name) / "baseline"
                SessionFlow.capture_raw(raw, "grok-ide", snapshot_dir, owned_assets=assets)
                if mutation == "composer":
                    with closing(sqlite3.connect(db_path)) as db, db:
                        row = db.execute("SELECT value FROM cursorDiskKV WHERE key=?",
                                         ("composerData:" + session,)).fetchone()
                        composer = json.loads(row[0])
                        composer["newOpaqueNativeField"] = "changed"
                        db.execute("UPDATE cursorDiskKV SET value=? WHERE key=?",
                                   (json.dumps(composer), "composerData:" + session))
                else:
                    key = f"bubbleId:{session}:bubble-user"
                    with closing(sqlite3.connect(db_path)) as db, db:
                        row = db.execute("SELECT value FROM cursorDiskKV WHERE key=?", (key,)).fetchone()
                        bubble = json.loads(row[0])
                        bubble["privateServerSignature"] = "changed-private-value"
                        db.execute("UPDATE cursorDiskKV SET value=? WHERE key=?",
                                   (json.dumps(bubble), key))
                before = db_path.read_bytes()
                run = Path(temporary.name) / "run"
                run.mkdir()
                with self.assertRaises(ValueError):
                    return_original(db_path, snapshot_dir / "session.json", session, self.pair(1), run)
                self.assertEqual(db_path.read_bytes(), before)

    def test_return_rejects_missing_blob_without_modifying_original(self):
        snapshot = self.capture()
        digest = next(iter(self.blobs))
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("DELETE FROM cursorDiskKV WHERE key=?", ("agentKv:blob:" + digest,))
        before = self.db.read_bytes()
        run = self.root / "run"
        run.mkdir()
        with self.assertRaises(ValueError):
            return_original(self.db, snapshot, self.session, self.pair(1), run)
        self.assertEqual(self.db.read_bytes(), before)

    def test_branch_requires_projection_and_does_not_copy_private_state(self):
        snapshot = self.capture()
        source = SessionFlow.verify(snapshot)
        run = self.root / "run"
        run.mkdir()
        from types import SimpleNamespace
        common = dict(original=snapshot, migration=None, branch_home=self.home, original_file=None)
        with self.assertRaisesRegex(ValueError, "allow-projection"):
            from session_branch import branch as session_branch
            session_branch(SimpleNamespace(**common, allow_projection=False), source,
                           self.pair(1), run, self.project)
        args = SimpleNamespace(**common, allow_projection=True, branch_model=None)
        from session_branch import branch as session_branch
        result = session_branch(args, source, self.pair(1), run, self.project)
        raw, project, _ = CursorHistory.source(self.home, result["sessionId"], assets={})
        self.assertEqual(project.resolve(), self.project.resolve())
        self.assertNotIn(b"PRIVATE", raw)
        branch_assets = {}
        CursorHistory.source(self.home, result["sessionId"], assets=branch_assets)
        self.assertNotIn(b"PRIVATE", branch_assets[ASSET])


if __name__ == "__main__":
    unittest.main()

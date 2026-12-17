"""Offline return and branch coverage using synthetic Grok IDE state only."""
from contextlib import closing, redirect_stderr, redirect_stdout
import hashlib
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
from cursor_state import decode_head
from cursor_return import _extend_index, import_rows, prepare_import, return_original
from dsh_session import DshSession
from mindskiff import Cli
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

    @staticmethod
    def summary(text="synthetic compact summary"):
        return SessionFlow.row("compact-summary", None, text, kind="compact")

    def cli(self, args):
        output = io.StringIO()
        with patch.object(sys, "argv", ["mindskiff.py", *map(str, args)]), \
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

    def test_summary_only_session_keeps_prefix_on_original_and_new_id(self):
        self.session, _ = import_rows(self.home, self.project, [self.summary()], "summary-only", "Test")
        migration, aider_file = self.transfer_to_aider()
        self.append_aider_turn(aider_file, 1)
        for destination in ("original", "new"):
            folder = self.backups / destination
            args = ["return", "--migration", migration, "--backup-dir", folder]
            if destination == "new":
                args.extend(["--destination", "new", "--allow-projection"])
            for _ in range(2):
                result, output = self.cli(args)
                self.assertEqual(result, 0, output)
            identifiers = {json.loads(f.read_bytes())["sessionId"] for f in folder.glob("return-*/target.json")}
            self.assertEqual(len(identifiers), 1)
            session = identifiers.pop()
            self.assertEqual(session == self.session, destination == "original")
            raw, _, _ = CursorHistory.source(self.home, session)
            _, rows, _, invalid = CursorHistory.parse(raw)
            self.assertFalse(invalid)
            self.assertEqual([(r["kind"], r["role"], r["text"]) for r in rows],
                             [(r["kind"], r["role"], r["text"]) for r in [self.summary(), *self.pair(1)]])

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
        with self.assertRaisesRegex(ValueError, "Grok Build IDE 仅允许开头一条摘要，其余内容须为完整公开问答"):
            import_rows(self.home, self.project, self.pair(1)[:1], "test", "title")
        duplicate = self.home / "User/workspaceStorage/duplicate"
        duplicate.mkdir()
        (duplicate / "workspace.json").write_text(json.dumps({"folder": self.project.as_uri()}))
        with self.assertRaisesRegex(ValueError, "唯一匹配"):
            import_rows(self.home, self.project, self.pair(1), "test", "title")
        self.assertEqual(self.db.read_bytes(), before)

    def test_summary_only_and_summary_plus_turn_import(self):
        from grok_agents_history import GrokAgentsHistory
        from cursor_state import _children

        cases = ([self.summary()], [self.summary()] + self.pair(7))
        for index, rows in enumerate(cases):
            with self.subTest(row_count=len(rows)):
                session, _ = import_rows(self.home, self.project, rows, f"summary-{index}", "Synthetic")
                raw, project, _ = CursorHistory.source(self.home, session)
                self.assertEqual(project.resolve(), self.project.resolve())
                _, records, opaque, invalid = CursorHistory.parse(raw, session)
                self.assertEqual((opaque, invalid), (0, []))
                self.assertEqual([(row["kind"], row["role"], row["text"]) for row in records],
                                 [("compact", None, rows[0]["text"])] +
                                 [("message", row["role"], row["text"]) for row in rows[1:]])
                self.assertEqual(records[0]["id"], GrokAgentsHistory.summary_message(rows[0]["text"])["id"])
                with closing(sqlite3.connect(self.db)) as db:
                    composer = json.loads(db.execute(
                        "SELECT value FROM cursorDiskKV WHERE key=?", ("composerData:" + session,)).fetchone()[0])
                    state = decode_head(composer["conversationState"])
                    references = [value for name, value in _children("state", state) if name == "*raw"]
                    message = json.dumps(GrokAgentsHistory.summary_message(rows[0]["text"]), ensure_ascii=False,
                                         separators=(",", ":")).encode()
                    digest = hashlib.sha256(message).digest()
                    self.assertEqual(references[0], digest)
                    self.assertEqual(db.execute("SELECT value FROM cursorDiskKV WHERE key=?",
                                                ("agentKv:blob:" + digest.hex(),)).fetchone()[0], message)

    def test_summary_blob_collision_is_never_overwritten(self):
        from grok_agents_history import GrokAgentsHistory

        row = self.summary()
        message = json.dumps(GrokAgentsHistory.summary_message(row["text"]), ensure_ascii=False,
                             separators=(",", ":")).encode()
        digest = hashlib.sha256(message).hexdigest()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("INSERT INTO cursorDiskKV VALUES (?,?)", ("agentKv:blob:" + digest, b"unrelated value"))
        before = self.db.read_bytes()
        with self.assertRaisesRegex(ValueError, "同名摘要记录"):
            import_rows(self.home, self.project, [row], "summary-collision", "Synthetic")
        self.assertEqual(self.db.read_bytes(), before)

    def test_prepare_import_is_read_only_and_checks_unique_project_and_schema(self):
        before = self.db.read_bytes()
        prepare_import(self.home, self.project)
        self.assertEqual(self.db.read_bytes(), before)

        with closing(sqlite3.connect(self.db)) as db, db:
            # A restored offline profile contains only the two chat tables.
            db.execute("DROP TABLE remoteAgentHeaders")
        prepare_import(self.home, self.project)
        unrelated = self.root / "unrelated-project"
        unrelated.mkdir()
        other_workspace = self.home / "User/workspaceStorage/other-workspace"
        other_workspace.mkdir()
        (other_workspace / "workspace.json").write_text(
            json.dumps({"folder": unrelated.as_uri()}), encoding="utf-8")
        prepare_import(self.home, self.project)
        workspace = self.home / "User/workspaceStorage/workspace-fixture/workspace.json"
        workspace.write_text(json.dumps({"folder": unrelated.as_uri()}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "唯一匹配当前项目的本地工作区"):
            prepare_import(self.home, self.project)
        workspace.write_text(json.dumps({"folder": self.project.as_uri()}), encoding="utf-8")
        duplicate = self.home / "User/workspaceStorage/duplicate-project"
        duplicate.mkdir()
        (duplicate / "workspace.json").write_text(
            json.dumps({"folder": self.project.as_uri()}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "唯一匹配当前项目的本地工作区"):
            prepare_import(self.home, self.project)
        (duplicate / "workspace.json").unlink()
        duplicate.rmdir()

        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("ALTER TABLE composerHeaders RENAME COLUMN subagentTypeName TO unknownField")
        with self.assertRaisesRegex(ValueError, "数据库结构"):
            prepare_import(self.home, self.project)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("ALTER TABLE composerHeaders RENAME COLUMN unknownField TO subagentTypeName")
            db.execute("ALTER TABLE cursorDiskKV RENAME TO unsupported_kv")
        malformed = self.db.read_bytes()
        with self.assertRaisesRegex(ValueError, "数据库结构"):
            prepare_import(self.home, self.project)
        self.assertEqual(self.db.read_bytes(), malformed)

    def test_summary_receiver_rejects_native_mode_and_wrong_project_before_model(self):
        dsh_home = self.root / "dsh-source"
        dsh_home.mkdir()
        source_id, _ = DshSession.import_rows(
            dsh_home, self.project, self.pair(9), "synthetic-source", "Synthetic source")
        common = ["transfer", "--from", "dsh", "--session", source_id,
                  "--source-home", dsh_home, "--project", self.project, "--to", "grok-ide",
                  "--target-home", self.home, "--compact", "after", "--backup-dir", self.backups]
        with patch("mindskiff.Compaction.project", side_effect=AssertionError("model was called")):
            code, message = self.cli(common)
        self.assertEqual(code, 1)
        self.assertIn("暂无原生摘要接口", message)

        other_home, *_ = test_cursor_archive.native_fixture(self.root / "isolated")
        workspace = other_home / "User/workspaceStorage/workspace-fixture/workspace.json"
        workspace.parent.mkdir(parents=True, exist_ok=True)
        other_project = self.root / "different-project"
        other_project.mkdir()
        workspace.write_text(json.dumps({"folder": other_project.as_uri()}), encoding="utf-8")
        common[common.index("--target-home") + 1] = other_home
        common.extend(["--compact-provider", "opencode-go", "--compact-model", "kimi-k3"])
        for mode in ("before", "after"):
            common[common.index("--compact") + 1] = mode
            with self.subTest(mode=mode), patch("mindskiff.Compaction.project") as model:
                code, message = self.cli(common)
                model.assert_not_called()
                self.assertEqual(code, 1)
                self.assertIn("Grok Build IDE 需要唯一匹配当前项目的本地工作区", message)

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

    def test_branch_keeps_summary_first_and_adds_complete_turns(self):
        from types import SimpleNamespace
        from session_branch import branch as session_branch

        snapshot = self.capture()
        source = SessionFlow.verify(snapshot)
        source["records"] = [self.summary("branch summary"), *self.pair(10)]
        run = self.root / "summary-branch"
        run.mkdir()
        args = SimpleNamespace(original=snapshot, migration=None, branch_home=self.home,
                               original_file=None, allow_projection=True, branch_model=None)
        result = session_branch(args, source, self.pair(11), run, self.project)
        raw, project, _ = CursorHistory.source(self.home, result["sessionId"], assets={})
        _, records, opaque, invalid = CursorHistory.parse(raw, result["sessionId"])

        self.assertEqual(project.resolve(), self.project.resolve())
        self.assertEqual(records[0]["kind"], "compact")
        self.assertEqual(records[0]["text"], "branch summary")
        self.assertEqual([(row["role"], row["text"]) for row in records[1:]],
                         [(row["role"], row["text"])
                          for row in self.pair(10) + self.pair(11)])
        self.assertFalse(opaque)
        self.assertFalse(invalid)


if __name__ == "__main__":
    unittest.main()

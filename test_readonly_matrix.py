"""Synthetic read-only IDE sources against all supported importers."""

import hashlib
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from cursor_history import CursorHistory
from opencode_session import OpenCodeSession
from session_flow import SessionFlow
import test_cursor_history
from test_transfer_matrix import (
    OPEN_CODE_MODEL, TARGET_ALIASES, canonical, safe_env, target_raw, run_cli,
    verify_repeat, verify_source_archive,
)
from test_zcode_store_fixture import init_zcode_home


ROOT = Path(__file__).resolve().parent


class ReadonlyMatrixTests(unittest.TestCase):
    def test_grok_ide_source_to_every_target_is_readonly_and_idempotent(self):
        self.verify_all("grok-ide", CursorHistory)

    def test_void_source_to_every_target_is_readonly_and_idempotent(self):
        from void_history import VoidHistory
        self.verify_all("void", VoidHistory)

    def test_zcode_source_to_every_target(self):
        from zcode_history import ZCodeHistory
        self.verify_all("zcode", ZCodeHistory)

    def test_workbuddy_source_to_every_target(self):
        from workbuddy_history import WorkBuddyHistory
        self.verify_all("workbuddy", WorkBuddyHistory)

    def test_grok_app_source_to_every_target(self):
        from grok_app import GrokAppHistory
        self.verify_all("grok-app", GrokAppHistory)

    def test_grok_agents_source_to_every_target(self):
        from grok_agents_history import GrokAgentsHistory
        self.verify_all("grok-agents", GrokAgentsHistory)

    def test_trae_export_to_every_target(self):
        from trae_history import TraeHistory
        self.verify_all("trae-ide", TraeHistory)

    def test_gemini_takeout_to_every_target(self):
        from gemini_takeout import GeminiTakeout
        self.verify_all("gemini-app", GeminiTakeout)

    def verify_all(self, provider, adapter):
        if not all(shutil.which(name) for name in ("codex", "zstd")):
            self.skipTest("the native read-only matrix requires Codex and Zstandard")
        try:
            cli = Path(OpenCodeSession.executable(None, desktop=True)).resolve(strict=True)
        except FileNotFoundError:
            self.skipTest("the native read-only matrix requires OpenCode")
        with tempfile.TemporaryDirectory(prefix=provider + "-matrix-") as temporary:
            root = Path(temporary)
            project = root / "synthetic-project"
            project.mkdir()
            if provider == "grok-agents":
                from test_grok_agents_history import GrokAgentsHistoryTests
                home, _, session, database, _, project, _ = GrokAgentsHistoryTests().fixture(root / "agents")
            elif provider == "grok-app":
                from test_grok_app import build_app_fixture
                home = root / "app"
                session, database = build_app_fixture(home, project)
            elif provider == "trae-ide":
                from test_trae_history import build_trae_export
                home, database = root, project / "sample.chat.json"
                database.write_bytes(build_trae_export())
                session = adapter.parse(database.read_bytes())[0]
            elif provider == "gemini-app":
                from test_gemini_takeout import build_takeout_export
                home, database, chat = root, root / "MyActivity.json", "mc123"
                session = "gemini-takeout:" + chat
                database.write_bytes(build_takeout_export(question="Synthetic question"))
            elif provider == "zcode":
                from test_zcode_history import build_fixture
                home, session = root / ".zcode", "synthetic-session"
                database = build_fixture(home)
            elif provider == "workbuddy":
                from test_workbuddy_history import build_workbuddy_fixture
                home = root / ".workbuddy"
                session, database = build_workbuddy_fixture(home, project)
            elif provider == "void":
                from test_void_history import build_void_fixture
                database = root / "Void" / "User" / "globalStorage" / "state.vscdb"
                home, session, thread = build_void_fixture(database)
            else:
                home, database, session, *_ = test_cursor_history.CursorHistoryTests().fixture(root)
                workspace = home / "User" / "workspaceStorage" / "workspace-fixture" / "workspace.json"
                workspace.write_text(json.dumps({"folder": project.as_uri()}), encoding="utf-8")
            source_digest = hashlib.sha256(database.read_bytes()).digest()
            def read():
                if provider == "trae-ide":
                    return database.read_bytes(), None, None
                if provider == "gemini-app":
                    selected = adapter.select(database.read_bytes(), chat)
                    return selected, None, None
                return adapter.source(home, session)
            source_raw, source_project, source_title = read()
            kind = SessionFlow.FORMATS[provider]
            native_id, source_records, opaque, invalid = SessionFlow.parse(kind, source_raw, session)
            expected = SessionFlow.portable_rows(kind, source_records)
            self.assertEqual(native_id, session)
            self.assertEqual(invalid, [])
            if provider == "grok-agents":
                self.assertEqual(canonical(expected), [
                    ("message", "user", "synthetic question"), ("message", "assistant", "synthetic answer")])
            elif provider == "trae-ide":
                self.assertEqual([row["role"] for row in expected], ["user", "assistant"] * 2)
            elif provider == "gemini-app":
                self.assertEqual(canonical(expected)[0], ("message", "user", "Synthetic question"))
                self.assertNotIn(b"UNRELATED_CHAT", source_raw)
            elif provider in ("zcode", "grok-app"):
                self.assertEqual(source_title, "Fixture title" if provider == "zcode" else "Fixture app")
                if provider == "zcode":
                    self.assertEqual(source_project.as_posix(), "C:/synthetic/project")
                self.assertEqual(canonical(expected), [
                    ("message", "user", "Synthetic question"),
                    ("message", "assistant", "Synthetic answer"),
                ])
            elif provider == "workbuddy":
                self.assertEqual(source_project, project)
                self.assertIsNone(source_title)
                self.assertEqual(canonical(expected), [
                    ("message", "user", "Synthetic question"),
                    ("message", "assistant", "Synthetic answer"),
                ])
            elif provider == "void":
                self.assertEqual(source_raw, thread)
                self.assertEqual({r["role"] for r in expected}, {"user", "assistant"})
            else:
                self.assertEqual(source_project, project)
                self.assertEqual(source_title, "Synthetic Cursor fixture")
                self.assertEqual(canonical(expected), [
                    ("message", "user", "synthetic prompt"),
                    ("message", "assistant", "synthetic answer"),
                ])
                self.assertEqual(opaque, 1)

            for target in TARGET_ALIASES:
                with self.subTest(target=target):
                    case_root = root / "cases" / target
                    target_home = case_root / "target-home"
                    if target == "zcode":
                        init_zcode_home(target_home)
                    codex_home = case_root / "codex-home"
                    operations = case_root / "operations"
                    for directory in (codex_home, operations):
                        directory.mkdir(parents=True, exist_ok=True)
                    if target != "grok-app":
                        target_home.mkdir(parents=True, exist_ok=True)
                    address = (["--source-file", str(database)] if provider == "trae-ide"
                               else ["--source-file", str(database), "--takeout-chat", chat]
                               if provider == "gemini-app"
                               else ["--session", session, "--source-home", str(home)])
                    args = ["--from", provider, *address, "--project", str(project),
                            "--to", target, "--target-home", str(target_home),
                            "--codex-home", str(codex_home), "--backup-dir", str(operations),
                            "--timeout", "60"]
                    if target in {"opencode", "opencode-desktop"}:
                        args.extend(["--model", OPEN_CODE_MODEL, "--opencode-cli", str(cli)])
                    command = [sys.executable, str(ROOT / "mindskiff.py"), "transfer", *args]
                    log = case_root / "transfer.json"
                    result = run_cli(command, project, safe_env(case_root / "fallback-codex"),
                                     log, timeout=600)
                    self.assertEqual(result["returncode"], 0, f"transfer failed for {target}")
                    receipts = list(operations.glob("transfer-*/target.json"))
                    self.assertEqual(len(receipts), 1, f"missing receipt for {target}")
                    receipt_path = receipts[0]
                    receipt = json.loads(receipt_path.read_bytes())
                    self.assertEqual(receipt.get("provider"), target)
                    if provider in {"void", "workbuddy"}:
                        self.assertEqual(Path(receipt["returnPoint"]["originalFile"]), database.resolve())
                    else:
                        self.assertNotIn("returnPoint", receipt)
                    self.assertEqual(verify_source_archive(receipt_path, provider, session), source_raw)
                    if provider == "gemini-app":
                        self.assertTrue(all(
                            b"UNRELATED_CHAT" not in item.read_bytes()
                            for item in receipt_path.parent.rglob("*") if item.is_file()
                        ))
                    raw, hint = target_raw(target, receipt, target_home, project, cli, 60)
                    target_id, target_records, target_opaque, target_invalid = SessionFlow.parse(
                        SessionFlow.FORMATS[target], raw, hint)
                    projected = SessionFlow.portable_rows(SessionFlow.FORMATS[target], target_records)
                    self.assertEqual(target_id, receipt.get("sessionId") or receipt.get("threadId"))
                    self.assertEqual(canonical(projected), canonical(expected))
                    self.assertEqual((target_opaque, target_invalid), (0, []))
                    verify_repeat(command, case_root, project, receipt, (raw, hint),
                                  lambda repeated: target_raw(target, repeated, target_home, project, cli, 60))
                    repeated_raw, _, _ = read()
                    self.assertEqual(repeated_raw, source_raw)
                    self.assertEqual(hashlib.sha256(database.read_bytes()).digest(), source_digest)


if __name__ == "__main__":
    unittest.main()

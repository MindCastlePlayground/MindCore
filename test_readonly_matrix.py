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


ROOT = Path(__file__).resolve().parent


class ReadonlyMatrixTests(unittest.TestCase):
    def test_grok_ide_source_to_every_target_is_readonly_and_idempotent(self):
        self.verify_all("grok-ide", CursorHistory)

    def test_void_source_to_every_target_is_readonly_and_idempotent(self):
        from void_history import VoidHistory
        self.verify_all("void", VoidHistory)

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
            if provider == "void":
                from test_void_history import build_void_fixture
                database = root / "Void" / "User" / "globalStorage" / "state.vscdb"
                home, session, thread = build_void_fixture(database)
            else:
                home, database, session, *_ = test_cursor_history.CursorHistoryTests().fixture(root)
                workspace = home / "User" / "workspaceStorage" / "workspace-fixture" / "workspace.json"
                workspace.write_text(json.dumps({"folder": project.as_uri()}), encoding="utf-8")
            source_digest = hashlib.sha256(database.read_bytes()).digest()
            source_raw, source_project, source_title = adapter.source(home, session)
            kind = SessionFlow.FORMATS[provider]
            native_id, source_records, opaque, invalid = SessionFlow.parse(kind, source_raw, session)
            expected = SessionFlow.portable_rows(kind, source_records)
            self.assertEqual(native_id, session)
            self.assertEqual(invalid, [])
            if provider == "void":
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
                    codex_home = case_root / "codex-home"
                    operations = case_root / "operations"
                    for directory in (target_home, codex_home, operations):
                        directory.mkdir(parents=True, exist_ok=True)
                    args = ["--from", provider, "--session", session,
                            "--source-home", str(home), "--project", str(project),
                            "--to", target, "--target-home", str(target_home),
                            "--codex-home", str(codex_home), "--backup-dir", str(operations),
                            "--timeout", "60"]
                    if target in {"opencode", "opencode-desktop"}:
                        args.extend(["--model", OPEN_CODE_MODEL, "--opencode-cli", str(cli)])
                    command = [sys.executable, str(ROOT / "mindcore.py"), "transfer", *args]
                    log = case_root / "transfer.json"
                    result = run_cli(command, project, safe_env(case_root / "fallback-codex"),
                                     log, timeout=600)
                    self.assertEqual(result["returncode"], 0, f"transfer failed for {target}")
                    receipts = list(operations.glob("transfer-*/target.json"))
                    self.assertEqual(len(receipts), 1, f"missing receipt for {target}")
                    receipt_path = receipts[0]
                    receipt = json.loads(receipt_path.read_bytes())
                    self.assertEqual(receipt.get("provider"), target)
                    self.assertNotIn("returnPoint", receipt)
                    self.assertEqual(verify_source_archive(receipt_path, provider, session), source_raw)
                    raw, hint = target_raw(target, receipt, target_home, project, cli, 60)
                    target_id, target_records, target_opaque, target_invalid = SessionFlow.parse(
                        SessionFlow.FORMATS[target], raw, hint)
                    projected = SessionFlow.portable_rows(SessionFlow.FORMATS[target], target_records)
                    self.assertEqual(target_id, receipt.get("sessionId") or receipt.get("threadId"))
                    self.assertEqual(canonical(projected), canonical(expected))
                    self.assertEqual((target_opaque, target_invalid), (0, []))
                    verify_repeat(command, case_root, project, receipt, (raw, hint),
                                  lambda repeated: target_raw(target, repeated, target_home, project, cli, 60))
                    repeated_raw, _, _ = adapter.source(home, session)
                    self.assertEqual(repeated_raw, source_raw)
                    self.assertEqual(hashlib.sha256(database.read_bytes()).digest(), source_digest)


if __name__ == "__main__":
    unittest.main()

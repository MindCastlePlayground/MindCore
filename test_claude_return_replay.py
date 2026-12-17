"""Opt-in Claude CLI → OpenCode Go → original DSH return integration checks.

Only synthetic sessions under a temporary directory are used. The Go calls
receive allowlisted synthetic history or summary text extracted from Claude's
request, plus a fixed question with no answer. No other Claude request content
is forwarded.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import uuid
from pathlib import Path

from claude_session import ClaudeSession
from dsh_session import DshSession
from session_flow import SessionFlow
from test_claude_replay import ReplayGateway, _environment


ROOT = Path(__file__).resolve().parent
QUESTION = "What exact synthetic reference code was recorded in the migrated conversation? Reply with only the code."


def _isolated_env(dsh_home, codex_home, *, go_key=None):
    env = os.environ.copy()
    for name in tuple(env):
        if name.endswith(("_API_KEY", "_TOKEN")) or name in {
            "OPENAI_API_KEY", "GEMINI_TEXT_API_KEY", "OPENCODE_GO_API_KEY",
            "ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN",
            "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CONFIG_DIR", "DSH_HOME",
        }:
            env.pop(name, None)
    env.update({"DSH_HOME": str(dsh_home), "CODEX_HOME": str(codex_home),
                "OPENCODE_DISABLE_MODELS_FETCH": "1", "OPENCODE_SKIP_START": "true",
                "HTTP_PROXY": "", "HTTPS_PROXY": "", "ALL_PROXY": "", "NO_PROXY": "*"})
    if go_key:
        env["OPENCODE_GO_API_KEY"] = go_key
    return env


def _run(command, cwd, env, timeout=300):
    result = subprocess.run(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, encoding="utf-8", errors="replace",
                            timeout=timeout, check=False,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        # Suppress arbitrary child output, which could contain sensitive state.
        raise RuntimeError(f"command failed (exit {result.returncode})")
    return result


def _rows(raw, provider, hint):
    projected = SessionFlow.projection(raw, provider, hint)
    if projected["invalid_lines"]:
        raise AssertionError("native session projection contains invalid records")
    return projected["native_session_id"], projected["records"]


def _shape(rows):
    return [(row.get("kind"), row.get("role"), row.get("text")) for row in rows]


def run_case(work_root: Path, scenario: str, go_model: str):
    if not shutil.which("claude"):
        raise RuntimeError("Claude Code CLI is not installed")
    from go_provider import api_key
    key = api_key() if scenario == "summary" else None
    project = work_root / "project"
    source_home = work_root / "dsh-home"
    target_home = work_root / "claude-home"
    operations = work_root / "operations"
    codex_home = work_root / "codex-home"
    for path in (project, source_home, target_home, operations, codex_home):
        path.mkdir(parents=True, exist_ok=True)

    marker = "LANTERN-" + secrets.token_hex(3).upper()
    rows = [
        {"id": "synthetic-user-1", "kind": "message", "role": "user",
         "text": "Synthetic reference code: " + marker + ". Remember this for the next turn."},
        {"id": "synthetic-assistant-1", "kind": "message", "role": "assistant",
         "text": "I recorded the synthetic reference code " + marker + "."},
    ]
    source_id, source_path = DshSession.import_rows(source_home, project, rows,
                                                    "claude-return-replay-" + uuid.uuid4().hex,
                                                    "Synthetic Claude return replay")
    source_bytes = source_path.read_bytes()
    source_projection = SessionFlow.projection(source_bytes, "dsh", source_id)
    if source_projection["invalid_lines"] or source_projection["native_session_id"] != source_id:
        raise AssertionError("seeded DSH source did not parse as the expected native session")
    expected_source_rows = source_projection["records"]

    transfer = [sys.executable, str(ROOT / "mindskiff.py"), "transfer",
                "--from", "dsh", "--session", source_id, "--source-home", str(source_home),
                "--project", str(project), "--to", "claude-code", "--target-home", str(target_home),
                "--backup-dir", str(operations), "--timeout", "180"]
    if scenario == "summary":
        transfer += ["--compact", "after", "--compact-provider", "opencode-go",
                     "--compact-model", go_model, "--keep-recent", "0"]
    _run(transfer, project, _isolated_env(
        source_home, codex_home, go_key=key if scenario == "summary" else None))
    receipt_paths = list(operations.glob("transfer-*/target.json"))
    if len(receipt_paths) != 1:
        raise AssertionError("transfer did not produce exactly one receipt")
    receipt_path = receipt_paths[0]
    receipt = json.loads(receipt_path.read_bytes())
    target_id = receipt["sessionId"]
    target_file, _, _ = ClaudeSession.source(target_home, target_id)
    target_before = target_file.read_bytes()
    before_id, before_rows = _rows(target_before, "claude-code", target_id)
    if before_id != target_id:
        raise AssertionError("imported Claude session ID does not match transfer receipt")
    if scenario == "full" and _shape(before_rows) != _shape(expected_source_rows):
        raise AssertionError("full-history import changed synthetic source rows")
    if scenario == "summary":
        if len(before_rows) != 1 or before_rows[0]["kind"] != "compact":
            raise AssertionError("after-compaction target is not a summary-only projection")
        if marker not in before_rows[0]["text"]:
            raise AssertionError("synthetic marker was not retained in the compacted target")

    token = secrets.token_urlsafe(32)
    allowed_context = [("user" if row["kind"] == "compact" else row["role"], row["text"])
                       for row in before_rows]
    gateway = ReplayGateway(marker, token, go_model=go_model, allowed_context=allowed_context,
                            question=QUESTION, expected_answer=marker)
    thread = threading.Thread(target=gateway.serve_forever, daemon=True)
    thread.start()
    try:
        command = ["claude", "--print", "--tools", "", "--model", "claude-opus-5-5",
                   "--effort", "medium", "--resume", target_id, "--output-format", "json"]
        completed = subprocess.run(command, input=QUESTION, text=True, encoding="utf-8",
                                   capture_output=True, cwd=project,
                                   env=_environment(target_home, gateway), timeout=180,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if completed.returncode:
            raise RuntimeError("Claude Code local replay command failed")
        if gateway.error or gateway.internal_error or not gateway.request_count or not gateway.marker_seen:
            raise AssertionError("loopback endpoint did not complete the synthetic continuation")
        output = json.loads(completed.stdout)
        if (output.get("session_id") != target_id or output.get("result") != marker
                or not gateway.strict_context_validated):
            raise AssertionError("Claude CLI did not continue the transferred session through the loopback gateway")
        target_after = target_file.read_bytes()
        if not target_after.startswith(target_before):
            raise AssertionError("Claude CLI changed the original imported JSONL byte prefix")
        after_id, after_rows = _rows(target_after, "claude-code", target_id)
        if after_id != target_id or len(after_rows) <= len(before_rows):
            raise AssertionError("Claude CLI continuation did not append portable records to the same ID")
        delta = after_rows[len(before_rows):]
        expected_delta = [("message", "user", QUESTION), ("message", "assistant", marker)]
        if _shape(delta) != expected_delta:
            raise AssertionError("CLI continuation delta differs from the exact question/answer pair")

        return_command = [sys.executable, str(ROOT / "mindskiff.py"), "return", "--migration",
                          str(receipt_path.parent), "--backup-dir", str(operations), "--timeout", "180"]
        _run(return_command, project, _isolated_env(source_home, codex_home))
        returned_bytes = source_path.read_bytes()
        if not returned_bytes.startswith(source_bytes):
            raise AssertionError("DSH return did not preserve the exact original compressed bytes")
        returned_id, returned_rows = _rows(returned_bytes, "dsh", source_id)
        if (returned_id != source_id or
                _shape(returned_rows[:len(expected_source_rows)]) != _shape(expected_source_rows)):
            raise AssertionError("DSH return changed the original ID or historical rows")
        if _shape(returned_rows[len(expected_source_rows):]) != _shape(delta):
            raise AssertionError("DSH received records other than the Claude CLI role-preserving delta")

        _run(return_command, project, _isolated_env(source_home, codex_home))
        replay_bytes = source_path.read_bytes()
        if replay_bytes != returned_bytes:
            raise AssertionError("second public return duplicated or changed the original DSH session")

        return {
            "scenario": scenario,
            "source_id_preserved": returned_id == source_id,
            "target_id_preserved": after_id == target_id,
            "allowlisted_history_sent_to_go": gateway.strict_context_validated,
            "original_byte_prefix_preserved": returned_bytes.startswith(source_bytes),
            "delta_roles": [row.get("role") for row in delta if row["kind"] == "message"],
            "second_return_idempotent": replay_bytes == returned_bytes,
            "cli_go_model": gateway.go_actual_model,
            "cli_go_usage": gateway.go_usage,
            "compaction": receipt.get("compaction"),
            "evidence_dir": str(work_root),
        }
    finally:
        gateway.shutdown()
        gateway.server_close()
        thread.join(timeout=5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=("full", "summary", "both"), default="both")
    parser.add_argument("--go-model", required=True, help="OpenCode Go model ID, for example kimi-k3")
    parser.add_argument("--evidence-root", type=Path,
                        help="retain synthetic sessions and receipts beneath this directory")
    args = parser.parse_args()
    results = []
    root = args.evidence_root or ROOT / ".mindskiff" / "claude-return-replay" / uuid.uuid4().hex
    root.mkdir(parents=True, exist_ok=False)
    scenarios = ("full", "summary") if args.scenario == "both" else (args.scenario,)
    for scenario in scenarios:
        results.append(run_case(root / scenario, scenario, args.go_model))
    print(json.dumps(results, ensure_ascii=False))
    return 0


@unittest.skipUnless(shutil.which("claude") and os.environ.get("MINDSKIFF_RUN_CLAUDE_GO_REPLAY") == "1",
                     "set MINDSKIFF_RUN_CLAUDE_GO_REPLAY=1 to opt into real Go usage")
class TestClaudeReturnReplay(unittest.TestCase):
    def test_full_history_cli_delta_returns_to_original_dsh_id(self):
        with tempfile.TemporaryDirectory(prefix="mindskiff-claude-return-full-") as directory:
            result = run_case(Path(directory) / "full", "full", os.environ.get("MINDSKIFF_GO_MODEL", "kimi-k3"))
        self.assertTrue(result["source_id_preserved"])
        self.assertTrue(result["original_byte_prefix_preserved"])
        self.assertTrue(result["second_return_idempotent"])

    def test_summary_only_cli_delta_returns_to_original_dsh_id(self):
        with tempfile.TemporaryDirectory(prefix="mindskiff-claude-return-summary-") as directory:
            result = run_case(Path(directory) / "summary", "summary",
                              os.environ.get("MINDSKIFF_GO_MODEL", "kimi-k3"))
        self.assertTrue(result["source_id_preserved"])
        self.assertTrue(result["original_byte_prefix_preserved"])
        self.assertTrue(result["second_return_idempotent"])


if __name__ == "__main__":
    raise SystemExit(main())

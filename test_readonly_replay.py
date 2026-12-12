"""Billable opt-in. Read synthetic native desktop histories and resume in Aider."""
import argparse
import json
import secrets
import tempfile
import traceback
from pathlib import Path

from live_acceptance import cli, emit, turn
from session_flow import SessionFlow


SOURCES = ("grok-ide", "grok-agents", "grok-app", "zcode", "trae-ide", "gemini-app")


def prepare(source, root, project, question):
    if source == "grok-ide":
        from test_cursor_history import CursorHistoryTests
        home, path, session, *_ = CursorHistoryTests().fixture(root, question=question)
        meta = home / "User/workspaceStorage/workspace-fixture/workspace.json"
        meta.write_text(json.dumps({"folder": project.as_uri()}))
    elif source == "grok-agents":
        from test_grok_agents_history import GrokAgentsHistoryTests
        home, _, session, path, _, project, _ = GrokAgentsHistoryTests().fixture(
            root, archived=True, archived_question=question)
    elif source == "grok-app":
        from test_grok_app import build_app_fixture
        home = root / "app"
        session, path = build_app_fixture(home, project, question=question)
    elif source == "zcode":
        from test_zcode_history import build_fixture
        home, session = root / "zcode", "synthetic-session"
        path = build_fixture(home, question=question)
    elif source == "trae-ide":
        from test_trae_history import build_trae_export
        path = root / "sample.chat.json"
        path.write_bytes(build_trae_export(question=question))
        return project, path, ["--source-file", path]
    elif source == "gemini-app":
        from test_gemini_takeout import build_takeout_export
        path = root / "MyActivity.json"
        path.write_bytes(build_takeout_export(question=question))
        return project, path, ["--source-file", path, "--takeout-chat", "mc123"]
    else:
        raise ValueError("unknown fixture")
    return project, path, ["--source-home", home, "--session", session]


def replay(source, root, args):
    marker = "MC" + secrets.token_hex(6).upper()
    project = root / "project"
    project.mkdir()
    question = f"Remember the verification code {marker} for later."
    project, path, address = prepare(source, root, project, question)
    baseline = path.read_bytes()
    home = root / "aider"
    cli("transfer", "--from", source, *address, "--to", "aider", "--project", project,
        "--target-home", home, "--backup-dir", root)
    migration, = root.glob("transfer-*")
    receipt = json.loads((migration / "target.json").read_bytes())
    snapshot = SessionFlow.verify(migration / "source/session.json")
    assert "returnPoint" not in receipt and snapshot["records"][0]["text"] == question
    if source == "gemini-app":
        assert all(b"UNRELATED_CHAT" not in item.read_bytes()
                   for item in migration.rglob("*") if item.is_file())
    assert path.read_bytes() == baseline
    _, answer = turn(args, project, home, "Return only the exact verification code from our earlier conversation. "
                     "Do not use tools.", receipt["sessionId"])
    assert answer == marker, "Model did not recall the exact code"
    assert path.read_bytes() == baseline
    emit(source=source, target="aider", model=args.model, sameFile=True, recalled=True, sourceUnchanged=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-go", action="store_true", required=True)
    parser.add_argument("--go-model", required=True)
    parser.add_argument("--source", choices=SOURCES, action="append")
    args = parser.parse_args()
    args.model, args.agent, args.timeout = "opencode-go/" + args.go_model, "aider", 180
    failed = []
    for provider in args.source or SOURCES:
        emit(source=provider, step="start")
        try:
            with tempfile.TemporaryDirectory(prefix="readonly-replay-") as folder:
                replay(provider, Path(folder), args)
        except Exception as exc:
            emit(source=provider, failure=type(exc).__name__, line=traceback.extract_tb(exc.__traceback__)[-1].lineno)
            failed.append(provider)
    raise SystemExit(int(bool(failed)))

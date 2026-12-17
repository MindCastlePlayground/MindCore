"""Opt-in DSH -> WorkBuddy packaged runtime -> isolated OpenCode Go replay."""

import argparse
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import tempfile
import threading
from unittest.mock import patch

from agent_runner import Runner
from claude_session import ClaudeSession
from compaction import TextTurn
from dsh_session import DshSession
from live_acceptance import cli
from session_flow import SessionFlow
from test_zcode_replay import ACK, Gateway, PROMPT, QUESTION, ROOT, dispatch_pair
from workbuddy_history import WorkBuddyHistory


def replay(root, home, project, server, marker, summary_only):
    question = PROMPT.format(marker=marker)
    origin = root / "dsh"
    sid, source = DshSession.import_rows(origin, project, [
        SessionFlow.row("u", "user", question), SessionFlow.row("a", "assistant", ACK)
    ], "workbuddy-replay", "Synthetic test")
    before = source.read_bytes()
    options = (["--compact", "after", "--compact-provider", "opencode-go",
                "--compact-model", server.model, "--keep-recent", "0"] if summary_only else [])
    cli("transfer", "--from", "dsh", "--source-home", origin, "--session", sid,
        "--project", project, "--to", "workbuddy", "--target-home", home, "--backup-dir", root, *options)
    migration, = root.glob("transfer-*")
    receipt = json.loads((migration / "target.json").read_bytes())
    session = receipt["sessionId"]
    raw, _, _ = WorkBuddyHistory.source(home, session)
    initial = WorkBuddyHistory.parse(raw, session)[1]
    assert receipt["returnPoint"]["rowCount"] == len(initial)
    if summary_only:
        assert len(initial) == 1 and initial[0]["kind"] == "compact" and marker in initial[0]["text"]
        print("Summary usage", [call["usage"] for call in receipt["compaction"]["calls"]], flush=True)
        expected = [("assistant", ClaudeSession.COMPACT_MARKER + "\n" + initial[0]["text"])]
    else:
        expected = [("user", question), ("assistant", ACK)]
    server.expected = expected + [("user", QUESTION)]
    store = TextTurn(200)
    status, reply, _ = Runner.run({
        "profile": Runner.profile("workbuddy", {"transport": "workbuddy", "home": str(home)}),
        "cwd": str(project), "agent": "workbuddy", "job_id": "wb-proof", "resume_session": session,
        "model": server.model, "prompt": QUESTION, "text_only": True,
    }, store)
    assert store.session_id == session and status == "completed" and reply == marker
    assert server.called and server.reply == marker and not server.failed and not server.rejected
    after, _, _ = WorkBuddyHistory.source(home, session)
    assert after.startswith(raw)
    cli("return", "--migration", migration, "--backup-dir", root)
    returned = source.read_bytes()
    assert returned.startswith(before)
    records = SessionFlow.projection(returned, "dsh", sid)["records"]
    assert [(r["role"], r["text"]) for r in records] == [
        ("user", question), ("assistant", ACK), ("user", QUESTION), ("assistant", marker)]
    cli("return", "--migration", migration, "--backup-dir", root)
    assert source.read_bytes() == returned
    print("PASS DSH -> WorkBuddy --resume -> Go -> DSH, repeat unchanged",
          "summary" if summary_only else "full", flush=True)


def run(args):
    (ROOT / ".mindskiff").mkdir(exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="workbuddy-replay-", dir=ROOT / ".mindskiff"))
    print("Isolated test", root, flush=True)
    project = root / "project"
    project.mkdir()
    home = root / "profile" / ".workbuddy"
    home.mkdir(parents=True)
    marker = "MC" + secrets.token_hex(8).upper()
    with ThreadingHTTPServer(("127.0.0.1", 0), Gateway) as server:
        server.local_token = secrets.token_urlsafe(32)
        server.called = server.failed = server.rejected = False
        server.lock = threading.Lock()
        server.session = "workbuddy-" + secrets.token_hex(12)
        server.model = args.go_model
        model = {"id": server.model, "name": "MindCore", "vendor": "openai", "provider": "openai",
                 "apiKey": "$" + "{MINDSKIFF_WORKBUDDY_API_KEY}", "supportsToolCall": False,
                 "url": f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
                 "maxInputTokens": 32768, "maxOutputTokens": 1024}
        (home / "models.json").write_text(json.dumps({"models": [model], "availableModels": [server.model]}))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with patch.dict(os.environ, MINDSKIFF_WORKBUDDY_API_KEY=server.local_token):
                if args.dispatch:
                    dispatch_pair(root, project, home, server, marker, agent="workbuddy")
                else:
                    replay(root, home, project, server, marker, args.summary_only)
        finally:
            server.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-go", action="store_true", required=True, help="bill the selected Go model")
    parser.add_argument("--go-model", required=True, choices=["kimi-k3"])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--summary-only", action="store_true", help="also bill for a receiving-side summary")
    mode.add_argument("--dispatch", action="store_true", help="two calls for background new and resume")
    run(parser.parse_args())

"""Opt-in synthetic Agents Window → Aider → original and branch recall with OpenCode Go."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import secrets
import sqlite3
import tempfile

from grok_agents_history import GrokAgentsHistory as History
from grok_agents_return import import_rows
from live_acceptance import cli, emit, turn
from mindskiff import PortableMigration


def transfer(home, session, project, folder, *options):
    target = folder / "aider"
    cli("transfer", "--from", "grok-agents", "--source-home", home, "--session", session,
        "--project", project, "--to", "aider", "--target-home", target, "--backup-dir", folder, *options)
    run, = folder.glob("transfer-*")
    receipt = json.loads((run / "target.json").read_bytes())
    assert receipt["returnPoint"]["deltaCondition"] == "complete-text-turns-only"
    assert receipt["sourceSessionId"] == session and not receipt["grokAgentsState"]["issues"]
    assert b"PRIVATE-HOST" not in Path(receipt["path"]).read_bytes()
    return run, receipt, target


def inspect(home, session, project):
    raw, located, _ = History.source(home, session)
    actual, rows, _, invalid = History.parse(raw, session)
    assert located == project and actual == session and not invalid
    return raw, [(r["role"], r["text"]) for r in rows]


def replay(args, folder):
    project = folder / "project"
    project.mkdir()
    home = folder / "home"
    first, second = ("MC" + secrets.token_hex(6).upper(), "NX" + secrets.token_hex(6).upper())
    history = [("user", f"Remember the first verification code {first} for later."), ("assistant", "Acknowledged.")]
    session, source = import_rows(home, project, [dict(role=r, text=t) for r, t in history],
                                  secrets.token_hex(12), "Synthetic handover")
    with closing(sqlite3.connect(source / "session.sqlite")) as db, db:
        db.execute("INSERT INTO ItemTable VALUES (?,?)", ("synthetic:private", b"PRIVATE-HOST"))
    before, records = inspect(home, session, project)
    assert records == history and b"PRIVATE-HOST" in before
    options = []
    if args.compact != "none":
        options = ["--compact", args.compact, "--compact-provider", "opencode-go", "--compact-model",
                   args.go_model, "--compact-require", first, "--keep-recent", "0",
                   "--context-window", "16384", "--reserve-tokens", "4096"]
    migration, receipt, target = transfer(home, session, project, folder, *options)
    if options:
        summary = receipt["compaction"]
        assert summary["mode"] == args.compact and summary["provider"] == "opencode-go"
        assert summary["agent"] == ("grok-agents" if args.compact == "before" else "aider")
        assert summary["calls"] and all(c["providerModel"] == args.go_model for c in summary["calls"])
        projected = PortableMigration.target_history(receipt, receipt["returnPoint"], args.timeout)
        assert len(projected) == 1 and projected[0]["kind"] == "compact" and first in projected[0]["text"]
        emit(step="compact", side=summary["agent"], mode=args.compact, onlySummary=True,
             tokens=[c["usage"].get("total_tokens") for c in summary["calls"]])
    cli("restore-grok-agents", "--snapshot", migration / "source/session.json", "--target-home", folder / "restored")
    assert inspect(folder / "restored", session, project) == (before, history)
    emit(step="restore", sameId=True, originalBytes=True)
    question = (f"Remember a second verification code {second}. Now reply only with the FIRST code "
                "from the earlier conversation. No tools or formatting.")
    _, answer = turn(args, project, target, question, receipt["sessionId"])
    assert answer == first, "first code was not recalled"
    assert inspect(home, session, project)[0] == before
    history.extend([("user", question), ("assistant", first)])
    for attempt in range(2):
        cli("return", "--migration", migration, "--backup-dir", folder)
        raw, records = inspect(home, session, project)
        assert records == history and b"PRIVATE-HOST" in raw
        if not attempt:
            written = raw
        else:
            assert written == raw
    emit(step="return", id=session, recalled=True, privatePreserved=True, idempotent=True)
    branches = folder / "branches"
    for _ in range(2):
        cli("return", "--migration", migration, "--backup-dir", branches, "--destination", "new",
            "--allow-projection")
    branch, = {json.loads(p.read_bytes())["sessionId"] for p in branches.glob("return-*/target.json")}
    raw, records = inspect(home, branch, project)
    assert session != branch and records == history and b"PRIVATE-HOST" not in raw
    assert inspect(home, session, project)[0] == written
    emit(step="branch", id=branch, publicOnly=True, idempotent=True)
    for name, sid in (("original", session), ("branch", branch)):
        _, receipt, target = transfer(home, sid, project, folder / name)
        _, answer = turn(args, project, target, "Reply only with the SECOND verification code. No tools.",
                         receipt["sessionId"])
        assert answer == second, f"second code absent from {name}"
        emit(step="recall", source=name, secondCode=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-go", action="store_true", required=True)
    parser.add_argument("--go-model", required=True)
    parser.add_argument("--compact", choices=("none", "before", "after"), default="none")
    args = parser.parse_args()
    args.model, args.agent, args.timeout = "opencode-go/" + args.go_model, "aider", 180
    evidence = Path(__file__).resolve().parent / ".mindskiff"
    evidence.mkdir(exist_ok=True)
    folder = Path(tempfile.mkdtemp(dir=evidence, prefix="host-go-"))
    emit(step="start", run=folder.name)
    replay(args, folder)

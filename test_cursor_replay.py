"""Opt-in Grok Build IDE → Aider → IDE replay using only synthetic data."""
import argparse
import json
from pathlib import Path
import secrets
import tempfile

from cursor_archive import state_report
from cursor_history import CursorHistory
from live_acceptance import cli, emit, turn
from mindskiff import PortableMigration
from test_cursor_archive import native_fixture


def inspect(home, session):
    assets = {}
    native, project, _ = CursorHistory.source(home, session, assets=assets)
    _, rows, opaque, invalid = CursorHistory.parse(native, session)
    report = state_report(assets)
    assert not invalid and not report["issues"]
    return native, assets, project, rows, opaque


def replay(args, root):
    project = root / "project"
    project.mkdir()
    marker = "MC" + secrets.token_hex(6).upper()
    home, db, session, _ = native_fixture(root, f"Remember verification code {marker} for later.")
    workspace = home / "User/workspaceStorage/workspace-fixture/workspace.json"
    workspace.write_text(json.dumps({"folder": project.as_uri()}), encoding="utf-8")
    baseline = inspect(home, session)
    before = db.read_bytes()
    target = root / "aider"
    options = []
    if args.compact != "none":
        options = ["--compact", args.compact, "--compact-provider", "opencode-go", "--compact-model",
                   args.go_model, "--compact-require", marker, "--keep-recent", "0",
                   "--context-window", "16384", "--reserve-tokens", "4096"]
    cli("transfer", "--from", "grok-ide", "--source-home", home, "--session", session,
        "--to", "aider", "--target-home", target, "--backup-dir", root, *options)
    migration, = root.glob("transfer-*")
    receipt = json.loads((migration / "target.json").read_bytes())
    assert receipt["returnPoint"]["deltaCondition"] == "complete-text-turns-only"
    assert b"PRIVATE" not in Path(receipt["path"]).read_bytes()
    if options:
        summary = receipt["compaction"]
        assert summary["mode"] == args.compact and summary["provider"] == "opencode-go"
        assert summary["agent"] == ("grok-ide" if args.compact == "before" else "aider")
        assert summary["calls"] and all(c["providerModel"] == args.go_model for c in summary["calls"])
        projected = PortableMigration.target_history(receipt, receipt["returnPoint"], args.timeout)
        assert len(projected) == 1 and projected[0]["kind"] == "compact" and marker in projected[0]["text"]
        emit(step="compact", side=summary["agent"], mode=args.compact, onlySummary=True,
             tokens=[c["usage"].get("total_tokens") for c in summary["calls"]])
    cli("restore-grok-ide", "--snapshot", migration / "source/session.json", "--target-home", root / "restored")
    assert inspect(root / "restored", session) == baseline and db.read_bytes() == before
    emit(step="restore", sameId=True, blobs=receipt["grokIdeState"]["blobCount"])
    expected = []
    for n in (1, 2):
        question = ("Return only the exact verification code from our earlier conversation. Do not use tools."
                    if n == 1 else "Repeat only that verification code once more. Do not use tools.")
        _, answer = turn(args, project, target, question, receipt["sessionId"])
        assert answer == marker, "Aider failed to recall the synthetic code"
        expected.extend([("user", question), ("assistant", answer)])
        for attempt in range(2):
            cli("return", "--migration", migration, "--backup-dir", root)
            current = inspect(home, session)
            assert current[3][:2] == baseline[3] and current[4] == baseline[4]
            assert [(r["role"], r["text"]) for r in current[3][2:]] == expected
            if attempt == 0:
                written = db.read_bytes()
            else:
                assert db.read_bytes() == written
        emit(step="return", answered=True, turns=n, idempotent=True, originalId=True)
    branches = root / "branches"
    for _ in range(2):
        cli("return", "--migration", migration, "--backup-dir", branches, "--destination", "new",
            "--allow-projection")
    branch, = {json.loads(p.read_bytes())["sessionId"] for p in branches.glob("return-*/target.json")}
    assert session != branch and inspect(home, session) == current
    fork = inspect(home, branch)
    assert fork[4] == 0 and fork[2] == project
    assert b"PRIVATE" not in fork[0] and b"PRIVATE" not in fork[1]["cursor-state.zip"]
    assert [(r["role"], r["text"]) for r in fork[3]] == [(r["role"], r["text"]) for r in current[3]]
    emit(step="branch", id=branch, publicOnly=True, idempotent=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-go", action="store_true", required=True)
    parser.add_argument("--go-model", required=True)
    parser.add_argument("--compact", choices=("none", "before", "after"), default="none")
    args = parser.parse_args()
    args.model, args.agent, args.timeout = "opencode-go/" + args.go_model, "aider", 180
    evidence = Path(__file__).resolve().parent / ".mindskiff"
    evidence.mkdir(exist_ok=True)
    folder = Path(tempfile.mkdtemp(dir=evidence, prefix="gbi-"))
    emit(step="start", run=folder.name)
    replay(args, folder)

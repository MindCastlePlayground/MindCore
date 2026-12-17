"""Opt-in offline round trips from Grok Build IDE or Agents Window to installed targets."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import tempfile

from acceptance_cases import STORAGE_ALIAS
from local_agents import inventory
from opencode_session import OpenCodeSession
from test_cursor_archive import native_fixture
from test_cursor_replay import inspect
from test_roundtrip_matrix import DELTA, append_target
from test_transfer_matrix import (ROOT, STORAGE, TARGET_ALIASES, OPEN_CODE_MODEL, canonical,
                                  run_cli, safe_env, target_raw)
from test_zcode_store_fixture import init_zcode_home
from grok_agents_history import GrokAgentsHistory
from grok_agents_return import import_rows as import_agents_rows
from session_flow import SessionFlow


def exercise(root, alias, cli, endpoint="grok-ide"):
    case = root / alias
    project = case / "project"
    project.mkdir(parents=True)
    if endpoint == "grok-ide":
        home, db, session, _ = native_fixture(case)
        workspace = home / "User/workspaceStorage/workspace-fixture/workspace.json"
        workspace.write_text(json.dumps({"folder": project.as_uri()}), encoding="utf-8")
        before = inspect(home, session)
    else:
        home = case / "agents"
        home.mkdir()
        seed_rows = [SessionFlow.row("agent-user", "user", "Synthetic agent question."),
                     SessionFlow.row("agent-assistant", "assistant", "Synthetic agent answer.")]
        session, session_dir = import_agents_rows(home, project, seed_rows,
                                                  "synthetic-agent-session", "Synthetic Agents Window")
        db = session_dir / "session.sqlite"
        raw, _, _ = GrokAgentsHistory.source(home, session)
        before = (raw, project, GrokAgentsHistory.parse(raw, session)[1])

    def source_state():
        if endpoint == "grok-ide":
            return inspect(home, session)
        raw, found_project, _ = GrokAgentsHistory.source(home, session)
        return raw, found_project, GrokAgentsHistory.parse(raw, session)[1]
    target = case / "target"
    if alias == "zcode":
        init_zcode_home(target)
    if alias != "grok-app":
        target.mkdir(exist_ok=True)

    def command(label, *args):
        destination = case / label
        call = [sys.executable, "-B", str(ROOT / "mindskiff.py"), *map(str, args),
                "--backup-dir", str(destination)]
        result = run_cli(call, project, safe_env(case / "codex"), case / f"{label}.json")
        if result["returncode"]:
            raise ValueError(f"{alias} {label}: {result['stderr'][-350:]}")
        path, = destination.glob("*/target.json")
        return path.parent, json.loads(path.read_bytes())

    options = ["--model", OPEN_CODE_MODEL, "--opencode-cli", cli] if STORAGE[alias] == "opencode" else []
    migration, receipt = command("send", "transfer", "--from", endpoint, "--session", session,
                                 "--source-home", home, "--project", project, "--to", alias,
                                 "--target-home", target, *options)
    assert "returnPoint" in receipt and source_state() == before
    target_id = receipt.get("sessionId") or receipt["threadId"]
    original, _ = target_raw(alias, receipt, target, project, cli, 90)
    append_target(STORAGE_ALIAS[STORAGE[alias]], target, receipt, target_id, project,
                  original, case / "append", 90, cli, delta=DELTA[:2])
    args = ["return", "--migration", migration]
    command("original", *args)
    current = source_state()
    if endpoint == "grok-ide":
        assert current[3][:2] == before[3] and current[4] == before[4]
        assert canonical(current[3][2:]) == canonical(DELTA[:2])
    else:
        assert canonical(current[2][:2]) == canonical(before[2])
        assert canonical(current[2][2:]) == canonical(DELTA[:2])
    first = db.read_bytes()
    command("repeat", *args)
    assert db.read_bytes() == first
    branch_args = [*args, "--destination", "new", "--allow-projection"]
    _, branch = command("branch", *branch_args)
    _, repeat = command("branch-repeat", *branch_args)
    assert branch["sessionId"] == repeat["sessionId"] != session
    if endpoint == "grok-ide":
        assert canonical(inspect(home, branch["sessionId"])[3]) == canonical(current[3])
    else:
        raw, _, _ = GrokAgentsHistory.source(home, branch["sessionId"])
        assert canonical(GrokAgentsHistory.parse(raw, branch["sessionId"])[1]) == canonical(current[2])
    assert source_state() == current
    print(alias, "OK", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=TARGET_ALIASES, action="append")
    parser.add_argument("--endpoint", choices=("grok-agents", "grok-ide"), default="grok-ide")
    args = parser.parse_args()
    clients = inventory()
    targets = args.target or [a for a in TARGET_ALIASES if a in clients]
    cli = OpenCodeSession.executable(None, desktop=True) if any(STORAGE[a] == "opencode" for a in targets) else None
    base = ROOT / ".mindskiff"
    base.mkdir(exist_ok=True)
    root = Path(tempfile.mkdtemp(dir=base, prefix="gbi-matrix-"))
    print(root.name, len(targets), "targets", flush=True)
    failures = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = {alias: pool.submit(exercise, root, alias, cli, args.endpoint) for alias in dict.fromkeys(targets)}
        for alias, future in futures.items():
            try:
                future.result()
            except Exception as exc:
                failures.append(alias)
                print(alias, type(exc).__name__, str(exc)[:400], flush=True)
    print("failed", failures)
    raise SystemExit(bool(failures))

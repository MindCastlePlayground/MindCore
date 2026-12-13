"""Opt-in offline round trips from an intact IDE snapshot to installed targets."""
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


def exercise(root, alias, cli):
    case = root / alias
    project = case / "project"
    project.mkdir(parents=True)
    home, db, session, _ = native_fixture(case)
    workspace = home / "User/workspaceStorage/workspace-fixture/workspace.json"
    workspace.write_text(json.dumps({"folder": project.as_uri()}), encoding="utf-8")
    before = inspect(home, session)
    target = case / "target"
    if alias == "zcode":
        init_zcode_home(target)
    if alias != "grok-app":
        target.mkdir(exist_ok=True)

    def command(label, *args):
        destination = case / label
        call = [sys.executable, "-B", str(ROOT / "mindcore.py"), *map(str, args),
                "--backup-dir", str(destination)]
        result = run_cli(call, project, safe_env(case / "codex"), case / f"{label}.json")
        if result["returncode"]:
            raise ValueError(f"{alias} {label}: {result['stderr'][-350:]}")
        path, = destination.glob("*/target.json")
        return path.parent, json.loads(path.read_bytes())

    options = ["--model", OPEN_CODE_MODEL, "--opencode-cli", cli] if STORAGE[alias] == "opencode" else []
    migration, receipt = command("send", "transfer", "--from", "grok-ide", "--session", session,
                                 "--source-home", home, "--project", project, "--to", alias,
                                 "--target-home", target, *options)
    assert "returnPoint" in receipt and inspect(home, session) == before
    target_id = receipt.get("sessionId") or receipt["threadId"]
    original, _ = target_raw(alias, receipt, target, project, cli, 90)
    append_target(STORAGE_ALIAS[STORAGE[alias]], target, receipt, target_id, project,
                  original, case / "append", 90, cli, delta=DELTA[:2])
    args = ["return", "--migration", migration]
    command("original", *args)
    current = inspect(home, session)
    assert current[3][:2] == before[3] and current[4] == before[4]
    assert canonical(current[3][2:]) == canonical(DELTA[:2])
    first = db.read_bytes()
    command("repeat", *args)
    assert db.read_bytes() == first
    branch_args = [*args, "--destination", "new", "--allow-projection"]
    _, branch = command("branch", *branch_args)
    _, repeat = command("branch-repeat", *branch_args)
    assert branch["sessionId"] == repeat["sessionId"] != session
    assert canonical(inspect(home, branch["sessionId"])[3]) == canonical(current[3])
    assert inspect(home, session) == current
    print(alias, "OK", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=TARGET_ALIASES, action="append")
    args = parser.parse_args()
    clients = inventory()
    targets = args.target or [a for a in TARGET_ALIASES if a in clients]
    cli = OpenCodeSession.executable(None, desktop=True) if any(STORAGE[a] == "opencode" for a in targets) else None
    base = ROOT / ".mindcore"
    base.mkdir(exist_ok=True)
    root = Path(tempfile.mkdtemp(dir=base, prefix="gbi-matrix-"))
    print(root.name, len(targets), "targets", flush=True)
    failures = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = {alias: pool.submit(exercise, root, alias, cli) for alias in dict.fromkeys(targets)}
        for alias, future in futures.items():
            try:
                future.result()
            except Exception as exc:
                failures.append(alias)
                print(alias, type(exc).__name__, str(exc)[:400], flush=True)
    print("failed", failures)
    raise SystemExit(bool(failures))

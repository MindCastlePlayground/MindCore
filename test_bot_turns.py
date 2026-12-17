"""Check Grok Bot's opening and consecutive-assistant turns offline.

Run ``python test_bot_turns.py`` for all 20 destinations, or add
``--target ALIAS`` to check one destination.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from opencode_session import OpenCodeSession
from session_flow import SessionFlow
from test_transfer_matrix import TARGET_ALIASES, safe_env, target_raw
from test_zcode_store_fixture import init_zcode_home

TARGETS = (*TARGET_ALIASES, "trae-ide")
ROWS = [
    {"id": "welcome", "kind": "message", "role": "assistant", "text": "Welcome to the fixture."},
    {"id": "u1", "kind": "message", "role": "user", "text": "First synthetic question."},
    {"id": "a1", "kind": "message", "role": "assistant", "text": "First reply segment."},
    {"id": "a2", "kind": "message", "role": "assistant", "text": "Second reply segment."},
    {"id": "u2", "kind": "message", "role": "user", "text": "Second synthetic question."},
    {"id": "a3", "kind": "message", "role": "assistant", "text": "Final synthetic answer."},
]
EXPECTED = [(row["kind"], row["role"], row["text"]) for row in ROWS]
TRAE_REFUSAL = "TRAE export messages must be ordered user then assistant"


def write_bot_cache(home: Path, rows=ROWS) -> str:
    home.mkdir()
    sid = "synthetic-sidebar-id"
    entries = []
    for seq, row in enumerate(rows, 1):
        if row["role"] == "user":
            entry = {"id": row["id"], "seq": seq, "timestampMs": seq,
                     "kind": "message", "role": "user", "content": row["text"]}
        else:
            entry = {"id": row["id"], "seq": seq, "timestampMs": seq,
                     "kind": "send-message", "message": {"type": "text", "content": row["text"]}}
        entries.append(entry)
    (home / "messages.blob").write_text(json.dumps({"schemaVersion": 1, "value": {"entries": entries}}),
                                         encoding="utf-8")
    index = {"schemaVersion": 4, "value": {"rows": [{"id": sid, "newestEntryId": rows[-1]["id"],
                                                     "lastActivityAt": len(rows), "isGroup": False}]}}
    (home / "index.blob").write_text(json.dumps(index), encoding="utf-8")
    return sid


def run_cli(command: list[str], project: Path, codex_home: Path) -> subprocess.CompletedProcess:
    return subprocess.run(command, cwd=project, env=safe_env(codex_home), stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)


def run_target(target: str, root: Path, opencode_cli: Path | None) -> dict:
    root.mkdir(parents=True)
    project = root / "project"
    project.mkdir()
    source_home = root / "bot-cache"
    sid = write_bot_cache(source_home)
    target_home = root / "target-home"
    target_home.mkdir()
    if target == "zcode":
        init_zcode_home(target_home)
    codex_home = root / "codex-home"
    codex_home.mkdir()
    backup = root / "operations"

    command = [sys.executable, str(Path(__file__).with_name("mindskiff.py")), "transfer",
               "--from", "grok-bot", "--session", sid, "--source-home", str(source_home),
               "--project", str(project), "--to", target, "--codex-home", str(codex_home),
               "--backup-dir", str(backup), "--title", "Synthetic Grok Bot turns"]
    if target != "trae-ide":
        command.extend(["--target-home", str(target_home)])
    if target in {"opencode", "opencode-desktop"}:
        if opencode_cli is None:
            raise RuntimeError("OpenCode executable was not resolved")
        command.extend(["--model", "local/fixture", "--opencode-cli", str(opencode_cli)])
    if target == "trae-ide":
        command.append("--manual-chat-file")

    result = run_cli(command, project, codex_home)
    diagnostic = result.stderr + result.stdout
    if result.returncode:
        if target == "trae-ide" and TRAE_REFUSAL in diagnostic:
            return {"target": target, "status": "expected-rejection"}
        category = "migration-verification-failed" if "核对未通过" in diagnostic else "migration-command-failed"
        return {"target": target, "status": "failure", "category": category}

    receipts = list(backup.glob("transfer-*/target.json"))
    if len(receipts) != 1:
        return {"target": target, "status": "failure", "category": "receipt-count", "count": len(receipts)}
    receipt = json.loads(receipts[0].read_text(encoding="utf-8"))
    raw, hint = target_raw(target, receipt, target_home, project, opencode_cli, 60)
    fmt = SessionFlow.FORMATS[target]
    observed_id, rows, opaque, invalid = SessionFlow.parse(fmt, raw, hint)
    rows = SessionFlow.portable_rows(fmt, rows)
    actual = [(row.get("kind"), row.get("role"), row.get("text")) for row in rows]
    if actual != EXPECTED or opaque or invalid:
        return {"target": target, "status": "failure", "category": "native-history-mismatch",
                "roles": [role for _, role, _ in actual]}
    return {"target": target, "status": "supported", "records": len(rows), "native_session": observed_id}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=TARGETS, help="Run only the named destination")
    args = parser.parse_args()
    selected = [args.target] if args.target else list(TARGETS)
    results = []
    with tempfile.TemporaryDirectory(prefix="mindskiff-bot-turns-") as temp:
        for target in selected:
            try:
                opencode_cli = None
                if target in {"opencode", "opencode-desktop"}:
                    opencode_cli = Path(OpenCodeSession.executable(
                        None, desktop=(target == "opencode-desktop"))).resolve(strict=True)
                result = run_target(target, Path(temp) / target, opencode_cli)
            except Exception as exc:
                # Keep output useful without leaking native paths or raw CLI stderr.
                result = {"target": target, "status": "failure", "category": type(exc).__name__}
            results.append(result)
            print(json.dumps(result, ensure_ascii=False), flush=True)

    counts = {key: sum(item["status"] == key for item in results)
              for key in ("supported", "expected-rejection", "failure")}
    print("summary=" + json.dumps(counts, ensure_ascii=False), flush=True)
    return int(counts["failure"] > 0)


if __name__ == "__main__":
    raise SystemExit(main())

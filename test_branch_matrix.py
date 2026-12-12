"""Run the isolated new-ID branch acceptance matrix without model calls.

Run with: python -B test_branch_matrix.py
All synthetic stores, CLI receipts, logs, and summaries are written under
.mindcore/branch-matrix. No user session or credential is read by the harness.
"""

from __future__ import annotations

import json
import argparse
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

from acceptance_cases import STORAGE_ALIAS
from claude_session import ClaudeSession
from dsh_session import DshSession
from mindcore import Codex, PortableMigration
from opencode_session import OpenCodeSession
from session_flow import SessionFlow
from test_roundtrip_matrix import original, read_rows
from test_transfer_matrix import (
    ARTIFACT_ROOT, OPEN_CODE_MODEL, ROOT, STORAGE, canonical, fixture_rows, run_cli,
    safe_env, seed_sources, source_options, target_raw,
)
from test_zcode_store_fixture import init_zcode_home


BRANCH_ROOT = ROOT / ".mindcore" / "branch-matrix"
DELTA = [
    {"id": "branch-user", "kind": "message", "role": "user",
     "text": "合成分支增量：新档案编号 M-482。"},
    {"id": "branch-assistant", "kind": "message", "role": "assistant",
     "text": "已记录 M-482。"},
    {"id": "branch-compact", "kind": "compact", "role": None,
     "text": "合成摘要：后续使用 M-482。"},
]
TARGET = "dsh"


def one_receipt(directory: Path, pattern: str) -> tuple[Path, dict]:
    paths = list(directory.glob(pattern))
    if len(paths) != 1:
        raise RuntimeError(f"expected one receipt matching {pattern}, got {len(paths)}")
    path = paths[0]
    return path, json.loads(path.read_bytes())


def source_bytes(alias, home, session, project, cli, timeout):
    if alias == "zcode":
        from zcode_history import ZCodeHistory
        raw, _, _ = ZCodeHistory.source(home, session)
        return raw, None
    if alias == "workbuddy":
        from workbuddy_history import WorkBuddyHistory
        raw, _, _ = WorkBuddyHistory.source(home, session)
        return raw, None
    if alias == "codex":
        path, _, _ = PortableMigration.codex_source(home, session, timeout)
        return path.read_bytes(), None
    if alias == "opencode":
        return OpenCodeSession.export_session(home, project, session, cli).encode("utf-8"), None
    if alias in {"claude-code", "claude-desktop"}:
        path, _, _ = ClaudeSession.source(home, session)
        return path.read_bytes(), None
    adapter = PortableMigration.FILE_ADAPTERS[SessionFlow.FORMATS[alias]]
    path, _, _ = adapter.source(home, session)
    if isinstance(path, bytes):
        return path, session
    return SessionFlow.read(path, alias)


def append_dsh_delta(target_home, receipt, before, case_root):
    target_id = receipt.get("sessionId") or receipt.get("threadId")
    path = Path(receipt["path"])
    backup = case_root / "append-backup"
    backup.mkdir(parents=True, exist_ok=True)
    DshSession.return_rows(path, before[0], target_id, DELTA, backup)
    after = SessionFlow.read(path, TARGET)
    if read_rows(TARGET, *after, target_id) != canonical(fixture_rows() + DELTA):
        raise RuntimeError("DSH target append does not match synthetic delta")
    return target_id, after


def execute_case(alias, run_root, homes, ids, source_archives, project, cli, rows, timeout=60):
    case_root = run_root / alias
    case_root.mkdir(parents=True)
    home = homes[STORAGE[alias]]
    session = ids[alias]
    before = source_bytes(alias, home, session, project, cli, timeout)
    if read_rows(alias, *before, session) != canonical(rows):
        raise RuntimeError("seeded source did not parse to canonical fixture")
    # Codex stores canonical rollout paths in its app-server index; the source
    # and branch therefore intentionally share the same isolated home.
    branch_home = home if alias == "codex" else case_root / "branch-home"
    if alias == "zcode":
        init_zcode_home(branch_home)
    target_home = case_root / "dsh-home"
    command = [sys.executable, str(ROOT / "mindcore.py"), "transfer",
               *source_options(alias, home, session, project, cli), "--to", TARGET,
               "--target-home", str(target_home), "--codex-home", str(case_root / "codex-home"),
               "--backup-dir", str(case_root / "transfer-ops"), "--timeout", str(timeout)]
    if alias == "opencode":
        command.extend(["--opencode-cli", str(cli)])
    log = case_root / "transfer.json"
    result = run_cli(command, project, safe_env(case_root / "fallback"), log, timeout=300)
    if result["returncode"]:
        raise RuntimeError(f"transfer to DSH failed; inspect {log}")
    transfer_path, transfer_receipt = one_receipt(case_root / "transfer-ops", "transfer-*/target.json")
    dsh_before = target_raw(TARGET, transfer_receipt, target_home, project, cli, timeout)
    target_id, dsh_after = append_dsh_delta(target_home, transfer_receipt, dsh_before, case_root)

    def return_once(label):
        op_root = case_root / label
        command = [sys.executable, str(ROOT / "mindcore.py"), "return", "--destination", "new",
                   "--migration", str(transfer_path.parent), "--branch-home", str(branch_home),
                   "--project", str(project), "--allow-projection", "--backup-dir", str(op_root / "ops"),
                   "--timeout", str(timeout)]
        if alias == "opencode":
            command.extend(["--branch-model", OPEN_CODE_MODEL, "--opencode-cli", str(cli)])
        log_path = op_root / "return.json"
        op_root.mkdir(parents=True)
        output = run_cli(command, project, safe_env(op_root / "fallback"), log_path, timeout=300)
        if output["returncode"]:
            raise RuntimeError(f"new branch return failed; inspect {log_path}")
        receipt_path, receipt = one_receipt(op_root / "ops", "*/target.json")
        return receipt_path, receipt, log_path

    branch_path, branch_receipt, branch_log = return_once("branch-first")
    branch_id = branch_receipt.get("sessionId") or branch_receipt.get("threadId")
    if not branch_id or branch_id == session:
        raise RuntimeError("branch receipt did not contain a distinct native ID")
    if branch_receipt.get("destination") != "new":
        raise RuntimeError("branch receipt does not identify destination=new")
    if alias not in {"claude-code", "codex"} and "portable-row projection" not in branch_receipt.get("retention", ""):
        raise RuntimeError("projected branch did not disclose its retention level")
    if alias == "codex":
        branch_raw = original("codex", branch_home, branch_id, project, cli, timeout)
    elif alias == "opencode":
        branch_raw = original("opencode", branch_home, branch_id, project, cli, timeout)
    else:
        branch_raw = source_bytes(alias, branch_home, branch_id, project, cli, timeout)
    if alias == "opencode":
        exported = json.loads(branch_raw[0])
        models = [message.get("model") for message in exported.get("messages", [])
                  if message.get("type") == "assistant" and isinstance(message.get("model"), dict)]
        if not models or any(model.get("providerID") != "local" or model.get("id") != "fixture"
                             for model in models):
            raise RuntimeError("OpenCode branch history does not retain the explicitly selected model")
    if alias != "codex" and read_rows(alias, *branch_raw, branch_id) != canonical(rows + DELTA):
        raise RuntimeError("new branch lacks the complete source history plus delta")

    # Replay the identical command in its own operation directory and verify
    # deterministic ID/content idempotency.
    repeat_path, repeated, repeat_log = return_once("branch-repeat")
    repeat_id = repeated.get("sessionId") or repeated.get("threadId")
    def normalized_path(value):
        if not value:
            return value
        value = str(value).removeprefix("\\\\?\\")
        return os.path.normcase(os.path.normpath(value))

    same_path = normalized_path(repeated.get("path")) == normalized_path(branch_receipt.get("path"))
    if repeat_id != branch_id or not same_path:
        raise RuntimeError("repeat branch changed native ID or stored path")
    if alias == "codex":
        repeated_raw = original("codex", branch_home, repeat_id, project, cli, timeout)
    elif alias == "opencode":
        repeated_raw = original("opencode", branch_home, repeat_id, project, cli, timeout)
    else:
        repeated_raw = source_bytes(alias, branch_home, repeat_id, project, cli, timeout)
    if repeated_raw != branch_raw:
        raise RuntimeError("repeat branch changed native history bytes")

    # Verify the branch can be read again through MindCore's public source
    # path. This matters especially for Codex, whose local rollout file can
    # contain only a parent pointer while inherited turns are served by the
    # app-server history API.
    export_root = case_root / "branch-export"
    export_home = export_root / "dsh-home"
    export_cmd = [sys.executable, str(ROOT / "mindcore.py"), "transfer",
                  *source_options(alias, branch_home, branch_id, project, cli), "--to", TARGET,
                  "--target-home", str(export_home), "--codex-home", str(export_root / "codex-home"),
                  "--backup-dir", str(export_root / "ops"), "--timeout", str(timeout)]
    if alias == "opencode":
        export_cmd.extend(["--opencode-cli", str(cli)])
    export_log = export_root / "transfer.json"
    export_root.mkdir(parents=True)
    exported_transfer = run_cli(export_cmd, project, safe_env(export_root / "fallback"), export_log,
                                timeout=300)
    if exported_transfer["returncode"]:
        raise RuntimeError(f"branch could not be re-exported; inspect {export_log}")
    _, exported_receipt = one_receipt(export_root / "ops", "transfer-*/target.json")
    exported_raw = target_raw(TARGET, exported_receipt, export_home, project, cli, timeout)
    exported_id = exported_receipt.get("sessionId") or exported_receipt.get("threadId")
    if read_rows(TARGET, *exported_raw, exported_id) != canonical(rows + DELTA):
        raise RuntimeError("re-exported branch does not contain the full source history and delta")
    if source_bytes(alias, home, session, project, cli, timeout) != before:
        raise RuntimeError("branch operation modified the original session")
    return {
        "status": "PASS", "source": alias, "target": TARGET,
        "sourceSessionId": session, "dshSessionId": target_id, "branchSessionId": branch_id,
        "retention": branch_receipt.get("retention"), "recordCount": len(rows + DELTA),
        "sourceUnchanged": True, "repeatIdempotent": True,
        "branchReexported": True, "reexportRecordCount": len(rows + DELTA),
        "transferReceipt": str(transfer_path), "branchReceipt": str(branch_path),
        "branchLog": str(branch_log), "repeatReceipt": str(repeat_path), "repeatLog": str(repeat_log),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=tuple(STORAGE_ALIAS.values()), action="append",
                        help="select a source direction for targeted rechecks (repeatable)")
    args = parser.parse_args()
    cli = Path(OpenCodeSession.executable(None, desktop=True)).resolve(strict=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    run_root = BRANCH_ROOT / f"run-{stamp}"
    project = BRANCH_ROOT / "p"
    project.mkdir(parents=True, exist_ok=True)
    rows = fixture_rows()
    homes, ids, source_archives = seed_sources(run_root, project, rows, cli)
    sources = tuple(dict.fromkeys(args.source or STORAGE_ALIAS.values()))
    report = {"schema": "mindcore.branch-matrix.v1", "runId": run_root.name,
              "startedAt": datetime.now(timezone.utc).isoformat(), "target": TARGET,
              "sources": sources, "modelCalls": 0, "results": []}
    (run_root / "matrix.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                          encoding="utf-8")
    for alias in sources:
        try:
            item = execute_case(alias, run_root, homes, ids, source_archives, project, cli, rows)
        except Exception as exc:
            item = {"status": "FAIL", "source": alias, "target": TARGET,
                    "error": f"{type(exc).__name__}: {exc}"}
        report["results"].append(item)
        (run_root / "matrix.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                              encoding="utf-8")
        print(f"{item['status']} {alias} -> {TARGET}", flush=True)
    report["finishedAt"] = datetime.now(timezone.utc).isoformat()
    report["passCount"] = sum(item["status"] == "PASS" for item in report["results"])
    report["failCount"] = len(report["results"]) - report["passCount"]
    (run_root / "matrix.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                          encoding="utf-8")
    print(json.dumps({"run": str(run_root), "passCount": report["passCount"],
                      "failCount": report["failCount"]}, ensure_ascii=False), flush=True)
    return int(report["failCount"] != 0)


if __name__ == "__main__":
    raise SystemExit(main())

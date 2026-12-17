"""Run the isolated new-ID branch acceptance matrix without model calls.

Run with: python -B test_branch_matrix.py --all --workers 5
All synthetic stores, CLI receipts, logs, and summaries are written under
.mindskiff/branch-matrix. No user session or credential is read by the harness.
"""

from __future__ import annotations

import json
import argparse
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

from opencode_session import OpenCodeSession
from test_roundtrip_matrix import (CANONICAL, DELTA, append_target, original, read_rows,
                                   verify_grok_app_pair)
from test_transfer_matrix import (
    OPEN_CODE_MODEL, ROOT, STORAGE, canonical, fixture_rows, matrix_run, run_cli,
    safe_env, seed_sources, source_options, target_raw, write_json,
)
from test_zcode_store_fixture import init_zcode_home


BRANCH_ROOT = ROOT / ".mindskiff" / "branch-matrix"
EXPORT_TARGET = "dsh"


def one_receipt(directory: Path, pattern: str) -> tuple[Path, dict]:
    paths = list(directory.glob(pattern))
    if len(paths) != 1:
        raise RuntimeError(f"expected one receipt matching {pattern}, got {len(paths)}")
    path = paths[0]
    return path, json.loads(path.read_bytes())


def execute_case(alias, target, run_root, homes, ids, project, cli, rows, timeout=120):
    case_root = run_root / f"{alias}__{target}"
    # One marker per direction prevents a valid branch in the same home from
    # satisfying another direction's content check.
    delta = [dict(row, text=f"{alias}/{target} {row['text']}" if row["text"] else "") for row in DELTA]
    expected = canonical(rows + delta)
    case_root.mkdir(parents=True)
    home = homes[STORAGE[alias]]
    session = ids[alias]
    before = original(alias, home, session, project, cli, timeout)
    if read_rows(alias, *before, session) != canonical(rows):
        raise RuntimeError("seeded source did not parse to canonical fixture")
    # Codex stores canonical rollout paths in its app-server index; the source
    # and branch therefore intentionally share the same isolated home.
    branch_home = home if alias == "codex" else case_root / "branch-home"
    if alias == "zcode":
        init_zcode_home(branch_home)
    target_home = case_root / "target"
    if target == "zcode":
        init_zcode_home(target_home)
    command = [sys.executable, str(ROOT / "mindskiff.py"), "transfer",
               *source_options(alias, home, session, project, cli), "--to", target,
               "--target-home", str(target_home), "--codex-home", str(case_root / "codex-home"),
               "--backup-dir", str(case_root / "transfer-ops"), "--timeout", str(timeout)]
    if target == "opencode":
        command.extend(["--model", OPEN_CODE_MODEL, "--opencode-cli", str(cli)])
    log = case_root / "transfer.json"
    result = run_cli(command, project, safe_env(case_root / "fallback"), log, timeout=300)
    if result["returncode"]:
        raise RuntimeError(f"transfer to {target} failed; inspect {log}")
    transfer_path, transfer_receipt = one_receipt(case_root / "transfer-ops", "transfer-*/target.json")
    target_id = transfer_receipt.get("sessionId") or transfer_receipt.get("threadId")

    def read_target():
        return target_raw(target, transfer_receipt, target_home, project, cli, timeout)

    target_before = read_target()
    if read_rows(target, *target_before, target_id) != canonical(rows):
        raise RuntimeError("intermediate history does not match source")
    method = append_target(target, target_home, transfer_receipt, target_id, project, target_before[0],
                           case_root / "append-backup", timeout, cli, delta=delta)
    target_after = read_target()
    if read_rows(target, *target_after, target_id) != expected:
        raise RuntimeError("intermediate history does not match synthetic delta")
    if target == "grok-app":
        verify_grok_app_pair(target_home, target_id, rows + delta)

    def return_once(label):
        op_root = case_root / label
        command = [sys.executable, str(ROOT / "mindskiff.py"), "return", "--destination", "new",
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
    branch_raw = original(alias, branch_home, branch_id, project, cli, timeout)
    if alias == "opencode":
        exported = json.loads(branch_raw[0])
        models = [message.get("model") for message in exported.get("messages", [])
                  if message.get("type") == "assistant" and isinstance(message.get("model"), dict)]
        if not models or any(model.get("providerID") != "local" or model.get("id") != "fixture"
                             for model in models):
            raise RuntimeError("OpenCode branch history does not retain the explicitly selected model")
    if alias != "codex" and read_rows(alias, *branch_raw, branch_id) != expected:
        raise RuntimeError("new branch lacks the complete source history plus delta")
    if alias == "grok-app":
        verify_grok_app_pair(branch_home, branch_id, rows + delta)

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
    repeated_raw = original(alias, branch_home, repeat_id, project, cli, timeout)
    if repeated_raw != branch_raw:
        raise RuntimeError("repeat branch changed native history bytes")

    # Verify the branch can be read again through MindSkiff's public source
    # path. This matters especially for Codex, whose local rollout file can
    # contain only a parent pointer while inherited turns are served by the
    # app-server history API.
    export_root = case_root / "branch-export"
    export_home = export_root / "dsh-home"
    export_cmd = [sys.executable, str(ROOT / "mindskiff.py"), "transfer",
                  *source_options(alias, branch_home, branch_id, project, cli), "--to", EXPORT_TARGET,
                  "--target-home", str(export_home), "--codex-home", str(export_root / "codex-home"),
                  "--backup-dir", str(export_root / "ops"), "--timeout", str(timeout)]
    export_log = export_root / "transfer.json"
    export_root.mkdir(parents=True)
    exported_transfer = run_cli(export_cmd, project, safe_env(export_root / "fallback"), export_log,
                                timeout=300)
    if exported_transfer["returncode"]:
        raise RuntimeError(f"branch could not be re-exported; inspect {export_log}")
    _, exported_receipt = one_receipt(export_root / "ops", "transfer-*/target.json")
    exported_raw = target_raw(EXPORT_TARGET, exported_receipt, export_home, project, cli, timeout)
    exported_id = exported_receipt.get("sessionId") or exported_receipt.get("threadId")
    if read_rows(EXPORT_TARGET, *exported_raw, exported_id) != expected:
        raise RuntimeError("re-exported branch does not contain the full source history and delta")
    if original(alias, home, session, project, cli, timeout) != before:
        raise RuntimeError("branch operation modified the original session")
    if read_target() != target_after:
        raise RuntimeError("branch operation modified the intermediate history")
    return {
        "status": "PASS", "source": alias, "target": target, "targetDeltaMethod": method,
        "targetUnchanged": True,
        "sourceSessionId": session, "targetSessionId": target_id, "branchSessionId": branch_id,
        "retention": branch_receipt.get("retention"), "recordCount": len(expected),
        "sourceUnchanged": True, "repeatIdempotent": True,
        "branchReexported": True, "reexportRecordCount": len(expected),
        "transferReceipt": str(transfer_path), "branchReceipt": str(branch_path),
        "branchLog": str(branch_log), "repeatReceipt": str(repeat_path), "repeatLog": str(repeat_log),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=CANONICAL, action="append",
                        help="select a source direction for targeted rechecks (repeatable)")
    targets = parser.add_mutually_exclusive_group()
    targets.add_argument("--target", choices=CANONICAL, action="append")
    targets.add_argument("--all", action="store_true", help="include every intermediate storage")
    parser.add_argument("--workers", type=int, default=1)
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be positive")
    cli = Path(OpenCodeSession.executable(None, desktop=True)).resolve(strict=True)
    run_root = matrix_run(BRANCH_ROOT)
    project = BRANCH_ROOT / "p"
    project.mkdir(parents=True, exist_ok=True)
    rows = fixture_rows()
    homes, ids, _ = seed_sources(run_root, project, rows, cli)
    sources = tuple(dict.fromkeys(args.source or CANONICAL))
    targets = CANONICAL if args.all else tuple(dict.fromkeys(args.target or [EXPORT_TARGET]))
    report = {"schema": "mindcore.branch-matrix.v2", "runId": run_root.name,
              "startedAt": datetime.now(timezone.utc).isoformat(), "targets": targets,
              "sources": sources, "modelCalls": 0, "results": []}
    write_json(run_root / "matrix.json", report)

    def exercise_source(alias):
        # Only one worker uses a given origin at a time. In particular, Codex
        # forks use their parent's app-server index for native lineage.
        results = []
        for target in targets:
            try:
                item = execute_case(alias, target, run_root, homes, ids, project, cli, rows)
            except Exception as exc:
                item = {"status": "FAIL", "source": alias, "target": target,
                        "error": f"{type(exc).__name__}: {exc}"}
            results.append(item)
            print(f"{item['status']} {alias} -> {target}", flush=True)
        return results

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(exercise_source, alias) for alias in sources]
        for future in as_completed(futures):
            report["results"].extend(future.result())
            write_json(run_root / "matrix.json", report)
    report["finishedAt"] = datetime.now(timezone.utc).isoformat()
    report["passCount"] = sum(item["status"] == "PASS" for item in report["results"])
    report["failCount"] = len(report["results"]) - report["passCount"]
    write_json(run_root / "matrix.json", report)
    print(json.dumps({"run": str(run_root), "passCount": report["passCount"],
                      "failCount": report["failCount"]}, ensure_ascii=False), flush=True)
    return int(report["failCount"] != 0)


if __name__ == "__main__":
    raise SystemExit(main())

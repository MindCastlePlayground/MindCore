"""Offline inbound matrix for Grok Build profiles or manual TRAE Chat files.

Run with: python -B test_cursor_inbound.py --run [--endpoint grok-agents]
No model turns are requested; all source and target profiles are synthetic.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from io import BytesIO
import json
from zipfile import ZipFile
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile

from cursor_history import CursorHistory
from cursor_return import _append
from gemini_takeout import GeminiTakeout
from grok_agents_history import GrokAgentsHistory
from grok_agents_return import append_rows as append_agents_rows, import_rows as import_agents_rows
from opencode_session import OpenCodeSession
from session_flow import SessionFlow
from test_cursor_archive import native_fixture
from test_cursor_replay import inspect as _ide_inspect
from test_gemini_takeout import build_takeout_export
from test_roundtrip_matrix import original as read_original, read_rows, verify_opencode_queue
from test_trae_history import build_trae_export
from test_transfer_matrix import (
    ROOT, OPEN_CODE_MODEL, SOURCE_ALIASES, canonical, run_cli, safe_env, seed_codex, seed_sources,
    source_key, source_options, target_raw, verify_source_archive,
)
from trae_history import TraeHistory


# Exclude Gemini CLI from the local acceptance set.
COMMON = tuple(alias for alias in SOURCE_ALIASES if alias != "gemini-cli")
READONLY = ("trae-ide", "gemini-app")
RETURNABLE = frozenset((*COMMON, "grok-ide", "grok-agents"))
EXPECTED_CASES = 22


def _command(command, cwd, codex_home, log):
    result = run_cli(command, cwd, safe_env(codex_home), log, timeout=600)
    if result["returncode"]:
        raise RuntimeError(f"{Path(log).name}: exit {result['returncode']}; "
                           f"{result.get('stderr', '')[-500:]}")
    return result


def _source_archive(path, alias, session):
    raw = verify_source_archive(path, alias, session)
    if alias != "grok":
        return raw
    with ZipFile(BytesIO(raw)) as bundle:
        return {name: bundle.read(name) for name in bundle.namelist()}


def _return_alias(alias):
    return {"claude-desktop": "claude-code", "codex-desktop": "codex",
            "opencode-desktop": "opencode", "dsh-desktop": "dsh",
            "kimi-desktop": "kimi-code"}.get(alias, alias)


def _read_return_history(alias, origin, opencode_cli):
    if alias == "grok-ide":
        raw, _, _ = CursorHistory.source(origin["home"], origin["session"])
        _, rows, opaque, invalid = CursorHistory.parse(raw, origin["session"])
        if invalid:
            raise RuntimeError("returned Grok IDE source has invalid records")
        return raw, canonical(rows), opaque
    if alias == "grok-agents":
        raw, _, _ = GrokAgentsHistory.source(origin["home"], origin["session"])
        _, rows, opaque, invalid = GrokAgentsHistory.parse(raw, origin["session"])
        if invalid:
            raise RuntimeError("returned Grok Agents source has invalid records")
        return raw, canonical(rows), opaque
    provider = _return_alias(alias)
    raw, hint = read_original(provider, origin["home"], origin["session"],
                              origin["project"], opencode_cli, 60)
    return raw, read_rows(provider, raw, hint, origin["session"]), None


def _readonly_origins(root):
    origins = {}
    trae_project = root / "trae-project"
    trae_project.mkdir(parents=True)
    trae_path = trae_project / "sample.chat.json"
    trae = json.loads(build_trae_export(question="Synthetic user prompt"))
    trae["requests"] = trae["requests"][:1]
    trae_path.write_text(json.dumps(trae, ensure_ascii=False), encoding="utf-8")
    trae_raw = trae_path.read_bytes()
    trae_id, trae_rows, _, _ = TraeHistory.parse(trae_raw)
    origins["trae-ide"] = {
        "home": root, "session": trae_id, "project": trae_project,
        "address": ["--source-file", str(trae_path)], "raw": trae_raw,
        "rows": SessionFlow.portable_rows("trae-export", trae_rows),
    }

    takeout_path = root / "MyActivity.json"
    takeout_items = json.loads(build_takeout_export(question="Synthetic prompt"))
    takeout_path.write_text(json.dumps(takeout_items[:1], ensure_ascii=False), encoding="utf-8")
    selected = GeminiTakeout.select(takeout_path.read_bytes(), "mc123")
    takeout_id, takeout_rows, _, _ = GeminiTakeout.parse(selected)
    origins["gemini-app"] = {
        "home": root, "session": takeout_id, "project": root / "trae-project",
        "address": ["--source-file", str(takeout_path), "--takeout-chat", "mc123"],
        "raw": selected, "rows": SessionFlow.portable_rows("gemini-takeout", takeout_rows),
    }
    return origins


def _prepare_origins(root, project, opencode_cli):
    rows = [SessionFlow.row("inbound-u", "user", "Synthetic inbound question."),
            SessionFlow.row("inbound-a", "assistant", "Synthetic inbound answer.")]
    seed_root = root / "source-seed"
    seed_root.mkdir()
    homes, ids, archives = seed_sources(seed_root, project, rows, opencode_cli)
    origins = {}
    for alias in COMMON:
        source_home = homes[source_key(alias)]
        isolated_home = root / "sources" / alias
        isolated_home.parent.mkdir(exist_ok=True)
        session = ids[alias]
        # The Codex index stores absolute rollout paths. Copying that index
        # would let both aliases append to the seed thread during parallel runs.
        if alias == "codex":
            isolated_home = source_home
        elif alias == "codex-desktop":
            isolated_home, session = seed_codex(isolated_home, project, homes["claude"], ids["claude-code"])
        else:
            shutil.copytree(source_home, isolated_home)
        address = source_options(alias, isolated_home, session, project, opencode_cli)
        origins[alias] = {
            "home": isolated_home, "session": session, "project": project,
            "address": address[2:], "raw": archives[alias],
            "rows": rows,
        }
        if alias != "grok":
            origins[alias]["raw"] = _read_return_history(alias, origins[alias], opencode_cli)[0]

    ide_home, _, ide_session, _ = native_fixture(root / "sources" / "grok-ide")
    ide_project = root / "ide-project"
    ide_project.mkdir()
    workspace = ide_home / "User" / "workspaceStorage" / "workspace-fixture" / "workspace.json"
    workspace.write_text(json.dumps({"folder": ide_project.as_uri()}), encoding="utf-8")
    ide_raw, ide_project_found, _ = CursorHistory.source(ide_home, ide_session)
    _, ide_records, _, _ = CursorHistory.parse(ide_raw, ide_session)
    origins["grok-ide"] = {
        "home": ide_home, "session": ide_session, "project": ide_project_found,
        "address": ["--session", ide_session, "--source-home", str(ide_home)],
        "raw": ide_raw, "rows": SessionFlow.portable_rows("cursor", ide_records),
    }
    agent_home = root / "sources" / "grok-agents"
    agent_home.mkdir(parents=True)
    agent_project = root / "agent-project"
    agent_project.mkdir()
    agent_seed_rows = [SessionFlow.row("agent-user", "user", "Synthetic agent question."),
                       SessionFlow.row("agent-assistant", "assistant", "Synthetic agent answer.")]
    agent_session, _ = import_agents_rows(agent_home, agent_project, agent_seed_rows,
                                          "synthetic-agent-session", "Synthetic Agents Window")
    agent_raw, agent_project, _ = GrokAgentsHistory.source(agent_home, agent_session)
    _, agent_rows, _, agent_invalid = GrokAgentsHistory.parse(agent_raw, agent_session)
    if agent_invalid:
        raise RuntimeError("synthetic Grok Agents origin has invalid rows")
    origins["grok-agents"] = {
        "home": agent_home, "session": agent_session, "project": agent_project,
        "address": ["--session", agent_session, "--source-home", str(agent_home)],
        "raw": agent_raw, "rows": SessionFlow.portable_rows("grok-agents", agent_rows),
    }
    origins.update(_readonly_origins(root / "readonly"))
    if len(origins) != EXPECTED_CASES:
        raise RuntimeError(f"expected {EXPECTED_CASES} source aliases, found {len(origins)}")
    return origins


def _check_branch(case, alias, origin, cli, migration, additional, return_options=()):
    home, project = origin["home"], origin["project"]
    options = ["--branch-model", OPEN_CODE_MODEL, "--opencode-cli", cli] if _return_alias(alias) == "opencode" else []
    branch = None
    for label in ("branch", "branch-repeat"):
        dest = case / label
        command = [sys.executable, "-B", ROOT / "mindskiff.py", "return", "--destination", "new",
                   "--migration", migration, "--allow-projection", "--branch-home", home,
                   "--backup-dir", dest, *options, *return_options]
        _command(command, project, case / "codex-home", case / f"{label}.json")
        receipt, = dest.glob("*/target.json")
        result = json.loads(receipt.read_bytes())
        session = result.get("sessionId") or result.get("threadId")
        if not session or session == origin["session"] or (branch and session != branch):
            raise RuntimeError("branch ID missing, unchanged, or unstable")
        branch = session
    # Re-export through the public path to resolve inherited Codex history.
    export = case / "branch-export"
    command = [sys.executable, "-B", ROOT / "mindskiff.py", "transfer",
               *source_options(alias, home, branch, project, cli), "--to", "dsh",
               "--target-home", export / "dsh", "--backup-dir", export]
    _command(command, project, case / "codex-home", case / "branch-export.json")
    path, = export.glob("transfer-*/target.json")
    result = json.loads(path.read_bytes())
    raw, hint = target_raw("dsh", result, export / "dsh", project, cli, 60)
    if read_rows("dsh", raw, hint, result["sessionId"]) != canonical(origin["rows"] + additional):
        raise RuntimeError("branch did not reproduce the original and added question/answer pairs")


def _transfer_case(root, alias, origin, opencode_cli, return_enabled, endpoint="grok-ide"):
    case = root / "cases" / alias
    case.mkdir(parents=True)
    target_root = case / "target-profile"
    target_endpoint = endpoint
    manual = endpoint == "trae-ide"
    if manual:
        existing_id = target_home = None
    elif target_endpoint == "grok-ide":
        target_home, _, existing_id, _ = native_fixture(target_root)
        workspace = target_home / "User" / "workspaceStorage" / "workspace-fixture" / "workspace.json"
        workspace.write_text(json.dumps({"folder": origin["project"].as_uri()}), encoding="utf-8")
        target_db = target_home / "User" / "globalStorage" / "state.vscdb"
    else:
        target_home = target_root
        target_home.mkdir(parents=True)
        old_rows = [SessionFlow.row("old-u", "user", "Other question"),
                    SessionFlow.row("old-a", "assistant", "Other answer")]
        existing_id, _ = import_agents_rows(target_home, origin["project"], old_rows, "other", "Other")
        target_db = None

    def inspect_target(session):
        if manual:
            raw = (migration / "chat.json").read_bytes()
            _, rows, opaque, invalid = TraeHistory.parse(raw, session)
            if invalid or opaque:
                raise RuntimeError("TRAE manual file contains unrecognized data")
            return raw, None, origin["project"], rows, opaque
        if target_endpoint == "grok-ide":
            return _ide_inspect(target_home, session)
        raw, found_project, title = GrokAgentsHistory.source(target_home, session)
        identity, rows, opaque, invalid = GrokAgentsHistory.parse(raw, session)
        if invalid or identity != session:
            raise RuntimeError("Grok Agents target contains invalid history")
        return raw, title, found_project, rows, opaque

    existing_before = None if manual else inspect_target(existing_id)
    operation_root = case / "operations"
    operation_root.mkdir()
    codex_home = case / "codex-home"
    codex_home.mkdir()

    def transfer(label):
        backup = operation_root / label
        command = [sys.executable, "-B", str(ROOT / "mindskiff.py"), "transfer", "--from", alias,
                   *origin["address"], "--to", target_endpoint,
                   *(["--manual-chat-file"] if manual else ["--target-home", str(target_home)]),
                   "--project", str(origin["project"]), "--backup-dir", str(backup),
                   "--codex-home", str(codex_home), "--timeout", "60"]
        _command(command, origin["project"], codex_home, case / f"{label}.json")
        receipt_path, = backup.glob("transfer-*/target.json")
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        return receipt_path.parent, receipt_path, receipt

    before_source = origin["raw"]
    migration, receipt_path, receipt = transfer("first")
    target_id = receipt.get("sessionId")
    if not target_id or (manual and receipt.get("delivery") != "manual-chat-file"):
        raise RuntimeError("missing target handle or manual delivery status")
    if alias in RETURNABLE and not receipt.get("returnPoint"):
        raise RuntimeError("supported source unexpectedly lacks a returnPoint")
    if alias not in RETURNABLE and receipt.get("returnPoint"):
        raise RuntimeError("read-only source unexpectedly has a returnPoint")

    snapshot_file = receipt_path.parent / "source/session.json"
    source_snapshot = SessionFlow.verify(snapshot_file)
    if _source_archive(receipt_path, alias, origin["session"]) != before_source:
        raise RuntimeError("transfer source archive differs from pre-migration bytes")
    if canonical(source_snapshot["records"]) != canonical(origin["rows"]):
        raise RuntimeError("source snapshot projection differs from expected rows")

    imported_before = inspect_target(target_id)
    if (imported_before[2].resolve() != origin["project"].resolve()
            or canonical(imported_before[3]) != canonical(origin["rows"])
            or imported_before[4] != (len(origin["rows"]) // 2 if endpoint == "grok-agents" else 0)):
        raise RuntimeError("imported IDE session differs, has private state, or wrong project")
    _, second_receipt_path, second_receipt = transfer("repeat")
    if manual:
        repeated = (second_receipt_path.parent / "chat.json").read_bytes()
        if (canonical(TraeHistory.parse(repeated, second_receipt["sessionId"])[1]) != canonical(origin["rows"])
                or set(TraeHistory.request_ids(repeated)) & set(TraeHistory.request_ids(imported_before[0]))):
            raise RuntimeError("repeated TRAE handoffs must preserve text with distinct request IDs")
    elif second_receipt.get("sessionId") != target_id:
        raise RuntimeError("repeated transfer changed the target composer ID")
    if not manual and inspect_target(existing_id) != existing_before:
        raise RuntimeError("pre-existing target session changed during import")
    if inspect_target(target_id) != imported_before:
        raise RuntimeError("repeated transfer changed imported target state")
    if _source_archive(second_receipt_path, alias, origin["session"]) != before_source:
        raise RuntimeError("source bytes changed during repeated transfer")

    if alias in RETURNABLE and return_enabled:
        additional = [SessionFlow.row("inbound-return-u", "user", "Synthetic return question."),
                      SessionFlow.row("inbound-return-a", "assistant", "Synthetic return answer.")]
        return_options = []
        if manual:
            continued_file = case / "continued.json"
            payload = json.loads(imported_before[0])
            payload["requests"].append({"requestId": "new-turn", "message": additional[0]["text"],
                                        "response": [{"value": additional[1]["text"]}]})
            continued_file.write_text(json.dumps(payload), encoding="utf-8")
            return_options = ["--chat-export", continued_file]
        elif target_endpoint == "grok-ide":
            with closing(sqlite3.connect(target_db)) as db, db:
                _append(db, target_id, additional)
        else:
            append_agents_rows(target_home, target_id, additional)
        source_before_return, rows_before_return, opaque_before_return = _read_return_history(
            alias, origin, opencode_cli)
        if rows_before_return != canonical(origin["rows"]):
            raise RuntimeError("source native history differs before return")
        continued = inspect_target(target_id)
        _check_branch(case, alias, origin, opencode_cli, migration, additional, return_options)
        if (_read_return_history(alias, origin, opencode_cli)[0] != source_before_return
                or inspect_target(target_id) != continued):
            raise RuntimeError("branch changed original or intermediate session")
        first_return_receipt = None
        queue_id = None
        for label in ("return", "return-repeat"):
            return_root = case / label
            return_root.mkdir()
            command = [sys.executable, "-B", str(ROOT / "mindskiff.py"), "return",
                       "--migration", str(migration), "--backup-dir", str(return_root),
                       "--timeout", "60", *return_options]
            _command(command, origin["project"], codex_home, case / f"{label}.json")
            target_receipt, = return_root.glob("return-*/target.json")
            returned = json.loads(target_receipt.read_text(encoding="utf-8"))
            if (returned.get("sessionId") or returned.get("threadId")) != origin["session"]:
                raise RuntimeError("return receipt identifies a different source session")
            if label == "return":
                first_return_receipt = returned
                source_after_return, returned_rows, opaque_after_return = _read_return_history(
                    alias, origin, opencode_cli)
                if alias in {"opencode", "opencode-desktop"}:
                    queue_id = verify_opencode_queue(
                        origin["home"], origin["session"], source_before_return,
                        opencode_cli, origin["project"], 60, batches=(additional,))
                    if returned.get("delivery") != {"state": "queued", "messageId": queue_id}:
                        raise RuntimeError("return receipt does not identify the queued OpenCode input")
                elif returned_rows != canonical(origin["rows"] + additional):
                    raise RuntimeError("return did not append the synthetic turn to source history")
                # The host tracks a native turn reference per public pair.
                if opaque_after_return != (opaque_before_return + 1 if alias == "grok-agents" else opaque_before_return):
                    raise RuntimeError("return changed opaque native Grok IDE records")
            else:
                stable = ("sessionId", "threadId", "modelContextRows", "previousHistorySha256", "delivery")
                if any(returned.get(key) != first_return_receipt.get(key) for key in stable):
                    raise RuntimeError("repeated return changed its receipt or queued delivery")
                source_after_retry, rows_after_retry, opaque_after_retry = _read_return_history(
                    alias, origin, opencode_cli)
                if alias in {"opencode", "opencode-desktop"}:
                    repeated_queue_id = verify_opencode_queue(
                        origin["home"], origin["session"], source_before_return,
                        opencode_cli, origin["project"], 60, batches=(additional,))
                    if repeated_queue_id != queue_id:
                        raise RuntimeError("repeated return replaced the queued OpenCode input")
                if (source_after_retry != source_after_return
                        or (alias not in {"opencode", "opencode-desktop"}
                            and rows_after_retry != canonical(origin["rows"] + additional))
                        or opaque_after_retry != opaque_after_return):
                    raise RuntimeError("repeated return changed native source history")
        if not manual and inspect_target(existing_id) != existing_before:
            raise RuntimeError("return changed the pre-existing target IDE session")
    return alias, target_id


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", required=True,
                        help="explicitly run the offline native importer matrix")
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--source", choices=(*COMMON, "grok-ide", "grok-agents", *READONLY),
                        help="run only one seeded synthetic source")
    parser.add_argument("--endpoint", choices=("grok-agents", "grok-ide", "trae-ide"), default="grok-ide",
                        help="target native endpoint for the synthetic inbound matrix")
    parser.add_argument("--no-return", action="store_true",
                        help="skip the optional return-command checks")
    args = parser.parse_args()
    if not 1 <= args.workers <= 3:
        parser.error("--workers must be between 1 and 3")

    artifact_root = ROOT / ".mindskiff"
    artifact_root.mkdir(exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="gbi-inbound-", dir=artifact_root))
    project = root / "project"
    project.mkdir()
    print(f"run={root.name} sources={EXPECTED_CASES} workers={args.workers}", flush=True)
    try:
        print(f"phase=seed sources=18+grok-ide+grok-agents+2-readonly target={args.endpoint}", flush=True)
        opencode_cli = Path(OpenCodeSession.executable(None, desktop=True)).resolve(strict=True)
        origins = _prepare_origins(root, project, opencode_cli)
        selected = {alias: origin for alias, origin in origins.items()
                    if args.source is None or alias == args.source}
        print(f"phase=transfer start={len(selected)}", flush=True)
        failures = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = {
                pool.submit(_transfer_case, root, alias, origin, opencode_cli, not args.no_return,
                           args.endpoint): alias
                for alias, origin in selected.items()
            }
            completed = 0
            for future in as_completed(futures):
                alias = futures[future]
                try:
                    result = future.result()
                    completed += 1
                    print(f"case={completed}/{len(selected)} source={result[0]} status=PASS", flush=True)
                except Exception as exc:
                    failures.append((alias, f"{type(exc).__name__}: {exc}"))
                    completed += 1
                    print(f"case={completed}/{len(selected)} source={alias} status=FAIL "
                          f"reason={type(exc).__name__}: {str(exc)[:400]}", flush=True)
        print(f"summary=done passed={len(selected)-len(failures)} failed={len(failures)} "
              f"return_checks={'disabled' if args.no_return else 'enabled'} run={root}", flush=True)
        for alias, reason in failures:
            print(f"failure source={alias} reason={reason[:500]}", flush=True)
        return 1 if failures else 0
    except Exception as exc:
        print(f"summary=failed reason={type(exc).__name__}: {str(exc)[:500]} run={root}", flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

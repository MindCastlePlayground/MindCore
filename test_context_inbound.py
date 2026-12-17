"""Synthetic manual-context handoff matrix.

Run with: python -B test_context_inbound.py --run --workers 6
No model turns are requested; all histories and Gemini Takeout records are synthetic.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile
from unittest.mock import patch

from context_handoff import overhead, read_context
from gemini_takeout import GeminiTakeout
from opencode_session import OpenCodeSession
from session_flow import SessionFlow
from test_cursor_inbound import COMMON, _check_branch, _command, _prepare_origins, _read_return_history
from test_transfer_matrix import ROOT, canonical
from test_roundtrip_matrix import verify_opencode_queue
from compaction import cost
from compact_matrix_fixtures import bot_fixture, isolate, seed
from test_compact_matrix import MODEL, Responses, fixture as compact_fixture, invoke as compact_invoke
from test_transfer_matrix import safe_env

EXPECTED_SOURCES = 23
TARGETS = ("gemini-app", "grok-bot", "trae-solo")
RETURNABLE_SOURCES = frozenset((*COMMON, "grok-ide", "grok-agents"))


def _takeout(path: Path, chat_id: str, rows: list[dict]) -> bytes:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", chat_id):
        raise ValueError("synthetic Gemini chat ID is not URL-safe")
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    activities = []
    pairs = [(rows[i], rows[i + 1]) for i in range(0, len(rows), 2)]
    for index, (question, answer) in enumerate(pairs):
        q, a = question["text"], answer["text"]
        activities.append({
            "header": "Gemini", "title": "Used Gemini Apps",
            "titleUrl": f"https://gemini.google.com/app/c/{chat_id}",
            "time": (start + timedelta(seconds=index * 2)).isoformat().replace("+00:00", "Z"),
            "details": [{"name": "Request", "value": q}, {"name": "Response", "value": a}],
        })
    raw = json.dumps(activities, ensure_ascii=False, indent=2).encode("utf-8")
    path.write_bytes(raw)
    selected = GeminiTakeout.select(raw, chat_id)
    _, parsed, opaque, invalid = GeminiTakeout.parse(selected)
    if opaque or invalid or canonical(parsed) != canonical(rows):
        raise RuntimeError("synthetic Gemini Takeout does not contain the expected complete turns")
    return raw


def _transfer(root: Path, alias: str, origin: dict, target: str):
    case = root / "cases" / target / alias
    case.mkdir(parents=True)
    codex_home = case / "codex-home"
    codex_home.mkdir()
    migration = case / "migration"
    command = [sys.executable, "-B", ROOT / "mindskiff.py", "transfer", "--from", alias,
               *origin["address"], "--to", target, "--manual-context", "--project",
               str(origin["project"]), "--backup-dir", str(migration), "--codex-home", str(codex_home),
               "--timeout", "60"]
    _command(command, origin["project"], codex_home, case / "transfer.json")
    receipt_path, = migration.glob("transfer-*/target.json")
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    run_dir = receipt_path.parent
    text_path = run_dir / "context.txt"
    if not text_path.is_file() or receipt.get("delivery") != "manual-context":
        raise RuntimeError("manual-context transfer did not produce context.txt and delivery receipt")
    if any(key in receipt for key in ("sessionId", "threadId", "session_id")):
        raise RuntimeError("manual-context receipt must never claim a native session ID")
    if receipt.get("path") != str(text_path):
        raise RuntimeError("manual-context receipt path does not identify context.txt")
    if not receipt.get("contextId") or not isinstance(receipt.get("openingPrompt"), str):
        raise RuntimeError("manual-context receipt is missing its context ID or opening prompt")
    expects_return = target == "gemini-app" and alias in RETURNABLE_SOURCES
    if bool(receipt.get("returnPoint")) != expects_return:
        raise RuntimeError("manual-context receipt has unexpected return-point availability")
    migration = run_dir
    rows, code = read_context(migration, receipt)
    if canonical(rows) != canonical(origin["rows"]) or not code.strip():
        raise RuntimeError("read_context did not recover the exact synthetic context and return code")
    body = text_path.read_text(encoding="utf-8")
    if receipt["openingPrompt"] not in body or code not in body:
        raise RuntimeError("context.txt does not contain the opening prompt and return code")
    return alias, target, migration, receipt, rows, code, case


def _return(case_data: tuple, origin: dict, opencode_cli: Path):
    alias, _, migration, receipt, rows, code, case = case_data
    codex_home = case / "codex-home"
    if alias not in RETURNABLE_SOURCES:
        return
    chat_id = "context-return-synthetic"
    initial = [SessionFlow.row("ctx-open-u", "user", receipt["openingPrompt"]),
               SessionFlow.row("ctx-open-a", "assistant", code)]
    extra = [SessionFlow.row("ctx-extra-u", "user", "Synthetic follow-up after manual context."),
             SessionFlow.row("ctx-extra-a", "assistant", "Synthetic follow-up answer.")]
    takeout = case / "MyActivity.json"
    before = _takeout(takeout, chat_id, initial + extra)
    _, selected, opaque, invalid = GeminiTakeout.parse(GeminiTakeout.select(before, chat_id))
    if opaque or invalid or canonical(selected) != canonical(initial + extra):
        raise RuntimeError("synthetic first Gemini turn or added follow-up differs")
    return_options = ["--chat-export", str(takeout), "--takeout-chat", chat_id]
    _check_branch(case, alias, origin, opencode_cli, migration, extra, return_options)

    source_before, source_rows, opaque_before = _read_return_history(alias, origin, opencode_cli)
    if source_rows != canonical(origin["rows"]):
        raise RuntimeError("source session changed before manual-context return")
    first = None
    source_after = None
    opaque_after_return = None
    for label in ("return", "return-repeat"):
        out = case / label
        out.mkdir()
        command = [sys.executable, "-B", ROOT / "mindskiff.py", "return", "--migration", str(migration),
                   "--backup-dir", str(out), "--timeout", "60", *return_options]
        _command(command, origin["project"], codex_home, case / f"{label}.json")
        target_path, = out.glob("return-*/target.json")
        result = json.loads(target_path.read_text(encoding="utf-8"))
        if (result.get("sessionId") or result.get("threadId")) != origin["session"]:
            raise RuntimeError("manual-context return did not resolve the original native session")
        if label == "return":
            first = result
            _, rows_after, opaque_after = _read_return_history(alias, origin, opencode_cli)
            if alias in {"opencode", "opencode-desktop"}:
                queue_id = verify_opencode_queue(origin["home"], origin["session"], source_before,
                                                 opencode_cli, origin["project"], 60, batches=(extra,))
                if result.get("delivery") != {"state": "queued", "messageId": queue_id}:
                    raise RuntimeError("manual-context return did not enqueue the synthetic follow-up")
            elif rows_after != canonical(origin["rows"] + extra):
                raise RuntimeError("manual-context return did not append the synthetic follow-up")
            if opaque_after != (opaque_before + 1 if alias == "grok-agents" else opaque_before):
                raise RuntimeError("manual-context return changed unexpected opaque source records")
            source_after = _read_return_history(alias, origin, opencode_cli)[0]
            opaque_after_return = opaque_after
        else:
            stable = ("sessionId", "threadId", "modelContextRows", "previousHistorySha256", "delivery")
            if any(result.get(key) != first.get(key) for key in stable):
                raise RuntimeError("repeated manual-context return changed its receipt")
            raw_now, rows_now, opaque_now = _read_return_history(alias, origin, opencode_cli)
            if raw_now != source_after or opaque_now != opaque_after_return:
                raise RuntimeError("repeated manual-context return changed source state")
            if alias not in {"opencode", "opencode-desktop"} and rows_now != canonical(origin["rows"] + extra):
                raise RuntimeError("repeated manual-context return duplicated source history")


def _case(root, alias, origin, target, opencode_cli):
    result = _transfer(root, alias, origin, target)
    if target == "gemini-app" and alias in RETURNABLE_SOURCES:
        _return(result, origin, opencode_cli)
    return alias


def _offline_compact_case(case, source, target, mode, origins, cli, token, responses):
    origin = isolate(case, source, origins, cli)
    codex_home = case / "codex-home"
    operations = case / "operations"
    arguments = ["transfer", "--from", source, *origin["address"], "--project", str(origin["project"]),
               "--to", target, "--manual-context", "--backup-dir", str(operations),
               "--codex-home", str(codex_home), "--opencode-cli", str(cli), "--timeout", "90",
               "--compact", mode, "--compact-provider", "opencode-go", "--compact-model", MODEL,
               "--context-window", "6144", "--reserve-tokens", "4096", "--compact-window", "12288",
               "--compact-output", "1024", "--keep-recent", "2", "--compact-require", token]
    with patch.dict(os.environ, safe_env(codex_home), clear=True), patch("go_provider.complete", responses.summary):
        compact_invoke(*arguments)

    receipt_path = next(operations.glob("transfer-*/target.json"))
    receipt = json.loads(receipt_path.read_bytes())
    migration = receipt_path.parent
    source_data = SessionFlow.verify(migration / "source" / "session.json")
    if (source_data["provider"] != source or source_data["native_session_id"] != origin["session"]
            or canonical(source_data["records"]) != canonical(responses.rows)):
        raise RuntimeError("offline compact handoff changed the source identity or original rows")
    if receipt.get("provider") != target or receipt.get("delivery") != "manual-context":
        raise RuntimeError("offline compact handoff has the wrong target or delivery")
    if any(key in receipt for key in ("sessionId", "threadId", "nativeSessionId")):
        raise RuntimeError("manual compact receipt must not invent a native target ID")
    if bool(receipt.get("returnPoint")) != (target == "gemini-app" and source in RETURNABLE_SOURCES):
        raise RuntimeError("manual compact handoff has unexpected return eligibility")

    plan = receipt.get("compaction", {})
    expected_agent = source if mode == "before" else target
    if (plan.get("mode") != mode or plan.get("agent") != expected_agent
            or plan.get("provider") != "opencode-go" or plan.get("model") != MODEL
            or plan.get("sourceBudget") != cost(responses.rows)
            or plan.get("sourceBudget", 0) <= plan.get("targetHistoryBudget", 0)
            or plan.get("projectedBudget", 10**18) > plan.get("targetHistoryBudget", 0)
            or plan.get("retainedRows") != 2 or plan.get("summarizedRows") != 2
            or len(plan.get("calls", ())) != 1):
        raise RuntimeError("offline compact plan has the wrong endpoint, budget, or retained rows")
    incoming = migration / "incoming.json"
    if incoming.exists() != (mode == "after"):
        raise RuntimeError("only after compression should retain a full incoming archive")
    if incoming.exists():
        staged = json.loads(incoming.read_bytes())
        if staged.get("target") != target or canonical(staged.get("records", [])) != canonical(responses.rows):
            raise RuntimeError("after-compression incoming archive lost original history")

    projected, code = read_context(migration, receipt)
    if (len(projected) != 3 or projected[0]["kind"] != "compact"
            or projected[0]["text"] != token
            or canonical(projected[1:]) != canonical(responses.rows[2:])
            or not re.fullmatch(r"MC-[0-9A-F]{24}", code)):
        raise RuntimeError("manual compact text must contain the summary, latest complete Q/A, and valid code")
    if cost(projected) != plan["projectedBudget"]:
        raise RuntimeError("manual context cost differs from the compaction budget receipt")
    if (plan["targetHistoryBudget"] != 6144 - 4096 - overhead(target)
            or receipt.get("contextBudget", 10**18) > 6144 - 4096):
        raise RuntimeError("manual context envelope or overhead-adjusted history budget is incorrect")
    responses.continue_from(projected)
    return source, target, mode


def _offline_compact_group(target, mode, origins, cli, root, token):
    responses = Responses(token, live=False)
    failures = []
    completed = 0
    for source, origin in origins.items():
        try:
            with tempfile.TemporaryDirectory(dir=root, prefix="compact-case-") as folder:
                case = Path(folder)
                result = _offline_compact_case(case, source, target, mode, origins, cli, token, responses)
            completed += 1
            if completed % 5 == 0 or completed == len(origins):
                print(f"compact target={target} mode={mode} {completed}/{len(origins)} checked", flush=True)
        except Exception as exc:
            failures.append((source, f"{type(exc).__name__}: {exc}"))
            completed += 1
            print(f"compact target={target} mode={mode} source={source} FAIL {type(exc).__name__}: {exc}", flush=True)
    if failures:
        return {"target": target, "mode": mode, "passed": len(origins) - len(failures),
                "failed": failures, "requests": len(responses.answers), "replays": dict(responses.replayed)}
    return {"target": target, "mode": mode, "passed": completed, "failed": [],
            "requests": len(responses.answers), "replays": dict(responses.replayed)}


def _run_offline_compact(args):
    root = Path(tempfile.mkdtemp(prefix="mindskiff-context-compact-"))
    project = root / "project"
    project.mkdir()
    token = "DOCKET-" + secrets.token_hex(2).upper()
    cli = Path(OpenCodeSession.executable(None, desktop=True)).resolve(strict=True)
    origins = seed(root, project, compact_fixture(token), cli, sources={args.source} if args.source else None)
    expected = 1 if args.source else EXPECTED_SOURCES
    if len(origins) != expected:
        raise RuntimeError(f"expected {expected} compact source fixtures, found {len(origins)}")
    from concurrent.futures import ProcessPoolExecutor
    jobs = [(target, mode, origins, cli, root, token)
            for target in TARGETS for mode in ("before", "after")]
    print(f"offline_compact_cases={expected * len(jobs)} groups={len(jobs)} workers={args.workers} live=false",
          flush=True)
    results = []
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(_offline_compact_group, *job) for job in jobs]
        for future in as_completed(futures):
            result = future.result()
            results.append(result)
            print(json.dumps(result, ensure_ascii=False), flush=True)
    passed = sum(result["passed"] for result in results)
    failed = sum(len(result["failed"]) for result in results)
    print(f"offline_compact_passed={passed}/{expected * len(jobs)} failed={failed} live=false run={root}",
          flush=True)
    return int(failed != 0 or passed != expected * len(jobs))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    run_modes = parser.add_mutually_exclusive_group(required=True)
    run_modes.add_argument("--run", action="store_true", help="run the basic 23-source handoff matrix")
    run_modes.add_argument("--offline-compact", action="store_true",
                           help="run 23 sources × 3 targets × before/after offline compaction")
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--source", choices=(*COMMON, "grok-ide", "grok-agents", "trae-ide", "gemini-app", "grok-bot"))
    parser.add_argument("--target", choices=TARGETS, default="gemini-app")
    args = parser.parse_args()
    if not 1 <= args.workers <= 6:
        parser.error("--workers must be between 1 and 6")
    if args.offline_compact:
        return _run_offline_compact(args)
    root = Path(tempfile.mkdtemp(prefix="mindskiff-context-inbound-"))
    project = root / "project"
    project.mkdir()
    print(f"run={root} sources={EXPECTED_SOURCES} target={args.target} workers={args.workers}", flush=True)
    try:
        cli = Path(OpenCodeSession.executable(None, desktop=True)).resolve(strict=True)
        fixture_root = root / "fixtures"
        fixture_root.mkdir()
        origins = {} if args.source == "grok-bot" else _prepare_origins(fixture_root, project, cli)
        origins["grok-bot"] = bot_fixture(fixture_root, project, compact_fixture("DOCKET-1234"))
        selected = {name: origin for name, origin in origins.items() if args.source is None or args.source == name}
        if not args.source and len(origins) != EXPECTED_SOURCES:
            raise RuntimeError(f"expected {EXPECTED_SOURCES} source fixtures, got {len(origins)}")
        failures = []
        completed = 0
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = {pool.submit(_case, root, alias, origin, args.target, cli): alias
                       for alias, origin in selected.items()}
            for future in as_completed(futures):
                alias = futures[future]
                try:
                    future.result()
                    completed += 1
                    print(f"case={completed}/{len(selected)} source={alias} status=PASS", flush=True)
                except Exception as exc:
                    failures.append((alias, f"{type(exc).__name__}: {exc}"))
                    completed += 1
                    print(f"case={completed}/{len(selected)} source={alias} status=FAIL reason={exc}", flush=True)
        print(f"summary passed={len(selected)-len(failures)} failed={len(failures)} run={root}", flush=True)
        for alias, reason in failures:
            print(f"failure source={alias} reason={reason[:500]}", flush=True)
        return 1 if failures else 0
    except Exception as exc:
        print(f"summary=failed reason={type(exc).__name__}: {str(exc)[:500]} run={root}", flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

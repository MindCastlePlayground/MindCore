"""Opt-in compressed handoffs across installed clients, on isolated native stores.

--run-go buys one summary and one continuation per (phase, processing endpoint).
Only byte-identical model requests within that group may replay an answer.
This tests storage and Go injection, not GUI rendering or native subscriptions.
"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import secrets
import sqlite3
import sys
import tempfile
import time
from unittest.mock import patch

import go_provider
from agent_matrix import READ_ONLY, matrix, receipt_runners
from claude_session import ClaudeSession
from compaction import Compaction, chat_summary_overhead, cost, digest, summary_usage
from compact_matrix_fixtures import isolate, seed
from go_material import MODEL, build_prompt, check_response
from mindskiff import Cli, PortableMigration
from mindskiff_mcp import Server
from opencode_session import OpenCodeSession
from session_flow import SessionFlow
from test_cursor_archive import native_fixture
from test_cursor_inbound import _read_return_history, _return_alias
from test_roundtrip_matrix import append_target, receipt, verify_opencode_queue
from test_transfer_matrix import OPEN_CODE_MODEL, canonical, safe_env, target_raw, init_zcode_home

TIMEOUT = 90
REAL_GO = go_provider.complete


def check(condition, message):
    if not condition:
        raise ValueError(message)


def fixture(token):
    return [
        SessionFlow.row("u1", "user", f"Remember the exact docket token {token}. "
                        + ("Synthetic padding. " * 142).strip()),
        SessionFlow.row("a1", "assistant", "Acknowledged."),
        SessionFlow.row("u2", "user", "Preserve the test files."),
        SessionFlow.row("a2", "assistant", "The test files will be kept."),
    ]


def test_grok_bot_fixture_projects_read_only_native_blobs(tmp_path):
    from grok_bot_history import GrokBotHistory

    project = tmp_path / "project"
    project.mkdir()
    cli = Path(OpenCodeSession.executable(None, desktop=True)).resolve(strict=True)
    token = "DOCKET-ABCD"
    origin = seed(tmp_path, project, fixture(token), cli, sources={"grok-bot"})["grok-bot"]
    session, rows, opaque, invalid = GrokBotHistory.parse(origin["raw"], origin["session"])
    assert session == origin["session"] and not opaque and not invalid
    assert canonical(SessionFlow.portable_rows("grok-bot", rows)) == canonical(origin["rows"])
    isolated_root = tmp_path / "isolated"
    isolated_root.mkdir()
    isolated = isolate(isolated_root, "grok-bot", {"grok-bot": origin}, cli)
    assert isolated["address"] == ["--session", origin["session"], "--source-home",
                                   str(tmp_path / "isolated" / "home")]
    assert {p.name: p.read_bytes() for p in Path(isolated["address"][3]).glob("*.blob")} == origin["file_bytes"]


class Responses:
    """One pair of paid responses per processing endpoint, never across groups."""

    def __init__(self, token, live):
        self.token, self.live = token, live
        self.challenge = secrets.token_hex(8).upper()
        self.answers = {}
        self.usage = []
        self.replayed = Counter()
        self.rows = fixture(token)
        self.prefix = Compaction.INSTRUCTION.format(1024) + "Level 0, segment 0:\n" + "\n".join(
            json.dumps([row["role"], row["text"]], ensure_ascii=False) for row in self.rows[:2])

    def request(self, purpose, prompt, model, max_tokens, session_id):
        fingerprint = digest([model, max_tokens, session_id, prompt])
        if purpose in self.answers:
            key, answer = self.answers[purpose]
            check(key == fingerprint, "different request within replay group")
            self.replayed[purpose] += 1
            return {"model": model, "text": answer}
        if self.live:
            self.usage.append({"purpose": purpose})
            result = REAL_GO(prompt, model=model, session_id=session_id, timeout=TIMEOUT, max_tokens=max_tokens)
            self.usage[-1]["usage"] = result.get("usage", {})
        else:
            answer = self.token if purpose == "summary" else f"{self.token} {self.challenge}"
            result = {"model": model, "text": answer}
        text = result["text"].strip()
        check(self.token in text, "model omitted docket")
        if purpose == "answer":
            check(check_response(text, self.token, self.challenge), "model omitted challenge")
        self.answers[purpose] = fingerprint, text
        return result

    def summary(self, prompt, *, model, session_id, max_tokens, timeout):
        # Compare the entire model input, not just the presence of a marker.
        check(prompt == self.prefix and model == MODEL and max_tokens == 1024
              and session_id == "mindcore-" + digest(prompt)[:32], "unrecognised summary input")
        return self.request("summary", prompt, model, max_tokens, session_id)

    def continue_from(self, projected):
        expected = [SessionFlow.row("s", None, self.answers["summary"][1], "compact"), *self.rows[2:]]
        check(canonical(projected) == canonical(expected), "wrong summary or retained turn")
        prompt = build_prompt(projected, self.challenge)
        answer = self.request("answer", prompt, MODEL, 512, "mindcore-" + self.challenge)
        return [SessionFlow.row("u3", "user", prompt.split("\nQUESTION: ")[-1]),
                SessionFlow.row("a3", "assistant", answer["text"].strip())]


def test_replay_matches_exact_request_and_counts_only_live_usage():
    responses = Responses("DOCKET-ABCD", True)
    opts = dict(model=MODEL, session_id="mindcore-" + digest(responses.prefix)[:32],
                max_tokens=1024, timeout=TIMEOUT)
    with patch.object(sys.modules[__name__], "REAL_GO", return_value={
            "text": responses.token, "model": MODEL, "usage": {"total_tokens": 42}}) as go:
        responses.summary(responses.prefix, **opts)
        responses.summary(responses.prefix, **opts)
        assert go.call_count == 1 and responses.replayed == {"summary": 1}
        assert summary_usage(responses.usage)["tokens"] == 42
        for change in ("prefix", "model", "session_id", "max_tokens"):
            try:
                responses.summary(responses.prefix + ("!" if change == "prefix" else ""),
                                  **(opts if change == "prefix" else {**opts, change: "changed"}))
            except ValueError as exc:
                assert "unrecognised summary input" in str(exc)
            else:
                raise AssertionError(f"unexpectedly accepted change to {change}")
        assert go.call_count == 1


def test_wrong_continuation_never_enters_replay():
    responses = Responses("DOCKET-ABCD", True)
    with patch.object(sys.modules[__name__], "REAL_GO", return_value={"text": responses.token}):
        try:
            responses.request("answer", "synthetic test", MODEL, 512, "synthetic")
        except ValueError as exc:
            assert "challenge" in str(exc)
        else:
            raise AssertionError("accepted answer without the one-time challenge")
    assert not responses.answers and summary_usage(responses.usage)["unknown"] == 1


def invoke(*args):
    output = StringIO()
    with patch.object(sys, "argv", ["mindskiff.py", *map(str, args)]), redirect_stdout(output), redirect_stderr(output):
        result = Cli.main()
    if result:
        # No model response, CLI diagnostic or user path is copied into the report.
        category = next((key for key in ("预算", "模型", "摘要", "原会话", "压缩", "迁移", "项目",
                                         "无法", "不存在", "token") if key in output.getvalue()), "CLI")
        raise RuntimeError(f"{args[0]} failed ({category})")


def target_profile(case, target, project):
    folder = {"workbuddy": ".workbuddy", "zcode": ".zcode", "gemini-cli": ".gemini"}
    home = case / folder.get(target, "target")
    if target == "grok-ide":
        home, *_ = native_fixture(home)
        workspace = home / "User/workspaceStorage/workspace-fixture/workspace.json"
        workspace.write_text(json.dumps({"folder": project.as_uri()}), encoding="utf8")
    elif target == "zcode":
        init_zcode_home(home)
    elif target != "grok-app":
        home.mkdir()
    return home


def check_resume(case, path, data, home, project):
    """Exercise the real CLI through enqueue, without sending another prompt."""
    target = data["provider"]
    models = {"aider": "opencode-go/" + MODEL, "workbuddy": "fixture"}
    for agent in receipt_runners(target):
        options = ["--model", models[target]] if target in models else []
        with patch.object(Server, "enqueue", return_value={"job_id": "fixture", "status": "queued"}) as enqueue:
            invoke("call", "--state", case / "jobs.db", "--mode", "resume", "--to", agent,
                   "--migration", path.parent, "--text", "Continue the fixture.", *options)
        spec = enqueue.call_args.args[1]
        check(spec["resume_session"] == (data.get("sessionId") or data["threadId"])
              and spec["agent"] == agent and Path(spec["cwd"]) == project
              and spec["model"] == models.get(target, data.get("requestedModel")),
              "wrong receipt destination")
        profile = spec["profile"]
        addresses = [*profile.get("store_paths", {}).values()]
        if target == "gemini-cli":
            addresses = [Path(profile["store_paths"]["GEMINI_CLI_HOME"]) / ".gemini"]
        if profile.get("home"):
            addresses.append(profile["home"])
        check(bool(addresses) and all(Path(value).is_relative_to(home) for value in addresses),
              "wrong receipt store")


def add_turn(case, target, home, data, project, cli, delta):
    session = data.get("sessionId") or data["threadId"]
    if target == "grok-ide":
        from cursor_return import _append
        with closing(sqlite3.connect(data["path"])) as db, db:
            _append(db, session, delta)
    elif target == "grok-agents":
        from grok_agents_return import append_rows
        append_rows(home, session, delta)
    else:
        raw, _ = target_raw(target, data, home, project, cli, TIMEOUT)
        append_target(_return_alias(target), home, data, session, project, raw, case / "extend",
                      TIMEOUT, cli, delta=delta)


def check_original(case, source, origin, cli, migration, continued, delta, *return_args):
    queue = _return_alias(source) == "opencode"
    before, rows, _ = _read_return_history(source, origin, cli)
    check(rows == canonical(origin["rows"]), "source changed before return")
    previous = None
    for attempt in range(2):
        directory = case / f"return-{attempt}"
        invoke("return", "--migration", migration, "--backup-dir", directory,
               "--timeout", TIMEOUT, *return_args)
        path, result = receipt(directory, "return")
        archive = result["continuation"]
        snapshot = SessionFlow.verify(path.parent / archive["snapshot"])
        check(snapshot["raw_sha256"] == archive["rawSha256"]
              and snapshot["provider"] == archive["provider"]
              and snapshot["native_session_id"] == archive["sessionId"]
              and canonical(snapshot["records"]) == canonical(continued),
              "continuation archive does not match receiving history")
        if queue:
            current = verify_opencode_queue(origin["home"], origin["session"], before,
                                            cli, origin["project"], TIMEOUT, batches=(delta,))
        else:
            current, rows, _ = _read_return_history(source, origin, cli)
            check(rows == canonical(origin["rows"] + delta), "wrong delta on original ID")
        if attempt:
            check(previous == current, "duplicate return changed native history or queue")
        previous = current
    return "queued" if queue else "append"


def run_case(case, source, target, mode, origins, cli, responses):
    origin = isolate(case, source, origins, cli)
    project = origin["project"]
    home = target_profile(case, target, project)
    manual = target == "trae-ide"
    destination = ["--manual-chat-file"] if manual else ["--target-home", home]
    label_bytes = (len((ClaudeSession.COMPACT_MARKER + "\n").encode())
                   if SessionFlow.FORMATS[target] in ("codex", "claude") else 0)
    window = 6144 + (chat_summary_overhead() if manual else label_bytes)
    options = ["--model", OPEN_CODE_MODEL] if _return_alias(target) in ("opencode", "zcode") else []
    with patch("go_provider.complete", responses.summary):
        invoke("transfer", "--from", source, *origin["address"], "--project", project, "--to", target,
               *destination, "--backup-dir", case / "operations",
               "--codex-home", case / "codex", "--opencode-cli", cli, "--timeout", TIMEOUT,
               "--compact", mode, "--compact-provider", "opencode-go", "--compact-model", MODEL,
               "--context-window", window, "--reserve-tokens", 4096, "--compact-window", 12288,
               "--compact-output", 1024, "--keep-recent", 2, "--compact-require", responses.token, *options)
    path, data = receipt(case / "operations", "transfer")
    point = data.get("returnPoint")
    source_data = SessionFlow.verify(path.parent / "source/session.json")
    check(data["provider"] == target and source_data["provider"] == source
          and source_data["native_session_id"] == origin["session"]
          and canonical(source_data["records"]) == canonical(responses.rows), "wrong source backup")
    check(bool(point) == (source not in READ_ONLY), "unexpected return eligibility")
    plan = data["compaction"]
    check(plan["provider"] == "opencode-go" and plan["mode"] == mode and plan["model"] == MODEL
          and plan.get("targetMarkerBytes", 0) == label_bytes
          and plan["agent"] == (source if mode == "before" else target)
          and plan["sourceBudget"] == cost(responses.rows) > plan["targetHistoryBudget"] == 2048
          and plan["projectedBudget"] <= 2048 and plan["retainedRows"] == 2
          and len(plan["calls"]) == 1, "incorrect payer, window or retained rows")
    incoming = path.parent / "incoming.json"
    check(incoming.exists() == (mode == "after"), "wrong staging mode")
    if incoming.exists():
        pending = json.loads(incoming.read_bytes())
        check(pending["target"] == target and canonical(pending["records"]) == canonical(responses.rows),
              "staged history changed")
    locator = point or {"targetHome": str(home), "project": str(project),
                        "targetOpenCodeDb": data.get("database")}
    projected = PortableMigration.target_history(data, locator, TIMEOUT, opencode_cli=cli)
    if not manual:
        check_resume(case, path, data, home, project)
    delta = responses.continue_from(projected)
    check(cost(projected) == plan["projectedBudget"], "wrong estimated cost for native history")
    return_args = []
    if manual:
        exported = case / "continued.chat.json"
        payload = json.loads(Path(data["path"]).read_bytes())
        payload["requests"].append({"requestId": "followup", "message": delta[0]["text"],
                                    "response": [delta[1]["text"]]})
        exported.write_text(json.dumps(payload), encoding="utf-8")
        continued, _ = PortableMigration.chat_delta_source(
            argparse.Namespace(chat_export=exported, migration=path.parent), data)
        return_args = ["--chat-export", exported]
    else:
        add_turn(case, target, home, data, project, cli, delta)
        continued = PortableMigration.target_history(data, locator, TIMEOUT, opencode_cli=cli)
    check(canonical(continued) == canonical(projected + delta), "continued history differs")
    if not point:
        if source == "grok-bot":
            current = {p.name: p.read_bytes() for p in Path(origin["address"][3]).glob("*.blob")}
            check(current == origin["file_bytes"], "read-only Grok Bot blobs were modified")
        else:
            original = Path(origin["address"][1])
            check(original.read_bytes() == origin["file_bytes"], "read-only export was modified")
        return "read-only"
    return check_original(case, source, origin, cli, path.parent, continued, delta, *return_args)


def run_group(mode, payer, routes, origins, cli, root, token, live):
    responses = Responses(token, live)
    start = time.monotonic()
    totals = Counter()
    failures = []
    routes.sort(key=lambda pair: "dsh" not in pair)
    for index, (source, target) in enumerate(routes):
        try:
            with tempfile.TemporaryDirectory(dir=root) as folder:
                case = Path(folder)
                with patch.dict(os.environ, safe_env(case / "default-codex"), clear=True):
                    outcome = run_case(case, source, target, mode, origins, cli, responses)
            totals[outcome] += 1
        except Exception as exc:
            # Only known test assertions and command categories are safe to show.
            trace = exc.__traceback__
            while trace.tb_next:
                trace = trace.tb_next
            file = Path(trace.tb_frame.f_code.co_filename)
            reason = (str(exc) if file.name == Path(__file__).name and
                      trace.tb_frame.f_code.co_name in ("check", "invoke") else type(exc).__name__)
            failures.append([source, target, f"{file.name}:{trace.tb_lineno}", reason])
            if live and len(responses.answers) < 2:
                break
        if (index + 1) % 5 == 0:
            print(f"{mode} {payer}: {index + 1}/{len(routes)} checked", flush=True)
    return dict(phase=mode, payer=payer, expected=len(routes), counts=dict(totals), failed=failures,
                replay=dict(responses.replayed), usage=summary_usage(responses.usage),
                seconds=round(time.monotonic() - start, 2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--run-go", action="store_true", help="use live Go for each phase and processing endpoint")
    group.add_argument("--offline", action="store_true", help="use deterministic synthetic answers")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--source", action="append")
    parser.add_argument("--target", action="append")
    parser.add_argument("--mode", choices=("before", "after"))
    args = parser.parse_args()
    if not 1 <= args.workers <= 8:
        parser.error("--workers must be 1 to 8")
    installed = matrix(local=True)
    groups = {}
    for r in installed:
        a, b = r["source"], r["target"]
        # Keep the default run (including billable groups) scoped to native stores.
        if r["relation"] == "manual-file" and not args.target:
            continue
        if (args.source and a not in args.source) or (args.target and b not in args.target):
            continue
        for mode in ("before", "after"):
            if (not args.mode or args.mode == mode) and "opencode-go" in r["compact_" + mode]:
                payer = a if mode == "before" else b
                groups.setdefault((mode, payer), []).append((a, b))
    if not groups:
        parser.error("no eligible installed routes")
    expected = sum(map(len, groups.values()))
    if args.run_go:
        go_provider.api_key()
    token = "DOCKET-" + secrets.token_hex(2).upper()
    print(f"cases={expected} groups={len(groups)} live={args.run_go} workers={args.workers}", flush=True)
    results = []
    with tempfile.TemporaryDirectory(prefix="mc-") as folder:
        root = Path(folder)
        project = root / "project"
        project.mkdir()
        cli = Path(OpenCodeSession.executable(None, desktop=True)).resolve(strict=True)
        sources = {src for routes in groups.values() for src, dst in routes}
        origins = seed(root, project, fixture(token), cli, sources=sources)
        print(f"seeded={len(origins)}", flush=True)
        with ProcessPoolExecutor(max_workers=args.workers) as pool:
            futures = [pool.submit(run_group, mode, payer, routes, origins, cli, root, token, args.run_go)
                       for (mode, payer), routes in sorted(groups.items(),
                           key=lambda item: _return_alias(item[0][1]) not in ("opencode", "codex"))]
            for job in as_completed(futures):
                result = job.result()
                results.append(result)
                print(json.dumps(result, ensure_ascii=False), flush=True)
    total = sum(sum(r["counts"].values()) for r in results)
    requests = sum(r["usage"]["requests"] for r in results)
    tokens = sum(r["usage"]["tokens"] or 0 for r in results)
    unknown = sum(r["usage"]["unknown"] for r in results)
    print(f"passed={total}/{expected} requests={requests} known_tokens={tokens} unknown={unknown}", flush=True)
    return int(total != expected)


if __name__ == "__main__":
    raise SystemExit(main())

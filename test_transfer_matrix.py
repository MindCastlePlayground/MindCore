"""Run an isolated, offline transfer compatibility matrix.

All generated source sessions, target homes, operation staging, logs, and result
files live beneath .mindskiff/transfer-matrix. No source or target session from a
user's normal home is read or modified. No model turns are requested.

Run with: python test_transfer_matrix.py [--workers N] [--limit N]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from agy_session import AgySession
from aider_session import AiderSession
from claude_session import ClaudeSession
from dsh_session import DshSession
from gemini_session import GeminiSession
from grok_session import GrokSession
from grok_app import GrokAppHistory
from kimi_session import KimiSession
from mindskiff import Codex, PortableMigration
from opencode_session import OpenCodeSession
from session_flow import SessionFlow
from void_history import VoidHistory
from test_zcode_store_fixture import init_zcode_home


ROOT = Path(__file__).resolve().parent
ARTIFACT_ROOT = ROOT / ".mindskiff" / "transfer-matrix"
SOURCE_ALIASES = (
    "claude-code", "claude-desktop", "codex", "codex-desktop",
    "opencode", "opencode-desktop", "dsh", "dsh-desktop",
    "kimi-code", "kimi-desktop", "agy", "agy-desktop", "grok", "grok-app", "gemini-cli", "aider", "void", "zcode", "workbuddy",
)
TARGET_ALIASES = (
    "claude-code", "claude-desktop", "codex", "codex-desktop",
    "opencode", "opencode-desktop", "kimi-code", "kimi-desktop",
    "dsh", "dsh-desktop", "agy", "grok", "gemini-cli",
    "agy-desktop", "aider", "void", "zcode", "workbuddy", "grok-app",
)
STORAGE = {
    "claude-code": "claude", "claude-desktop": "claude",
    "codex": "codex", "codex-desktop": "codex",
    "opencode": "opencode", "opencode-desktop": "opencode",
    "dsh": "dsh", "dsh-desktop": "dsh",
    "kimi-code": "kimi", "kimi-desktop": "kimi",
    "agy": "agy", "agy-desktop": "agy-desktop", "grok": "grok", "grok-app": "grok-app", "gemini-cli": "gemini",
    "aider": "aider", "void": "void", "zcode": "zcode", "workbuddy": "workbuddy",
}
OPEN_CODE_MODEL = "local/fixture"
TITLE = "MindCore offline transfer matrix"


def canonical(rows):
    return [(row.get("kind"), row.get("role"), row.get("text")) for row in rows]


def fixture_rows():
    rows = []
    # Seven turns, a readable checkpoint, one post-checkpoint turn, and a later
    # empty checkpoint. This keeps the 7+1 handoff shape and tests both kinds
    # of compaction payload.
    for turn in range(1, 9):
        if turn == 8:
            rows.append({"id": "checkpoint-7", "kind": "compact", "role": None,
                         "text": "合成压缩摘要：保留第七轮位置和后续内容。"})
        rows.append({"id": f"u{turn}", "kind": "message", "role": "user",
                     "text": f"Synthetic request for turn {turn}." + (" 你好 🌌" if turn == 1 else "")})
        rows.append({"id": f"a{turn}", "kind": "message", "role": "assistant",
                     "text": f"Synthetic answer for turn {turn}." + (" 已确认。" if turn == 1 else "")})
    rows.append({"id": "checkpoint-empty", "kind": "compact", "role": None, "text": ""})
    return rows


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def safe_env(codex_home):
    env = os.environ.copy()
    # The harness never sends requests to models. Keep provider secrets out of
    # its CLI subprocesses and logs even if the interactive shell has them.
    for name in tuple(env):
        if name.endswith("_API_KEY") or name.endswith("_TOKEN") or name in {
            "OPENAI_API_KEY", "GEMINI_TEXT_API_KEY", "OPENCODE_GO_API_KEY",
        }:
            env.pop(name, None)
    env["CODEX_HOME"] = str(codex_home)
    env["OPENCODE_DISABLE_MODELS_FETCH"] = "1"
    env["OPENCODE_SKIP_START"] = "true"
    return env


def run_cli(command, cwd, env, log_path, timeout=300):
    started = time.monotonic()
    try:
        result = subprocess.run(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                                text=True, encoding="utf-8", errors="replace",
                                timeout=timeout, check=False,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        payload = {"returncode": result.returncode, "durationSeconds": round(time.monotonic() - started, 3),
                   "stdout": result.stdout, "stderr": result.stderr, "command": list(map(str, command))}
    except subprocess.TimeoutExpired as error:
        payload = {"returncode": 124, "durationSeconds": round(time.monotonic() - started, 3),
                   "stdout": error.stdout.decode(errors="replace") if isinstance(error.stdout, bytes) else (error.stdout or ""),
                   "stderr": error.stderr.decode(errors="replace") if isinstance(error.stderr, bytes) else (error.stderr or ""),
                   "command": list(map(str, command)), "timeout": timeout}
    write_json(log_path, payload)
    return payload


def seed_codex(codex_seed_root, project, claude_home, claude_id):
    codex_seed_target = codex_seed_root / "target-home"
    codex_seed_target.mkdir(parents=True, exist_ok=True)
    seed_command = [sys.executable, str(ROOT / "mindskiff.py"), "transfer",
                    "--from", "claude-code", "--session", claude_id,
                    "--source-home", str(claude_home), "--project", str(project),
                    "--to", "codex", "--target-home", str(codex_seed_target),
                    "--codex-home", str(codex_seed_root / "codex-home"),
                    "--backup-dir", str(codex_seed_root / "operations"), "--timeout", "60"]
    log = codex_seed_root / "seed-codex.json"
    seed_log = run_cli(seed_command, project, safe_env(codex_seed_root / "default-codex"), log, timeout=600)
    if seed_log["returncode"]:
        raise RuntimeError(f"Codex seed import failed; see {log}")
    seed_runs = list((codex_seed_root / "operations").glob("transfer-*/target.json"))
    if len(seed_runs) != 1:
        raise RuntimeError(f"expected one Codex seed receipt, found {len(seed_runs)}")
    seed_receipt = json.loads(seed_runs[0].read_text(encoding="utf-8"))
    codex_id = seed_receipt.get("threadId") or seed_receipt.get("sessionId")
    if not codex_id:
        raise RuntimeError("Codex seed receipt omitted its native thread ID")
    return codex_seed_target, codex_id


def matrix_run(root, prefix="run"):
    # Two Windows workers can observe the same timestamp. Reserve the
    # directory before spawning clients that populate the fixture stores.
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    path = root / f"{prefix}-{stamp}"
    try:
        path.mkdir(parents=True)
    except FileExistsError:
        path = root / f"{prefix}-{stamp}-{os.getpid()}"
        path.mkdir()
    return path


def seed_sources(run_root, project, rows, opencode_cli, *, aliases=SOURCE_ALIASES):
    stores = {STORAGE[alias] for alias in aliases}
    homes = {name: run_root / "source-homes" / name
             for name in set(STORAGE.values()) - {"codex"}}
    for home in homes.values():
        if home.name != "grok-app":
            home.mkdir(parents=True, exist_ok=True)

    claude_id, claude_path = ClaudeSession.import_rows(
        homes["claude"], project, rows, "matrix-claude-source", TITLE)
    # These two seeds launch external runtimes. A filtered replay should not start either unnecessarily.
    codex_id = opencode_id = None
    if "codex" in stores:
        homes["codex"], codex_id = seed_codex(run_root / "codex-seed", project, homes["claude"], claude_id)
    if "opencode" in stores:
        opencode_seed_run = run_root / "opencode-seed"
        opencode_seed_run.mkdir(parents=True, exist_ok=True)
        opencode_id, _ = OpenCodeSession.import_rows(homes["opencode"], project, rows,
                                                    "matrix-opencode-source", TITLE,
                                                    OPEN_CODE_MODEL, opencode_seed_run,
                                                    opencode_cli, None)
    dsh_id, _ = DshSession.import_rows(homes["dsh"], project, rows, "matrix-dsh-source", TITLE)
    kimi_id, _ = KimiSession.import_rows(homes["kimi"], project, rows, "matrix-kimi-source", TITLE)
    agy_id, _ = AgySession.import_rows(homes["agy"], project, rows, "matrix-agy-source", TITLE)
    agy_desktop_id, _ = AgySession.import_rows(homes["agy-desktop"], project, rows,
                                               "matrix-agy-desktop-source", TITLE, desktop=True)
    grok_id, _ = GrokSession.import_rows(homes["grok"], project, rows, "matrix-grok-source", TITLE)
    grok_app_id, _ = GrokAppHistory.import_rows(homes["grok-app"], project, rows,
                                                "matrix-grok-app-source", TITLE)
    gemini_id, gemini_path = GeminiSession.import_rows(homes["gemini"], project, rows, "matrix-gemini-source", TITLE)
    aider_id, _ = AiderSession.import_rows(homes["aider"], project, rows, "matrix-aider-source", TITLE)
    void_id, _ = VoidHistory.import_rows(homes["void"], project, rows, "matrix-void-source", TITLE)
    zcode_home = run_root / "source-homes" / "zcode"
    init_zcode_home(zcode_home)
    from zcode_history import ZCodeHistory
    zcode_id, _ = ZCodeHistory.import_rows(zcode_home, project, rows, "matrix-zcode-source", TITLE)
    homes["zcode"] = zcode_home
    from workbuddy_history import WorkBuddyHistory
    workbuddy_home = run_root / "source-homes" / "workbuddy"
    workbuddy_id, _ = WorkBuddyHistory.import_rows(
        workbuddy_home, project, rows, "matrix-workbuddy-source", TITLE)
    homes["workbuddy"] = workbuddy_home

    ids = {"claude-code": claude_id, "claude-desktop": claude_id,
           "codex": codex_id, "codex-desktop": codex_id,
           "opencode": opencode_id, "opencode-desktop": opencode_id,
           "dsh": dsh_id, "dsh-desktop": dsh_id,
           "kimi-code": kimi_id, "kimi-desktop": kimi_id,
           "agy": agy_id, "agy-desktop": agy_desktop_id, "grok": grok_id, "grok-app": grok_app_id,
           "gemini-cli": gemini_id, "aider": aider_id, "void": void_id, "zcode": zcode_id,
           "workbuddy": workbuddy_id}
    source_archives = {}
    # Ensure each seeded physical source really projects to the expected rows.
    for alias in aliases:
        source_format = SessionFlow.FORMATS[alias]
        if alias == "claude-code" or alias == "claude-desktop":
            raw = claude_path.read_bytes()
            native_hint = None
        elif source_format == "codex":
            with Codex(homes["codex"], 60) as codex:
                codex.call("thread/list", {})
                thread = codex.read(codex_id)
            raw, native_hint = Path(thread["path"]).read_bytes(), None
        elif source_format == "opencode":
            raw = OpenCodeSession.export_session(homes["opencode"], project, opencode_id,
                                                 opencode_cli).encode("utf-8")
            native_hint = None
        elif source_format == "dsh":
            path, _, _ = DshSession.source(homes["dsh"], dsh_id)
            raw, native_hint = path.read_bytes(), None
        elif source_format == "kimi":
            path, _, _ = KimiSession.source(homes["kimi"], kimi_id)
            raw, native_hint = SessionFlow.read(path, alias)
        elif source_format == "agy":
            alias_home = homes["agy-desktop"] if alias == "agy-desktop" else homes["agy"]
            native_id = agy_desktop_id if alias == "agy-desktop" else agy_id
            path, _, _ = AgySession.source(alias_home, native_id)
            raw, native_hint = AgySession.snapshot(path), None
        elif source_format == "aider":
            path, _, _ = AiderSession.source(homes["aider"], aider_id)
            raw, native_hint = path.read_bytes(), None
        elif source_format == "gemini":
            raw, native_hint = gemini_path.read_bytes(), None
        elif source_format == "void":
            raw, native_hint = VoidHistory.source(homes["void"], void_id)[0], void_id
        elif source_format == "zcode":
            raw, _, _ = ZCodeHistory.source(homes["zcode"], zcode_id)
            native_hint = None
        elif source_format == "workbuddy":
            raw, _, _ = WorkBuddyHistory.source(homes["workbuddy"], workbuddy_id)
            native_hint = None
        elif source_format == "grok-app":
            raw, _, _ = GrokAppHistory.source(homes["grok-app"], grok_app_id)
            native_hint = grok_app_id
        else:
            path, _, _ = GrokSession.source(homes["grok"], grok_id)
            raw, native_hint = path.read_bytes(), None
        native, records, opaque, bad = SessionFlow.parse(source_format, raw, native_hint)
        records = SessionFlow.portable_rows(source_format, records)
        if native != ids[alias] or canonical(records) != canonical(rows) or bad or opaque:
            raise RuntimeError(f"seeded source {alias} does not match the canonical fixture")
        if source_format == "grok":
            checkpoints = path.parent / "compaction_checkpoints"
            source_archives[alias] = {path.name: raw, **{
                file.relative_to(path.parent).as_posix(): file.read_bytes()
                for file in (*checkpoints.glob("*.json"),
                             path.with_name("summary.json"), path.with_name("chat_history.jsonl"))
            }}
        else:
            source_archives[alias] = raw
    return homes, {alias: ids[alias] for alias in aliases}, source_archives


def source_options(alias, home, session_id, project, opencode_cli, *, use_file=False):
    if alias == "workbuddy" and use_file:
        from workbuddy_history import WorkBuddyHistory
        return ["--from", alias, "--source-file", str(WorkBuddyHistory.path(home, session_id)),
                "--project", str(project)]
    args = ["--from", alias, "--session", session_id, "--source-home", str(home),
            "--project", str(project)]
    if alias in {"opencode", "opencode-desktop"}:
        args.extend(["--opencode-cli", str(opencode_cli)])
    return args


def source_key(alias):
    return STORAGE[alias]


def target_raw(target, receipt, target_home, project, opencode_cli, timeout):
    provider = receipt["provider"]
    session = receipt.get("sessionId") or receipt.get("threadId")
    source_format = SessionFlow.FORMATS[provider]
    if source_format == "void":
        return VoidHistory.source(target_home, session)[0], session
    if source_format == "grok-app":
        raw, _, _ = GrokAppHistory.source(target_home, session)
        return raw, session
    if source_format == "zcode":
        from zcode_history import ZCodeHistory
        raw, _, _ = ZCodeHistory.source(target_home, session)
        return raw, None
    if source_format == "workbuddy":
        from workbuddy_history import WorkBuddyHistory
        raw, _, _ = WorkBuddyHistory.source(target_home, session)
        return raw, None
    if source_format == "codex":
        path, _, _ = PortableMigration.codex_source(target_home, session, timeout)
        return path.read_bytes(), None
    if source_format == "opencode":
        raw = OpenCodeSession.export_session(target_home, project, session, opencode_cli)
        return raw.encode("utf-8"), None
    path = Path(receipt["path"])
    return SessionFlow.read(path, provider)


def verify_source_archive(receipt_path, source_alias, source_id):
    path = receipt_path.parent / "source" / "session.json"
    snapshot = SessionFlow.verify(path)
    if (snapshot["provider"], snapshot["native_session_id"]) != (source_alias, source_id):
        raise RuntimeError("source archive does not identify the original session and alias")
    return path.with_name(snapshot["raw_file"]).read_bytes()


def verify_repeat(command, case_root, project, receipt, baseline, reader):
    log = case_root / "repeat-transfer.json"
    existing = set((case_root / "operations").glob("transfer-*/target.json"))
    repeated = run_cli(command, project, safe_env(case_root / "default-codex"), log, timeout=600)
    new = set((case_root / "operations").glob("transfer-*/target.json")) - existing
    if repeated["returncode"] or len(new) != 1:
        raise RuntimeError(f"repeat transfer did not write a new receipt: {log}")
    second = json.loads(new.pop().read_bytes())
    identity = ("sessionId", "threadId")
    if any(second.get(key) != receipt.get(key) for key in identity) or reader(second) != baseline:
        raise RuntimeError(f"repeat transfer changed the target ID or native history: {log}")
    return str(log)


def assert_kimi_compaction(raw, expected_rows):
    records = [json.loads(line) for line in raw.splitlines() if line.strip()]
    checkpoints = [record for record in records
                   if record.get("type") == "context.apply_compaction"]
    expected = [row for row in expected_rows if row["kind"] == "compact"]
    if len(checkpoints) != len(expected) or len(expected) != 2:
        raise RuntimeError("Kimi target must contain both native compaction points")
    if [record.get("summary") for record in checkpoints] != [row["text"] for row in expected]:
        raise RuntimeError("Kimi native compaction summaries or order differ from the fixture")
    if [record.get("compactedCount") for record in checkpoints] != [14, 0]:
        raise RuntimeError("Kimi native compaction boundaries differ from the fixture")
    if any(record.get("agentId") != "main" for record in checkpoints):
        raise RuntimeError("Kimi native compaction points must belong to the main agent")
    append_records = [record for record in records
                      if record.get("type") == "context.append_message"]
    marker_text = next(row["text"] for row in expected if row["text"])
    if any("mindcoreCompact" in json.dumps(record, ensure_ascii=False)
           or marker_text in json.dumps(record, ensure_ascii=False)
           for record in append_records):
        raise RuntimeError("Kimi compact summary was duplicated as a message marker")


def verify_case(case, run_root, homes, source_ids, source_archives, expected_rows, project, opencode_cli,
                timeout=60):
    source_alias, target_alias = case["source"], case["target"]
    case_id = case["id"]
    case_root = run_root / "cases" / case_id
    target_home = case_root / "target-home"
    if target_alias != "grok-app":
        target_home.mkdir(parents=True, exist_ok=True)
    if target_alias == "zcode":
        init_zcode_home(target_home)
    codex_home = case_root / "codex-home"
    backup = case_root / "operations"
    source_home = homes[source_key(source_alias)]
    # OpenCode export uses a mutable SQLite/native store. Parallel matrix
    # cases must not share the seeded source DB: a per-case copy preserves the
    # same native ID and bytes while preventing competing export readers from
    # observing each other's transient state.
    if source_alias in {"opencode", "opencode-desktop"}:
        isolated_source = case_root / "source-home"
        shutil.copytree(source_home, isolated_source)
        source_home = isolated_source
    args = source_options(source_alias, source_home, source_ids[source_alias], project, opencode_cli,
                          use_file=(source_alias == "workbuddy"))
    command = [sys.executable, str(ROOT / "mindskiff.py"), "transfer", *args,
               "--to", target_alias, "--target-home", str(target_home),
               "--codex-home", str(codex_home), "--backup-dir", str(backup), "--timeout", str(timeout)]
    if target_alias in {"opencode", "opencode-desktop"}:
        command.extend(["--model", OPEN_CODE_MODEL, "--opencode-cli", str(opencode_cli)])
    elif source_alias in {"opencode", "opencode-desktop"}:
        command.extend(["--opencode-cli", str(opencode_cli)])
    run = run_cli(command, project, safe_env(case_root / "default-codex"), case_root / "transfer.json", timeout=600)
    if run["returncode"]:
        raise RuntimeError(f"transfer exited {run['returncode']}; see {case_root / 'transfer.json'}")
    receipts = list(backup.glob("transfer-*/target.json"))
    if len(receipts) != 1:
        raise RuntimeError(f"expected one transfer receipt, found {len(receipts)}")
    archived = verify_source_archive(receipts[0], source_alias, source_ids[source_alias])
    if source_alias == "grok":
        with ZipFile(BytesIO(archived)) as bundle:
            archived = {name: bundle.read(name) for name in bundle.namelist()}
    if archived != source_archives[source_alias]:
        raise RuntimeError("source archive differs from the native bytes captured before migration")
    receipt = json.loads(receipts[0].read_text(encoding="utf-8"))
    native_id = receipt.get("sessionId") or receipt.get("threadId")
    if not native_id:
        raise RuntimeError("target receipt omitted sessionId/threadId")
    raw, hint = target_raw(target_alias, receipt, target_home, project, opencode_cli, timeout)
    source_format = SessionFlow.FORMATS[target_alias]
    assertions = {}
    if source_format == "kimi":
        assert_kimi_compaction(raw, expected_rows)
        assertions["kimi-native-target-compaction"] = True
    observed_id, rows, opaque, bad = SessionFlow.parse(source_format, raw, hint)
    rows = SessionFlow.portable_rows(source_format, rows)
    if observed_id != native_id:
        raise RuntimeError(f"native target ID mismatch: receipt={native_id}, stored={observed_id}")
    if canonical(rows) != canonical(expected_rows):
        raise RuntimeError("native target rows differ in role, text, order, or compaction position")
    if bad or opaque:
        raise RuntimeError(f"target has invalid lines={bad!r}, opaque records={opaque}")
    repeat_log = verify_repeat(command, case_root, project, receipt, (raw, hint),
                               lambda result: target_raw(target_alias, result, target_home, project, opencode_cli, timeout))
    relation = ("same-alias-clone" if source_alias == target_alias else
                "same-storage-alias-variant" if STORAGE[source_alias] == STORAGE[target_alias] else
                "cross-storage")
    result = {"status": "PASS", "source": source_alias, "target": target_alias,
            "group": "clone" if source_alias == target_alias else "different-alias",
            "storageRelation": relation,
            "nativeSessionId": native_id, "recordCount": len(rows),
            "compactCount": sum(row["kind"] == "compact" for row in rows),
            "transferLog": str(case_root / "transfer.json"), "receipt": str(receipts[0]), "repeatLog": repeat_log}
    if assertions:
        result["assertions"] = assertions
    return result


def case_matrix():
    native = [{"source": source, "target": target,
               "group": "clone" if source == target else "different-alias",
               "storageRelation": ("same-alias-clone" if source == target else
                                   "same-storage-alias-variant" if STORAGE[source] == STORAGE[target] else
                                   "cross-storage"),
               "id": f"{source}__{target}"}
              for source in SOURCE_ALIASES for target in TARGET_ALIASES]
    return native


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--limit", type=int,
                        help=f"run only the first N cases; default runs all {len(SOURCE_ALIASES) * len(TARGET_ALIASES)}")
    parser.add_argument("--source", choices=SOURCE_ALIASES)
    parser.add_argument("--target", choices=TARGET_ALIASES)
    parser.add_argument("--timeout", type=int, default=60)
    args = parser.parse_args()
    if args.workers < 1 or args.timeout < 1 or (args.limit is not None and args.limit < 1):
        parser.error("workers, timeout, and limit must be positive")
    opencode_cli = Path(OpenCodeSession.executable(None, desktop=True)).resolve(strict=True)
    opencode_cli_alias = Path(OpenCodeSession.executable(None, desktop=False)).resolve(strict=True)
    run_root = matrix_run(ARTIFACT_ROOT)
    # Grok and Kimi encode the project path inside one directory segment. Keep
    # this stable workdir short to stay within Windows' native path limit.
    project = ARTIFACT_ROOT / "p"
    project.mkdir(parents=True, exist_ok=True)
    rows = fixture_rows()
    write_json(run_root / "fixture.json", {"title": TITLE, "turnsBeforeCheckpoint": 7,
                                           "turnsAfterCheckpoint": 1, "compactCount": 2,
                                           "checkpointAfterTurn": 7, "records": rows})
    homes, source_ids, source_archives = seed_sources(run_root, project, rows, opencode_cli)
    cases = [case for case in case_matrix()
             if (args.source is None or case["source"] == args.source)
             and (args.target is None or case["target"] == args.target)]
    if args.limit is not None:
        cases = cases[:args.limit]
    storage_edges = {(STORAGE[source], STORAGE[target])
                     for source in SOURCE_ALIASES for target in TARGET_ALIASES
                     if STORAGE[source] != STORAGE[target]}
    different_alias_pairs = sum(source != target for source in SOURCE_ALIASES for target in TARGET_ALIASES)
    clone_pairs = sum(source == target for source in SOURCE_ALIASES for target in TARGET_ALIASES)
    same_storage_alias_pairs = sum(source != target and STORAGE[source] == STORAGE[target]
                                    for source in SOURCE_ALIASES for target in TARGET_ALIASES)
    cross_storage_alias_pairs = sum(STORAGE[source] != STORAGE[target]
                                    for source in SOURCE_ALIASES for target in TARGET_ALIASES)
    report = {"runId": run_root.name, "startedAt": datetime.now(timezone.utc).isoformat(),
              "expectedCaseCount": len(SOURCE_ALIASES) * len(TARGET_ALIASES), "executedCaseCount": len(cases),
              "sourceAliases": SOURCE_ALIASES, "targetAliases": TARGET_ALIASES,
              "pairCounts": {"nativeOrderedAliasPairs": len(SOURCE_ALIASES) * len(TARGET_ALIASES),
                             "orderedDifferentAliasPairs": different_alias_pairs,
                             "sameAliasClonePairs": clone_pairs,
                             "distinctCrossStoragePairs": len(storage_edges),
                             "differentAliasSameStoragePairs": same_storage_alias_pairs,
                             "differentAliasCrossStoragePairs": cross_storage_alias_pairs},
              "opencodeCli": str(opencode_cli),
              "opencodeAliasCliProbe": {"cliAlias": str(opencode_cli_alias),
                                         "desktopAlias": str(opencode_cli),
                                         "sameExecutable": opencode_cli_alias == opencode_cli},
              "opencodeModel": OPEN_CODE_MODEL,
              "fixture": str(run_root / "fixture.json"), "results": []}
    write_json(run_root / "matrix.json", report)
    failures = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {}
        for case in cases:
            future = pool.submit(verify_case, case, run_root, homes, source_ids, source_archives, rows, project,
                                 opencode_cli, args.timeout)
            futures[future] = case
        for future in as_completed(futures):
            case = futures[future]
            try:
                item = future.result()
            except Exception as error:
                item = {"status": "FAIL", "source": case["source"], "target": case["target"],
                        "group": case["group"], "error": f"{type(error).__name__}: {error}"}
                failures.append(item)
            report["results"].append(item)
            write_json(run_root / "matrix.json", report)
            print(f"{item['status']} {item['source']} -> {item['target']}", flush=True)
    report["results"].sort(key=lambda item: (item["source"], item["target"]))
    counts = {group: {status: sum(item["group"] == group and item["status"] == status
                                  for item in report["results"])
                      for status in ("PASS", "FAIL")}
              for group in ("different-alias", "clone")}
    report.update(finishedAt=datetime.now(timezone.utc).isoformat(), counts=counts,
                  passCount=sum(item["status"] == "PASS" for item in report["results"]),
                  failCount=len(failures),
                  failures=failures)
    write_json(run_root / "matrix.json", report)
    print(json.dumps({"run": str(run_root), "pairCounts": report["pairCounts"],
                      "counts": counts,
                      "passCount": report["passCount"], "failCount": report["failCount"]},
                     ensure_ascii=False), flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())

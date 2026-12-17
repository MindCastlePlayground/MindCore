"""Exercise the public return command using isolated native session stores."""

import argparse
import base64
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from itertools import product
from pathlib import Path
from shutil import copytree

from claude_session import ClaudeSession
from local_agents import inventory
from mindskiff import Codex, PortableMigration
from opencode_session import OpenCodeSession
from grok_app import GrokAppHistory
from grok_session import GrokSession
from session_flow import SessionFlow
from acceptance_cases import STORAGE_ALIAS
from test_transfer_matrix import (
    ARTIFACT_ROOT, OPEN_CODE_MODEL, ROOT, STORAGE, canonical, fixture_rows, safe_env,
    matrix_run, run_cli, seed_codex, seed_sources, source_options, target_raw,
)
from test_zcode_store_fixture import init_zcode_home


CANONICAL = tuple(STORAGE_ALIAS.values())
RETURNABLE = tuple(alias for alias in CANONICAL if SessionFlow.FORMATS[alias] in {
    "claude", "codex", "opencode", *PortableMigration.RETURN_ADAPTERS,
})
DELTA = [
    {"id": "b-user", "kind": "message", "role": "user", "text": "合成目标续聊：更新交接号 R-8001。"},
    {"id": "b-assistant", "kind": "message", "role": "assistant", "text": "已记录交接号 R-8001。"},
    {"id": "b-summary", "kind": "compact", "role": None, "text": "交接号 R-8001 已替换旧编号。"},
    {"id": "b-next-user", "kind": "message", "role": "user", "text": "合成压缩后续聊：新库房编号 B-37。"},
    {"id": "b-next-assistant", "kind": "message", "role": "assistant", "text": "后续以 B-37 为准。"},
    {"id": "b-empty", "kind": "compact", "role": None, "text": ""},
]


def receipt(directory, topic):
    files = list(directory.glob(f"{topic}-*/target.json"))
    if topic == "return":
        # Both transfer and return use the shared Migration.run_dir naming.
        files = list(directory.glob("*/target.json"))
    if len(files) != 1:
        raise ValueError(f"expected one {topic} receipt, found {len(files)}")
    return files[0], json.loads(files[0].read_bytes())


def original(alias, home, session, project, cli, timeout):
    if alias == "grok-app":
        raw, _, _ = GrokAppHistory.source(home, session)
        return raw, session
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
    adapter = ClaudeSession if alias == "claude-code" else PortableMigration.FILE_ADAPTERS[SessionFlow.FORMATS[alias]]
    path, _, _ = adapter.source(home, session)
    if isinstance(path, bytes):
        return path, session
    return SessionFlow.read(path, alias)


def read_rows(alias, raw, hint, native_id):
    kind = SessionFlow.FORMATS[alias]
    session, rows, _, invalid = SessionFlow.parse(kind, raw, hint)
    if session != native_id or invalid:
        raise ValueError("native history has a mismatched session ID or invalid records")
    return canonical(SessionFlow.portable_rows(kind, rows))


def verify_grok_app_pair(home, session, expected_rows):
    raw, project, title = GrokAppHistory.source(home, session)
    snapshot = json.loads(raw)
    if not snapshot.get("cliSnapshot") or not snapshot.get("agentSessionId"):
        raise ValueError("Grok App journal lost its paired Grok CLI session")
    _, cli_rows, opaque, invalid = GrokSession.parse(
        base64.b64decode(snapshot["cliSnapshot"], validate=True), snapshot["agentSessionId"])
    if canonical(cli_rows) != canonical(expected_rows) or opaque or invalid:
        raise ValueError("Grok App and paired CLI journals differ after append")
    entry = GrokAppHistory.entry(home, session)
    if entry.get("title") != title or entry.get("agentSessionId") != snapshot["agentSessionId"]:
        raise ValueError("Grok App sidebar index no longer matches the paired session")
    return raw


def run_return(migration, root, project, timeout):
    command = [sys.executable, str(ROOT / "mindskiff.py"), "return", "--migration", str(migration),
               "--backup-dir", str(root / "operations"), "--timeout", str(timeout)]
    log = root / "return.json"
    result = run_cli(command, project, safe_env(root / "fallback"), log, timeout=300)
    if result["returncode"]:
        raise RuntimeError(f"return failed; {log}\n{result['stderr'][-700:]}")
    return result, log


def append_opencode(target_home, project, target_before, backup, cli, delta):
    original = json.loads(target_before)
    prefix = original["messages"].copy()
    backup.mkdir(parents=True)
    _, delta_file = OpenCodeSession.import_rows(backup / "delta-home", project, delta,
                                                f"matrix-target-delta-{len(prefix)}", "MindCore target delta",
                                                OPEN_CODE_MODEL, backup, cli)
    added = json.loads(delta_file.read_bytes())["messages"]
    last = max(message["time"]["created"] for message in prefix)
    for index, message in enumerate(added, 1):
        message["time"] = {key: last + index for key in message["time"]}
    original["messages"].extend(added)
    original["info"]["time"]["updated"] = last + len(added)
    fixture = backup / "target-with-delta.json"
    fixture.write_text(json.dumps(original, ensure_ascii=False), encoding="utf-8")

    # Arrange a settled native history using the supported import in a fresh
    # store. Replacing the isolated store avoids merging two exports with the
    # same session ID and does not simulate native queue consumption.
    # Import directly at the receipt's target home. On Windows the standalone
    # export may leave the freshly used directory briefly unavailable for rename.
    target_home.rename(backup / "pre-delta-target")
    env = OpenCodeSession._environment(target_home)
    OpenCodeSession._run(str(cli), env, ["session", "import", fixture, "--directory", project, "--standalone"], project)
    checked = OpenCodeSession.export_session(target_home, project, original["info"]["id"], cli)
    if json.loads(checked)["messages"][:len(prefix)] != prefix:
        raise ValueError("OpenCode target fixture changed its original native messages")
    return "opencode-native-export-import-fixture"


def append_target(alias, target_home, target_receipt, target_id, project, target_before, backup, timeout, cli, *, delta=DELTA):
    if alias == "codex":
        items = []
        for row in delta:
            role, text = (("user", ClaudeSession.compact_text(row["text"])) if row["kind"] == "compact"
                          else (row["role"], row["text"]))
            items.append({"type": "message", "role": role, "content": [{
                "type": "input_text" if role == "user" else "output_text", "text": text,
            }]})
        with Codex(target_home, timeout) as codex:
            codex.read(target_id)
            codex.call("thread/resume", {"threadId": target_id, "excludeTurns": True})
            codex.call("thread/inject_items", {"threadId": target_id, "items": items})
        return "codex-app-server-injection"
    if alias == "opencode":
        return append_opencode(target_home, project, target_before, backup, cli, delta)
    target_file = Path(target_receipt["path"])
    if alias == "grok-app":
        backup.mkdir(parents=True)
        GrokAppHistory.return_rows(target_file, GrokAppHistory.source(target_home, target_id)[0],
                                   target_id, delta, backup)
        return "grok-app-native-journal-fixture"
    if alias == "claude-code":
        tip = ClaudeSession.tip(target_before, target_id)
        with target_file.open("ab") as stream:
            stream.write(ClaudeSession.encode(ClaudeSession.entries(delta, target_id, project, tip)))
        return "claude-native-jsonl-fixture"
    backup.mkdir(parents=True)
    adapter = PortableMigration.RETURN_ADAPTERS[SessionFlow.FORMATS[alias]]
    adapter.return_rows(target_file, target_before, target_id, delta, backup)
    return f"{SessionFlow.FORMATS[alias]}-native-adapter-fixture"


def verify_opencode_queue(home, session, before, cli, project, timeout, batches=(DELTA,)):
    env = OpenCodeSession._environment(home)
    with OpenCodeSession._server(str(cli), env, project, timeout) as server:
        inbox = OpenCodeSession._request(server, timeout, f"/api/session/{session}/inbox")
        current = OpenCodeSession._request(server, timeout, f"/api/experimental/session/{session}/export?sanitize=false")
    if current["info"]["id"] != session or current["messages"] != json.loads(before)["messages"]:
        raise ValueError("OpenCode original ID or settled history changed on enqueue")
    if len(inbox) != len(batches):
        raise ValueError("Unexpected number of queued OpenCode inputs")
    for message, batch in zip(inbox, batches):
        payload = message.get("payload", message)
        if (message["type"] != "synthetic" or payload["metadata"].get("source") != SessionFlow.OPENCODE_RETURN
                or [tuple(row) for row in payload["metadata"]["rows"]] != canonical(batch)):
            raise ValueError("OpenCode persisted unexpected queued history")
    return inbox[-1]["id"]


def run_case(a, b, item, root, home, session, project, cli, rows, timeout, *, incremental=False):
    def read_origin():
        return original(a, home, session, project, cli, timeout)

    target_home = root / "target"
    if b == "zcode":
        init_zcode_home(target_home)
    command = [sys.executable, str(ROOT / "mindskiff.py"), "transfer",
               *source_options(a, home, session, project, cli), "--to", b,
               "--target-home", str(target_home), "--codex-home", str(root / "codex"),
               "--backup-dir", str(root / "operations"), "--timeout", str(timeout)]
    if b == "opencode":
        command += ["--model", OPEN_CODE_MODEL, "--opencode-cli", str(cli)]
    baseline = read_origin()
    if read_rows(a, *baseline, session) != canonical(rows):
        raise ValueError("source fixture differs before transfer")
    transfer_log = root / "transfer.json"
    transfer = run_cli(command, project, safe_env(root / "fallback"), transfer_log, timeout=300)
    if transfer["returncode"]:
        raise RuntimeError(f"transfer failed; {transfer_log}")
    receipt_path, target_receipt = receipt(root / "operations", "transfer")
    target_id = target_receipt.get("sessionId") or target_receipt["threadId"]
    item.update(originalSessionId=session, targetSessionId=target_id,
                forward={"receipt": str(receipt_path), "log": str(transfer_log)})

    def read_target():
        return target_raw(b, target_receipt, target_home, project, cli, timeout)

    target_before = read_target()
    if read_rows(b, *target_before, target_id) != canonical(rows):
        raise ValueError("target history differs before return")
    no_delta, log = run_return(receipt_path.parent, root / "no-delta", project, timeout)
    item["reverse"] = {"noDelta": str(log)}
    if ("外部会话没有新增正文或压缩记录" not in no_delta["stdout"] or
            read_origin() != baseline or read_target() != target_before):
        raise ValueError("no-delta return did not report the no-op or changed session history")
    item["assertions"]["no-target-delta"] = True

    item["targetDeltaMethod"] = append_target(
        b, target_home, target_receipt, target_id, project, target_before[0], root / "target-before", timeout, cli)
    target_with_delta = read_target()
    if read_rows(b, *target_with_delta, target_id) != canonical(rows + DELTA):
        raise ValueError("B native append did not produce the expected delta")
    if b == "grok-app":
        verify_grok_app_pair(target_home, target_id, rows + DELTA)
    _, log = run_return(receipt_path.parent, root / "return", project, timeout)
    item["reverse"]["append"] = str(log)
    back_path, back = receipt(root / "return" / "operations", "return")
    item["reverse"]["receipt"] = str(back_path)
    item["returnedSessionId"] = back.get("sessionId") or back.get("threadId")
    if item["returnedSessionId"] != session:
        raise ValueError("return receipt did not identify the original session")
    after = read_origin()
    if a == "opencode":
        queue_id = verify_opencode_queue(home, session, baseline[0], cli, project, timeout)
        if back.get("delivery") != {"state": "queued", "messageId": queue_id}:
            raise ValueError("receipt must identify the pending message in the original inbox")
        item["assertions"]["return-queued"] = True
    else:
        if read_rows(a, *after, session) != canonical(rows + DELTA):
            raise ValueError("original history differs after appending target delta")
        if a == "grok-app":
            verify_grok_app_pair(home, session, rows + DELTA)
        if a in {"codex", "claude-code", "dsh", "kimi-code", "gemini-cli", "aider", "workbuddy"} and not after[0].startswith(baseline[0]):
            raise ValueError("original native prefix was rewritten")
        item["assertions"]["return-id-and-delta"] = True
    _, log = run_return(receipt_path.parent, root / "repeat", project, timeout)
    item["reverse"]["repeat"] = str(log)
    if read_origin() != after:
        raise ValueError("repeated return changed original history")
    if a == "opencode" and verify_opencode_queue(home, session, baseline[0], cli, project, timeout) != queue_id:
        raise ValueError("repeated return replaced the original queued input")
    item["assertions"]["return-replay"] = True
    if read_target() != target_with_delta:
        raise ValueError("return changed target history")
    item["assertions"]["target-unchanged"] = True
    if not incremental:
        return
    more = [SessionFlow.row("later-q", "user", "第二次交接号是什么？"),
            SessionFlow.row("later-a", "assistant", "第二次交接号为 R-8002。")]
    append_target(b, target_home, target_receipt, target_id, project, target_with_delta[0],
                  root / "target-second", timeout, cli, delta=more)
    extended = read_target()
    expected = canonical(rows + DELTA + more)
    if read_rows(b, *extended, target_id) != expected:
        raise ValueError("second target fixture has unexpected content")
    previous = None
    for label in ("second", "repeat-second"):
        _, log = run_return(receipt_path.parent, root / label, project, timeout)
        item["reverse"][label] = str(log)
        _, result = receipt(root / label / "operations", "return")
        current = read_origin()
        if (result.get("sessionId") or result.get("threadId")) != session or read_target() != extended:
            raise ValueError("second return changed the original ID or target")
        if a == "opencode":
            second_id = verify_opencode_queue(home, session, baseline[0], cli, project, timeout, (DELTA, more))
            if second_id == queue_id or result["delivery"] != {"state": "queued", "messageId": second_id}:
                raise ValueError("second queued batch has wrong ID or delivery state")
        elif read_rows(a, *current, session) != expected:
            raise ValueError("second return lost or duplicated rows")
        if a == "grok-app":
            verify_grok_app_pair(home, session, rows + DELTA + more)
        if a in {"codex", "claude-code", "dsh", "kimi-code", "aider", "workbuddy"} and not current[0].startswith(after[0]):
            raise ValueError("second return rewrote previous bytes")
        if previous is not None and current != previous:
            raise ValueError("repeating second return changed original history")
        previous = current
        item["assertions"][label] = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all", action="store_true", help="include all canonical storage pairs, including clones")
    parser.add_argument("--source", choices=CANONICAL)
    parser.add_argument("--target", choices=CANONICAL)
    parser.add_argument("--local", action="store_true", help="only exercise locally installed storage pairs")
    parser.add_argument("--incremental", action="store_true", help="continue again and repeat the cumulative return")
    parser.add_argument("--timeout", type=int, default=60)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.timeout < 1 or args.workers < 1:
        parser.error("timeout and workers must be positive")
    if args.all or args.source or args.target:
        pairs = list(product((args.source,) if args.source else CANONICAL,
                             (args.target,) if args.target else CANONICAL))
    else:
        pairs = list(zip(CANONICAL, (*CANONICAL[1:], CANONICAL[0])))
    if args.local:
        installed = inventory()
        pairs = [(a, b) for a, b in pairs if a in installed and b in installed]
        if not pairs:
            parser.error("no installed pair in the selection")
    root = matrix_run(ARTIFACT_ROOT, "roundtrip")
    project = ARTIFACT_ROOT / "p"
    project.mkdir(parents=True, exist_ok=True)
    rows = fixture_rows()
    cli = Path(OpenCodeSession.executable(None, desktop=True)).resolve(strict=True)
    homes, ids, _ = seed_sources(root, project, rows, cli)
    def exercise(pair):
        a, b = pair
        item = {"source": a, "target": b, "assertions": {}, "status": "PASS"}
        if a not in RETURNABLE:
            item.update(status="BLOCKED", reason="original-ID return is unavailable for this source")
        else:
            # The append cases mutate A. Give each case an independent origin
            # and preserve the exact baseline in the shared seeded fixtures.
            case = root / f"{a}__{b}"
            try:
                home, session = homes[STORAGE[a]], ids[a]
                if a == "codex":
                    # The app server indexes absolute rollout paths, so seed a new home per pair.
                    home, session = seed_codex(case / "origin", project, homes["claude"], ids["claude-code"])
                else:
                    home = case / "origin"
                    copytree(homes[STORAGE[a]], home)
                run_case(a, b, item, case, home, session, project, cli, rows, args.timeout,
                         incremental=args.incremental)
            except Exception as error:
                item.update(status="FAIL", error=f"{type(error).__name__}: {error}")
        print(f"{item['status']} {a} -> {b}: {', '.join(item['assertions'])}", flush=True)
        return item

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(exercise, pairs))
    out = args.output or (root / "roundtrip.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"schema": "mindcore.roundtrip.v1", "results": results},
                              ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(out)
    return int(any(item["status"] == "FAIL" for item in results))


if __name__ == "__main__":
    raise SystemExit(main())

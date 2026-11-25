"""Exercise the public return command using isolated native session stores."""

import argparse
import json
import sys
from datetime import datetime, timezone
from itertools import product
from pathlib import Path
from shutil import copytree

from claude_session import ClaudeSession
from dsh_session import DshSession
from kimi_session import KimiSession
from mindcore import PortableMigration
from opencode_session import OpenCodeSession
from session_flow import SessionFlow
from test_transfer_matrix import (
    ARTIFACT_ROOT, OPEN_CODE_MODEL, ROOT, STORAGE, canonical, fixture_rows, safe_env,
    run_cli, seed_sources, source_options, target_raw,
)


CANONICAL = ("claude-code", "codex", "opencode", "dsh", "kimi-code", "agy", "grok")
RETURNABLE = CANONICAL[:5]
DELTA = [
    {"id": "b-user", "kind": "message", "role": "user", "text": "合成目标续聊：更新交接号 R-8001。"},
    {"id": "b-assistant", "kind": "message", "role": "assistant", "text": "已记录交接号 R-8001。"},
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
    if alias == "codex":
        path, _, _ = PortableMigration.codex_source(home, session, timeout)
        return path.read_bytes(), None
    if alias == "opencode":
        return OpenCodeSession.export_session(home, project, session, cli).encode("utf-8"), None
    adapter = {"claude-code": ClaudeSession, "dsh": DshSession, "kimi-code": KimiSession}[alias]
    path, _, _ = adapter.source(home, session)
    return SessionFlow.read(path, alias)


def read_rows(alias, raw, hint, native_id):
    kind = SessionFlow.FORMATS[alias]
    session, rows, _, invalid = SessionFlow.parse(kind, raw, hint)
    if session != native_id or invalid:
        raise ValueError("native history has a mismatched session ID or invalid records")
    return canonical(SessionFlow.portable_rows(kind, rows))


def run_return(migration, root, project, timeout):
    command = [sys.executable, str(ROOT / "mindcore.py"), "return", "--migration", str(migration),
               "--backup-dir", str(root / "operations"), "--timeout", str(timeout)]
    log = root / "return.json"
    result = run_cli(command, project, safe_env(root / "fallback"), log, timeout=300)
    if result["returncode"]:
        raise RuntimeError(f"return failed; {log}\n{result['stderr'][-700:]}")
    return result, log


def run_case(a, b, item, root, home, session, project, cli, rows, timeout):
    def read_origin():
        return original(a, home, session, project, cli, timeout)

    target_home = root / "target"
    command = [sys.executable, str(ROOT / "mindcore.py"), "transfer",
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

    # Claude's appendable JSONL stores genuine native-shaped user/assistant
    # rows. OpenCode's original queue is deferred until a subsequent turn.
    # Keep these fixture gaps visible instead of substituting a handoff prompt.
    if b != "claude-code" or a == "opencode":
        return
    target_file = Path(target_receipt["path"])
    tip = ClaudeSession.tip(target_file.read_bytes(), target_id)
    with target_file.open("ab") as stream:
        stream.write(ClaudeSession.encode(ClaudeSession.entries(DELTA, target_id, project, tip)))
    target_with_delta = read_target()
    if read_rows(b, *target_with_delta, target_id) != canonical(rows + DELTA):
        raise ValueError("B native append did not produce the expected delta")
    _, log = run_return(receipt_path.parent, root / "return", project, timeout)
    item["reverse"]["append"] = str(log)
    back_path, back = receipt(root / "return" / "operations", "return")
    item["reverse"]["receipt"] = str(back_path)
    item["returnedSessionId"] = back.get("sessionId") or back.get("threadId")
    after = read_origin()
    if item["returnedSessionId"] != session or read_rows(a, *after, session) != canonical(rows + DELTA):
        raise ValueError("original ID or history differs after appending target delta")
    if a in {"codex", "claude-code"} and not after[0].startswith(baseline[0]):
        raise ValueError("original native prefix was rewritten")
    item["assertions"]["return-id-and-delta"] = True
    _, log = run_return(receipt_path.parent, root / "repeat", project, timeout)
    item["reverse"]["repeat"] = str(log)
    if read_origin() != after:
        raise ValueError("repeated return changed original history")
    item["assertions"]["return-replay"] = True
    if read_target() != target_with_delta:
        raise ValueError("return changed target history")
    item["assertions"]["target-unchanged"] = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all", action="store_true", help="include all canonical storage pairs, including clones")
    parser.add_argument("--source", choices=CANONICAL)
    parser.add_argument("--target", choices=CANONICAL)
    parser.add_argument("--timeout", type=int, default=60)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.timeout < 1:
        parser.error("timeout must be positive")
    if args.all or args.source or args.target:
        pairs = list(product((args.source,) if args.source else CANONICAL,
                             (args.target,) if args.target else CANONICAL))
    else:
        pairs = list(zip(CANONICAL, (*CANONICAL[1:], CANONICAL[0])))
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    root = ARTIFACT_ROOT / f"roundtrip-{stamp}"
    project = ARTIFACT_ROOT / "p"
    project.mkdir(parents=True, exist_ok=True)
    rows = fixture_rows()
    cli = Path(OpenCodeSession.executable(None, desktop=True)).resolve(strict=True)
    homes, ids, _, _, _ = seed_sources(root, project, rows, cli)
    results = []
    # Codex indexes absolute rollout paths. Run its sole mutating pair after
    # every read-only probe of the isolated origin rather than copying its DB.
    pairs.sort(key=lambda pair: pair == ("codex", "claude-code"))
    for a, b in pairs:
        item = {"source": a, "target": b, "assertions": {}, "status": "PASS"}
        if a not in RETURNABLE:
            item.update(status="BLOCKED", reason="original-ID return is unavailable for this source")
        else:
            # The append cases mutate A. Give each case an independent origin
            # and preserve the exact baseline in the shared seeded fixtures.
            home = homes[STORAGE[a]]
            if b == "claude-code" and a not in {"opencode", "codex"}:
                home = root / f"{a}__{b}" / "origin"
                copytree(homes[STORAGE[a]], home)
            try:
                run_case(a, b, item, root / f"{a}__{b}", home, ids[a], project, cli, rows, args.timeout)
            except Exception as error:
                item.update(status="FAIL", error=f"{type(error).__name__}: {error}")
        results.append(item)
        print(f"{item['status']} {a} -> {b}: {', '.join(item['assertions'])}", flush=True)
    out = args.output or (root / "roundtrip.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"schema": "mindcore.roundtrip.v1", "results": results},
                              ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(out)
    return int(any(item["status"] == "FAIL" for item in results))


if __name__ == "__main__":
    raise SystemExit(main())

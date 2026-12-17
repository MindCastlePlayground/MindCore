"""Run isolated Go material checks for targets without a usable native protocol.

This verifies projected prompt material and a portable return loop. It does not
inject a request into, or resume, a desktop client's native UI/runtime.
"""

import argparse
from contextlib import closing
import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

import go_provider
import context_handoff
from agent_matrix import TEXT_PAIR_TARGETS
from compaction import summary_usage
from agy_session import AgySession
from claude_session import ClaudeSession
from dsh_session import DshSession
from mindskiff import PortableMigration
from session_flow import SessionFlow


ROOT = Path(__file__).resolve().parent
TARGETS = ("claude-code", "claude-desktop", "agy-desktop")
SUPPORTED = TARGETS + TEXT_PAIR_TARGETS + ("trae-ide",) + context_handoff.TARGETS
MODEL = "kimi-k3"
TIMEOUT = 90
_SAFE_GO_FAILURES = {
    "OPENCODE_GO_API_KEY is unavailable",
    "OpenCode Go returned invalid JSON",
    "OpenCode Go response is incomplete",
    "OpenCode Go response has an unsupported shape",
    "OpenCode Go timeout",
    "OpenCode Go connection failure",
}


def build_prompt(rows, challenge):
    """Build a prompt exclusively from portable rows and a synthetic challenge."""
    if not isinstance(rows, list) or not rows:
        raise ValueError("projected material is empty")
    if not isinstance(challenge, str) or not re.fullmatch(r"[A-Z0-9]{16}", challenge):
        raise ValueError("invalid synthetic challenge")
    material = [{key: row.get(key) for key in ("kind", "role", "text")} for row in rows]
    return (
        "Use only this synthetic conversation material. Answer the question by stating the docket token "
        "you find in the conversation and repeat the supplied one-time challenge exactly. "
        "Do not add other details.\nMATERIAL_JSON:\n"
        + json.dumps(material, ensure_ascii=False, separators=(",", ":"))
        + f"\nQUESTION: What is the docket token? One-time challenge: {challenge}"
    )


def check_response(text, docket_token, challenge):
    return (isinstance(text, str) and docket_token in text and challenge in text)


def _cli_env(root):
    env = os.environ.copy()
    for name in tuple(env):
        if name != "PATH" and re.search(r"(API.?KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL)", name, re.I):
            env.pop(name, None)
    env.update({
        "CLAUDE_CONFIG_DIR": str(root / "claude-config"),
        "DSH_HOME": str(root / "dsh-home"),
        "AGY_HOME": str(root / "agy-cli-home"),
        "MINDSKIFF_AIDER_HOME": str(root / "aider-home"),
        "GROK_HOME": str(root / "grok-home"),
        "GEMINI_CLI_HOME": str(root / "gemini-home"),
        "CODEX_HOME": str(root / "codex-home"),
    })
    return env


def _run_cli(root, project, env, *args):
    result = subprocess.run(
        [sys.executable, "-B", str(ROOT / "mindskiff.py"), *map(str, args)],
        cwd=project, env=env, capture_output=True, text=True, timeout=TIMEOUT,
        check=False,
    )
    if result.returncode:
        # Never expose captured output; CLI diagnostics can contain local paths or IDs.
        raise RuntimeError("MindSkiff isolated operation failed")
    return result


def _append_native_answer(target, receipt, raw, answer, work):
    session = receipt["sessionId"]
    path = Path(receipt["path"]).resolve(strict=True)
    if target in ("claude-code", "claude-desktop"):
        target_home = Path(receipt["path"]).parents[2]
        if not path.is_relative_to(target_home.resolve()):
            raise ValueError("Claude fixture escaped its isolated target home")
        tip = ClaudeSession.tip(raw, session)
        entries = list(ClaudeSession.entries([answer], session, Path(tip["cwd"]), tip))
        with path.open("ab") as stream:
            if raw and not raw.endswith(b"\n"):
                stream.write(b"\n")
            stream.write(ClaudeSession.encode(entries))
    else:
        target_home = path.parent.parent
        if not path.is_relative_to(target_home.resolve()):
            raise ValueError("Antigravity fixture escaped its isolated target home")
        backup = work / "native-append-backup"
        backup.mkdir(parents=True, exist_ok=True)
        AgySession.return_rows(path, raw, session, [answer], backup)


def _check_grok_prompts(target, receipt, expected):
    """Cross-check model messages against the UI projection before any Go call."""
    from cursor_state import _children, decode_head, payload
    from cursor_return import _composer
    from grok_agents_return import _state, _meta

    session = receipt["sessionId"]
    path = Path(receipt["path"])
    with closing(sqlite3.connect(path.as_uri() + "?immutable=1", uri=True)) as db:
        if target == "grok-agents":
            refs = _state(db, _meta(path.parent))[3]
        else:
            head = decode_head(_composer(db, session)["conversationState"])
            refs = [ref for kind, ref in _children("state", head) if kind == "*raw"]
        messages = []
        for ref in refs:
            blob, = db.execute("SELECT value FROM cursorDiskKV WHERE key=?", ("agentKv:blob:" + ref.hex(),)).fetchone()
            record = json.loads(payload(blob))
            is_summary = record.get("providerOptions", {}).get("cursor", {}).get("isSummary") is True
            messages.append((record["role"], record["content"], is_summary))
    if messages != [("user", r["text"], True) if r["kind"] == "compact" else
                    (r["role"], [{"type": "text", "text": r["text"]}], False) for r in expected]:
        raise RuntimeError("Grok Build model messages differ from the synthetic fixture")


def _ask(prompt):
    try:
        return go_provider.complete(prompt, model=MODEL, session_id="mindskiff-material:" + uuid.uuid4().hex,
                                    max_tokens=1536, timeout=TIMEOUT)
    except RuntimeError as error:
        message = str(error)
        if message in _SAFE_GO_FAILURES or re.fullmatch(r"OpenCode Go returned HTTP [0-9]{3}", message):
            raise SafeGoFailure(message) from None
        raise


def _context_questions(folder, receipt, challenge):
    _, code = context_handoff.read_context(folder, receipt)
    attachment = (folder / "context.txt").read_bytes().decode("utf-8")
    prompt = attachment + "\n用户：" + receipt["openingPrompt"]
    first = _ask(prompt)
    if first["text"].strip() != code:
        raise RuntimeError("Go response did not match the exact handoff code")
    question = f"只输出历史中的 DOCKET 编号和本轮校验串 {challenge}，用空格分隔。"
    # Replay the actual text and first answer in a separate stateless request.
    completion = _ask(prompt + "\n助手：" + code + "\n用户：" + question)
    return first, question, completion


def _gemini_export(project, receipt, handshake, question, answer):
    chat = uuid.uuid4().hex
    export = project / "MyActivity.json"
    turns = [(receipt["openingPrompt"], handshake), (question, answer)]
    activities = [
        {"titleUrl": f"https://gemini.google.com/app/{chat}", "time": f"2026-01-01T00:00:0{i}Z",
         "details": [{"name": "Request", "value": q}, {"name": "Response", "value": a}]}
        for i, (q, a) in enumerate(turns)
    ]
    export.write_text(json.dumps(activities, ensure_ascii=False), encoding="utf-8")
    return export, chat


def _one_target(root, target, compact="none"):
    work = root / target
    project = work / "project"
    dsh_home = work / "dsh-home"
    target_home = work / "target-home"
    operations = work / "operations"
    for directory in (project, dsh_home, target_home, operations):
        directory.mkdir(parents=True, exist_ok=True)

    if target == "grok-ide":
        from test_cursor_archive import native_fixture
        target_home, *_ = native_fixture(target_home)
        workspace = target_home / "User/workspaceStorage/workspace-fixture/workspace.json"
        workspace.write_text(json.dumps({"folder": project.as_uri()}), encoding="utf-8")

    challenge = secrets.token_hex(8).upper()
    docket_token = "DOCKET-" + secrets.token_hex(5).upper()
    rows = [
        {"id": "synthetic-user", "kind": "message", "role": "user",
         "text": f"Synthetic docket token: {docket_token}. No real user data."},
        {"id": "synthetic-assistant", "kind": "message", "role": "assistant",
         "text": "This isolated fixture contains only generated acceptance material."},
    ]
    options = []
    if compact != "none":
        rows[0]["text"] += " Test padding." * 1000
        options = ["--compact", compact, "--compact-provider", "opencode-go", "--compact-model", MODEL,
                   "--compact-require", docket_token, "--keep-recent", "0", "--context-window", "8192",
                   "--reserve-tokens", "4096", "--compact-window", "16384"]
    source_id, _ = DshSession.import_rows(dsh_home, project, rows, "go-material:" + uuid.uuid4().hex,
                                          "Synthetic Go material fixture")
    source_path, _, _ = DshSession.source(dsh_home, source_id)
    original = source_path.read_bytes()
    env = _cli_env(work)
    if options:
        env["OPENCODE_GO_API_KEY"] = go_provider.api_key()
    transfer_dir = operations / "transfer"
    transfer_dir.mkdir()
    destination = ["--manual-chat-file"] if target == "trae-ide" else ["--target-home", target_home]
    context = target in context_handoff.TARGETS
    if context:
        destination = ["--manual-context"]
    _run_cli(work, project, env, "transfer", "--from", "dsh", "--session", source_id,
             "--source-home", dsh_home, "--project", project, "--to", target,
             *destination, "--title", "Synthetic Go material fixture",
             "--backup-dir", transfer_dir, *options)
    env.pop("OPENCODE_GO_API_KEY", None)
    receipts = list(transfer_dir.glob("transfer-*/target.json"))
    if len(receipts) != 1:
        raise RuntimeError("isolated transfer receipt missing or ambiguous")
    receipt = json.loads(receipts[0].read_bytes())
    locator = receipt.get("returnPoint")
    can_return = not context or target == "gemini-app"
    if bool(locator) != can_return:
        raise RuntimeError("isolated transfer return point unavailable")

    material = PortableMigration.target_history(receipt, locator, TIMEOUT)
    if options:
        plan = receipt["compaction"]
        if (len(material) != 1 or material[0]["kind"] != "compact" or docket_token not in material[0]["text"]
                or plan["agent"] != ("dsh" if compact == "before" else target)
                or plan["provider"] != "opencode-go" or plan["mode"] != compact
                or not plan["sourceBudget"] > plan["targetHistoryBudget"] >= plan["projectedBudget"]
                or (receipts[0].parent / "incoming.json").exists() != (compact == "after")):
            raise RuntimeError("invalid synthetic summary projection")
    elif [tuple(row.get(key) for key in ("kind", "role", "text")) for row in material] != [
        tuple(row[key] for key in ("kind", "role", "text")) for row in rows
    ]:
        raise RuntimeError("target projection differs from synthetic source material")
    if target == "trae-ide":
        if (receipt.get("delivery") != "manual-chat-file" or
                Path(receipt["path"]).resolve(strict=True) != receipts[0].parent / "chat.json"):
            raise RuntimeError("invalid isolated handoff file")
    elif target in TEXT_PAIR_TARGETS:
        _check_grok_prompts(target, receipt, material)
    if context:
        first, question, completion = _context_questions(receipts[0].parent, receipt, challenge)
    else:
        completion = _ask(build_prompt(material, challenge))
    answer_text = completion["text"].strip()
    if not check_response(answer_text, docket_token, challenge):
        raise RuntimeError("Go response did not recover both synthetic answer markers")
    evidence = {"target": target, "model": completion.get("model", MODEL), "material_rows": len(material),
                "tokens": completion.get("usage", {}).get("total_tokens")}
    if options:
        evidence.update(compact=compact, summary=summary_usage(plan["calls"]),
                        history_budget=plan["targetHistoryBudget"], source_cost=plan["sourceBudget"],
                        projected_cost=plan["projectedBudget"])
    if context:
        evidence.update(delivery="manual-context", native_answer_rows=0,
                        handshake_tokens=first.get("usage", {}).get("total_tokens"))
        if source_path.read_bytes() != original:
            raise RuntimeError("material preparation modified the source")
        if not can_return:
            return dict(evidence, delta_rows=0, return_supported=False)
    answer = {"id": "synthetic-go-answer", "kind": "message", "role": "assistant", "text": answer_text}
    delta = [answer]
    return_input = []
    if target in TEXT_PAIR_TARGETS or target == "trae-ide":
        delta.insert(0, SessionFlow.row("synthetic-go-question", "user",
                                       f"What is the docket token? One-time challenge: {challenge}"))
    if context:
        delta.insert(0, SessionFlow.row("synthetic-go-question", "user", question))
        export, chat = _gemini_export(project, receipt, first["text"], question, answer_text)
        return_input = ["--chat-export", export, "--takeout-chat", chat]
        after_material, _ = context_handoff.takeout_history(receipts[0].parent, receipt, export, chat)
    elif target == "trae-ide":
        # Simulate a separate re-export. Never modify the original handoff.
        export = project / "continued.chat.json"
        payload = json.loads(Path(receipt["path"]).read_bytes())
        payload["requests"].append({"requestId": str(uuid.uuid4()), "message": delta[0]["text"],
                                    "response": [{"value": answer_text, "isTrusted": False}]})
        export.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return_input = ["--chat-export", export]
        after_material, _ = PortableMigration.chat_delta_source(
            argparse.Namespace(chat_export=export, migration=receipts[0].parent), receipt)
    elif target in TEXT_PAIR_TARGETS:
        path = Path(receipt["path"]).resolve(strict=True)
        if not path.is_relative_to(target_home.resolve()):
            raise ValueError("Grok Build fixture escaped its isolated target home")
        if target == "grok-agents":
            from grok_agents_return import append_rows
            append_rows(target_home, receipt["sessionId"], delta)
        else:
            from cursor_return import _append
            with closing(sqlite3.connect(path)) as db, db:
                _append(db, receipt["sessionId"], delta)
        _check_grok_prompts(target, receipt, material + delta)
    else:
        target_raw, _ = SessionFlow.read(Path(receipt["path"]), target)
        _append_native_answer(target, receipt, target_raw, answer, work)
    if not return_input:
        after_material = PortableMigration.target_history(receipt, locator, TIMEOUT)
    shape = lambda items: [tuple(row.get(key) for key in ("kind", "role", "text")) for row in items]
    if shape(after_material[:len(material)]) != shape(material) or shape(after_material[len(material):]) != shape(delta):
        raise RuntimeError("Go answer was not present in projected target history")

    for _ in range(2):
        _run_cli(work, project, env, "return", "--migration", receipts[0].parent, *return_input,
                 "--backup-dir", operations, "--timeout", TIMEOUT)
    returned = source_path.read_bytes()
    parsed_id, returned_rows, _, invalid = SessionFlow.parse("dsh", returned, source_id)
    if (parsed_id != source_id or invalid or shape(returned_rows[:len(rows)]) != shape(rows)
            or shape(returned_rows[len(rows):]) != shape(delta)):
        raise RuntimeError("returned DSH session failed ID, prefix, or delta verification")
    if returned == original:
        raise RuntimeError("return did not change the isolated DSH source")
    native_backups = [path for path in operations.rglob(DshSession.LOG_NAME)
                      if path != source_path and path.read_bytes() == original]
    if not native_backups:
        raise RuntimeError("exact original DSH bytes were not retained by return")
    target_after_return = Path(receipt["path"]).read_bytes()
    _run_cli(work, project, env, "return", "--migration", receipts[0].parent, *return_input,
             "--backup-dir", operations, "--timeout", TIMEOUT)
    if source_path.read_bytes() != returned or Path(receipt["path"]).read_bytes() != target_after_return:
        raise RuntimeError("repeated return changed an already completed history")
    return {**evidence, "delta_rows": len(delta),
            **({"delivery": receipt["delivery"], "simulated_reexport": True, "native_answer_rows": 0}
               if return_input else {"native_answer_rows": 1}),
            "exact_source_backup": True, "idempotent_return": True}


def run_material_checks(targets=TARGETS, compact="none"):
    if not targets or any(target not in SUPPORTED for target in targets):
        raise ValueError("unsupported material target")
    if compact != "none" and (len(targets) != 1 or targets[0] not in (*TEXT_PAIR_TARGETS, "trae-ide", *context_handoff.TARGETS)
                             or compact not in ("before", "after")):
        raise ValueError("compact material check requires a single Grok Build or manual handoff target")
    base = ROOT / ".mindskiff" / "live" / "go-material"
    base.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="run-", dir=base) as temporary:
        root = Path(temporary)
        return [_one_target(root, target, compact) for target in targets]


class SafeGoFailure(RuntimeError):
    """An allowlisted provider diagnostic that contains no request data."""


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="perform explicit live Go material checks")
    parser.add_argument("--compact", choices=("none", "before", "after"), default="none",
                        help="add a billed Go summary for a single Grok Build or manual handoff target")
    parser.add_argument("--target", choices=SUPPORTED, action="append",
                        help="run one isolated target; repeat to select several (default: Claude CLI/Desktop and Antigravity Desktop)")
    args = parser.parse_args(argv)
    if not args.run:
        parser.error("live Go calls require explicit --run")
    try:
        results = run_material_checks(args.target or TARGETS, args.compact)
    except SafeGoFailure as error:
        print(f"Go material acceptance failed ({error})", file=sys.stderr)
        return 1
    except Exception as error:
        # Keep exception text private: it can contain generated IDs or local paths.
        print(f"Go material acceptance failed ({type(error).__name__})", file=sys.stderr)
        return 1
    for result in results:
        print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

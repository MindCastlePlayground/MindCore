"""Opt-in synthetic DSH -> ZCode CLI -> OpenCode Go -> DSH replay check.

Requires the ZCode 3.14.5 or 4.2.0 runtime and an OpenCode Go credential in the
parent environment. ZCode receives only a random loopback test token; the Go
credential is used by this Python process and is never passed to the CLI.
"""

from __future__ import annotations

import argparse
import json
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import go_provider
from dsh_session import DshSession
from session_flow import SessionFlow
from zcode_history import ZCodeHistory
import zcode_runtime


ROOT = Path(__file__).resolve().parent
ACK = "I will remember it."
PROMPT = "MindCore checkpoint. Remember this code for later: {marker}"
QUESTION = "Which checkpoint code did I ask you to remember? Reply with just the code."
DISALLOWED = "Bash Read Write WebFetch WebSearch Edit AskUserQuestion Task ExitPlanMode"


def _plain(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(_plain(item) for item in value)
    if isinstance(value, dict):
        return str(value.get("text", value.get("content", "")))
    return ""


class Gateway(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_POST(self):
        state = self.server
        if (self.server.server_address[0] != "127.0.0.1" or self.path != "/v1/chat/completions"
                or self.headers.get("Authorization") != "Bearer " + state.local_token):
            return self.send_error(403)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size < 1_000_000:
                return self.send_error(400)
            request = json.loads(self.rfile.read(size))
            messages = request["messages"]
            # Confirm the imported source user row, ACK, and the new CLI prompt
            # were all sent in order. Ignore system/developer context for this
            # assertion, and never forward it to Go.
            rows = [(m.get("role"), _plain(m.get("content"))) for m in messages
                    if isinstance(m, dict) and m.get("role") in {"user", "assistant"}]
            expected = state.expected
            match_index = 0
            for row in rows:
                role, text = expected[match_index]
                if row[0] == role and text in row[1]:
                    match_index += 1
                    if match_index == len(expected):
                        break
            matched = match_index == len(expected)
            if request.get("model") != state.model or not matched:
                state.rejected = True
                return self.send_error(422)
            with state.lock:
                if state.called:
                    return self.send_error(409)
                state.called = True
            # Deliberately construct the only Go payload from the
            # approved synthetic rows, excluding all other CLI context.
            approved = "\n".join(f"{role}: {text}" for role, text in expected)
            result = go_provider.complete(approved, model=state.model, session_id=state.session,
                                          max_tokens=512)
            reply = result["text"].strip()
            print("Go usage", result["usage"], flush=True)
            state.reply = reply
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            completion_id = "chatcmpl-" + secrets.token_hex(12)
            for delta, finish in [({"role": "assistant", "content": reply}, None), ({}, "stop")]:
                event = {"id": completion_id, "object": "chat.completion.chunk",
                         "created": int(time.time()), "model": state.model,
                         "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
                self.wfile.write(("data: " + json.dumps(event) + "\n\n").encode())
            self.wfile.write(b"data: [DONE]\n\n")
        except (KeyError, TypeError, ValueError, RuntimeError):
            state.failed = True
            self.send_error(502)


def _event_values(line):
    try:
        value = json.loads(line)
    except json.JSONDecodeError:
        return None, None
    if not isinstance(value, dict):
        return None, None
    return value.get("sessionId"), value.get("response")


def dispatch_pair(root, project, home, gateway, marker, *, agent="zcode", acp_env=None):
    from mindskiff_mcp import Jobs, Server

    config = root / "settings.json"
    if agent == "opencode-desktop":
        assert acp_env and acp_env.get("OPENCODE_DB") == str(home / "db" / "opencode.db")
        settings = {"env": acp_env, "omit_env": ["ALL_PROXY"]}
        selection = {"model": "local/" + gateway.model}
    elif acp_env is not None:
        assert agent in {"kimi-desktop", "dsh-desktop"}
        settings = {"env": acp_env, "omit_env": ["ALL_PROXY", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
                                                 "XDG_CACHE_HOME", "XDG_STATE_HOME"]}
        # DSH advertises the fixture provider but still defaults to deepseek-official
        # for new ACP sessions. The native option value is a serialized pair.
        selection = ({"model": json.dumps(["mindcore-fixture", gateway.model], separators=(",", ":"))}
                     if agent == "dsh-desktop" else {})
    else:
        assert agent in {"zcode", "workbuddy"}
        settings = {"home": str(home)}
        selection = {"model": ("mindcore/" if agent == "zcode" else "") + gateway.model}
    config.write_text(json.dumps({"agents": {agent: settings}}), encoding="utf-8")
    jobs = Jobs(root / "jobs.sqlite")
    server = Server(jobs, config, [project])
    caller = agent + "-test"

    def send(history, prompt, **params):
        gateway.expected = [*history, ("user", prompt)]
        gateway.called = gateway.failed = gateway.rejected = False
        gateway.reply = None
        job_id = server.dispatch(dict(agent=agent, prompt=prompt, cwd=str(project),
                                      caller=caller, **params))["job_id"]
        print("Waiting for", agent, params["mode"], job_id, flush=True)
        until = time.monotonic() + 240
        while time.monotonic() < until:
            item = jobs.snapshot(job_id)
            if item["status"] in jobs.TERMINAL:
                break
            time.sleep(.5)
        assert item["status"] == "completed", (item["status"], item["message"])
        assert gateway.called and not gateway.failed and not gateway.rejected
        assert item["reply"] == gateway.reply and item["session_id"]
        assert [j["job_id"] for j in jobs.inbox(caller)] == [job_id]
        jobs.ack(caller, job_id)
        assert not jobs.inbox(caller)
        return item

    prompt = PROMPT.format(marker=marker) + " Reply only OK."
    first = send([], prompt, mode="new", **selection)
    assert first["reply"].strip().rstrip(".").lower() == "ok"
    second = send([("user", prompt), ("assistant", first["reply"])], QUESTION,
                  mode="resume", resume_job_id=first["job_id"])
    assert second["session_id"] == first["session_id"] and second["reply"] == marker
    print("PASS", agent, "background new, resume, inbox and ack", flush=True)
    return second["session_id"]


def resume_cli(home, project, session, marker):
    completed = subprocess.run(
        [*zcode_runtime.command(home), "--prompt", QUESTION, "--mode", "plan", "--cwd", str(project),
         "--resume", session, "--surface", "desktop", "--output-format", "stream-json",
         "--disallowed-tools", DISALLOWED],
        cwd=project, env=zcode_runtime.environment(home), capture_output=True, text=True, timeout=300, check=False)
    if completed.returncode:
        raise RuntimeError(f"ZCode CLI exited with status {completed.returncode}")
    events = [_event_values(line) for line in completed.stdout.splitlines()]
    assert {sid for sid, _ in events if sid} == {session}, "ZCode did not resume the imported ID"
    response = "".join(text for _, text in events if isinstance(text, str))
    assert marker in response, "ZCode stream-json response omitted the synthetic code"


def run(*, model="kimi-k3", summary_only=False, dispatch=False, desktop=False):
    (ROOT / ".mindskiff").mkdir(exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="zcode-replay-", dir=ROOT / ".mindskiff"))
    print(f"Isolated fixture: {root}", flush=True)
    project = root / "project"
    project.mkdir()
    home = root / "profile" / ".zcode"
    home.mkdir(parents=True)
    marker = "MC" + secrets.token_hex(8).upper()
    source_question = PROMPT.format(marker=marker)
    dsh_home = root / "dsh"
    sid, source = DshSession.import_rows(
        dsh_home, project,
        [dict(role="user", kind="message", text=source_question, id="1"),
         dict(role="assistant", kind="message", text=ACK, id="2")], "zcode-replay-synthetic",
        "ZCode replay fixture")
    baseline = source.read_bytes()
    extra = (["--compact", "after", "--compact-provider", "opencode-go", "--compact-model", model,
              "--keep-recent", "0"] if summary_only else [])

    migration_root = root / "migrations"
    transfer = subprocess.run(
        [sys.executable, "-B", str(ROOT / "mindskiff.py"), "transfer", "--from", "dsh",
         "--session", sid, "--source-home", str(dsh_home), "--to", "zcode",
         "--target-home", str(home), "--project", str(project), "--model", "mindcore/kimi-k3",
         "--backup-dir", str(migration_root), *extra],
        cwd=project, capture_output=True, text=True, timeout=120, check=False)
    if transfer.returncode:
        raise RuntimeError(f"MindCore ZCode import exited with status {transfer.returncode}")
    migration, = migration_root.glob("transfer-*/target.json")
    info = json.loads(migration.read_bytes())
    target_session = info["sessionId"]
    initial = ZCodeHistory.parse(ZCodeHistory.source(home, target_session)[0], target_session)[1]
    assert info["returnPoint"]["rowCount"] == len(initial)
    if summary_only:
        assert len(initial) == 1 and initial[0]["kind"] == "compact" and marker in initial[0]["text"]
        print("Summary usage", [c.get("usage") for c in info["compaction"]["calls"]], flush=True)
        history = [("assistant", ZCodeHistory.SUMMARY + "\n" + initial[0]["text"])]
    else:
        history = [("user", source_question), ("assistant", ACK)]

    # This token is random, local to this temporary profile, and accepted only
    # by the loopback gateway below. Never inherit Go or unrelated API keys.
    local_token = secrets.token_urlsafe(32)
    config_path = home / "v2" / "provider_config.json"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps({"schemaVersion": 1, "config": {
        "providerConfigRules": {"providerRules": [{
            "providerId": "mindcore", "providerName": "MindCore",
            "config": {"group": "standard-personal",
                       "access": {"type": "api-key", "apiKey": local_token},
                       "api": {"type": "openai-chat-completions", "baseUrl": ""},
                       "personalModelIds": [model]},
        }]},
        "modelConfigRules": {"providerModelRules": [], "manualProviderModelRules": []},
        "defaultModelSelection": {"providerId": "mindcore", "modelId": model},
    }}), encoding="utf-8")

    with ThreadingHTTPServer(("127.0.0.1", 0), Gateway) as server:
        server.local_token = local_token
        server.expected = history + [("user", QUESTION)]
        server.model = model
        server.session = target_session
        server.called = server.rejected = server.failed = False
        server.reply = None
        server.lock = threading.Lock()
        threading.Thread(target=server.serve_forever, daemon=True).start()
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["config"]["providerConfigRules"]["providerRules"][0]["config"]["api"]["baseUrl"] = (
            f"http://127.0.0.1:{server.server_port}/v1")
        config_path.write_text(json.dumps(config), encoding="utf-8")
        try:
            if dispatch:
                code = "MC" + secrets.token_hex(8).upper()
                delegated = dispatch_pair(root, project, home, server, code)
                if desktop:
                    from test_zcode_window import show_delegated
                    show_delegated(root, home, project, delegated, QUESTION, code)
                return
            if desktop:
                from test_zcode_window import replay
                replay(root, home, project, target_session, QUESTION, marker, summary_only)
            else:
                resume_cli(home, project, target_session, marker)
            if not server.called or server.failed or server.rejected:
                raise AssertionError("ZCode did not submit the validated history to the loopback Go gateway")
            raw, _, _ = ZCodeHistory.source(home, target_session)
            _, records, _, invalid = ZCodeHistory.parse(raw, target_session)
            assert not invalid
            rows = [(row["role"], row["text"]) for row in records]
            assert records[:len(initial)] == initial
            assert rows[len(initial):] == [("user", QUESTION), ("assistant", marker)]
            assert server.reply == marker, "OpenCode Go did not return the DSH-only random code"
        finally:
            server.shutdown()

    def return_rows():
        result = subprocess.run(
            [sys.executable, "-B", str(ROOT / "mindskiff.py"), "return", "--migration", str(migration.parent),
             "--backup-dir", str(root / "return-backups")],
            cwd=project, capture_output=True, text=True, timeout=120, check=False)
        if result.returncode:
            raise RuntimeError(f"MindCore DSH return exited with status {result.returncode}")

    return_rows()
    returned = source.read_bytes()
    assert returned.startswith(baseline)
    expected = [("user", source_question), ("assistant", ACK), ("user", QUESTION), ("assistant", marker)]
    records = SessionFlow.projection(returned, "dsh", sid)["records"]
    assert [(row["role"], row["text"]) for row in records] == expected
    return_rows()
    assert source.read_bytes() == returned
    entry = "Desktop" if desktop else "CLI --resume"
    result = f"PASS DSH -> ZCode {entry} -> OpenCode Go -> DSH; repeat unchanged"
    print(result, "summary" if summary_only else "full", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-go", action="store_true", help="opt in to a real OpenCode Go call")
    parser.add_argument("--go-model", required=True, choices=["kimi-k3"])
    parser.add_argument("--summary-only", action="store_true", help="bill Go for one receiving-side summary as well")
    parser.add_argument("--dispatch", action="store_true", help="test background new and resume with two Go calls")
    parser.add_argument("--desktop", action="store_true", help="open and restart ZCode Desktop 4.2.0 (Chinese, Windows)")
    args = parser.parse_args()
    if not args.run_go:
        parser.error("pass --run-go to opt in to the OpenCode Go call")
    if args.dispatch and args.summary_only:
        parser.error("--dispatch and --summary-only are separate scenarios")
    run(model=args.go_model, summary_only=args.summary_only, dispatch=args.dispatch, desktop=args.desktop)

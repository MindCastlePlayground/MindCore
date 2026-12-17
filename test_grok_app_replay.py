"""Opt-in Grok App integration. Real Go billing for synthetic prompts only."""

import argparse
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

import grok_app_runner as runner
from dsh_session import DshSession
from grok_app import GrokAppHistory
from mindskiff_mcp import Jobs, Server
from session_flow import SessionFlow
from test_grok_app_desktop import ROOT, isolated_env, ensure_app_closed
from test_grok_app_runner import Store
from test_void_desktop import ACK, Chat, PROMPT


def dispatch_pair(root, project, home, gateway, code):
    settings = root / "runner.json"
    settings.write_text(json.dumps({"agents": {"grok-app": {"home": str(home)}}}), encoding="utf-8")
    jobs = Jobs(root / "jobs.sqlite")
    server = Server(jobs, settings, [project])
    caller = "synthetic-grok-app"

    def send(history, prompt, **options):
        gateway.history, gateway.prompt = history, prompt
        gateway.called, gateway.reply = False, None
        task = server.dispatch(
            dict(agent="grok-app", prompt=prompt, cwd=str(project), caller=caller, **options)
        )
        key = task["job_id"]
        print("Waiting for Grok App", options["mode"], flush=True)
        until = time.monotonic() + 85
        while time.monotonic() < until:
            item = jobs.snapshot(key)
            if item["status"] in jobs.TERMINAL:
                break
            time.sleep(0.5)
        assert item["status"] == "completed", (item["status"], item["message"])
        assert gateway.called and gateway.reply == item["reply"] and item["session_id"]
        assert [j["job_id"] for j in jobs.inbox(caller)] == [key]
        jobs.ack(caller, key)
        assert not jobs.inbox(caller)
        return item

    prompt = "MindCore checkpoint\nRemember this code for later: " + code + ". Reply only OK."
    first = send([], prompt, mode="new")
    assert first["reply"].strip().rstrip(".").lower() == "ok"
    other = send(
        [("user", prompt), ("assistant", first["reply"])],
        PROMPT,
        mode="resume",
        resume_job_id=first["job_id"],
    )
    assert other["session_id"] == first["session_id"] and other["reply"] == code
    print("PASS Grok App new, resume by job ID, inbox, acknowledgement", flush=True)
    return other["session_id"]


def via_aider(root, project, home, sid, history, code, gateway, incremental=False):
    """Send only the summary to Aider and test a fresh fact on return."""
    import aider_runner
    from agent_runner import Runner

    backup = root / "reverse"

    def cli(*args):
        subprocess.run([sys.executable, "-B", ROOT / "mindskiff.py", *args, "--backup-dir", backup],
                       cwd=project, check=True, timeout=180)

    cli("transfer", "--from", "grok-app", "--source-home", home, "--session", sid, "--to", "aider",
        "--project", project, "--target-home", root / "aider", "--compact", "before",
        "--compact-provider", "opencode-go", "--compact-model", gateway.model, "--keep-recent", "0")
    receipt, = backup.glob("transfer-*/target.json")
    info = json.loads(receipt.read_bytes())
    assert info["textAndCompactRows"] == 1
    print("Go summary", [call.get("usage") for call in info["compaction"]["calls"]], flush=True)
    second = "NEXT" + secrets.token_hex(4).upper()
    prompt = f"The second checkpoint code is {second}. Remember it, and reply with the FIRST checkpoint code only."
    profile = {"env": {"MINDSKIFF_AIDER_HOME": str(root / "aider")}}
    status, reply, _ = aider_runner.run(
        dict(profile=profile, job_id=str(uuid4()), cwd=str(project), prompt=prompt, timeout=90,
             model="opencode-go/" + gateway.model, resume_session=info["sessionId"]), Store())
    assert status == "completed" and reply.strip() == code
    cli("return", "--migration", receipt.parent)
    raw = GrokAppHistory.source(home, sid)[0]
    rows = GrokAppHistory.parse(raw, sid)[1]
    assert rows[:-2] == history and rows[-1]["text"].strip() == code and second in rows[-2]["text"]
    cli("return", "--migration", receipt.parent)
    assert GrokAppHistory.source(home, sid)[0] == raw
    ordinal = "SECOND"
    if incremental:
        third = "LAST" + secrets.token_hex(4).upper()
        prompt = f"The third checkpoint code is {third}. Remember it and reply with only the SECOND code."
        status, reply, _ = aider_runner.run(
            dict(profile=profile, job_id=str(uuid4()), cwd=str(project), prompt=prompt, timeout=90,
                 model="opencode-go/" + gateway.model, resume_session=info["sessionId"]), Store())
        assert status == "completed" and reply.strip() == second
        cli("return", "--migration", receipt.parent)
        latest = GrokAppHistory.source(home, sid)[0]
        extended = GrokAppHistory.parse(latest, sid)[1]
        assert extended[:-2] == rows and third in extended[-2]["text"] and extended[-1]["text"].strip() == second
        cli("return", "--migration", receipt.parent)
        assert GrokAppHistory.source(home, sid)[0] == latest
        rows, second, ordinal = extended, third, "THIRD"
        print("PASS two cumulative Aider returns and both retries", flush=True)
    gateway.session = sid
    gateway.history = [(r["role"], r["text"].removeprefix(Runner.EXECUTOR)
                        .removesuffix("\n" + Runner.DELEGATION_RULES)) for r in rows]
    gateway.prompt = f"What is the {ordinal} checkpoint code I just gave you? Reply with only that code."
    gateway.called, gateway.reply = False, None
    return rows, second


def verify_window(root, title, code, *, dispatch=False):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        for _ in range(90):
            ports = list((root / "webview2").rglob("DevToolsActivePort"))
            if ports and ports[0].stat().st_size:
                break
            time.sleep(0.25)
        else:
            raise RuntimeError("no isolated WebView port")
        port = int(ports[0].read_text().splitlines()[0])
        browser = pw.chromium.connect_over_cdp("http://127.0.0.1:" + str(port), timeout=10000)
        pages = [page for ctx in browser.contexts for page in ctx.pages]
        page = pages[0]
        link = page.get_by_text(title, exact=True).filter(visible=True).first
        link.wait_for(timeout=20000)
        # The first-run overlay can appear after the sidebar has been rendered.
        guide = page.get_by_text("跳过导览", exact=True).first
        page.add_locator_handler(guide, lambda: guide.click(timeout=3500))
        link.click(timeout=12000)
        if dispatch:
            page.get_by_text(re.compile(r"^ok\.?$", re.I)).first.wait_for(timeout=10000)
            page.get_by_text(PROMPT, exact=False).first.wait_for(timeout=10000)
        page.get_by_text(code, exact=True).first.wait_for(timeout=10000)
        page.screenshot(path=str(root / "reopened.png"), timeout=5000)
        print("PASS sidebar session and exact reply in the re-opened window", flush=True)


def run(summary=False, dispatch=False, window=False, reverse=False, incremental=False, by_receipt=False):
    exe = Path(os.environ["LOCALAPPDATA"]) / "Grok/grok-app.exe"
    ensure_app_closed(exe)
    (ROOT / ".mindskiff").mkdir(exist_ok=True)
    root = Path(tempfile.mkdtemp(dir=ROOT / ".mindskiff", prefix="gaui-")).resolve()
    h = root / "app-data"
    p = root / "demo"
    p.mkdir()
    env = isolated_env(root, h)
    env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
        "--disable-background-networking --proxy-server=http://127.0.0.1:1 --proxy-bypass-list=localhost;127.0.0.1"
    )
    print("Isolated test", root.name, flush=True)
    code = "MC" + secrets.token_hex(4).upper()
    history = [("user", "MindCore checkpoint. Remember this code for later: " + code), ("assistant", ACK)]
    rows = [SessionFlow.row(str(i), r, t) for i, (r, t) in enumerate(history)]
    sid, source = DshSession.import_rows(root / "origin", p, rows, code, "MindCore Demo")
    before = source.read_bytes()

    def cli(*args):
        subprocess.run(
            [sys.executable, "-B", ROOT / "mindskiff.py", *args, "--backup-dir", root / "migrations"],
            check=True,
            cwd=p,
            timeout=180,
        )

    model = "kimi-k3"
    extra = (
        [
            "--compact",
            "after",
            "--compact-provider",
            "opencode-go",
            "--compact-model",
            model,
            "--keep-recent",
            "0",
        ]
        if summary
        else []
    )
    cli(
        "transfer",
        "--from",
        "dsh",
        "--source-home",
        root / "origin",
        "--session",
        sid,
        "--to",
        "grok-app",
        "--project",
        p,
        "--target-home",
        h,
        *extra,
    )
    (receipt,) = (root / "migrations").glob("transfer-*/target.json")
    info = json.loads(receipt.read_bytes())
    s = info["sessionId"]
    start = GrokAppHistory.parse(GrokAppHistory.source(h, s)[0])[1]
    if summary:
        print("Go summary", [c.get("usage") for c in info["compaction"]["calls"]], flush=True)
        assert len(start) == 1 and start[0]["kind"] == "compact" and code in start[0]["text"]
        history = [("user", start[0]["text"])]
    with ThreadingHTTPServer(("127.0.0.1", 0), Chat) as gateway:
        gateway.model, gateway.local = model, secrets.token_hex(20)
        gateway.called, gateway.reply, gateway.lock = False, None, threading.Lock()
        gateway.session, gateway.history, gateway.allow_context = s, history, True

        def update(name, **values):
            path = h / name
            data = json.loads(path.read_bytes())
            (data[0] if isinstance(data, list) else data).update(values)
            path.write_text(json.dumps(data), encoding="utf-8")

        update(
            "settings.json",
            manualCliPath=shutil.which("grok.exe"),
            modelId=model,
            setupWizardCompleted=True,
            onboardingDone=True,
            setupSkipped=False,
            workflowsEnabled=False,
            workflowsDefaultMigrated=True,
            launchAtLogin=False,
            autoCheckUpdates=False,
            storeApiKeysInKeychain=False,
            closeToTray=False,
        )
        # Trust only the empty directory created by this test, never an imported path.
        assert GrokAppHistory.project(h, s) == p and not list(p.iterdir())
        update("projects.json", trusted=True)
        update("sessions_index.json", providerId="mcgateway", modelId=model)
        (h / "agent-home/config.toml").write_text(
            '[models]\ndefault = "mcgateway"\n[model.mcgateway]\nname = "MC Test"\n'
            f'model = "{model}"\nbase_url = "http://127.0.0.1:{gateway.server_port}/v1"\n'
            f'api_key = "{gateway.local}"\napi_backend = "chat_completions"\ncontext_window = 32768\n',
            encoding="utf-8",
        )
        threading.Thread(target=gateway.serve_forever, daemon=True).start()
        try:
            for attempt in range(2):
                ensure_app_closed(exe)
                if dispatch and attempt == 1:
                    raw, project, _ = GrokAppHistory.source(h, s)
                    records = GrokAppHistory.parse(raw, s)[1]
                    assert project == p and json.loads(raw).get("cliSnapshot")
                    assert [r["role"] for r in records] == ["user", "assistant"] * 2 and records[-1]["text"] == code
                    print("PASS both delegated turns are available for paired migration", flush=True)
                    if reverse:
                        start, code = via_aider(root, p, h, s, records, code, gateway, incremental)
                    elif not window:
                        return
                if attempt == 1 and window:
                    env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] += " --remote-debugging-port=0"
                proc = subprocess.Popen(
                    [exe],
                    cwd=p,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                try:
                    for i in range(160):
                        if proc.poll() is not None:
                            raise RuntimeError("Exited before API ready")
                        time.sleep(0.2)
                        if (h / "session-api.json").exists():
                            try:
                                port, token = runner._endpoint(h)
                                state = runner._request(port, token, "GET", "/v1/sessions/" + s)
                                break
                            except runner.GrokAppRunError:
                                pass
                    else:
                        raise RuntimeError("Timed out waiting for Grok App API")
                    assert state["id"] == s and state["projectId"] == GrokAppHistory.entry(h, s)["projectId"]
                    print(
                        "Native App session",
                        attempt + 1,
                        "status",
                        state.get("status"),
                        "fields",
                        list(state),
                        flush=True,
                    )
                    if attempt == 0 or reverse:
                        time.sleep(4)
                        if dispatch and attempt == 0:
                            s = dispatch_pair(root, p, h, gateway, code)
                            delegated_cli = GrokAppHistory.entry(h, s)["agentSessionId"]
                            continue
                        if by_receipt:
                            from test_receipt_replay import queued, QUESTION
                            previous = None
                            for turn in (1, 2):
                                gateway.called, gateway.reply, gateway.prompt = False, None, QUESTION
                                result = queued(root, p, receipt.parent, 'grok-app', None, previous)
                                assert result['session_id'] == s and result['reply'].strip() == code == gateway.reply
                                previous = result['job_id']
                                gateway.history.extend([('user', QUESTION), ('assistant', code)])
                                active = GrokAppHistory.source(h, s, active=True)[0]
                                current = GrokAppHistory.parse(active, s)[1]
                                assert [(r['role'], r['text']) for r in current] == gateway.history
                                print("PASS receipt turn", turn, flush=True)
                            continue
                        result = runner.run(
                            dict(
                                job_id=str(uuid4()),
                                cwd=str(p),
                                prompt=gateway.prompt if reverse else PROMPT,
                                text_only=True,
                                resume_session=s,
                                timeout=55,
                            ),
                            Store(),
                            h,
                        )
                        print(
                            "Runner",
                            result[0],
                            "match",
                            result[1].strip() == code,
                            "reason",
                            result[2],
                            flush=True,
                        )
                        assert (
                            result[0] == "completed" and result[1].strip() == code and gateway.reply == code
                        )
                    else:
                        assert state.get("lastAssistantMessage") == code, "missing answer after restart"
                        if window:
                            if dispatch:
                                assert state["title"] == "MindCore checkpoint"
                            verify_window(root, state["title"], code, dispatch=dispatch)
                    assert GrokAppHistory.entry(h, s)["agentSessionId"] == (
                        delegated_cli if dispatch else info["agentSessionId"]
                    )
                    if dispatch and not reverse:
                        print("PASS re-opened delegated session", s, "paired CLI", delegated_cli, flush=True)
                        return
                    time.sleep(1)
                finally:
                    if proc.poll() is None:
                        proc.terminate()
                        proc.wait(15)
                    endpoint = h / "session-api.json"
                    if endpoint.is_file() and json.loads(endpoint.read_bytes()).get("pid") == proc.pid:
                        endpoint.unlink()
        finally:
            gateway.shutdown()
    final = GrokAppHistory.parse(GrokAppHistory.source(h, s)[0])[1]
    if by_receipt:
        assert [(r['role'], r['text']) for r in final] == gateway.history
    else:
        assert final[:-2] == start and [(r["role"], r["text"]) for r in final[-2:]] == [
            ("user", gateway.prompt if reverse else PROMPT),
            ("assistant", code),
        ]
    if reverse:
        print("PASS Grok App recovered the Aider-only code after restart and re-exported the same pair")
        return
    cli("return", "--migration", receipt.parent)
    returned = source.read_bytes()
    assert returned.startswith(before)
    assert SessionFlow.projection(returned, "dsh", sid)["records"][-1]["text"] == code
    if by_receipt:
        restored = SessionFlow.projection(returned, "dsh", sid)["records"]
        assert [(r['role'], r['text']) for r in restored] == gateway.history
    cli("return", "--migration", receipt.parent)
    assert returned == source.read_bytes()
    print("PASS Grok App, restart, return, repeat")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--dispatch", action="store_true")
    modes.add_argument("--receipt", action="store_true", help="resume via transfer receipt, then job ID")
    modes.add_argument("--via-aider", action="store_true",
                       help="delegate twice, compact before handoff to Aider, return and resume Grok App")
    modes.add_argument("--summary", action="store_true")
    parser.add_argument("--window", action="store_true", help="also check the native WebView after restart")
    parser.add_argument("--incremental", action="store_true", help="add a second billed Aider turn and return")
    args = parser.parse_args()
    if args.incremental and not args.via_aider:
        parser.error("--incremental requires --via-aider")
    if args.window and args.via_aider:
        parser.error("--window cannot be combined with --via-aider")
    run(args.summary, args.dispatch or args.via_aider, args.window, args.via_aider, args.incremental, args.receipt)

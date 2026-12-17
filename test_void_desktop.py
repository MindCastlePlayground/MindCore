"""Opt-in end-to-end Void check. Creates its own profile, project and DSH conversation.

The chat provider lives on localhost. Only validated synthetic lines are sent to
OpenCode Go. A real key is never entered in Void or passed to the child process.
"""
import argparse
import json
import os
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import go_provider
from dsh_session import DshSession
from session_flow import SessionFlow
from void_history import VoidHistory


ROOT = Path(__file__).resolve().parent
PROMPT = "Which checkpoint code did I ask you to remember? Reply with just the code."
ACK = "I will remember it."


def matches_history(order, expected, allow_context=False):
    # Kimi inserts environment reminders as separate user messages.
    if allow_context:
        order = [(role, body) for role, body in order if role != "user" or
                 any(role == r and json.dumps(t)[1:-1] in body for r, t in expected)]
    return len(order) >= len(expected) and all(
        a == b and json.dumps(text)[1:-1] in content
        for (a, content), (b, text) in zip(order[-len(expected):], expected))


class Chat(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        state = self.server
        if self.path != "/v1/chat/completions" or self.headers.get("Authorization") != "Bearer " + state.local:
            return self.send_error(403)
        size = int(self.headers.get("Content-Length", 0))
        if not 0 < size < 1_000_000:
            return self.send_error(400)
        request = json.loads(self.rfile.read(size))
        messages = request["messages"]
        order = [(m["role"], json.dumps(m.get("content"))) for m in messages if m["role"] != "system"]
        expected = state.history + [("user", getattr(state, "prompt", PROMPT))]
        if (request.get("model") != state.model or not request.get("stream") or
                not matches_history(order, expected, getattr(state, "allow_context", False))):
            print("Rejected request", request.get("model") == state.model, bool(request.get("stream")),
                  [(a, [t in content for _, t in expected]) for a, content in order], flush=True)
            return self.send_error(422)
        with state.lock:
            if state.called:
                return self.send_error(409)
            state.called = True
        print("Desktop submitted the imported history and the new question", flush=True)
        try:
            response = go_provider.complete("\n".join(f"{r}: {s}" for r, s in expected),
                                            model=state.model, session_id=state.session, max_tokens=512)
        except RuntimeError as error:
            print(str(error), flush=True)
            return self.send_error(502)
        state.reply = response["text"].strip()
        print("OpenCode Go", response["usage"], flush=True)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for delta, stop in [({"role": "assistant", "content": state.reply}, None), ({}, "stop")]:
            event = {"id": "chatcmpl-test", "model": state.model, "created": int(time.time()),
                     "object": "chat.completion.chunk",
                     "choices": [{"index": 0, "delta": delta, "finish_reason": stop}]}
            self.wfile.write(("data: " + json.dumps(event) + "\n\n").encode())
        self.wfile.write(b"data: [DONE]\n\n")


@contextmanager
def desktop(exe, root, project, home):
    from playwright.sync_api import Error, sync_playwright
    allowed = {"LOCALAPPDATA", "PATH", "PATHEXT", "SYSTEMDRIVE", "SYSTEMROOT", "TEMP", "TMP", "WINDIR",
               "USERPROFILE", "APPDATA", "USERNAME", "COMSPEC", "PROGRAMDATA", "PROCESSOR_ARCHITECTURE",
               "NUMBER_OF_PROCESSORS", "HOMEDRIVE", "HOMEPATH", "PUBLIC", "PROGRAMFILES", "PROGRAMFILES(X86)"}
    env = {key: value for key, value in os.environ.items() if key.upper() in allowed}
    port = home / "DevToolsActivePort"
    port.unlink(missing_ok=True)
    proc = subprocess.Popen([exe, "--user-data-dir", home, "--extensions-dir", root / "extensions",
                             "--disable-extensions", "--disable-workspace-trust", "--skip-welcome",
                             "--skip-release-notes", "--disable-updates", "--disable-telemetry",
                             "--new-window", "--remote-debugging-port=0", project], cwd=project, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    with sync_playwright() as pw:
        for _ in range(120):
            if port.is_file() and port.stat().st_size:
                break
            time.sleep(.25)
        browser = pw.chromium.connect_over_cdp("http://127.0.0.1:" + port.read_text().splitlines()[0])
        try:
            context = browser.contexts[0]
            page = next((p for p in context.pages if "workbench" in p.url), None)
            if not page:
                page = context.wait_for_event("page", timeout=25000)
            page.set_default_timeout(15000)
            page.get_by_role("button", name="View Past Chats").first.wait_for()
            yield page
        finally:
            try:
                browser.new_browser_cdp_session().send("Browser.close")
            except Error:
                # The connection can drop before Browser.close gets its reply.
                pass
            proc.wait(timeout=20)


def configure(page, server):
    def click(text):
        page.get_by_text(text, exact=True).last.click()

    click("Get Started")
    click("Cloud/Other")
    page.get_by_placeholder("baseURL (https://my-website.com/v1)").fill(f"http://127.0.0.1:{server.server_port}/v1")
    page.get_by_placeholder("API Key (sk-key...)").fill(server.local)
    page.keyboard.press("Tab")
    click("Add a model")
    click("Provider Name")
    click("OpenAI-Compatible")
    page.get_by_placeholder("Model Name").fill(server.model)
    click("Add")
    page.get_by_text(server.model, exact=True).first.wait_for(state="attached")
    click("Next")
    click("Enter the Void")
    page.wait_for_timeout(800)
    if page.get_by_text("Enter the Void", exact=True).is_visible():
        page.keyboard.press("Escape")
    # Void defaults an unknown model to 4096 input + output, reserving all
    # 4096 for the reply. Set the isolated test gateway's actual capabilities.
    page.locator('[aria-label="Void: Toggle Settings"]').first.click()
    page.get_by_text(server.model, exact=True).first.locator('xpath=../..').locator(
        '[data-tooltip-content="Advanced Settings"]').click()
    settings = page.locator('textarea[placeholder*="contextWindow"]')
    if not settings.is_editable():
        page.get_by_text("Override model defaults", exact=True).locator("xpath=../*[1]").click()
    settings.fill(json.dumps({"contextWindow": 32768, "reservedOutputTokenSpace": 4096,
                              "supportsSystemMessage": "system-role"}))
    page.get_by_text("Save", exact=True).last.click()
    settings.wait_for(state="hidden", timeout=3000)
    page.locator('[aria-label="Void: Toggle Settings"]').first.click()


def reopen(page, question, summary_only=False, restarted=False):
    page.get_by_role("button", name="View Past Chats", exact=True).first.click()
    # The history menu uses the first real user message, or "" until that turn.
    title = (PROMPT if restarted else '""') if summary_only else question
    page.get_by_text(title, exact=True).first.click()
    page.get_by_text("迁移前的上下文压缩点" if summary_only else ACK, exact=False).first.wait_for()


def run(exe, model, summary_only=False):
    if (exe.parent / "data").exists():
        raise ValueError("portable Void may ignore the isolated data directory")
    base = ROOT / ".mindskiff"
    base.mkdir(exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="void-ui-", dir=base))
    print(root, flush=True)
    project, home = root / "project", root / "Void"
    project.mkdir()
    (home / "User").mkdir(parents=True)
    (home / "User/settings.json").write_text('{"git.openRepositoryInParentFolders":"never"}', encoding="utf-8")
    marker = "MC" + secrets.token_hex(4).upper()
    question = "MindCore checkpoint. Remember this code for later: " + marker
    rows = [dict(role="user", kind="message", text=question, id="1"),
            dict(role="assistant", kind="message", text=ACK, id="2")]
    sid, source = DshSession.import_rows(root / "dsh", project, rows, marker, "MindCore")
    baseline = source.read_bytes()

    def cli(*args):
        subprocess.run([sys.executable, "-B", ROOT / "mindskiff.py", *args, "--backup-dir", root / "migrations"],
                       check=True, cwd=project, timeout=120)

    extra = (["--compact", "after", "--compact-provider", "opencode-go", "--compact-model", model,
              "--keep-recent", "0"] if summary_only else [])
    cli("transfer", "--from", "dsh", "--session", sid, "--source-home", root / "dsh",
        "--to", "void", "--target-home", home, "--project", project, *extra)
    migration, = (root / "migrations").glob("transfer-*/target.json")
    info = json.loads(migration.read_bytes())
    assert info["returnPoint"]["rowCount"] == (1 if summary_only else 2)
    assert bool(info.get("voidUntitled")) == summary_only
    initial = json.loads(VoidHistory.source(home, info["sessionId"])[0])["messages"]
    if summary_only:
        assert initial[0]["role"] == "assistant" and marker in initial[0]["displayContent"]
        print("Summary usage", [c.get("usage") for c in info["compaction"]["calls"]], flush=True)
    with ThreadingHTTPServer(("127.0.0.1", 0), Chat) as server:
        server.model, server.session = model, info["sessionId"]
        server.history = [(row["role"], row["displayContent"]) for row in initial]
        server.local, server.called, server.reply = secrets.token_hex(16), False, None
        server.lock = threading.Lock()
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with desktop(exe, root, project, home) as page:
                configure(page, server)
                reopen(page, question, summary_only)
                field = page.get_by_placeholder("@ to mention").first
                field.fill(PROMPT)
                field.press("Enter")
                for _ in range(240):
                    page.wait_for_timeout(500)
                    if _ == 20 and not server.called:
                        print("Void 未发送测试请求", flush=True)
                        break
                    if server.reply is not None:
                        break
                assert server.reply == marker, "no correct model reply"
                page.get_by_text(marker, exact=True).first.wait_for()
                page.screenshot(path=str(root / "answer.png"))
        finally:
            server.shutdown()
    with desktop(exe, root, project, home) as page:
        reopen(page, question, summary_only, restarted=True)
        page.get_by_text(marker, exact=True).first.wait_for()
        page.screenshot(path=str(root / "reopened.png"))
    raw = VoidHistory.source(home, info["sessionId"])[0]
    actual = VoidHistory.parse(raw, info["sessionId"])[1]
    assert [r["text"] for r in actual[-2:]] == [PROMPT, marker]
    if summary_only:
        assert len(actual) == 3 and actual[0]["kind"] == "compact"
    else:
        assert [r["text"] for r in actual[:2]] == [question, ACK]
    cli("return", "--migration", migration.parent)
    returned = source.read_bytes()
    assert returned.startswith(baseline)
    records = SessionFlow.projection(returned, "dsh", sid)["records"]
    assert [(r["role"], r["text"]) for r in records] == [
        ("user", question), ("assistant", ACK), ("user", PROMPT), ("assistant", marker)]
    cli("return", "--migration", migration.parent)
    assert source.read_bytes() == returned
    print("PASS DSH -> Void UI -> Go -> Void restart -> DSH, repeat unchanged")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", required=True, type=Path)
    parser.add_argument("--go-model", required=True)
    parser.add_argument("--summary-only", action="store_true", help="also bill one Go summary before opening Void")
    args = parser.parse_args()
    run(args.exe.resolve(strict=True), args.go_model, args.summary_only)

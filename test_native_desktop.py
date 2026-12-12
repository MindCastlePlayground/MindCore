"""Opt-in Windows desktop smoke test. Only synthetic lines are sent to OpenCode Go.

Requires Playwright, git, zstd and a Chinese-language Kimi Code or DSH Desktop.
The child app receives only a disposable local key and a new, empty profile.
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
from http.server import ThreadingHTTPServer
from pathlib import Path

from dsh_session import DshSession
from kimi_session import KimiSession
from session_flow import SessionFlow
from test_void_desktop import ACK, PROMPT, ROOT, Chat


def profile(root, home, kimi, server):
    keep = {"SYSTEMROOT", "WINDIR", "PATH", "COMSPEC", "OS", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS",
            "PROGRAMFILES", "PROGRAMFILES(X86)", "COMMONPROGRAMFILES", "PUBLIC", "PROGRAMDATA", "PATHEXT",
            "SYSTEMDRIVE", "USERNAME"}
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    user = root / "profile"
    for path in (user / "AppData/Local", user / "AppData/Roaming", root / "temp", home):
        path.mkdir(parents=True)
    env.update(HOME=str(user), USERPROFILE=str(user), LOCALAPPDATA=str(user / "AppData/Local"),
               APPDATA=str(user / "AppData/Roaming"), TEMP=str(root / "temp"), TMP=str(root / "temp"),
               NO_PROXY="localhost,127.0.0.1", HTTPS_PROXY="http://127.0.0.1:1", HTTP_PROXY="http://127.0.0.1:1")
    base = f"http://127.0.0.1:{server.server_port}/v1"
    if kimi:
        env.update(KIMI_CODE_HOME=str(home), KIMI_DISABLE_TELEMETRY="1", KIMI_DESKTOP_NO_SHELL_ENV="1",
                   KIMI_CODE_MODEL_CATALOG_REFRESH_ON_START="0")
        (home / "config.toml").write_text(
            'default_model = "mc"\ntelemetry = false\nbuiltin_product_skills = false\n'
            'merge_all_available_skills = false\n[providers.local]\ntype = "openai"\n'
            f'api_key = "{server.local}"\nbase_url = "{base}"\n[models.mc]\nprovider = "local"\n'
            f'model = {json.dumps(server.model)}\nmax_context_size = 32768\n', encoding="utf-8")
    else:
        env.update(DSH_HOME=str(home), DSH_TELEMETRY_DISABLED="1", MINDCORE_DSH_TEST_KEY=server.local)
        (home / "cordis.patch.yml").write_text(f"""- id: llm-pi-ai
  config:
    providers:
      mindcore-fixture:
        apiKeyEnv: MINDCORE_DSH_TEST_KEY
        api: openai-completions
        baseURL: {base}
        models:
          - id: {json.dumps(server.model)}
            name: MindCore Test
            contextWindow: 32768
- id: agent-default-model
  config:
    provider: mindcore-fixture
    model: {json.dumps(server.model)}
- id: session-title-llm
  disabled: true
""", encoding="utf-8")
    return env


@contextmanager
def desktop(exe, project, env, kimi, *, restart=False):
    from playwright.sync_api import Error, sync_playwright

    data = project.parent / "user-data"
    data.mkdir(exist_ok=True)
    port = data / "DevToolsActivePort"
    port.unlink(missing_ok=True)
    with sync_playwright() as pw:
        proc = subprocess.Popen(
            [exe, f"--user-data-dir={data}", "--remote-debugging-port=0", "--remote-debugging-address=127.0.0.1",
             "--no-first-run", "--no-default-browser-check", "--proxy-server=http://127.0.0.1:1",
             "--proxy-bypass-list=localhost;127.0.0.1"], env=env, cwd=project,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
        browser = None
        try:
            for _ in range(140):
                if proc.poll() is not None:
                    raise RuntimeError("isolated app exited")
                if port.is_file() and port.stat().st_size:
                    break
                time.sleep(.25)
            endpoint = "http://127.0.0.1:" + port.read_text().splitlines()[0]
            browser = pw.chromium.connect_over_cdp(endpoint)
            context = browser.contexts[0]
            for _ in range(160):
                page = next((p for p in context.pages if p.url.startswith(("app:", "dsh-app:"))
                             and p.locator("body").count() and
                             ("mc-demo" in p.locator("body").inner_text() or
                              (kimi and not restart and p.get_by_text("跳过", exact=True).count()))), None)
                if page:
                    break
                time.sleep(.25)
            else:
                raise RuntimeError("the test project did not appear")
            if kimi and not restart:
                page.get_by_text("跳过", exact=True).first.click()
            page.get_by_text("mc-demo", exact=True).first.wait_for()
            if not kimi:
                # One imported conversation in a fresh workspace. Before the
                # first projection the cold list may have no cached title.
                page.get_by_text("未命名", exact=True).or_(
                    page.get_by_text("MindCore Demo", exact=True)).first.click()
            page.get_by_text("MindCore Demo", exact=True).first.wait_for()
            yield page
        finally:
            # DSH can keep the CDP close call pending. Bound the call itself,
            # only for the process created above with this fresh user-data-dir.
            deadline = threading.Timer(12, proc.terminate)
            deadline.start()
            try:
                if browser:
                    try:
                        browser.new_browser_cdp_session().send("Browser.close")
                    except Error:
                        pass
                proc.wait(timeout=18)
            finally:
                deadline.cancel()


def run(target, exe, model, summary):
    kimi = target == "kimi-desktop"
    origin, writer = ("dsh", DshSession) if kimi else ("kimi-code", KimiSession)
    base = ROOT / ".mindcore"
    base.mkdir(exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix=target + "-ui-", dir=base))
    print(root, flush=True)
    project, home = root / "mc-demo", root / "home"
    marker = "MC" + secrets.token_hex(4).upper()
    question = "MindCore checkpoint. Remember this code for later: " + marker
    history = [("user", question), ("assistant", ACK)]
    expected = history + [("user", PROMPT), ("assistant", marker)]

    def cli(*args):
        subprocess.run([sys.executable, "-B", ROOT / "mindcore.py", *args, "--backup-dir", root / "migrations"],
                       check=True, cwd=project, timeout=180)

    with ThreadingHTTPServer(("127.0.0.1", 0), Chat) as server:
        server.model, server.local = model, secrets.token_hex(20)
        server.called, server.reply, server.lock = False, None, threading.Lock()
        server.allow_context = True
        env = profile(root, home, kimi, server)
        project.mkdir()
        subprocess.run(["git", "init", "-q", project], env=env, cwd=project, check=True)
        rows = [SessionFlow.row(n, role, text) for n, (role, text) in enumerate(history)]
        sid, source = writer.import_rows(root / "origin", project, rows, marker, "MindCore Demo")
        original = source.read_bytes()
        extra = ["--compact", "after", "--compact-provider", "opencode-go", "--compact-model", model,
                 "--keep-recent", "0"] if summary else []
        cli("transfer", "--from", origin, "--source-home", root / "origin", "--session", sid,
            "--to", target, "--project", project, "--target-home", home, *extra)
        receipt, = (root / "migrations").glob("transfer-*/target.json")
        info = json.loads(receipt.read_bytes())
        server.session = info["sessionId"]
        path = Path(info["path"])
        start = SessionFlow.projection(path.read_bytes(), target, server.session)["records"]
        server.history = history
        if summary:
            print("Go compression", [c.get("usage") for c in info["compaction"]["calls"]], flush=True)
            assert len(start) == 1 and start[0]["kind"] == "compact" and marker in start[0]["text"]
            server.history = [("user", start[0]["text"])]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with desktop(exe, project, env, kimi) as page:
                label = ("查看摘要" if kimi else "[上下文压缩]") if summary else ACK
                page.get_by_text(label, exact=not summary).first.wait_for()
                page.screenshot(path=str(root / "initial.png"))
                field = page.locator("[contenteditable=true]:visible").first
                field.fill(PROMPT)
                field.press("Enter")
                if kimi:
                    page.get_by_text("信任此项目", exact=True).last.wait_for()
                    page.keyboard.press("Control+Enter")
                    page.wait_for_timeout(1250)
                    if field.inner_text().strip() == PROMPT and not server.called:
                        field.press("Enter")
                page.get_by_text(marker, exact=True).first.wait_for(timeout=120000)
                assert server.reply == marker
                page.wait_for_timeout(1300)
                page.screenshot(path=str(root / "answer.png"))
        finally:
            server.shutdown()
    with desktop(exe, project, env, kimi, restart=True) as page:
        page.get_by_text(marker, exact=True).first.wait_for()
        page.screenshot(path=str(root / "reopened.png"))
    restored, cwd, _ = (KimiSession if kimi else DshSession).source(home, server.session)
    assert restored.resolve() == path.resolve() and cwd == project
    result = SessionFlow.projection(restored.read_bytes(), target, server.session)
    actual = result["records"]
    assert not result["invalid_lines"] and actual[:-2] == start
    assert [(r["role"], r["text"]) for r in actual[-2:]] == expected[-2:]
    cli("return", "--migration", receipt.parent)
    after = source.read_bytes()
    assert after.startswith(original)
    returned = SessionFlow.projection(after, origin, sid)["records"]
    assert [(r["role"], r["text"]) for r in returned] == expected
    cli("return", "--migration", receipt.parent)
    assert after == source.read_bytes()
    print("PASS", target, "restart, return and repeat")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=["kimi-desktop", "dsh-desktop"], required=True)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--go-model", required=True)
    parser.add_argument("--summary-only", action="store_true", help="also bill one receiving-side summary")
    args = parser.parse_args()
    run(args.target, args.exe.resolve(strict=True), args.go_model, args.summary_only)

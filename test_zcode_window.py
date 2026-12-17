"""Windows-only ZCode 4.2.0 window checks for test_zcode_replay.py --desktop."""

from contextlib import closing, contextmanager
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import time

import zcode_runtime


@contextmanager
def preserve_protocol(exe):
    """The desktop re-registers zcode:// even when its profile is isolated."""
    import winreg

    path = r"Software\Classes\zcode\shell\open\command"
    # This check targets an installed version or a parallel copy on a machine
    # with an existing handler. Never create a permanent link to a test binary.
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as key:
        original, kind = winreg.QueryValueEx(key, "")
        try:
            yield
        finally:
            current = winreg.QueryValueEx(key, "")[0]
            if current != original and current == f'"{exe}" -- "%1"':
                winreg.SetValueEx(key, "", 0, kind, original)
                if winreg.QueryValueEx(key, "")[0] != original:
                    raise RuntimeError("Could not restore the original ZCode URL handler")


@contextmanager
def window(root, home, project):
    from playwright.sync_api import Error, sync_playwright

    if os.name != "nt" or not os.environ.get("MINDSKIFF_ZCODE_ENTRYPOINT"):
        raise ValueError("Set MINDSKIFF_ZCODE_ENTRYPOINT to the 4.2.0 test package on Windows")
    exe = zcode_runtime.entrypoint().parents[2] / "ZCode.exe"
    active = subprocess.check_output(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command",
         "Get-Process -Name ZCode -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Id; exit 0"],
        timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
    if active.strip():
        raise RuntimeError("Close other ZCode windows before running this test")
    env = zcode_runtime.environment(home)
    port = home.parent / "AppData/Roaming/ZCode/session/DevToolsActivePort"
    port.unlink(missing_ok=True)
    args = [exe, "--user-data-dir=" + str(root / "electron"), "--session-data-dir=" + str(root / "session-data"),
            "--remote-debugging-port=0", "--proxy-server=http://127.0.0.1:1",
            "--proxy-bypass-list=localhost;127.0.0.1", str(project)]
    with preserve_protocol(exe), sync_playwright() as pw:
        proc = subprocess.Popen(args, cwd=project, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        browser = None
        try:
            for _ in range(120):
                if port.is_file() and port.stat().st_size:
                    break
                if proc.poll() is not None:
                    raise RuntimeError("ZCode exited before opening its isolated window")
                time.sleep(.25)
            browser = pw.chromium.connect_over_cdp("http://127.0.0.1:" + port.read_text().splitlines()[0])
            context = browser.contexts[0]
            page = context.pages[-1] if context.pages else context.wait_for_event("page", timeout=25000)
            page.set_default_timeout(25000)
            new_project = page.get_by_role("button", name="新项目", exact=True)
            api = page.get_by_text("使用 API key", exact=True)
            api.or_(new_project).first.wait_for()
            if api.is_visible():
                api.click()
                page.get_by_text("暂时跳过", exact=True).click()
            new_project.wait_for()
            yield page, proc.pid
        finally:
            if browser:
                try:
                    browser.new_browser_cdp_session().send("Browser.close")
                except Error:
                    pass  # Chrome can drop the connection before replying.
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                proc.terminate()
                proc.wait(timeout=10)
                raise


def register(page, pid, project):
    """Select the newly created test folder using only this process's folder dialog."""
    import win32con
    import win32gui
    import win32process

    page.get_by_role("button", name="新项目", exact=True).click()
    page.get_by_placeholder("新项目").fill("MindCore Test")
    page.get_by_text("选择文件夹", exact=True).last.click()
    dialogs = []

    def collect(handle, _):
        if (win32process.GetWindowThreadProcessId(handle)[1] == pid
                and win32gui.GetClassName(handle) == "#32770" and win32gui.IsWindowVisible(handle)):
            dialogs.append(handle)

    for _ in range(60):
        win32gui.EnumWindows(collect, None)
        if dialogs:
            break
        page.wait_for_timeout(200)
    dialog, = dialogs
    edits = []

    def find_edit(handle, _):
        if (win32gui.GetClassName(handle) == "Edit" and win32gui.GetDlgCtrlID(handle) == 1152
                and win32gui.IsWindowVisible(handle)):
            edits.append(handle)

    for _ in range(40):
        win32gui.EnumChildWindows(dialog, find_edit, None)
        if edits:
            break
        page.wait_for_timeout(150)
    edit, = edits
    win32gui.SendMessage(edit, win32con.WM_SETTEXT, 0, str(project))
    win32gui.PostMessage(win32gui.GetDlgItem(dialog, 1), win32con.BM_CLICK, 0, 0)
    page.get_by_text("主要", exact=True).wait_for()
    page.get_by_role("button", name="创建项目", exact=True).click()
    page.get_by_text(str(project), exact=True).last.wait_for()
    page.get_by_role("button", name="信任文件夹并创建", exact=True).click()
    page.get_by_text("MindCore Test", exact=True).first.wait_for()


def register_and_close(root, home, project):
    print("Registering isolated desktop project", flush=True)
    with window(root, home, project) as (page, pid):
        register(page, pid, project)
        page.wait_for_timeout(2500)


def assert_sidebar(home, project, session):
    index = (home / "v2/tasks-index.sqlite").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(index, uri=True)) as db:
        hits = db.execute("SELECT workspace_path, project_id FROM tasks WHERE task_id=? AND NOT deleted", (session,))
        (path, project_id), = hits.fetchall()
        assert Path(path) == project and project_id
        assert db.execute("SELECT 1 FROM project_roots WHERE project_id=? AND root_path=?",
                          (project_id, str(project))).fetchone()
    print("PASS ZCode window and sidebar ID", session, flush=True)


def show_delegated(root, home, project, session, question, marker):
    from zcode_history import ZCodeHistory

    _, cwd, title = ZCodeHistory.source(home, session)
    assert cwd == project and title.startswith("MindCore checkpoint")
    register_and_close(root, home, project)
    with window(root, home, project) as (page, _):
        page.get_by_text(title, exact=True).first.click()
        page.get_by_text(re.compile(r"^ok\.?$", re.I)).first.wait_for()
        page.get_by_text(question, exact=False).first.wait_for()
        page.get_by_text(marker, exact=True).last.wait_for()
        page.screenshot(path=root / "delegated.png")
    assert_sidebar(home, project, session)


def replay(root, home, project, session, question, marker, summary_only):
    title = "ZCode replay fixture"
    register_and_close(root, home, project)
    for restart in (False, True):
        print("Checking restarted history" if restart else "Opening imported history", flush=True)
        with window(root, home, project) as (page, _):
            page.get_by_text(title, exact=True).first.click()
            page.get_by_text(marker, exact=False).first.wait_for()
            if summary_only:
                page.get_by_text("MindCore 上下文摘要", exact=False).first.wait_for()
            else:
                page.get_by_text("I will remember it.", exact=True).first.wait_for()
            if not restart:
                page.screenshot(path=root / "before.png")
                editor = page.locator("[contenteditable=true]:visible")
                editor.fill(question)
                page.get_by_role("button", name="发送", exact=True).click()
            page.get_by_text(question, exact=True).first.wait_for()
            # A summary can format the old marker as inline code, which also
            # matches an exact text selector. Require a separate answer after
            # the follow-up and wait for the send button to replace Stop.
            page.wait_for_function(
                r"""([question, code]) => {
                    const text = document.body.innerText;
                    const offset = text.lastIndexOf(question);
                    return offset >= 0 && text.slice(offset + question.length)
                        .split('\n').some(line => line.trim() === code);
                }""", arg=[question, marker], timeout=150000)
            page.get_by_role("button", name="发送", exact=True).wait_for()
            page.wait_for_timeout(1100)
            page.screenshot(path=root / ("restart.png" if restart else "answer.png"))
    assert_sidebar(home, project, session)

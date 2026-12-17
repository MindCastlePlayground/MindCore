"""Isolated Grok App host for the opt-in receipt continuation test."""

import json
import os
import secrets
import shutil
import subprocess
import threading
import time
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path

import grok_app_runner as runner
from grok_app import GrokAppHistory
from test_grok_app_desktop import ensure_app_closed, isolated_env
from test_void_desktop import Chat


@contextmanager
def _desktop_process(exe, project, env):
    import win32api
    import win32con
    import win32event
    import win32job
    import win32process
    import win32service

    name = "MindSkiffReceipt-" + secrets.token_hex(12)
    desktop = win32service.CreateDesktop(name, 0, win32con.GENERIC_ALL, None)
    try:
        job = win32job.CreateJobObject(None, "")
        try:
            limits = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
            limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, limits)
            startup = win32process.STARTUPINFO()
            startup.lpDesktop = name
            process, thread, pid, _ = win32process.CreateProcess(
                str(exe), subprocess.list2cmdline([str(exe)]), None, None, False,
                win32con.CREATE_SUSPENDED | subprocess.CREATE_NO_WINDOW, env, str(project), startup,
            )
            assigned = False
            try:
                win32job.AssignProcessToJobObject(job, process)
                assigned = True
                win32process.ResumeThread(thread)
                yield pid, process
            finally:
                try:
                    if assigned:
                        win32job.TerminateJobObject(job, 1)
                    else:
                        win32api.TerminateProcess(process, 1)
                    if win32event.WaitForSingleObject(process, 15000) == win32event.WAIT_TIMEOUT:
                        raise TimeoutError("Grok App fixture did not exit")
                finally:
                    thread.Close()
                    process.Close()
        finally:
            job.Close()
    finally:
        desktop.CloseDesktop()


def _update(home, name, values, *, identity=None):
    path = home / name
    item = (json.loads(GrokAppHistory._read(home, name)) if identity is None
            else GrokAppHistory._find(home, name, identity))
    item.update(values)
    path.write_text(json.dumps([item] if identity is not None else item), encoding="utf-8")


def _wait_api(home, sid, project_id, pid, process):
    import win32event

    deadline = time.monotonic() + 32
    while time.monotonic() < deadline:
        if win32event.WaitForSingleObject(process, 0) != win32event.WAIT_TIMEOUT:
            raise RuntimeError("Grok App exited before the receipt session became ready")
        try:
            if runner._safe_json(home / "session-api.json").get("pid") != pid:
                raise RuntimeError("Grok App endpoint belongs to another process")
            port, token = runner._endpoint(home)
            state = runner._request(port, token, "GET", "/v1/sessions/" + sid, timeout=1)
        except runner.GrokAppRunError:
            time.sleep(.2)
            continue
        if (state.get("id"), state.get("projectId")) != (sid, project_id):
            raise RuntimeError("Grok App endpoint returned a different receipt session or project")
        return
    raise TimeoutError("Grok App receipt session API did not start")


@contextmanager
def app_target(root, project, home, receipt, initial, marker):
    """Start the freshly migrated receipt in a private Windows desktop.

    ``home`` is the absolute ``--target-home`` used for transfer. For every
    turn, set the gateway's ``prompt`` and expected ``history`` and clear
    ``called`` and ``reply`` before dispatch. Return only after the host exits.
    """
    root = Path(root).resolve(strict=True)
    project, home = Path(project), Path(home)
    if (home != home.resolve(strict=True) or not home.is_relative_to(root) or home == root
            or project != project.resolve(strict=True) or project == home
            or (not project.is_relative_to(root) and project != root.parent / "project")):
        raise ValueError("Grok App fixture requires separate isolated paths under the test root")
    if any(item.name != ".git" or not item.is_dir() or item.resolve() != item for item in project.iterdir()):
        raise ValueError("Grok App fixture requires an empty project or a freshly initialized Git project")
    sid = receipt["sessionId"]
    raw, registered_project, _ = GrokAppHistory.source(home, sid)
    snap = json.loads(raw)
    rows = GrokAppHistory.parse(raw, sid)[1]
    history = [(row["role"] or "user", row["text"]) for row in initial]
    if (receipt.get("provider") != "grok-app" or registered_project != project or not snap.get("cliSnapshot")
            or snap["agentSessionId"] != receipt.get("agentSessionId")
            or history != [(row["role"] or "user", row["text"]) for row in rows]
            or not marker or not any(marker in body for _, body in history)):
        raise ValueError("Grok App fixture requires the paired synthetic receipt and verification code")
    for name in ("projects.json", "sessions_index.json"):
        if len(GrokAppHistory._list(GrokAppHistory._read(home, name))) != 1:
            raise ValueError("Grok App fixture requires an independent home containing only the receipt session")

    exe = (Path(os.environ["LOCALAPPDATA"]) / "Grok/grok-app.exe").resolve(strict=True)
    cli = shutil.which("grok.exe")
    if not cli:
        raise FileNotFoundError("grok.exe is required by the isolated Grok App fixture")
    ensure_app_closed(exe)
    env = isolated_env(root, home)
    env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
        "--disable-background-networking --proxy-server=http://127.0.0.1:1 --proxy-bypass-list=localhost;127.0.0.1"
    )
    with ThreadingHTTPServer(("127.0.0.1", 0), Chat) as gateway:
        gateway.model, gateway.local = "kimi-k3", secrets.token_hex(20)
        gateway.called, gateway.reply, gateway.lock = True, None, threading.Lock()
        gateway.session, gateway.history, gateway.allow_context = sid, history, True
        _update(home, "settings.json", dict(
            manualCliPath=cli, modelId=gateway.model, setupWizardCompleted=True, onboardingDone=True,
            setupSkipped=False, workflowsEnabled=False, workflowsDefaultMigrated=True, launchAtLogin=False,
            autoCheckUpdates=False, storeApiKeysInKeychain=False, closeToTray=False,
        ))
        _update(home, "projects.json", dict(trusted=True), identity=snap["projectId"])
        _update(home, "sessions_index.json", dict(providerId="mcgateway", modelId=gateway.model), identity=sid)
        GrokAppHistory._safe(home / "agent-home/config.toml").write_text(
            '[models]\ndefault = "mcgateway"\n[model.mcgateway]\nname = "MC Test"\n'
            f'model = "{gateway.model}"\nbase_url = "http://127.0.0.1:{gateway.server_port}/v1"\n'
            f'api_key = "{gateway.local}"\napi_backend = "chat_completions"\ncontext_window = 32768\n',
            encoding="utf-8",
        )
        thread = threading.Thread(target=gateway.serve_forever, daemon=True)
        thread.start()
        endpoint = home / "session-api.json"
        pid = None
        try:
            with _desktop_process(exe, project, env) as (pid, process):
                _wait_api(home, sid, snap["projectId"], pid, process)
                yield gateway
        finally:
            gateway.shutdown()
            thread.join(timeout=5)
            if pid is not None and endpoint.is_file() and runner._safe_json(endpoint).get("pid") == pid:
                endpoint.unlink()

"""Run Aider against an isolated history file and explicit OpenCode Go model."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import ctypes
from pathlib import Path

from aider_session import AiderSession


GO_BASE = "https://opencode.ai/inference/go/v1"
GO_PREFIX = "opencode-go/"
_MODEL_ID = re.compile(r"[A-Za-z0-9._-]{1,128}\Z")


class AiderRunError(RuntimeError):
    pass


def _executable(profile):
    selected = profile.get("command", "aider")
    path = shutil.which(selected) or (shutil.which(selected + ".exe") if os.name == "nt" else None)
    if not path:
        raise AiderRunError("找不到 Aider CLI")
    return path


def _home(profile):
    env = profile.get("env", {})
    value = env.get("MINDSKIFF_AIDER_HOME") or os.environ.get("MINDSKIFF_AIDER_HOME")
    return Path(value).expanduser() if value else Path.home() / ".mindskiff" / "aider"


def _safe_env(profile, key, isolated_home):
    env = os.environ.copy()
    env.update({name: os.path.expandvars(str(value)) for name, value in profile.get("env", {}).items()})
    for name in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_API_BASE", "AIDER_OPENAI_API_KEY",
                 "AIDER_OPENAI_API_BASE", "OPENCODE_GO_API_KEY", "ANTHROPIC_API_KEY",
                 "ANTHROPIC_AUTH_TOKEN", "GEMINI_API_KEY", "GOOGLE_API_KEY", "HTTP_PROXY",
                 "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        env.pop(name, None)
    env["AIDER_OPENAI_API_KEY"] = key
    env["AIDER_OPENAI_API_BASE"] = GO_BASE
    env["USERPROFILE"] = str(isolated_home)
    env["HOME"] = str(isolated_home)
    env["APPDATA"] = str(isolated_home / "AppData" / "Roaming")
    env["LOCALAPPDATA"] = str(isolated_home / "AppData" / "Local")
    env["XDG_CONFIG_HOME"] = str(isolated_home / ".config")
    env["XDG_CACHE_HOME"] = str(isolated_home / ".cache")
    env["XDG_DATA_HOME"] = str(isolated_home / ".local" / "share")
    for name in ("APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME"):
        Path(env[name]).mkdir(parents=True, exist_ok=True)
    return env


def _model_settings(model_id, session_id, effort=None):
    model = "openai/" + model_id
    go_session = "aider-" + __import__("hashlib").sha256(session_id.encode("utf-8")).hexdigest()[:32]
    # JSON strings are valid YAML scalars. This file contains no credentials.
    quote = lambda value: json.dumps(value, ensure_ascii=False)
    settings = (f"- name: {quote(model)}\n"
            "  extra_params:\n"
            "    extra_headers:\n"
            f"      User-Agent: {quote('aider/0.86.2')}\n"
            f"      x-opencode-session: {quote(go_session)}\n")
    if effort is not None:
        if not isinstance(effort, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", effort):
            raise AiderRunError("invalid reasoning effort")
        # LiteLLM filters top-level reasoning_effort for unregistered OpenAI-compatible models.
        settings += f"    extra_body:\n      reasoning_effort: {quote(effort)}\n"
    return settings


def _windows_job(process):
    """Put Aider and descendants in a kill-on-close Job Object."""
    if os.name != "nt":
        return None
    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong),
                    ("PerJobUserTimeLimit", ctypes.c_longlong),
                    ("LimitFlags", ctypes.c_ulong),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", ctypes.c_ulong),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", ctypes.c_ulong),
                    ("SchedulingClass", ctypes.c_ulong)]
    class IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in
                    ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                     "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]
    class Extended(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", IoCounters),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = ctypes.c_void_p
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    kernel.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                               ctypes.c_void_p, ctypes.c_ulong]
    kernel.SetInformationJobObject.restype = ctypes.c_int
    kernel.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel.AssignProcessToJobObject.restype = ctypes.c_int
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel.CloseHandle.restype = ctypes.c_int
    handle = kernel.CreateJobObjectW(None, None)
    if not handle:
        raise AiderRunError("无法建立 Aider 子进程清理范围")
    limits = Extended()
    limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    ok = kernel.SetInformationJobObject(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits))
    if not ok or not kernel.AssignProcessToJobObject(handle, ctypes.c_void_p(int(process._handle))):
        kernel.CloseHandle(handle)
        raise AiderRunError("无法隔离 Aider 子进程清理范围")
    return (kernel, handle)


def _execute(argv, project, env, timeout):
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if os.name == "nt":
        flags |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    process = subprocess.Popen(argv, cwd=project, env=env, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               creationflags=flags)
    job = None
    try:
        job = _windows_job(process)
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            raise AiderRunError("Aider turn timed out") from None
        return process.returncode, stdout, stderr
    except BaseException:
        if process.poll() is None:
            process.kill()
            process.wait()
        raise
    finally:
        if job is not None:
            # Closing kills any detached child that still holds temporary files.
            job[0].CloseHandle(job[1])


def run(job, store):
    """Run one noninteractive Aider turn; history continuity is file based.

    ``job.resume_session`` must be the ``aider-file:`` identity returned by
    AiderSession. Only ``opencode-go/<model-id>`` is accepted here.
    """
    profile = job["profile"]
    model = job.get("model") or ""
    if not model.startswith(GO_PREFIX):
        raise AiderRunError("Aider Go run requires explicit opencode-go/<model-id>")
    model_id = model[len(GO_PREFIX):]
    if not _MODEL_ID.fullmatch(model_id):
        raise AiderRunError("invalid OpenCode Go model ID")
    project = Path(job["cwd"]).resolve(strict=True)
    if not project.is_dir():
        raise AiderRunError("Aider project directory is invalid")
    home = _home(profile)
    try:
        from go_provider import api_key
        key = api_key()
    except RuntimeError as exc:
        raise AiderRunError(str(exc)) from None

    session = job.get("resume_session")
    if session:
        history, stored_project, _ = AiderSession.source(home, session)
        if stored_project is not None and stored_project.resolve() != project:
            raise AiderRunError("Aider file session belongs to a different project")
        before = history.read_bytes()
        restore = True
    else:
        session, history = AiderSession.create(home, project, job.get("title", ""))
        before = history.read_bytes()
        restore = False

    # Keep transient prompt and provider settings out of the repo and user config.
    with tempfile.TemporaryDirectory(prefix="mindskiff-aider-") as transient:
        transient = Path(transient)
        prompt_file = transient / "prompt.txt"
        settings_file = transient / "model-settings.yaml"
        config_file = transient / "aider-config.yml"
        env_file = transient / "empty.env"
        prompt = job.get("prompt")
        if not isinstance(prompt, str) or not prompt:
            raise AiderRunError("Aider prompt must be non-empty text")
        prompt_file.write_text(prompt, encoding="utf-8")
        settings_file.write_text(_model_settings(model_id, session, job.get("effort")), encoding="utf-8")
        config_file.write_text("{}\n", encoding="utf-8")
        env_file.write_text("", encoding="utf-8")
        argv = [
            _executable(profile), "--model", "openai/" + model_id,
            "--openai-api-base", GO_BASE,
            "--config", str(config_file), "--env-file", str(env_file),
            "--model-settings-file", str(settings_file),
            "--chat-history-file", str(history),
            "--message-file", str(prompt_file),
            "--no-git", "--no-auto-commits", "--no-analytics",
            # Fresh homes otherwise prompt to open documentation in the default
            # browser, which can keep the temporary profile locked on Windows.
            "--no-show-release-notes", "--no-show-model-warnings", "--no-check-update",
            "--no-stream", "--no-pretty",
        ]
        if job.get("text_only") or job.get("wake_notification"):
            argv.extend(["--chat-mode", "ask"])
        if restore:
            argv.append("--restore-chat-history")
        try:
            returncode, stdout, stderr = _execute(argv, project,
                _safe_env(profile, key, transient / "home"), float(job.get("timeout", 120)))
        except subprocess.TimeoutExpired:
            raise AiderRunError("Aider turn timed out") from None
        except OSError:
            raise AiderRunError("Aider CLI could not be started") from None
    if returncode:
        # Do not return CLI output: it can include prompt text or provider details.
        category = "unknown"
        diagnostic = (stderr + b"\n" + stdout).lower()
        for marker, name in ((b"401", "authentication"), (b"unauthorized", "authentication"),
                             (b"429", "quota"), (b"rate limit", "quota"),
                             (b"model not found", "model"), (b"unknown model", "model"),
                             (b"connection", "connection"), (b"timed out", "timeout"),
                             (b"invalid model", "model"), (b"model settings", "configuration"),
                             (b"yaml", "configuration"), (b"config", "configuration"),
                             (b"unexpected argument", "arguments"), (b"unrecognized arguments", "arguments"),
                             (b"litellm", "model configuration"), (b"error:", "configuration")):
            if marker in diagnostic:
                category = name
                break
        signals = [name for needle, name in ((b"model-settings", "model_settings"),
                   (b"yaml", "yaml"), (b"config", "config"), (b"env-file", "env_file"),
                   (b"no such file", "file_missing"), (b"authentication", "auth"),
                   (b"401", "http_401"), (b"429", "http_429"), (b"http", "http"),
                   (b"traceback", "traceback"), (b"api key", "api_key"),
                   (b"model", "model"), (b"unexpected argument", "arguments"))
                   if needle in diagnostic]
        raise AiderRunError(f"Aider exited with code {returncode} ({category};{','.join(signals)})")

    after = history.read_bytes()
    if after == before:
        raise AiderRunError("Aider completed without updating its history file")
    identity_before, before_rows, _, before_invalid = AiderSession.parse(before, native_hint=session)
    identity_after, rows, _, invalid = AiderSession.parse(after, native_hint=session)
    if before_invalid or identity_before != session:
        raise AiderRunError("Aider history snapshot is malformed or has a different file identity")
    if invalid:
        raise AiderRunError("Aider wrote malformed MindCore metadata at history lines " +
                            ",".join(map(str, invalid)))
    if identity_after != session or rows[:len(before_rows)] != before_rows:
        raise AiderRunError("Aider history does not preserve the original prefix")
    delta = rows[len(before_rows):]
    if not delta or not any(row.get("kind") == "message" and row.get("role") == "user"
                            and row.get("text", "").strip() == prompt.strip() for row in delta):
        raise AiderRunError("Aider history has no matching new user turn")
    answer = next((row["text"] for row in reversed(delta)
                   if row.get("kind") == "message" and row.get("role") == "assistant"), "")
    if not answer:
        raise AiderRunError("Aider history contains no assistant response")
    store.session(job["job_id"], session)
    return "completed", answer, "Aider history-file turn completed"

"""WorkBuddy 5.4.4 packaged runtime. No interactive tools or access to the daily profile."""

import json
import os
from pathlib import Path
import re
import subprocess
from uuid import uuid4

from agent_runner import AgentError, Runner
from claude_runner import StreamSession
from workbuddy_history import WorkBuddyHistory


def _entrypoint():
    override = os.environ.get("MINDSKIFF_WORKBUDDY_ENTRYPOINT")
    if override:
        return Path(override).expanduser().resolve(strict=True)
    if os.name == "nt":
        import winreg
        uninstall = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, uninstall) as root:
                    for n in range(winreg.QueryInfoKey(root)[0]):
                        try:
                            with winreg.OpenKey(root, winreg.EnumKey(root, n)) as item:
                                name = winreg.QueryValueEx(item, "DisplayName")[0]
                                if not re.fullmatch(r"WorkBuddy(?: \d[\d.]*)?", name, re.I):
                                    continue
                                icon = winreg.QueryValueEx(item, "DisplayIcon")[0]
                                folder = Path(icon.split(",")[0].strip('"')).parent
                                path = folder / "resources/app.asar.unpacked/cli/bin/codebuddy"
                                if path.is_file():
                                    return path.resolve()
                        except OSError:
                            continue
            except OSError:
                continue
    raise AgentError("找不到 WorkBuddy 随包运行时，请指定 MINDSKIFF_WORKBUDDY_ENTRYPOINT")


def profile(settings):
    location = settings.get("home") or os.environ.get("MINDSKIFF_WORKBUDDY_HOME")
    if not location:
        raise AgentError("WorkBuddy 后台任务需要配置独立的 MINDSKIFF_WORKBUDDY_HOME 或 agents.workbuddy.home")
    home = Path(location).expanduser().resolve()
    if home.name != ".workbuddy" or home.parent == Path.home().resolve():
        raise AgentError("WorkBuddy 后台任务需要独立用户目录中的 .workbuddy")
    return {"transport": "workbuddy", "home": str(home)}


def _environment(home):
    base = home.parent
    allowed = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "SYSTEMDRIVE", "OS",
               "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS", "MINDSKIFF_WORKBUDDY_API_KEY"}
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    for folder in ("AppData/Local", "AppData/Roaming", "tmp"):
        (base / folder).mkdir(exist_ok=True, parents=True)
    env.update(HOME=str(base), USERPROFILE=str(base), LOCALAPPDATA=str(base / "AppData/Local"),
               APPDATA=str(base / "AppData/Roaming"), TEMP=str(base / "tmp"), TMP=str(base / "tmp"),
               WORKBUDDY_CONFIG_DIR=str(home), CODEBUDDY_CONFIG_DIR=str(home),
               WORKBUDDY_USER_DATA_DIR=str(home / "app"), NO_COLOR="1", CI="true",
               NO_PROXY="127.0.0.1,localhost")
    return env


def _invoke(job, store):
    home = WorkBuddyHistory.writable_home(profile(job["profile"])["home"])
    model = job.get("model")
    if not model or model.startswith(Runner.GO_PREFIX) or not re.fullmatch(r"[\w][\w./:-]*", model):
        raise AgentError("WorkBuddy 需要独立 models.json 中的模型 ID，请勿用 Go 前缀替换本地模型")
    models({**job, "profile": {"home": str(home)}})
    project = Path(job["cwd"]).resolve(strict=True)
    resume = job.get("resume_session")
    session = resume or str(uuid4())
    prefix = b""
    if resume:
        prefix, source, _ = WorkBuddyHistory.source(home, session)
        if (source.resolve() != project or
                WorkBuddyHistory.path(home, session).parent.name != WorkBuddyHistory.slug(project)):
            raise AgentError("WorkBuddy 续接会话不属于当前项目")
    args = [Runner.executable("node"), str(_entrypoint()), "--model", model, "--print",
            "--tools", "", "--verbose", "--input-format", "stream-json", "--output-format", "stream-json",
            "--include-partial-messages", "--resume" if resume else "--session-id", session]
    prompt = Runner.prompt(job)
    store.session(job["job_id"], session)
    process = subprocess.Popen(args, env=_environment(home), cwd=project, stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8",
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    stream = StreamSession(job, store)
    result = stream.exchange(process, session_id=session)
    if result is None:
        return None, None
    if (result.get("type") != "result" or result.get("subtype") != "success" or result.get("is_error")
            or result.get("session_id") != session):
        raise AgentError("WorkBuddy 未返回指定会话的成功结果")
    # On resume 5.4.4 can send the full assistant message and an empty result.
    # The same text must also be present in the newly appended native record.
    reply = result.get("result") or stream.partial
    if not isinstance(reply, str) or not reply.strip():
        raise AgentError("WorkBuddy 未返回有效正文")
    raw, source, _ = WorkBuddyHistory.source(home, session)
    if source.resolve() != project or not raw.startswith(prefix):
        raise AgentError("WorkBuddy 会话路径或原始历史发生变化")
    events = [json.loads(line) for line in raw[len(prefix):].splitlines() if line.strip()]
    messages = [e for e in events if e["type"] == "message"]
    if (len(messages) != 2 or messages[0]["role"] != "user" or messages[1]["role"] != "assistant"
            or messages[1]["status"] != "completed" or messages[1]["providerData"]["model"] != model
            or messages[0]["content"][0]["text"] != prompt or messages[1]["content"][0]["text"] != reply):
        raise AgentError("WorkBuddy 写入的消息、角色或模型与本次模型请求不符")
    usage = result.get("usage")
    if isinstance(usage, dict):
        job["usage"] = {k: v for k, v in usage.items() if isinstance(v, int)}
    if hasattr(store, "selection"):
        store.selection(job["job_id"], messages[1]["providerData"]["model"], None)
    return session, reply


def models(job):
    """Read the isolated WorkBuddy catalog without creating or changing files."""
    try:
        home = Path(job["profile"]["home"]).expanduser().resolve()
        config = json.loads((home / "models.json").read_bytes())
        definitions, enabled = config["models"], config["availableModels"]
        if not isinstance(definitions, list) or not isinstance(enabled, list):
            raise ValueError
        options = []
        for item in definitions:
            if not isinstance(item, dict):
                continue
            model_id = item.get("id")
            if (isinstance(model_id, str) and not model_id.startswith(Runner.GO_PREFIX) and enabled.count(model_id) == 1
                    and sum(isinstance(row, dict) and row.get("id") == model_id for row in definitions) == 1
                    and re.fullmatch(r"[\w][\w./:-]*", model_id)):
                label = item.get("name")
                options.append({"value": model_id, "name": label if isinstance(label, str) and label else model_id})
        current = job.get("model")
        available = {item["value"] for item in options}
        if current is not None and current not in available:
            raise AgentError("WorkBuddy 指定模型未在独立配置中唯一启用")
        if not options:
            raise AgentError("WorkBuddy 独立配置没有可用模型")
        if current is None and len(options) == 1:
            current = options[0]["value"]
        selector = {"category": "model", "type": "select", "currentValue": current, "options": options}
        return {"agent": job["agent"], "cwd": job["cwd"], "source": "profile", "model": selector,
                "thought_level": None, "model_id": current, "effort": None}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise AgentError("无法读取 WorkBuddy 独立模型目录") from exc


def run(job, store):
    try:
        session, reply = _invoke(job, store)
    except (OSError, ValueError, IndexError, KeyError, TypeError, AttributeError) as exc:
        raise AgentError("WorkBuddy 独立模型配置、会话或运行时结果无法核对") from exc
    if not session:
        return "cancelled", "", "WorkBuddy interrupted"
    return "completed", reply, ""

"""ZCode's bidirectional desktop App Server, restricted to an explicitly configured profile."""

from collections import deque
import json
import os
from pathlib import Path
import re
import subprocess
import time
from uuid import uuid4

from agent_runner import AgentError, Protocol, Runner
from zcode_history import ZCodeHistory
import zcode_runtime


def profile(settings):
    location = settings.get("home") or os.environ.get("MINDSKIFF_ZCODE_HOME")
    if not location:
        raise AgentError("ZCode 后台任务需要配置独立的 MINDSKIFF_ZCODE_HOME 或 agents.zcode.home")
    home = Path(location).expanduser().resolve()
    if home.name != ".zcode" or home.parent == Path.home().resolve():
        raise AgentError("ZCode 后台任务只允许使用独立用户目录中的 .zcode")
    return {"transport": "zcode", "home": str(home)}


def validate(job, home):
    model = job.get("model")
    if not model or model.startswith(Runner.GO_PREFIX):
        raise AgentError("ZCode 需指定与独立配置匹配的 provider/model，未启用自动 Go 注入")
    wanted = ZCodeHistory.selection(model)
    session = job.get("resume_session")
    if session:
        raw, project, _ = ZCodeHistory.source(home, session)
        if not project or project.resolve() != Path(job["cwd"]).resolve():
            raise AgentError("ZCode 会话所属项目与本次任务不一致")
        actual = ZCodeHistory.bound_model(json.loads(raw))
    else:
        actual = _profile_selection(home, check_level=job.get("effort") is not None)
    if not isinstance(actual, dict) or any(actual.get(k) != wanted[k] for k in ("providerId", "modelId")):
        raise AgentError("ZCode 指定模型与独立配置的默认模型或原会话绑定不一致")
    options = actual.get("options")
    bound_effort = options.get("reasoningLevel") if isinstance(options, dict) else None
    if job.get("effort") is not None and bound_effort != job["effort"]:
        raise AgentError("ZCode 独立配置或原会话未绑定指定 reasoningLevel")
    return f"{actual['providerId']}/{actual['modelId']}", bound_effort


def _check_level(model, api, level):
    # ZCode replaces invalid defaults with an effective level such as "max".
    # Match only the packaged rules for this API, never execute provider mappings.
    if not level or not api.get("type"):
        return
    try:
        path = zcode_runtime.entrypoint().parent.parent / "config/provider/zcode-builtin.json"
        rules = json.loads(path.read_bytes())["config"]["modelConfigRules"]
    except FileNotFoundError:
        # Profiles can also be inspected on machines without the packaged runtime.
        return
    values = None
    for group in ("modelRules", "modelApiRules", "providerSiteRules"):
        for rule in rules.get(group, []):
            levels = rule["config"].get("optionSpecs", {}).get("reasoningLevel", {}).get("values")
            if levels is None:
                continue
            if not re.fullmatch(rule["modelMatch"], model, re.IGNORECASE):
                continue
            if "apiTypeMatch" in rule and not re.fullmatch(rule["apiTypeMatch"], api["type"]):
                continue
            if "baseUrlMatch" in rule and not re.fullmatch(rule["baseUrlMatch"], api.get("baseUrl", "")):
                continue
            values = levels
    if values is not None and level not in values:
        raise AgentError("ZCode 随包模型规则不支持配置中的 reasoningLevel，请核对独立配置")


def _profile_selection(home, *, check_level=True):
    """Return the usable configured default, without exposing provider details."""
    data = json.loads((Path(home) / "v2/provider_config.json").read_bytes())
    config = data["config"]
    selected = config.get("defaultModelSelection")
    if not isinstance(selected, dict):
        raise AgentError("ZCode 独立配置未设置默认模型")
    provider, model = selected.get("providerId"), selected.get("modelId")
    rules = config.get("providerConfigRules", {}).get("providerRules", [])
    definition = next((rule["config"] for rule in rules
                       if isinstance(rule, dict) and rule.get("providerId") == provider
                       and isinstance(rule.get("config"), dict)
                       and model in rule["config"].get("personalModelIds", [])), None)
    if (rules and definition is None) or not isinstance(provider, str) or not isinstance(model, str):
        raise AgentError("ZCode 默认模型未在独立配置中启用")
    options = selected.get("options") or {}
    if check_level and definition:
        _check_level(model, definition.get("api") or {}, options.get("reasoningLevel"))
    return {"providerId": provider, "modelId": model, "options": options}


def models(job):
    try:
        home = Path(job["profile"]["home"]).expanduser().resolve()
        selection = _profile_selection(home)
        level = selection.get("options", {}).get("reasoningLevel")
        model_id = f"{selection['providerId']}/{selection['modelId']}"
        requested = job.get("model")
        if requested is not None and requested != model_id:
            raise AgentError("ZCode 只能选择独立配置中已启用的默认模型")
        effort = job.get("effort")
        if effort is not None and effort != level:
            raise AgentError("ZCode 无法修改独立配置绑定的 reasoningLevel")
        model = {"category": "model", "type": "select", "currentValue": model_id,
                 "options": [{"value": model_id, "name": model_id}]}
        thinking = ({"category": "thought_level", "type": "select", "currentValue": level,
                     "options": [{"value": level, "name": level}]} if level else None)
        return {"agent": job["agent"], "cwd": job["cwd"], "source": "profile", "model": model,
                "thought_level": thinking, "model_id": model_id, "effort": level}
    except AgentError:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise AgentError("无法读取 ZCode 独立模型配置") from exc


class ZCodeServer:
    def __init__(self, job, store, process):
        self.job, self.store = job, store
        self.identity = job["job_id"]
        self.rpc = Protocol(process, jsonrpc=False)
        self.pending = deque()
        self.session = None
        self.input_id = str(uuid4())
        self.turn = None
        self.cancel = None
        self.partial = ""
        self.updated = 0

    def receive(self):
        event = self.rpc.next(.25)
        if not event:
            return
        if "method" not in event:
            return event
        params = event.get("params") or {}
        if "id" in event:
            if event["method"] == "session/requestRuntimePreferences":
                self.rpc.send(id=event["id"], result={"nativeSearchEnhancementsEnabled": False,
                                                      "memoryEnabled": False})
            else:
                self.rpc.send(id=event["id"], error={"code": -32601, "message": "Unsupported client request"})
        elif event["method"] == "session/event" and self.session and params.get("sessionId") == self.session:
            self.pending.append(params)

    def call(self, method, params):
        seq = self.rpc.request(method, params)
        deadline = time.monotonic() + 45
        last_tick = 0
        while time.monotonic() < deadline:
            now = time.monotonic()
            if now - last_tick >= .25:
                last_tick = now
                if self.store.tick(self.identity) and method != "session/send":
                    raise Cancelled
            event = self.receive()
            if event and event.get("id") == seq:
                if "error" in event:
                    raise AgentError(f"ZCode 拒绝 {method} 请求")
                return event["result"]
        raise AgentError(f"ZCode {method} 等待超时")

    def execute(self):
        job = self.job
        resume = job.get("resume_session")
        selected = ZCodeHistory.selection(job["model"])
        level = job.get("bound_effort")
        # The desktop protocol can report build even when plan is requested.
        # Restrict the tools at the session boundary, including for existing sessions.
        denied = "Bash Write Edit WebFetch WebSearch Task AskUserQuestion ExitPlanMode".split()
        allowed = ["Read", "Glob", "Grep"]
        if job.get("text_only"):
            denied.extend(allowed)
        params = {"workspace": {"workspacePath": job["cwd"], "workspaceKey": job["cwd"]},
                  "toolAllowlist": allowed, "toolDenylist": denied, "mcpServers": []}
        if level:
            params["thoughtLevel"] = level
            selected["options"] = {"reasoningLevel": level}
        if resume:
            snapshot = self.call("session/resume", {**params, "sessionId": resume})
        else:
            snapshot = self.call("session/create", {**params, "mode": "plan", "model": selected,
                                                    "titleGenerationEnabled": False})
        session = snapshot["session"]
        self.session = session["sessionId"]
        if (not self.session or resume and self.session != resume
                or Path(session["workspace"]["workspacePath"]).resolve() != Path(job["cwd"]).resolve()):
            raise AgentError("ZCode 返回的会话或项目不符")
        settings = snapshot["settings"]
        actual = settings["model"]["current"]
        model = f"{actual['providerId']}/{actual['modelId']}"
        effort = (actual.get("options") or {}).get("reasoningLevel")
        if model != job["model"] or (level and effort != level):
            raise AgentError("ZCode 未确认指定模型和 reasoningLevel，已停止发送")
        if hasattr(self.store, "selection"):
            self.store.selection(self.identity, model, effort)
        subscribed = self.call("session/subscribe", {"sessionId": self.session, "deliveryKind": "desktop-continuous"})
        if subscribed["sessionId"] != self.session:
            raise AgentError("ZCode 事件订阅会话不符")
        if self.store.tick(self.identity):
            return None, None
        sent = self.call("session/send", {"sessionId": self.session, "content": Runner.prompt(job),
                                          "inputId": self.input_id, "modelSelection": actual,
                                          "toolDenylist": denied})
        if sent.get("accepted") is not True or sent["sessionId"] != self.session:
            raise AgentError("ZCode 未接收本次请求")
        return self.wait()

    def wait(self):
        last_tick = 0
        start_deadline = time.monotonic() + 45
        while True:
            now = time.monotonic()
            if not self.turn and not self.cancel and now > start_deadline:
                raise AgentError("ZCode 未确认本次请求的轮次 ID")
            if now - last_tick >= .25:
                last_tick = now
                if self.store.tick(self.identity) and not self.cancel:
                    self.cancel = self.rpc.request("session/stop", {"sessionId": self.session})
                    deadline = now + 20
                if self.cancel and now > deadline:
                    raise AgentError("ZCode 未确认 session/stop")
            if not self.pending:
                event = self.receive()
                if self.cancel and event and event.get("id") == self.cancel:
                    if "error" in event:
                        raise AgentError("ZCode 拒绝 session/stop")
                    return None, None
                continue
            data = self.pending.popleft()
            kind, payload = data["type"], data.get("payload") or {}
            if kind == "turn.started" and payload.get("inputId") == self.input_id:
                self.turn = data["turnId"]
            if kind == "turn.failed" and (self.turn and data.get("turnId") == self.turn
                                          or not self.turn and payload.get("inputId") == self.input_id):
                if self.cancel:
                    return None, None
                raise AgentError("ZCode 本轮执行失败")
            if not self.turn or data.get("turnId") != self.turn:
                continue
            if kind == "model.streaming" and payload.get("kind") == "text_delta":
                self.partial = (self.partial + payload["delta"])[-16000:]
                if hasattr(self.store, "progress") and now - self.updated >= .2:
                    self.store.progress(self.identity, {"text": self.partial}, turn_id=self.turn)
                    self.updated = now
            if kind == "turn.completed":
                reply = payload.get("response")
                if (payload.get("resultType") != "success" or payload.get("inputId") != self.input_id
                        or not isinstance(reply, str) or not reply.strip()):
                    raise AgentError("ZCode 未返回本轮成功结果和正文")
                return self.session, reply


class Cancelled(Exception):
    pass


def _invoke(job, store, home):
    args = [*zcode_runtime.command(home), "app-server", "--surface", "desktop"]
    process = subprocess.Popen(args, env=zcode_runtime.environment(home), cwd=job["cwd"],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               encoding="utf-8", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    server = ZCodeServer(job, store, process)
    try:
        session, reply = server.execute()
    except Cancelled:
        return None, None
    finally:
        server.rpc.close()
    if session:
        confirmed = validate({**job, "resume_session": session}, home)
        if hasattr(store, "selection"):
            store.selection(job["job_id"], *confirmed)
    return session, reply


def run(job, store):
    try:
        home = ZCodeHistory.writable_home(profile(job["profile"])["home"])
        _, level = validate(job, home)
        session, reply = _invoke({**job, "bound_effort": level}, store, home)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise AgentError("无法启动 ZCode 或核对独立配置、会话与模型，请关闭占用该库的窗口") from exc
    if not session:
        return "cancelled", "", "ZCode interrupted"
    if job.get("resume_session") and job["resume_session"] != session:
        raise AgentError("ZCode 续接返回了不同的会话 ID")
    store.session(job["job_id"], session)
    return "completed", reply, ""

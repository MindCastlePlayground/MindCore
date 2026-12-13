"""ZCode's headless plan-mode task runner, restricted to an explicitly configured profile."""

import json
import os
from pathlib import Path
import subprocess

from agent_runner import AgentError, Runner
from zcode_history import ZCodeHistory
import zcode_runtime


# The packaged CLI only accepts prompt text in argv. Read it inside Node to
# keep both delegated context and summaries out of the system process list.
_STDIN = ('const fs=require("node:fs");process.argv.push("--prompt",fs.readFileSync(0,"utf8"));'
          'require("node:module").runMain();')


def profile(settings):
    location = settings.get("home") or os.environ.get("MINDCORE_ZCODE_HOME")
    if not location:
        raise AgentError("ZCode 后台任务需要配置独立的 MINDCORE_ZCODE_HOME 或 agents.zcode.home")
    home = Path(location).expanduser().resolve()
    if home.name != ".zcode" or home.parent == Path.home().resolve():
        raise AgentError("ZCode 后台任务只允许使用独立用户目录中的 .zcode")
    return {"transport": "zcode", "home": str(home)}


def _validate(job, home):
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
        data = json.loads((home / "v2/provider_config.json").read_bytes())
        actual = data["config"].get("defaultModelSelection")
    if not isinstance(actual, dict) or any(actual.get(k) != wanted[k] for k in ("providerId", "modelId")):
        raise AgentError("ZCode 指定模型与独立配置的默认模型或原会话绑定不一致")


def _prompt(job):
    # ZCode derives its sidebar title from the first line of the prompt.
    # Keep the assignment first and retain the scope limits on delegated turns.
    if job.get("text_only") or job.get("wake_notification"):
        return job["prompt"]
    return job["prompt"] + "\n\n" + Runner.EXECUTOR.removeprefix("[EXECUTOR] ").strip()


def _invoke(job, store, home):
    node, script = zcode_runtime.command(home)
    args = [node, "-e", _STDIN, script, "--cwd", str(job["cwd"]), "--mode", "plan", "--surface", "desktop",
            "--output-format", "stream-json", "--disallowed-tools",
            "Bash Write Edit WebFetch WebSearch Task AskUserQuestion ExitPlanMode" +
            (" Read Glob Grep" if job.get("text_only") else "")]
    if job.get("resume_session"):
        args.extend(["--resume", job["resume_session"]])
    with subprocess.Popen(args, env=zcode_runtime.environment(home), cwd=job["cwd"],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
        request = _prompt(job).encode("utf-8")
        try:
            while True:
                try:
                    output, _ = proc.communicate(request, timeout=0.6)
                    break
                except subprocess.TimeoutExpired:
                    request = None
                    if store.tick(job["job_id"]):
                        proc.terminate()
                        return None, None
        finally:
            if proc.poll() is None:
                proc.kill()
    completed = result = None
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "turn.completed":
            completed = event.get("sessionId")
        elif event.get("type") == "result":
            result = event
    if proc.returncode or not completed or not result or result.get("sessionId") != completed:
        raise AgentError(f"ZCode 未返回同一会话的完成事件和结果，退出码 {proc.returncode}")
    reply = result.get("response")
    if not isinstance(reply, str) or not reply.strip():
        raise AgentError("ZCode 未返回正文")
    _validate({**job, "resume_session": completed}, home)
    return completed, reply


def run(job, store):
    try:
        home = ZCodeHistory.writable_home(profile(job["profile"])["home"])
        _validate(job, home)
        session, reply = _invoke(job, store, home)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise AgentError("无法启动 ZCode 或核对独立配置、会话与模型，请关闭占用该库的窗口") from exc
    if not session:
        return "cancelled", "", "ZCode interrupted"
    if job.get("resume_session") and job["resume_session"] != session:
        raise AgentError("ZCode 续接返回了不同的会话 ID")
    store.session(job["job_id"], session)
    return "completed", reply, ""

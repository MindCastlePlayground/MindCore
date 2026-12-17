import json
import os
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from agent_runner import Runner
from gemini_session import GeminiSession
from test_mcp_reconnect import payload, run_rpc


class LoopbackGemini(BaseHTTPRequestHandler):
    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append(request)
        candidate = {"index": 0, "content": {"role": "model", "parts": [{"text": self.server.reply}]},
                     "finishReason": "STOP"}
        result = {"totalTokens": 100, "candidates": [candidate],
                  "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 8,
                                    "totalTokenCount": 108}}
        streaming = ":streamGenerateContent" in self.path
        body = json.dumps(result).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream" if streaming else "application/json")
        self.end_headers()
        self.wfile.write(b"data: " + body + b"\n\n" if streaming else body)

    def log_message(self, *args):
        pass


def test_native_resume_reads_compact_and_persists_on_same_session(tmp_path):
    entrypoint = os.environ.get("MINDSKIFF_GEMINI_ENTRYPOINT")
    if not entrypoint:
        pytest.skip("set MINDSKIFF_GEMINI_ENTRYPOINT to Gemini CLI bundle/gemini.js")
    node = shutil.which("node")
    assert node and Path(entrypoint).is_file()
    project, home = tmp_path / "project", tmp_path / ".gemini"
    project.mkdir()
    summary, prompt, reply = "压缩摘要值 Q-981", "请确认本次合成续聊。", "Gemini 合成续聊确认"
    rows = [{"kind": "message", "role": "user", "text": "归档项目已开始。"},
            {"kind": "message", "role": "assistant", "text": "已记录。"},
            {"kind": "compact", "role": None, "text": summary},
            {"kind": "compact", "role": None, "text": ""},
            {"kind": "message", "role": "user", "text": "已更新归档任务。"},
            {"kind": "message", "role": "assistant", "text": "已保存更新。"}]
    session, _ = GeminiSession.import_rows(home, project, rows, "native-resume-test", "resume check")
    (home / "settings.json").write_text(json.dumps({
        "security": {"auth": {"selectedType": "gemini-api-key"}}, "telemetry": {"enabled": False},
        "model": {"name": "gemini-2.5-flash"},
    }), encoding="utf-8")
    with ThreadingHTTPServer(("127.0.0.1", 0), LoopbackGemini) as server:
        server.requests, server.reply = [], reply
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        env = {key: value for key, value in os.environ.items() if key.upper() in Runner.SYSTEM_ENV}
        local = {"GEMINI_CLI_HOME": str(tmp_path), "GEMINI_CLI_TRUST_WORKSPACE": "true",
                 "GEMINI_API_KEY": "synthetic-local-fixture", "GOOGLE_API_KEY": "",
                 "GOOGLE_GENAI_USE_VERTEXAI": "", "GOOGLE_GENAI_USE_GCA": "",
                 "NO_PROXY": "127.0.0.1,localhost",
                 "GOOGLE_GEMINI_BASE_URL": f"http://127.0.0.1:{server.server_port}"}
        env.update(local)
        try:
            result = subprocess.run(
                [node, entrypoint, "--resume", session, "-p", prompt,
                 "--model", "gemini-2.5-flash", "--output-format", "json"],
                cwd=project, env=env, capture_output=True, encoding="utf-8", timeout=45,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            assert result.returncode == 0, result.stderr
            output = json.loads(result.stdout)
            assert (output["session_id"], output["response"].strip()) == (session, reply)
            contents = [[part.get("text") for content in request.get("contents", [])
                         for part in content.get("parts", [])] for request in server.requests]
            model_context = next(parts for parts in contents if prompt in parts)
            assert model_context.count(summary) == 1
            assert "归档项目已开始。" in model_context and "已更新归档任务。" in model_context
            file, _, _ = GeminiSession.source(home, session)
            native, observed, _, bad = GeminiSession.parse(file.read_bytes())
            assert native == session and not bad
            assert [(row["kind"], row["role"], row["text"]) for row in observed] == [
                (row["kind"], row["role"], row["text"]) for row in rows
            ] + [("message", "user", prompt), ("message", "assistant", reply)]
            check_mcp_reconnect(tmp_path, project, node, entrypoint, local, session, reply)
        finally:
            server.shutdown()
            worker.join()


def check_mcp_reconnect(root, project, node, entrypoint, env, origin, reply):
    caller, agent = "gemini-fixture", "gemini-cli"
    state, config = root / "jobs.sqlite", root / "mcp.json"
    route = {"agent": agent, "cwd": str(project)}
    config.write_text(json.dumps({
        "agents": {agent: {"command": node, "args": [entrypoint, "--acp"], "env": env,
                           "omit_env": ["GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_CLOUD_PROJECT",
                                        "GOOGLE_CLOUD_LOCATION"]}},
        "callers": {caller: {**route, "session_id": origin}},
    }), encoding="utf-8")

    def rpc(tool, arguments):
        result, = run_rpc(state, root, [(tool, arguments)], config)
        assert not result["isError"], payload(result)
        return payload(result)

    def completed(job):
        status = {"job_id": job, "wait_seconds": 10}
        for _ in range(6):
            result = rpc("status", status)
            if result["status"] not in {"queued", "running"} or result.get("permission_request"):
                break
        assert result["status"] == "completed", (
            result["status"], result["message"], bool(result.get("permission_request")),
        )
        assert result["reply"].strip() == reply
        return result

    request = {**route, "caller": caller, "prompt": "请直接确认合成 MCP 任务。"}
    job = rpc("dispatch", {**request, "wake_caller": True})["job_id"]
    first = completed(job)
    assert first["session_id"] != origin
    assert any(row["job_id"] == job for row in rpc("inbox", {"caller": caller}))
    assert rpc("ack", {"caller": caller, "job_id": job}) == {"acknowledged": True}
    wake = rpc("wake", {"caller": caller, "job_id": job})["job_id"]
    assert completed(wake)["session_id"] == origin
    resumed = rpc("dispatch", {**request, "prompt": "请再次确认同一合成 MCP 任务。", "resume_job_id": job})["job_id"]
    assert completed(resumed)["session_id"] == first["session_id"]

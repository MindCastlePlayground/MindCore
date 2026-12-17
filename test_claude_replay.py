"""Isolated Claude Code replay check against a loopback Messages endpoint.

Zero-cost mode uses a deterministic local reply. ``--run-go --go-model MODEL``
asks OpenCode Go to answer only the synthetic random marker extracted from the
local Claude request, then returns that answer through the same local endpoint.
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from claude_session import ClaudeSession


ROOT = Path(__file__).resolve().parent
REPLY = "MindCore local synthetic gateway reply"
PROMPT = "Continue the imported synthetic session. Reply with a short answer."


def _message_text(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from _message_text(item)
    elif isinstance(value, dict):
        for key in ("content", "text"):
            if key in value:
                yield from _message_text(value[key])


def _events(reply, model):
    events = (
        ("message_start", {"type": "message_start", "message": {
            "id": "msg_mindcore_synthetic", "type": "message", "role": "assistant",
            "model": model, "content": [], "stop_reason": None, "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1},
        }}),
        ("content_block_start", {"type": "content_block_start", "index": 0,
                                  "content_block": {"type": "text", "text": ""}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                  "delta": {"type": "text_delta", "text": reply}}),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        ("message_delta", {"type": "message_delta", "delta": {
            "stop_reason": "end_turn", "stop_sequence": None},
                            "usage": {"output_tokens": 8}}),
        ("message_stop", {"type": "message_stop"}),
    )
    return "".join(f"event: {name}\ndata: {json.dumps(body)}\n\n" for name, body in events).encode()


class ReplayGateway(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, marker, token, go_model=None, *, allowed_context=None, question=None,
                 expected_answer=None):
        self.marker = marker
        self.token = token
        self.go_model = go_model
        self.allowed_context = allowed_context
        self.question = question
        self.expected_answer = expected_answer
        self.request_count = 0
        self.marker_seen = False
        self.reply = REPLY
        self.error = None
        self.internal_error = None
        self.go_called = False
        self.go_call_count = 0
        self.go_usage = None
        self.strict_context_validated = False
        self._state_lock = threading.Lock()
        super().__init__(("127.0.0.1", 0), ReplayHandler)

    def handle_error(self, _request, _client_address):
        error_type = sys.exc_info()[0]
        if error_type is not ConnectionResetError:
            self.internal_error = error_type.__name__ if error_type else "UnknownError"


class ReplayHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, _format, *_args):
        return

    def do_HEAD(self):
        if self.path.split("?", 1)[0] == "/api/hello":
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path.split("?", 1)[0] != "/v1/messages":
            self.send_error(404)
            return
        expected = "Bearer " + self.server.token
        if not hmac.compare_digest(self.headers.get("Authorization", ""), expected):
            self.send_error(401)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 4 * 1024 * 1024:
                raise ValueError
            request = json.loads(self.rfile.read(length))
            messages = request.get("messages")
            if not isinstance(messages, list):
                raise ValueError
            marker_seen = any(self.server.marker in text
                              for message in messages
                              for text in _message_text(message))
            if not marker_seen:
                raise ValueError
            with self.server._state_lock:
                self.server.request_count += 1
                self.server.marker_seen = True
                call_go = self.server.go_model and not self.server.go_called
                if call_go:
                    self.server.go_called = True
                    self.server.go_call_count += 1
            reply = self.server.reply
            if call_go:
                # Strict mode matches synthetic context against Claude's request,
                # then rebuilds a minimal allowlisted prompt. It does not forward
                # system text, settings, IDs or arbitrary request content.
                from go_provider import complete
                prompt = "Reply only with this synthetic marker: " + self.server.marker
                if self.server.allowed_context is not None:
                    by_role = {"user": [], "assistant": []}
                    for item in messages:
                        role = item.get("role") if isinstance(item, dict) else None
                        if role in by_role:
                            by_role[role].extend(_message_text(item.get("content")))
                    selected = []
                    for role, text in self.server.allowed_context:
                        if not any(text in candidate for candidate in by_role[role]):
                            raise ValueError("synthetic allowlisted history was not present")
                        selected.append(f"{role}: {text}")
                    if not any(self.server.question in candidate for candidate in by_role["user"]):
                        raise ValueError("synthetic question was not present")
                    selected.append("user: " + self.server.question)
                    prompt = ("Use only this synthetic migrated conversation and answer its final question.\n"
                              + "\n".join(selected))
                    with self.server._state_lock:
                        self.server.strict_context_validated = True
                result = complete(prompt,
                                  model=self.server.go_model,
                                  session_id="mindcore-replay-" + uuid.uuid4().hex, max_tokens=1536)
                reply = result["text"]
                expected_answer = self.server.expected_answer or self.server.marker
                if reply.strip() != expected_answer:
                    raise ValueError("Go did not return the expected synthetic response")
                with self.server._state_lock:
                    self.server.reply = reply
                    self.server.go_actual_model = result["model"]
                    self.server.go_usage = result.get("usage", {})
            payload = _events(reply, request.get("model", "claude-opus-5-5"))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            self.wfile.flush()
        except Exception as error:
            # Keep request bodies, headers and provider error details out of logs.
            with self.server._state_lock:
                self.server.error = type(error).__name__
            self.send_error(400)


def _environment(config_home, gateway):
    env = os.environ.copy()
    for key in (
        "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN",
        "ANTHROPIC_BASE_URL", "ANTHROPIC_BEDROCK_BASE_URL", "ANTHROPIC_VERTEX_BASE_URL",
        "ANTHROPIC_FOUNDRY_BASE_URL", "ANTHROPIC_AWS_BASE_URL", "CLAUDE_CODE_USE_BEDROCK",
        "CLAUDE_CODE_USE_VERTEX", "AWS_BEARER_TOKEN_BEDROCK", "GOOGLE_APPLICATION_CREDENTIALS",
        "ANTHROPIC_CUSTOM_HEADERS", "OPENCODE_GO_API_KEY", "OPENAI_API_KEY",
    ):
        env.pop(key, None)
    env.update({
        "CLAUDE_CONFIG_DIR": str(config_home),
        "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{gateway.server_address[1]}",
        "ANTHROPIC_AUTH_TOKEN": gateway.token,
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "HTTP_PROXY": "", "HTTPS_PROXY": "", "ALL_PROXY": "", "NO_PROXY": "*",
    })
    return env


def run_replay(work_root: Path, go_model=None):
    project = work_root / "project"
    config_home = work_root / "claude-config"
    project.mkdir()
    config_home.mkdir()
    marker = "MC" + secrets.token_hex(8)
    synthetic_id = str(uuid.uuid4())
    rows = [{"id": "synthetic-user-row", "kind": "message", "role": "user", "text": marker}]
    session, transcript = ClaudeSession.import_rows(
        config_home, project, rows, "claude-replay-" + synthetic_id, "Synthetic replay fixture"
    )
    original = transcript.read_bytes()
    token = secrets.token_urlsafe(32)
    gateway = ReplayGateway(marker, token, go_model=go_model)
    server_thread = threading.Thread(target=gateway.serve_forever, daemon=True)
    server_thread.start()
    try:
        command = [
            "claude", "--print", "--tools", "", "--model", "claude-opus-5-5",
            "--effort", "medium", "--resume", session, "--output-format", "json",
        ]
        completed = subprocess.run(
            command, input=PROMPT, text=True, encoding="utf-8", capture_output=True,
            cwd=project, env=_environment(config_home, gateway), timeout=120,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        assert completed.returncode == 0, "Claude Code local replay command failed"
        assert gateway.error is None, "Loopback Messages endpoint rejected the synthetic test request"
        assert gateway.internal_error is None, "Loopback Messages endpoint encountered an unexpected server error"
        assert gateway.request_count >= 1 and gateway.marker_seen, "Imported synthetic history was not sent"
        output = json.loads(completed.stdout)
        assert output.get("session_id") == session, "Claude Code did not reopen the requested session ID"
        assert output.get("result") == gateway.reply, "Claude Code did not return the local gateway response"
        source, source_project, _ = ClaudeSession.source(config_home, session)
        assert source.resolve() == transcript.resolve(), "Claude Code wrote a different transcript path"
        assert source_project.resolve() == project.resolve(), "Claude Code changed the session project"
        raw = source.read_bytes()
        assert marker.encode() in raw, "Imported synthetic history was not preserved"
        assert raw.startswith(original) and gateway.reply.encode() in raw[len(original):], (
            "Local response was not appended to the reopened session")
        ClaudeSession.tip(raw, session)
        result = {"session_id_matches": True, "local_request_count": gateway.request_count,
                  "synthetic_marker_seen": True, "same_transcript_reloaded": True,
                  "reply_persisted": True}
        if go_model:
            assert gateway.go_call_count == 1, "OpenCode Go was not called exactly once"
            result["go_model"] = gateway.go_actual_model
        return result
    finally:
        gateway.shutdown()
        gateway.server_close()
        server_thread.join(timeout=5)


class TestClaudeReplay(unittest.TestCase):
    @unittest.skipUnless(shutil.which("claude"), "Claude Code CLI is not installed")
    def test_reopens_imported_session_through_loopback_gateway(self):
        with tempfile.TemporaryDirectory(prefix="mindskiff-claude-replay-") as directory:
            result = run_replay(Path(directory))
        self.assertTrue(result["session_id_matches"])
        self.assertTrue(result["synthetic_marker_seen"])
        self.assertTrue(result["same_transcript_reloaded"])
        self.assertTrue(result["reply_persisted"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-go", action="store_true",
                        help="可选付费模式：仅将本地请求中的合成随机口令发给 OpenCode Go")
    parser.add_argument("--go-model", required="--run-go" in sys.argv,
                        help="OpenCode Go 模型 ID，仅与 --run-go 同用")
    args = parser.parse_args()
    if args.run_go:
        with tempfile.TemporaryDirectory(prefix="mindskiff-claude-replay-") as directory:
            result = run_replay(Path(directory), go_model=args.go_model)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(TestClaudeReplay)
    return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())

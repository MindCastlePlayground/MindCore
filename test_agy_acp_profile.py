"""Opt-in, no-prompt ACP loading checks for isolated Antigravity profiles."""

import os
import secrets
import uuid

import pytest

from agent_runner import Acp, Runner
from agy_session import AgySession


pytestmark = pytest.mark.skipif(
    os.environ.get("MINDSKIFF_TEST_AGY") != "1",
    reason="set MINDSKIFF_TEST_AGY=1 to run the installed Antigravity ACP integration test",
)


class _LoadCapture(Acp):
    def __init__(self, job):
        super().__init__(job)
        self.methods = []
        self.chunks = []

    def call(self, method, params, timeout=None):
        self.methods.append(method)
        if method == "session/prompt":
            raise AssertionError("profile loading test must not send a prompt")
        return super().call(method, params, timeout)

    def update(self, event):
        params = event.get("params", {})
        update = params.get("update", {})
        kind = update.get("sessionUpdate")
        content = update.get("content", {})
        if (event.get("method") == "session/update"
                and kind in {"user_message_chunk", "agent_message_chunk"}
                and content.get("type") == "text"
                and isinstance(content.get("text"), str)):
            self.chunks.append((kind, content["text"]))
        super().update(event)


@pytest.mark.parametrize(
    ("desktop", "app_data_name"),
    [(False, "antigravity-cli"), (True, "antigravity")],
    ids=["cli-store", "desktop-store"],
)
def test_acp_load_uses_explicit_isolated_profile_without_prompt(
    tmp_path, monkeypatch, desktop, app_data_name
):
    # Each place the native runtime may resolve user or application data stays
    # below pytest's temporary root. The test never inherits a daily AGY_HOME.
    monkeypatch.delenv("AGY_HOME", raising=False)
    user_root = tmp_path / "isolated-user"
    user_root.mkdir()
    for variable, subdir in (
        ("USERPROFILE", "user"),
        ("HOME", "user"),
        ("LOCALAPPDATA", "localappdata"),
        ("APPDATA", "roaming"),
        ("TEMP", "temp"),
        ("TMP", "temp"),
        ("TMPDIR", "temp"),
    ):
        path = tmp_path / "environment" / subdir
        path.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv(variable, str(path if variable not in {"USERPROFILE", "HOME"} else user_root))

    project = tmp_path / "project"
    project.mkdir()
    selected_home = tmp_path / "selected-profile" / app_data_name
    decoy_home = user_root / ".gemini" / app_data_name
    identity = "synthetic-agy-acp-" + uuid.uuid4().hex
    expected = "MINDCORE-EXPECTED-" + secrets.token_hex(12).upper()
    decoy = "MINDCORE-DECOY-" + secrets.token_hex(12).upper()

    expected_rows = [
        {"id": "synthetic-user", "kind": "message", "role": "user",
         "text": "Synthetic target question. Token: " + expected},
        {"id": "synthetic-assistant", "kind": "message", "role": "assistant",
         "text": "Synthetic target answer. Token: " + expected},
    ]
    decoy_rows = [
        {"id": "synthetic-user", "kind": "message", "role": "user",
         "text": "Synthetic default decoy question. Token: " + decoy},
        {"id": "synthetic-assistant", "kind": "message", "role": "assistant",
         "text": "Synthetic default decoy answer. Token: " + decoy},
    ]
    session, target_db = AgySession.import_rows(
        selected_home, project, expected_rows, identity, "Synthetic profile test", desktop=desktop
    )
    decoy_session, decoy_db = AgySession.import_rows(
        decoy_home, project, decoy_rows, identity, "Synthetic default decoy", desktop=desktop
    )
    assert decoy_session == session
    assert selected_home.resolve() != decoy_home.resolve()
    assert target_db.resolve().is_relative_to(tmp_path.resolve())
    assert decoy_db.resolve().is_relative_to(tmp_path.resolve())
    assert expected not in AgySession.parse(AgySession.snapshot(decoy_db), session)[1][0]["text"]
    assert decoy in AgySession.parse(AgySession.snapshot(decoy_db), session)[1][0]["text"]

    base_profile = Runner.profile("agy", Runner.DEFAULTS["agy"])
    profile = Runner.agy_profile(base_profile, selected_home)
    profile = {
        **profile,
        "args": [*profile.get("args", ()), "--disable-telemetry",
                 "--include-default-customizations=false"],
    }
    assert "--gemini-dir" in profile["args"]
    assert "--app-data-dir" in profile["args"]
    assert "--disable-telemetry" in profile["args"]
    assert "--include-default-customizations=false" in profile["args"]
    assert "AGY_HOME" not in profile.get("env", {})

    client = _LoadCapture({"profile": profile, "cwd": str(project), "resume_session": session})
    with client.connected():
        client.open_session(timeout=45)

    assert client.session == session
    assert client.methods == ["initialize", "session/load"]
    assert not any(method in {"session/prompt", "session/new"} for method in client.methods)
    user_chunks = [text for kind, text in client.chunks if kind == "user_message_chunk"]
    assistant_chunks = [text for kind, text in client.chunks if kind == "agent_message_chunk"]
    assert user_chunks and assistant_chunks
    assert expected in "\n".join(user_chunks)
    assert expected in "\n".join(assistant_chunks)
    assert decoy not in "\n".join(text for _, text in client.chunks)

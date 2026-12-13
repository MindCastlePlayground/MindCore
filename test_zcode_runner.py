"""Synthetic tests for the isolated ZCode background runner."""

import json
import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest

from agent_runner import AgentError
from test_zcode_store_fixture import init_zcode_home
from zcode_history import ZCodeHistory
import zcode_runner


MODEL = "mindcore/kimi-k3"
SELECTION = {"providerId": "mindcore", "modelId": "kimi-k3"}


class Store:
    def __init__(self):
        self.sessions = []
        self.finished = []

    def session(self, job_id, session_id):
        self.sessions.append((job_id, session_id))

    def finish(self, job_id, status, reply, message):
        self.finished.append((job_id, status, reply, message))

    def tick(self, _job_id):
        return False


def profile(home):
    return {"transport": "zcode", "home": str(home)}


def job(home, cwd, *, model=MODEL, resume_session=None):
    return {
        "job_id": "job-zcode-test",
        "cwd": str(cwd),
        "agent": "zcode",
        "profile": profile(home),
        "prompt": "Synthetic prompt",
        "model": model,
        "resume_session": resume_session,
    }


def configure(home, selection=SELECTION):
    config = home / "v2" / "provider_config.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({
        "schemaVersion": 1,
        "config": {"defaultModelSelection": selection},
    }), encoding="utf-8")


def test_completed_turn_checks_the_actual_returned_session(tmp_path):
    task = job(tmp_path, tmp_path, resume_session="migrated")
    events = [{"type": "turn.completed", "sessionId": "migrated"},
              {"type": "result", "sessionId": "migrated", "response": "ok"}]
    with patch("zcode_runtime.command", return_value=("node", "zcode.cjs")), \
            patch("zcode_runtime.environment", return_value={}), \
            patch("subprocess.Popen") as start, patch.object(zcode_runner, "validate") as validate:
        proc = start.return_value.__enter__.return_value
        proc.returncode = 0
        proc.communicate.return_value = (b"\n".join(json.dumps(e).encode() for e in events), None)
        assert zcode_runner._invoke(task, Store(), tmp_path) == ("migrated", "ok")
        validate.assert_called_once_with(task, tmp_path)


def test_new_dispatch_requires_matching_explicit_model(tmp_path):
    home = tmp_path / "profile" / ".zcode"
    home.mkdir(parents=True)
    configure(home)
    cwd = tmp_path / "project"
    cwd.mkdir()
    store = Store()

    with patch.object(zcode_runner, "_invoke", return_value=("new-session", "Synthetic reply")) as invoke:
        result = zcode_runner.run(job(home, cwd), store)

    assert result == ("completed", "Synthetic reply", "")
    invoke.assert_called_once()
    assert invoke.call_args.args[0]["model"] == MODEL
    assert invoke.call_args.args[2] == home
    assert store.sessions == [("job-zcode-test", "new-session")]


def test_new_dispatch_rejects_model_that_disagrees_with_isolated_config(tmp_path):
    home = tmp_path / "profile" / ".zcode"
    home.mkdir(parents=True)
    configure(home, {"providerId": "mindcore", "modelId": "other-model"})
    cwd = tmp_path / "project"
    cwd.mkdir()
    store = Store()

    with patch.object(zcode_runner, "_invoke") as invoke:
        with pytest.raises(AgentError):
            zcode_runner.run(job(home, cwd), store)

    invoke.assert_not_called()
    assert store.sessions == []


def test_unconfigured_model_does_not_select_a_different_provider(tmp_path):
    home = tmp_path / "profile" / ".zcode"
    configure(home)
    with patch.object(zcode_runner, "_invoke") as invoke:
        for model in (None, "opencode-go/kimi-k3", "kimi-k3"):
            with pytest.raises(AgentError):
                zcode_runner.run(job(home, tmp_path, model=model), Store())
    invoke.assert_not_called()
    assert ZCodeHistory.selection(None) is None
    for model in ("opencode-go/kimi-k3", "kimi-k3"):
        with pytest.raises(ValueError):
            ZCodeHistory.selection(model)


def test_resume_requires_matching_project_model_and_returned_session_id(tmp_path):
    home = tmp_path / "profile" / ".zcode"
    home.mkdir(parents=True)
    configure(home)
    init_zcode_home(home)
    cwd = tmp_path / "project"
    cwd.mkdir()
    session_id, _ = ZCodeHistory.import_rows(
        home, cwd,
        [{"kind": "message", "role": "user", "text": "Earlier question"},
         {"kind": "message", "role": "assistant", "text": "Earlier answer"}],
        "runner-resume-fixture", "Runner resume fixture", model=MODEL,
    )
    store = Store()

    with patch.object(zcode_runner, "_invoke", return_value=(session_id, "Resumed reply")) as invoke:
        result = zcode_runner.run(job(home, cwd, resume_session=session_id), store)

    assert result == ("completed", "Resumed reply", "")
    invoke.assert_called_once()
    assert invoke.call_args.args[0]["resume_session"] == session_id
    assert store.sessions == [("job-zcode-test", session_id)]


@pytest.mark.parametrize("mismatch", ["project", "model", "returned_session"])
def test_resume_rejects_mismatched_project_model_or_returned_id(tmp_path, mismatch):
    home = tmp_path / "profile" / ".zcode"
    home.mkdir(parents=True)
    configure(home)
    init_zcode_home(home)
    cwd = tmp_path / "project"
    cwd.mkdir()
    session_id, _ = ZCodeHistory.import_rows(
        home, cwd,
        [{"kind": "message", "role": "user", "text": "Earlier question"},
         {"kind": "message", "role": "assistant", "text": "Earlier answer"}],
        "runner-resume-fixture-" + mismatch, "Runner resume fixture", model=MODEL,
    )
    if mismatch == "model":
        database = sqlite3.connect(home / "cli" / "db" / "db.sqlite")
        try:
            database.execute(
                "UPDATE session_entry SET data=? WHERE session_id=? AND type='runtime/model_selection'",
                (json.dumps({"modelSelection": {"providerId": "mindcore", "modelId": "other-model"}}),
                 session_id),
            )
            database.commit()
        finally:
            database.close()
    target_cwd = tmp_path / "other-project" if mismatch == "project" else cwd
    if mismatch == "project":
        target_cwd.mkdir()
    requested_model = MODEL
    returned_id = "different-session" if mismatch == "returned_session" else session_id
    store = Store()

    with patch.object(zcode_runner, "_invoke", return_value=(returned_id, "Synthetic reply")) as invoke:
        with pytest.raises(AgentError):
            zcode_runner.run(
                job(home, target_cwd, model=requested_model, resume_session=session_id), store)

    if mismatch == "returned_session":
        invoke.assert_called_once()
    else:
        invoke.assert_not_called()
    assert store.sessions == []

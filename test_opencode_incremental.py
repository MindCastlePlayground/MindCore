"""Return successive batches from one transfer using a synthetic OpenCode 2.x store."""

from contextlib import nullcontext
import json
import os

import pytest

from opencode_session import OpenCodeSession as OpenCode
from session_flow import SessionFlow


def turns():
    return [SessionFlow.row("q1", "user", "First question"),
            SessionFlow.row("a1", "assistant", "First reply"),
            SessionFlow.row("q2", "user", "Second question"),
            SessionFlow.row("a2", "assistant", "Second reply")]


def test_legacy_message_and_queue_advance():
    rows = turns()
    first = {"type": "synthetic", "id": "msg_original", **OpenCode._return_payload(rows[:2])}
    waiting = {"type": "synthetic", "id": first["id"], "payload": OpenCode._return_payload(rows[:2])}
    offset, identity, receipt = OpenCode._return_progress(first["id"], rows, [first], [waiting])
    assert offset == 2 and receipt is None and identity != first["id"]
    second = {"id": identity, "type": "synthetic", "payload": OpenCode._return_payload(rows[2:])}
    assert OpenCode._return_progress(first["id"], rows, [first], [second])[2]["state"] == "queued"
    settled = [first, {"id": identity, "type": "synthetic", **second["payload"]}]
    assert OpenCode._return_progress(first["id"], rows, settled, [second])[2]["state"] == "consumed"
    switched = {"id": "switch", "type": "model-switched"}
    assert OpenCode._return_progress(first["id"], rows, [switched, *settled], [])[2]["state"] == "consumed"
    with pytest.raises(ValueError):
        OpenCode._return_progress(first["id"], rows, [switched, first], [])
    for invalid in [[second, waiting], [{**waiting, "type": "user"}],
                    [waiting, {**second, "payload": {**second["payload"], "text": "edit"}}]]:
        with pytest.raises(ValueError):
            OpenCode._return_progress(first["id"], rows, [], invalid)
    with pytest.raises(ValueError):
        OpenCode._return_progress(first["id"], rows, [first, {"type": "user", "id": "local"}], [])


def test_other_process_writes_while_backing_up(tmp_path, monkeypatch):
    sid = "ses_Test"
    info = {"id": sid, "location": {"directory": str(tmp_path)}}
    original = {"info": info, "messages": []}
    history = []

    def request(server, timeout, path, payload=None):
        assert payload is None, "must not post into a session changed by a concurrent client"
        if path.endswith("/inbox"):
            return []
        if path == "/api/session/active":
            history.append({"id": "other", "type": "user"})
            return []
        return {"info": info, "messages": history.copy()}

    monkeypatch.setattr(OpenCode, "executable", lambda *_: "stub")
    monkeypatch.setattr(OpenCode, "_server", lambda *_: nullcontext())
    monkeypatch.setattr(OpenCode, "_request", request)
    with pytest.raises(ValueError, match="其他新增内容"):
        OpenCode.return_rows(None, json.dumps(original), sid, turns(), tmp_path, 5)
    assert json.loads((tmp_path / "before.json").read_bytes()) == original


@pytest.mark.skipif(os.getenv("MINDSKIFF_TEST_OPENCODE") != "1", reason="requires OpenCode 2.x CLI")
def test_native_queue_persists_only_pending_batches(tmp_path):
    cli = OpenCode.executable(desktop=True)
    project = tmp_path / "project"
    project.mkdir()
    home = tmp_path / "opencode"
    base = [SessionFlow.row("base", "user", "Original entry")]
    sid, export = OpenCode.import_rows(home, project, base, "two-batches", "Isolated", "local/fixture", tmp_path, cli)
    original = export.read_bytes()
    rows = turns()

    def send(name, data):
        run = tmp_path / name
        run.mkdir()
        return OpenCode.return_rows(home, original, sid, data, run, 40, cli)

    first = send("first", rows[:2])
    second = send("second", rows)
    assert first["state"] == second["state"] == "queued"
    assert first["messageId"] != second["messageId"]
    assert send("repeat", rows) == second
    with pytest.raises(ValueError, match="不同的回迁内容"):
        send("conflict", [{**rows[0], "text": "changed"}, *rows[1:]])
    backup = json.loads((tmp_path / "second" / "before-inbox.json").read_bytes())
    assert [item["id"] for item in backup] == [first["messageId"]]
    with OpenCode._server(cli, OpenCode._environment(home), project, 40) as server:
        inbox = OpenCode._request(server, 40, f"/api/session/{sid}/inbox")
    assert [entry["id"] for entry in inbox] == [first["messageId"], second["messageId"]]
    assert [entry["payload"]["metadata"]["rows"] for entry in inbox] == [
        OpenCode._return_payload(batch)["metadata"]["rows"] for batch in (rows[:2], rows[2:])]
    current = json.loads(OpenCode.export_session(home, project, sid, cli))
    assert current["messages"] == json.loads(original)["messages"]

import base64
import json
from pathlib import Path
from uuid import uuid4

import pytest

from grok_app import GrokAppHistory as App


def build_app_fixture(home, project, *, question="Synthetic question"):
    sid = str(uuid4())
    folder = home / "sessions" / sid
    folder.mkdir(parents=True)
    entry = {"id": sid, "projectId": "p", "agentSessionId": str(uuid4()), "title": "Fixture app"}
    (home / "sessions_index.json").write_text(json.dumps([entry, {"id": str(uuid4()), "title": "excluded"}]))
    (home / "projects.json").write_text(json.dumps([{"id": "p", "path": str(project), "trusted": True}]))
    journal = folder / "messages.json"
    contents = [{"id": "1", "role": "user", "content": question, "attachments": [{}]},
                {"id": "2", "role": "tool", "content": "tool-only"},
                {"id": "3", "role": "assistant", "content": "Synthetic answer", "thought": "hidden"},
                {"id": "4", "role": "assistant", "content": "error-only", "isError": True}]
    journal.write_bytes(json.dumps(contents, indent=2).encode() + b"\r\n")
    return sid, journal


def test_only_the_selected_app_journal_is_archived(tmp_path, monkeypatch):
    home = tmp_path / "app"
    monkeypatch.setenv("GROK_APP_HOME", str(home))
    assert App.default_home() == home
    sid, journal = build_app_fixture(home, tmp_path)
    raw, path, title = App.source(home, sid)
    assert title == "Fixture app" and path == tmp_path
    snap = json.loads(raw)
    assert base64.b64decode(snap["messages"]) == journal.read_bytes() and b"excluded" not in raw
    app_id, rows, opaque, invalid = App.parse(raw)
    assert (app_id, opaque, invalid) == (sid, 4, [])
    assert [r["text"] for r in rows] == ["Synthetic question", "Synthetic answer"]
    assert snap["agentSessionId"] != sid
    for wrong in ("../", snap["agentSessionId"]):
        with pytest.raises(ValueError):
            App.source(home, wrong)
        with pytest.raises(ValueError):
            App.parse(raw, wrong)


def test_worktree_compaction_and_duplicate_id(tmp_path):
    sid, journal = build_app_fixture(tmp_path, tmp_path)
    index = tmp_path / "sessions_index.json"
    entry = App.entry(tmp_path, sid)
    worktree = tmp_path / "worktree"
    entry["worktreePath"] = str(worktree)
    index.write_text(json.dumps([entry]))
    assert App.project(tmp_path, sid) == worktree
    messages = App.messages(tmp_path, sid)
    messages.append({"role": "tool", "marker": "context_compact", "content": "synthetic digest"})
    journal.write_text(json.dumps(messages))
    raw = App.source(tmp_path, sid)[0]
    last = App.parse(raw)[1][-1]
    assert (last["kind"], last["role"], last["text"]) == ("compact", None, "synthetic digest")
    index.write_text(json.dumps([entry, entry]))
    with pytest.raises(ValueError):
        App.source(tmp_path, sid)

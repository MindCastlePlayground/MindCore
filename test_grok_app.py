import base64
import json
from pathlib import Path
from uuid import uuid4

import pytest

from grok_app import GrokAppHistory as App
from grok_session import GrokSession


ROWS = [
    {"id": "u1", "kind": "message", "role": "user", "text": "synthetic question"},
    {"id": "a1", "kind": "message", "role": "assistant", "text": "synthetic answer"},
    {"id": "c1", "kind": "compact", "role": None, "text": "synthetic checkpoint"},
    {"id": "u2", "kind": "message", "role": "user", "text": "after checkpoint"},
]
DELTA = [
    {"id": "du", "kind": "message", "role": "user", "text": "synthetic follow-up"},
    {"id": "da", "kind": "message", "role": "assistant", "text": "synthetic response"},
    {"id": "dc", "kind": "compact", "role": None, "text": "new compact summary"},
]


def paired_fixture(home, project, *, identity="test-pair"):
    project.mkdir(parents=True, exist_ok=True)
    sid, journal = App.import_rows(home, project, ROWS, identity, "Synthetic pair")
    snap, source_project, title = App.source(home, sid)
    assert source_project == project and title == "Synthetic pair"
    return sid, journal, snap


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


def test_delegated_prompt_visible_without_changing_legacy_projection(tmp_path):
    sid, journal = build_app_fixture(tmp_path, tmp_path)
    items = App.messages(tmp_path, sid)
    items.extend([{"role": "user", "marker": "auto_wake", "content": "follow up"},
                  {"role": "assistant", "content": "new answer"}])
    journal.write_text(json.dumps(items))
    raw = App.source(tmp_path, sid)[0]
    assert [r["text"] for r in App.parse(raw)[1][-2:]] == ["follow up", "new answer"]
    old = json.loads(raw)
    del old["projectionVersion"]
    _, rows, opaque, _ = App.parse(json.dumps(old).encode())
    assert opaque == 5 and [r["text"] for r in rows][-2:] == ["Synthetic answer", "new answer"]


def test_only_auto_wake_accepts_normalized_executor_separator(tmp_path):
    from agent_runner import Runner
    home = tmp_path / "app"
    rows = [dict(ROWS[0], text=Runner.EXECUTOR[:-1] + "test\n\nbody"), ROWS[1]]
    sid, journal = App.import_rows(home, tmp_path, rows, "wake", "test")
    messages = App.messages(home, sid)
    text = Runner.EXECUTOR + "test\n\nbody"
    messages[0].update(marker="auto_wake", content=text)
    journal.write_bytes(json.dumps(messages).encode())
    raw = App.source(home, sid)[0]
    assert App.parse(raw)[1][0]["text"] == text
    assert "cliSnapshot" in json.loads(raw)
    for marker, content in [(None, text), ("auto_wake", text.replace("test\n\n", "test\n"))]:
        messages[0].update(marker=marker, content=content)
        journal.write_bytes(json.dumps(messages).encode())
        with pytest.raises(ValueError, match="历史不一致"):
            App.source(home, sid)


def test_event_sidecar_is_archived_and_protected_on_return(tmp_path):
    home, project = tmp_path / "profile", tmp_path / "project"
    sid, journal, initial = paired_fixture(home, project)
    cli = App._cli_path(home, project, json.loads(initial)["agentSessionId"])
    events = cli.with_name("events.jsonl")
    events.write_bytes(b'{"opaque":"native"}\r\n')
    raw = App.source(home, sid)[0]
    assert base64.b64decode(json.loads(raw)["cliEvents"]) == events.read_bytes()
    events.write_bytes(b'{"opaque":"changed"}\r\n')
    before = journal.read_bytes(), cli.read_bytes()
    for snapshot in (initial, raw):
        with pytest.raises(ValueError, match="事件记录已变更"):
            App.return_rows(journal, snapshot, sid, DELTA, tmp_path / "backup")
    assert (journal.read_bytes(), cli.read_bytes()) == before
    cli.unlink()
    with pytest.raises(ValueError, match="缺少原关联"):
        App.import_rows(home, project, ROWS, "test-pair", "Synthetic pair")


def test_writable_home_rejects_default_shared_remote_and_running_profiles(tmp_path, monkeypatch):
    user_home = tmp_path / "user"
    appdata = tmp_path / "roaming"
    monkeypatch.setattr(Path, "home", lambda: user_home)
    monkeypatch.setenv("APPDATA", str(appdata))
    for protected in (user_home / ".grok", user_home / ".grok-app",
                      appdata / "grokapp" / "grok-app" / "data"):
        with pytest.raises(ValueError):
            App.writable_home(protected)
    with pytest.raises(ValueError):
        App.writable_home(None)

    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "config.json").write_text("{}")
    with pytest.raises(ValueError):
        App.writable_home(shared)

    running = tmp_path / "running"
    running.mkdir()
    (running / "settings.json").write_text(json.dumps({
        "sessionDataMode": "independent", "theme": "system", "permissionPolicy": "ask",
        "mode": "agent", "onboardingDone": False, "setupSkipped": False,
    }))
    (running / "session-api.json").write_text("{}")
    with pytest.raises(ValueError):
        App.writable_home(running)

    project = tmp_path / "remote-project"
    project.mkdir()
    remote = tmp_path / "remote-profile"
    remote.mkdir()
    (remote / "settings.json").write_text(json.dumps({
        "sessionDataMode": "independent", "theme": "system", "permissionPolicy": "ask",
        "mode": "agent", "onboardingDone": False, "setupSkipped": False,
    }))
    (remote / "projects.json").write_text(json.dumps([{
        "id": "remote-project", "path": str(project), "sshHost": "synthetic-host",
    }]))
    with pytest.raises(ValueError):
        App.import_rows(remote, project, ROWS, "remote", "remote")
    assert not (remote / "sessions_index.json").exists()


def test_project_conflict_precedes_paid_summary(tmp_path, monkeypatch):
    import sys
    from mindskiff import Cli, Compaction
    source = tmp_path / "source"
    project = tmp_path / "project"
    sid, _, _ = paired_fixture(source, project)
    target = tmp_path / "target"
    paired_fixture(target, project)
    projects = target / "projects.json"
    projects.write_bytes(json.dumps(json.loads(projects.read_bytes()) * 2).encode())
    monkeypatch.setattr(Compaction, "project", lambda *_: pytest.fail("unexpected model request"))
    monkeypatch.setattr(sys, "argv", [
        "mindskiff.py", "transfer", "--from", "grok-app", "--source-home", str(source),
        "--session", sid, "--project", str(project), "--to", "grok-app", "--target-home", str(target),
        "--compact", "before", "--compact-provider", "opencode-go", "--compact-model", "kimi-k3",
        "--backup-dir", str(tmp_path / "backups")])
    assert Cli.main() != 0


def test_incomplete_cli_pair_keeps_read_only_sidebar_export(tmp_path):
    home, project = tmp_path / "profile", tmp_path / "project"
    sid, _, raw = paired_fixture(home, project)
    cli = App._cli_path(home, project, json.loads(raw)["agentSessionId"])
    cli.with_name("summary.json").unlink()
    journal = App.source(home, sid)[0]
    assert "cliSnapshot" not in json.loads(journal)
    assert App.parse(journal)[1] == App.parse(raw)[1]


def test_independent_import_pairs_histories_without_granting_trust(tmp_path):
    home, project = tmp_path / "profile", tmp_path / "project"
    sid, journal, raw = paired_fixture(home, project)
    assert App.independent(home)
    settings = json.loads((home / "settings.json").read_bytes())
    assert settings["sessionDataMode"] == "independent"
    projects = json.loads((home / "projects.json").read_bytes())
    assert len(projects) == 1 and projects[0]["trusted"] is False
    snap = json.loads(raw)
    assert snap["sessionId"] == sid and snap["cwd"] == str(project.resolve())
    assert "cliSnapshot" in snap
    _, app_rows, _, invalid = App.parse(raw)
    _, native_rows, _, bad = GrokSession.parse(base64.b64decode(snap["cliSnapshot"]), snap["agentSessionId"])
    assert not invalid and not bad
    assert [(r["kind"], r.get("role"), r["text"]) for r in app_rows] == [
        (r["kind"], r.get("role"), r["text"]) for r in ROWS]
    assert [(r["kind"], r.get("role"), r["text"]) for r in native_rows] == [
        (r["kind"], r.get("role"), r["text"]) for r in ROWS]
    assert journal.is_file()


def test_legacy_journal_only_snapshot_remains_readable(tmp_path):
    sid, _ = build_app_fixture(tmp_path / "legacy", tmp_path)
    raw, _, _ = App.source(tmp_path / "legacy", sid)
    snapshot = json.loads(raw)
    assert "cliSnapshot" not in snapshot
    _, rows, opaque, invalid = App.parse(raw)
    assert [r["text"] for r in rows] == ["Synthetic question", "Synthetic answer"]
    assert opaque >= 2 and not invalid


def test_rebound_duplicate_and_deleted_pairings_are_rejected(tmp_path):
    home, project = tmp_path / "profile", tmp_path / "project"
    sid, journal, raw = paired_fixture(home, project)
    index_path = home / "sessions_index.json"
    index = json.loads(index_path.read_bytes())
    cli_id = App.entry(home, sid)["agentSessionId"]

    # A second App row claiming the same native session invalidates the pair.
    index.append({"id": str(uuid4()), "agentSessionId": cli_id, "projectId": index[0]["projectId"]})
    index_path.write_text(json.dumps(index))
    with pytest.raises(ValueError, match="唯一配对"):
        App.return_rows(journal, raw, sid, DELTA, tmp_path / "backup-duplicate")

    index = json.loads(index_path.read_bytes())
    index.pop()
    index[0]["agentSessionId"] = str(uuid4())
    index_path.write_text(json.dumps(index))
    with pytest.raises(ValueError):
        App.return_rows(journal, raw, sid, DELTA, tmp_path / "backup-rebound")

    index[0]["agentSessionId"] = cli_id
    index_path.write_text(json.dumps(index))
    (home / "deleted_cli_sessions.json").write_text(json.dumps({"ids": [cli_id]}))
    with pytest.raises(ValueError, match="已在 Grok App 删除"):
        App.return_rows(journal, raw, sid, DELTA, tmp_path / "backup-deleted")


def test_changed_app_or_cli_original_blocks_return_without_partial_app_write(tmp_path):
    home, project = tmp_path / "profile", tmp_path / "project"
    sid, journal, raw = paired_fixture(home, project)
    original_app = journal.read_bytes()
    index = App.entry(home, sid)
    cli_path = App._cli_path(home, project, index["agentSessionId"])
    original_cli = cli_path.read_bytes()
    journal.write_bytes(original_app.replace(b"synthetic question", b"edited question"))
    with pytest.raises(ValueError, match="原会话出现其他改动"):
        App.return_rows(journal, raw, sid, DELTA, tmp_path / "backup-app-change")
    assert cli_path.read_bytes() == original_cli

    journal.write_bytes(original_app)
    cli_path.write_bytes(original_cli + b'{"synthetic":"unrelated"}\n')
    with pytest.raises(ValueError):
        App.return_rows(journal, raw, sid, DELTA, tmp_path / "backup-cli-change")
    assert journal.read_bytes() == original_app


def test_cli_first_interruption_can_be_replayed_once_with_prefix_and_compactions(tmp_path):
    home, project = tmp_path / "profile", tmp_path / "project"
    sid, journal, raw = paired_fixture(home, project)
    snap = json.loads(raw)
    cli_path = App._cli_path(home, project, snap["agentSessionId"])
    cli_archive = base64.b64decode(snap["cliSnapshot"])
    app_prefix = journal.read_bytes()
    cli_prefix = cli_path.read_bytes()
    backup = tmp_path / "backup"
    backup.mkdir()

    # Model interruption after native CLI append but before the App projection write.
    GrokSession.return_rows(cli_path, cli_archive, snap["agentSessionId"], DELTA, backup)
    assert journal.read_bytes() == app_prefix
    assert cli_path.read_bytes() != cli_prefix
    App.return_rows(journal, raw, sid, DELTA, backup)
    once_app, once_cli = journal.read_bytes(), cli_path.read_bytes()
    App.return_rows(journal, raw, sid, DELTA, backup)
    assert journal.read_bytes() == once_app and cli_path.read_bytes() == once_cli

    app_rows = App.parse(App.source(home, sid)[0])[1]
    assert [(r["kind"], r.get("role"), r["text"]) for r in app_rows] == [
        (r["kind"], r.get("role"), r["text"]) for r in ROWS + DELTA]
    cli_after, _, _ = GrokSession.source(home / "agent-home", snap["agentSessionId"])
    cli_rows = GrokSession.parse(GrokSession.snapshot(cli_after, cli_after.read_bytes()), snap["agentSessionId"])[1]
    assert [(r["kind"], r.get("role"), r["text"]) for r in cli_rows] == [
        (r["kind"], r.get("role"), r["text"]) for r in ROWS + DELTA]
    assert once_app.startswith(app_prefix[:-1])

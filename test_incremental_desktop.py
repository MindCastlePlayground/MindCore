"""Synthetic immutable-snapshot incremental return checks for native adapters."""

import json
import base64
import hashlib
import pytest
from io import BytesIO
from zipfile import ZipFile
from grok_session import GrokSession
from grok_app import GrokAppHistory
from void_history import VoidHistory
from workbuddy_history import WorkBuddyHistory


BASE = [
    {"id": "seed-u", "kind": "message", "role": "user", "text": "synthetic seed question"},
    {"id": "seed-a", "kind": "message", "role": "assistant", "text": "synthetic seed answer"},
]
Q1 = [
    {"id": "q1-u", "kind": "message", "role": "user", "text": "synthetic first continuation"},
    {"id": "q1-a", "kind": "message", "role": "assistant", "text": "synthetic first answer"},
    {"id": "q1-summary", "kind": "compact", "role": None, "text": "synthetic retained compact boundary"},
]
Q2 = [
    {"id": "q2-u", "kind": "message", "role": "user", "text": "synthetic second continuation"},
    {"id": "q2-a", "kind": "message", "role": "assistant", "text": "synthetic second answer"},
]


def _rows(adapter, raw, sid):
    return adapter.parse(raw, sid)[1]


def _public(rows):
    return [(row["kind"], row["role"], row["text"]) for row in rows]


def _run(tmp_path, adapter, name):
    project = tmp_path / "project"
    project.mkdir()
    home = tmp_path / name
    sid, native_path = adapter.import_rows(home, project, BASE, "synthetic-" + name, "Synthetic")
    if adapter is GrokSession:
        before = adapter.snapshot(native_path, native_path.read_bytes())
        backup_name = "original-grok-snapshot.bin"
    else:
        before, _, _ = adapter.source(home, sid)
        backup_name = "original-void-thread.json" if adapter is VoidHistory else native_path.name
    run1, first_replay, wrong, run2, replay = (tmp_path / f"{name}-{label}" for label in
                                               ("q1", "q1-replay", "wrong", "q2", "replay"))
    for run in (run1, first_replay, wrong, run2, replay):
        run.mkdir()
    adapter.return_rows(native_path, before, sid, Q1, run1)
    after_q1 = (adapter.snapshot(native_path, native_path.read_bytes()) if adapter is GrokSession
                else adapter.source(home, sid)[0])
    assert _public(_rows(adapter, after_q1, sid)) == _public(BASE + Q1)
    adapter.return_rows(native_path, before, sid, Q1, first_replay)
    assert (adapter.snapshot(native_path, native_path.read_bytes()) if adapter is GrokSession
            else adapter.source(home, sid)[0]) == after_q1
    with pytest.raises(ValueError):
        adapter.return_rows(native_path, before, sid, Q2, wrong)
    adapter.return_rows(native_path, before, sid, Q1 + Q2, run2)
    after_q2 = (adapter.snapshot(native_path, native_path.read_bytes()) if adapter is GrokSession
                else adapter.source(home, sid)[0])
    assert _public(_rows(adapter, after_q2, sid)) == _public(BASE + Q1 + Q2)
    if adapter is WorkBuddyHistory:
        assert after_q2.startswith(before)
    elif adapter is GrokSession:
        with ZipFile(BytesIO(before)) as archive:
            assert native_path.read_bytes().startswith(archive.read("updates.jsonl"))
    assert (run1 / backup_name).read_bytes() == before
    assert (run2 / backup_name).read_bytes() == after_q1
    adapter.return_rows(native_path, before, sid, Q1 + Q2, replay)
    replayed = (adapter.snapshot(native_path, native_path.read_bytes()) if adapter is GrokSession
                else adapter.source(home, sid)[0])
    assert replayed == after_q2


def test_workbuddy_two_incremental_returns_from_same_snapshot(tmp_path):
    _run(tmp_path, WorkBuddyHistory, "workbuddy")


def test_workbuddy_recognizes_older_unmarked_return_suffix(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    home = tmp_path / "workbuddy"
    sid, path = WorkBuddyHistory.import_rows(home, project, BASE, "synthetic-workbuddy-legacy", "Synthetic")
    original, _, _ = WorkBuddyHistory.source(home, sid)
    _, prior, _, cwd, tip, latest = WorkBuddyHistory._decode(original, sid)
    legacy_seed = hashlib.sha256(original + json.dumps(
        [(row["kind"], row["role"], row["text"]) for row in Q1], ensure_ascii=False).encode()).hexdigest()
    legacy_suffix = WorkBuddyHistory._encode(sid, cwd, Q1, legacy_seed, tip, latest)
    path.write_bytes(original + (b"" if original.endswith(b"\n") else b"\n") + legacy_suffix)
    run = tmp_path / "legacy-return"
    run.mkdir()
    WorkBuddyHistory.return_rows(path, original, sid, Q1 + Q2, run)
    _, actual, _, _ = WorkBuddyHistory.parse(path.read_bytes(), sid)
    assert _public(actual) == _public(BASE + Q1 + Q2)
    after = path.read_bytes()
    WorkBuddyHistory.return_rows(path, original, sid, Q1 + Q2, run)
    assert path.read_bytes() == after
    again = tmp_path / "third-return"
    again.mkdir()
    WorkBuddyHistory.return_rows(path, original, sid, Q1 + Q2 + Q1, again)
    latest = path.read_bytes()
    assert latest.startswith(after)
    assert _public(WorkBuddyHistory.parse(latest, sid)[1]) == _public(BASE + Q1 + Q2 + Q1)
    WorkBuddyHistory.return_rows(path, original, sid, Q1 + Q2 + Q1, again)
    assert path.read_bytes() == latest


def test_void_two_incremental_returns_from_same_snapshot(tmp_path):
    _run(tmp_path, VoidHistory, "void")


def test_grok_two_incremental_returns_from_same_snapshot(tmp_path):
    _run(tmp_path, GrokSession, "grok")


def test_grok_app_and_paired_cli_two_incremental_returns(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    home = tmp_path / "grok-app"
    sid, journal = GrokAppHistory.import_rows(home, project, BASE, "synthetic-grok-app", "Synthetic")
    before, _, _ = GrokAppHistory.source(home, sid)
    runs = [tmp_path / name for name in ("app-q1", "app-q1-replay", "app-wrong", "app-q2", "app-replay")]
    for run in runs:
        run.mkdir()
    GrokAppHistory.return_rows(journal, before, sid, Q1, runs[0])
    after_q1, _, _ = GrokAppHistory.source(home, sid)
    GrokAppHistory.return_rows(journal, before, sid, Q1, runs[1])
    assert GrokAppHistory.source(home, sid)[0] == after_q1
    with pytest.raises(ValueError):
        GrokAppHistory.return_rows(journal, before, sid, Q2, runs[2])
    journal_before_q2 = journal.read_bytes()
    GrokAppHistory.return_rows(journal, before, sid, Q1 + Q2, runs[3])
    assert (runs[3] / "original-grok-snapshot.bin").read_bytes() == base64.b64decode(
        json.loads(after_q1)["cliSnapshot"], validate=True)
    assert (runs[3] / "original-grok-app-messages.json").read_bytes() == journal_before_q2
    after, _, _ = GrokAppHistory.source(home, sid)
    assert _public(_rows(GrokAppHistory, after, sid)) == _public(BASE + Q1 + Q2)
    snapshot = json.loads(after)
    cli_raw = base64.b64decode(snapshot["cliSnapshot"], validate=True)
    _, cli_rows, _, invalid = GrokSession.parse(cli_raw, snapshot["agentSessionId"])
    assert not invalid
    assert _public(cli_rows) == _public(BASE + Q1 + Q2)
    original_messages = GrokAppHistory._list(base64.b64decode(json.loads(before)["messages"], validate=True))
    returned_messages = GrokAppHistory._list(base64.b64decode(snapshot["messages"], validate=True))
    assert returned_messages[:len(original_messages)] == original_messages
    GrokAppHistory.return_rows(journal, before, sid, Q1 + Q2, runs[4])
    replay, _, _ = GrokAppHistory.source(home, sid)
    assert replay == after


def test_grok_app_native_payload_and_changed_message_identity(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    home = tmp_path / "grok-app"
    sid, journal = GrokAppHistory.import_rows(home, project, BASE, "synthetic-grok-app-tamper", "Synthetic")
    before, _, _ = GrokAppHistory.source(home, sid)
    first_run = tmp_path / "first"
    first_run.mkdir()
    GrokAppHistory.return_rows(journal, before, sid, Q1, first_run)
    snapshot = json.loads(before)
    cli = GrokAppHistory._cli_path(home, project, snapshot["agentSessionId"])
    cli_before = cli.read_bytes()
    items = GrokAppHistory._list(journal.read_bytes())
    first = len(GrokAppHistory._list(base64.b64decode(snapshot["messages"], validate=True)))
    for item in items[first:]:
        assert set(item) <= {"id", "role", "content", "createdAt", "thought", "isError", "marker"}
    items[first]["id"] = "tampered-id"
    GrokSession._atomic_write(journal, json.dumps(items, ensure_ascii=False, separators=(",", ":")).encode())
    retry = tmp_path / "retry"
    retry.mkdir()
    with pytest.raises(ValueError, match="原会话出现其他改动"):
        GrokAppHistory.return_rows(journal, before, sid, Q1 + Q2, retry)
    assert cli.read_bytes() == cli_before

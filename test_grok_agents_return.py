from contextlib import closing
import json
import sqlite3
from pathlib import Path

import pytest

import grok_agents_return as writer
from grok_agents_history import GrokAgentsHistory as History


def pair(question, answer):
    return [
        {"role": "user", "text": question},
        {"role": "assistant", "text": answer},
    ]


def summary(text="summary marker"):
    from session_flow import SessionFlow

    return SessionFlow.row("summary-test", None, text, "compact")


def root_and_summary(folder, session):
    with closing(sqlite3.connect(folder / writer.DATABASE)) as db:
        meta = writer._meta(folder)
        root = writer._state(db, meta)[1]
        blob_id = root["summarySlot"][0]
        value = db.execute("SELECT value FROM cursorDiskKV WHERE key=?",
                           ("agentKv:blob:" + blob_id,)).fetchone()[0]
    return root, json.loads(value)


@pytest.fixture
def setup(tmp_path):
    home = tmp_path / "isolated-agent-home"
    project = tmp_path / "project"
    home.mkdir()
    project.mkdir()
    rows = pair("question one", "answer one")
    session, folder = writer.import_rows(home, project, rows, "identity-one", "Synthetic")
    return home, project, session, folder, rows


def test_duplicate_import_is_idempotent_and_rejects_different_content(setup):
    home, project, session, folder, rows = setup
    assert writer.import_rows(home, project, rows, "identity-one", "changed title") == (session, folder)
    with pytest.raises(ValueError):
        writer.import_rows(home, project, pair("different", "answer"), "identity-one", "Synthetic")


@pytest.mark.parametrize("rows", [[summary()], [summary()] + pair("question one", "answer one")])
def test_import_accepts_one_leading_summary_and_keeps_it_in_summary_slot(tmp_path, rows):
    home = tmp_path / "isolated-agent-home"
    project = tmp_path / "project"
    home.mkdir()
    project.mkdir()
    session, folder = writer.import_rows(home, project, rows, "summary-identity", "Synthetic")

    root, saved_summary = root_and_summary(folder, session)
    assert len(root["summarySlot"]) == 1
    assert root["promptPrefix"] == []
    assert root["body"] == [0, len(rows) - 1]
    assert saved_summary["role"] == "user"
    assert saved_summary["content"] == "summary marker"
    assert saved_summary["providerOptions"]["cursor"]["isSummary"] is True
    assert writer.import_rows(home, project, rows, "summary-identity", "Changed title") == (session, folder)

    if len(rows) > 1:
        parsed = History.parse(History.source(home, session)[0], session)[1]
        assert [(row["role"], row["text"], row["kind"]) for row in parsed] == [
            (None, "summary marker", "compact"),
            ("user", "question one", "message"), ("assistant", "answer one", "message")]


def test_summary_import_then_append_preserves_history_order_and_kind(tmp_path):
    home = tmp_path / "isolated-agent-home"
    project = tmp_path / "project"
    home.mkdir()
    project.mkdir()
    session, folder = writer.import_rows(home, project, [summary()] + pair("question one", "answer one"),
                                         "summary-append", "Synthetic")

    writer.append_rows(home, session, pair("question two", "answer two"))
    root, saved_summary = root_and_summary(folder, session)
    assert len(root["summarySlot"]) == 1
    assert saved_summary["content"] == "summary marker"
    parsed = History.parse(History.source(home, session)[0], session)[1]
    assert [(row["role"], row["text"], row["kind"]) for row in parsed] == [
        (None, "summary marker", "compact"),
        ("user", "question one", "message"), ("assistant", "answer one", "message"),
        ("user", "question two", "message"), ("assistant", "answer two", "message")]


@pytest.mark.parametrize("rows", [
    [summary("")],
    [summary(), summary("second summary")],
    pair("question one", "answer one") + [summary()],
    [summary(), {"role": "user", "text": "half turn"}],
])
def test_import_rejects_invalid_summary_placement_or_incomplete_turn(tmp_path, rows):
    home = tmp_path / "isolated-agent-home"
    project = tmp_path / "project"
    home.mkdir()
    project.mkdir()
    with pytest.raises(ValueError):
        writer.import_rows(home, project, rows, "invalid-summary", "Synthetic")


def test_append_rows_remains_pair_only(setup):
    home, _, session, _, _ = setup
    with pytest.raises(ValueError):
        writer.append_rows(home, session, [summary()])


def test_incremental_append_and_retry_from_original_snapshot(setup, tmp_path):
    home, project, session, folder, initial = setup
    original, _, _ = History.source(home, session)
    all_rows = initial + pair("question two", "answer two") + pair("question three", "answer three")
    run = tmp_path / "run"
    run.mkdir()
    # Only the new turns, relative to the departure snapshot, arrive from the target.
    delta = all_rows[len(initial):]
    writer.append_rows(home, session, delta[:2], original=original, run=run)
    assert (run / "original-grok-agents.zip").read_bytes() == original
    writer.append_rows(home, session, delta, original=original, run=run)
    written = History.source(home, session)[0]
    writer.append_rows(home, session, delta, original=original, run=run)
    assert History.source(home, session)[0] == written
    _, actual, _, invalid = History._parse_database(folder / writer.DATABASE, session, writer._meta(folder))
    assert not invalid
    assert [(r["role"], r["text"]) for r in actual] == [(r["role"], r["text"]) for r in all_rows]


def test_private_database_record_is_preserved_by_append(setup):
    home, _, session, folder, _ = setup
    db_path = folder / writer.DATABASE
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("INSERT INTO ItemTable VALUES (?, ?)", ("private:opaque", json.dumps({"keep": [1, 2]})))
    writer.append_rows(home, session, pair("question two", "answer two"))
    with closing(sqlite3.connect(db_path)) as db, db:
        assert db.execute("SELECT value FROM ItemTable WHERE key='private:opaque'").fetchone()[0] == '{"keep": [1, 2]}'


def test_original_snapshot_detects_private_record_conflict(setup, tmp_path):
    home, _, session, folder, _ = setup
    original, _, _ = History.source(home, session)
    with closing(sqlite3.connect(folder / writer.DATABASE)) as db, db:
        db.execute("INSERT INTO ItemTable VALUES (?, ?)", ("private:opaque", b'changed'))
    run = tmp_path / "run"
    run.mkdir()
    with pytest.raises(ValueError):
        writer.append_rows(home, session, pair("question two", "answer two"), original=original, run=run)


def test_existing_identity_cannot_be_reused_for_another_project(setup, tmp_path):
    home, _, _, _, rows = setup
    other = tmp_path / "other-project"
    other.mkdir()
    with pytest.raises(ValueError):
        writer.import_rows(home, other, rows, "identity-one", "Synthetic")


def test_corrupt_root_is_rejected_before_append(setup):
    home, _, session, folder, _ = setup
    meta = writer._meta(folder)
    with closing(sqlite3.connect(folder / writer.DATABASE)) as db, db:
        key = "agentKv:blob:" + meta["latestRootBlobIdHex"]
        value = db.execute("SELECT value FROM cursorDiskKV WHERE key=?", (key,)).fetchone()[0]
        db.execute("UPDATE cursorDiskKV SET value=? WHERE key=?", (value + b"x", key))
    with pytest.raises(ValueError):
        writer.append_rows(home, session, pair("question two", "answer two"))


@pytest.mark.parametrize("blocker", ["daily", "daemon.lock", "wal", "archived"])
def test_rejects_unsafe_home_or_session_state(setup, blocker):
    home, _, session, folder, _ = setup
    if blocker == "daily":
        # Directory validation alone is sufficient; no real profile is touched.
        with pytest.raises(ValueError):
            writer._directory(Path.home() / ".grok", session)
        return
    if blocker == "daemon.lock":
        (home / writer.STORE / "daemon.lock").write_text("synthetic")
    elif blocker == "wal":
        (folder / (writer.DATABASE + "-wal")).write_bytes(b"unmerged")
    else:
        meta = writer._meta(folder)
        meta["isArchived"] = True
        (folder / writer.METADATA).write_text(json.dumps(meta))
    with pytest.raises(ValueError):
        writer.append_rows(home, session, pair("question two", "answer two"))


def test_committed_wal_profile_backs_up_before_exclusive_lock(setup, tmp_path):
    home, _, session, folder, _ = setup
    path = folder / writer.DATABASE
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
    original = History.source(home, session)[0]
    writer.append_rows(home, session, pair("follow-up", "reply"), original=original, run=tmp_path)
    assert (tmp_path / "original-grok-agents.zip").read_bytes() == original
    assert len(History.parse(History.source(home, session)[0], session)[1]) == 4


@pytest.mark.parametrize("corrupt", ["anchor", "nested", "sidecar"])
def test_incomplete_host_remains_export_only(setup, corrupt):
    home, _, session, folder, _ = setup
    with closing(sqlite3.connect(folder / writer.DATABASE)) as db, db:
        if corrupt == "anchor":
            db.execute("DELETE FROM ItemTable WHERE key LIKE 'agentHost:anchor:%'")
        elif corrupt == "nested":
            *_, turns, _ = writer._state(db, writer._meta(folder))
            turn = History._blob_row(db, turns[0].hex())
            (_, chat), = writer._children("turn", turn)
            user = next(value for name, value in writer._children("chat", chat) if name == "*user")
            db.execute("DELETE FROM cursorDiskKV WHERE key=?", ("agentKv:blob:" + user.hex(),))
        else:
            (folder / "session.lock").touch()
    assert writer.state_report(home, session)["issues"]
    assert len(History.parse(History.source(home, session)[0], session)[1]) == 2
    with pytest.raises(ValueError):
        writer.append_rows(home, session, pair("follow-up", "reply"))


@pytest.mark.parametrize("mode", ["before", "after"])
def test_host_target_checks_profile_before_charging(mode, setup, monkeypatch):
    from argparse import Namespace
    from mindskiff import PortableMigration
    from compaction import Compaction

    home = setup[0]
    monkeypatch.setattr(Compaction, "project", lambda *_: pytest.fail("unexpected charge"))
    args = Namespace(target="grok-agents", compact=mode, model=None, target_home=None)
    with pytest.raises(ValueError, match="独立配置"):
        PortableMigration.send(args)
    args.target_home = home
    (home / writer.STORE / "daemon.lock").touch()
    with pytest.raises(ValueError, match="正在运行"):
        PortableMigration.send(args)


def test_restore_keeps_private_bytes_and_refuses_overwrite(setup, tmp_path):
    from session_flow import SessionFlow

    home, _, session, folder, _ = setup
    with closing(sqlite3.connect(folder / writer.DATABASE)) as db, db:
        db.execute("INSERT INTO ItemTable VALUES (?,?)", ("opaque:test", b"\xff\x00\x01private"))
    original = History.source(home, session)[0]
    source = tmp_path / "departure"
    SessionFlow.capture_raw(original, "grok-agents", source)
    snapshot = source / "session.json"
    target = tmp_path / "restored"
    writer.append_rows(home, session, pair("new question", "new answer"))
    assert writer.restore(snapshot, target) == session
    assert History.source(target, session)[0] == original
    assert not writer.state_report(target, session)["issues"]
    with pytest.raises(ValueError):
        writer.restore(snapshot, home)
    assert len(History.parse(History.source(home, session)[0], session)[1]) == 4


def test_restore_rejects_damaged_private_reference_before_publish(setup, tmp_path):
    from session_flow import SessionFlow

    home, _, session, folder, _ = setup
    with closing(sqlite3.connect(folder / writer.DATABASE)) as db, db:
        db.execute("DELETE FROM ItemTable WHERE key LIKE 'agentHost:anchor:%'")
    source = tmp_path / "departure"
    SessionFlow.capture_raw(History.source(home, session)[0], "grok-agents", source)
    with pytest.raises(ValueError):
        writer.restore(source / "session.json", tmp_path / "restored")
    assert not (tmp_path / "restored").exists()

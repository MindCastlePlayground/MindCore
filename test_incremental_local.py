"""Isolated regression coverage for cumulative local-adapter returns."""

import json
import hashlib
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
import uuid

import pytest

from aider_session import AiderSession
from agy_session import AgySession
from claude_session import ClaudeSession
from dsh_session import DshSession
from kimi_session import KimiSession
from mindskiff import PortableMigration


BASE = [
    {"id": "base-u", "kind": "message", "role": "user", "text": "synthetic base question"},
    {"id": "base-a", "kind": "message", "role": "assistant", "text": "synthetic base answer"},
]
Q1 = [
    {"id": "q1", "kind": "message", "role": "user", "text": "synthetic q1"},
    {"id": "a1", "kind": "message", "role": "assistant", "text": "synthetic a1"},
]
Q2 = [
    {"id": "q2", "kind": "message", "role": "user", "text": "synthetic q2"},
    {"id": "a2", "kind": "message", "role": "assistant", "text": "synthetic a2"},
]
Q3 = [
    {"id": "q3", "kind": "message", "role": "user", "text": "synthetic q3"},
    {"id": "a3", "kind": "message", "role": "assistant", "text": "synthetic a3"},
]
Q1_COMPACT = [
    {"id": "compact-1", "kind": "compact", "role": None, "text": "synthetic summary 1"},
    *Q1,
]
Q2_COMPACT = [
    *Q2,
    {"id": "compact-2", "kind": "compact", "role": None, "text": "synthetic summary 2"},
]


def test_claude_keeps_original_bytes_and_parent_chain_across_returns(tmp_path):
    sid = str(uuid.uuid4())
    path = tmp_path / f"{sid}.jsonl"
    original = ClaudeSession.encode(ClaudeSession.entries(BASE, sid, tmp_path)).rstrip(b"\n")
    path.write_bytes(original)

    def send(name, rows):
        backup = tmp_path / name
        backup.mkdir()
        PortableMigration.return_to_claude(path, backup, original, sid, rows)
        return json.loads((backup / "target.json").read_bytes())["appendedRows"]

    assert send("first", Q1_COMPACT) == len(Q1_COMPACT)
    first = path.read_bytes()
    assert first.startswith(original + b"\n")
    assert send("second", Q1_COMPACT + Q2) == len(Q2)
    second = path.read_bytes()
    assert second.startswith(first)
    assert (tmp_path / "second" / path.name).read_bytes() == first
    records = [json.loads(line) for line in second.splitlines()]
    assert all(right["parentUuid"] == left["uuid"] for left, right in zip(records, records[1:]))
    assert send("repeat", Q1_COMPACT + Q2) == 0 and path.read_bytes() == second
    with pytest.raises(ValueError, match="其他新增内容"):
        send("rewrite", Q1_COMPACT + [dict(Q2[0], text="changed"), Q2[1]])
    independent = second + b'{"type":"user","uuid":"local"}\n'
    path.write_bytes(independent)
    with pytest.raises(ValueError, match="其他新增内容"):
        send("conflict", Q1_COMPACT + Q2 + Q3)
    assert path.read_bytes() == independent


def make_case(kind, root):
    home, project = root / "home", root / "project"
    home.mkdir(parents=True)
    project.mkdir()
    if kind == "dsh":
        session, path = DshSession.import_rows(home, project, BASE, "synthetic", "fixture")
    elif kind == "kimi":
        session, path = KimiSession.import_rows(home, project, BASE, "synthetic", "fixture")
    elif kind == "agy":
        session, path = AgySession.import_rows(home, project, BASE, "synthetic", "fixture")
    else:
        session, path = AiderSession.import_rows(home, project, BASE, "synthetic", "fixture")
    original = AgySession.snapshot(path) if kind == "agy" else path.read_bytes()
    return home, project, session, path, original


def return_rows(kind, path, original, session, rows, backup):
    backup.mkdir(parents=True, exist_ok=True)
    if kind == "aider":
        return AiderSession.return_rows(path, original, session, rows, backup)
    if kind == "dsh":
        return DshSession.return_rows(path, original, session, rows, backup)
    if kind == "kimi":
        return KimiSession.return_rows(path, original, session, rows, backup)
    return AgySession.return_rows(path, original, session, rows, backup)


def public_texts(kind, home, path, session):
    if kind == "dsh":
        records = DshSession._decode(path.read_bytes(), DshSession._zstd())
        texts = []
        for record in records:
            if record.get("type") == "user/message":
                texts.append(record["data"]["content"][0]["text"])
            elif record.get("type") == "assistant/message":
                texts.append(record["data"]["message"]["content"][0]["text"])
        return texts
    if kind == "kimi":
        records = [json.loads(line) for line in path.read_bytes().splitlines() if line.strip()]
        return [record["message"]["content"][0]["text"] for record in records
                if record.get("type") == "context.append_message"]
    if kind == "agy":
        return [row["text"] for row in AgySession.parse(AgySession.snapshot(path), session)[1]
                if row["kind"] == "message"]
    return [row["text"] for row in AiderSession.parse(path.read_bytes())[1]
            if row["kind"] == "message"]


@pytest.mark.parametrize("kind", ["dsh", "kimi", "agy", "aider"])
def test_cumulative_return_is_incremental_idempotent_and_backed_up(kind, tmp_path):
    home, project, session, path, original = make_case(kind, tmp_path / kind)
    return_rows(kind, path, original, session, Q1, tmp_path / kind / "backup-q1")
    before_second = AgySession.snapshot(path) if kind == "agy" else path.read_bytes()

    return_rows(kind, path, original, session, Q1 + Q2, tmp_path / kind / "backup-q2")
    after_second = path.read_bytes()

    assert (tmp_path / kind / "backup-q2" / {
        "dsh": DshSession.LOG_NAME,
        "kimi": "original-wire.jsonl",
        "agy": "original-antigravity.db",
        "aider": "original-aider-history.md",
    }[kind]).read_bytes() == before_second
    if kind != "agy":
        assert after_second.startswith(original)
    expected_rows = BASE + Q1 + Q2
    expected_texts = [("[上下文压缩]\n" + row["text"] if kind == "dsh" and row["kind"] == "compact"
                       else row["text"]) for row in expected_rows if row["kind"] == "message" or kind == "dsh"]
    assert public_texts(kind, home, path, session) == expected_texts

    return_rows(kind, path, original, session, Q1 + Q2, tmp_path / kind / "backup-repeat")
    assert path.read_bytes() == after_second

    before_third = AgySession.snapshot(path) if kind == "agy" else path.read_bytes()
    return_rows(kind, path, original, session, Q1 + Q2 + Q3, tmp_path / kind / "backup-q3")
    backup_name = {"dsh": DshSession.LOG_NAME, "kimi": "original-wire.jsonl",
                   "agy": "original-antigravity.db", "aider": "original-aider-history.md"}[kind]
    assert (tmp_path / kind / "backup-q3" / backup_name).read_bytes() == before_third
    assert public_texts(kind, home, path, session) == [row["text"] for row in BASE + Q1 + Q2 + Q3]
    after_third = path.read_bytes()
    return_rows(kind, path, original, session, Q1 + Q2 + Q3, tmp_path / kind / "backup-repeat-third")
    assert path.read_bytes() == after_third


@pytest.mark.parametrize("kind", ["dsh", "kimi", "agy", "aider"])
def test_cumulative_returns_with_compaction_rows(kind, tmp_path):
    home, project, session, path, original = make_case(kind, tmp_path / kind)
    first = Q1_COMPACT
    cumulative = Q1_COMPACT + Q2_COMPACT
    return_rows(kind, path, original, session, first, tmp_path / kind / "backup-first")
    before_second = AgySession.snapshot(path) if kind == "agy" else path.read_bytes()
    return_rows(kind, path, original, session, cumulative, tmp_path / kind / "backup-second")
    assert (tmp_path / kind / "backup-second" / {
        "dsh": DshSession.LOG_NAME, "kimi": "original-wire.jsonl",
        "agy": "original-antigravity.db", "aider": "original-aider-history.md",
    }[kind]).read_bytes() == before_second
    expected_rows = BASE + Q1_COMPACT + Q2_COMPACT
    expected_texts = [("[上下文压缩]\n" + row["text"] if kind == "dsh" and row["kind"] == "compact"
                       else row["text"]) for row in expected_rows if row["kind"] == "message" or kind == "dsh"]
    assert public_texts(kind, home, path, session) == expected_texts
    after = path.read_bytes()
    return_rows(kind, path, original, session, cumulative, tmp_path / kind / "backup-repeat")
    assert path.read_bytes() == after


def test_kimi_recognizes_legacy_batch_before_cumulative_extension(tmp_path):
    home, project, session, path, original = make_case("kimi", tmp_path / "kimi")
    legacy_rows = [{"id": row["id"], "kind": row["kind"], "role": row["role"], "text": row["text"]}
                   for row in Q1_COMPACT]
    original_records = [json.loads(line) for line in original.splitlines() if line.strip()]
    original_hash = hashlib.sha256(original).hexdigest()
    rows_hash = hashlib.sha256(json.dumps(legacy_rows, ensure_ascii=False, sort_keys=True,
        separators=(",", ":")).encode("utf-8")).hexdigest()
    messages = []
    for index, row in enumerate(legacy_rows):
        if row["kind"] == "compact":
            messages.append({"type": "context.apply_compaction", "summary": row["text"]})
        else:
            message_id = uuid.uuid5(KimiSession._NAMESPACE,
                f"{session}:{original_hash}:{rows_hash}:{index}").hex
            messages.append({"type": "context.append_message", "message": {
                "role": row["role"], "content": [{"type": "text", "text": row["text"]}],
                "toolCalls": [], "id": message_id}})
    stamp = 1_800_000_000_000
    legacy_records = list(KimiSession._turn_records(messages, stamp,
        sum(record.get("type") == "turn.prompt" for record in original_records),
        KimiSession._context_message_count(original_records)))
    with path.open("ab") as stream:
        if not original.endswith((b"\n", b"\r")):
            stream.write(b"\n")
        for record in legacy_records:
            stream.write((json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode())

    cumulative = Q1_COMPACT + Q2_COMPACT
    return_rows("kimi", path, original, session, cumulative, tmp_path / "kimi" / "backup-upgrade")
    extended = cumulative + Q3
    return_rows("kimi", path, original, session, extended, tmp_path / "kimi" / "backup-third")
    after = path.read_bytes()
    return_rows("kimi", path, original, session, extended, tmp_path / "kimi" / "backup-repeat")
    assert path.read_bytes() == after
    assert public_texts("kimi", home, path, session) == [row["text"] for row in BASE + Q1 + Q2 + Q3]


def test_kimi_stable_return_ids_include_absolute_row_position(tmp_path):
    _, _, session, path, original = make_case("kimi", tmp_path / "kimi")
    repeated = {"id": "same-native-id", "kind": "message", "role": "user", "text": "same text"}
    rows = [repeated.copy(), repeated.copy()]
    return_rows("kimi", path, original, session, rows, tmp_path / "kimi" / "backup")
    records = [json.loads(line) for line in path.read_bytes().splitlines() if line.strip()]
    ids = [record["message"]["id"] for record in records if record.get("type") == "context.append_message"
           and "id" in record.get("message", {})]
    assert len(ids) == 2
    assert ids[0] != ids[1]


@pytest.mark.parametrize("kind", ["dsh", "kimi", "agy", "aider"])
def test_cumulative_return_rejects_changed_target_prefix(kind, tmp_path):
    home, project, session, path, original = make_case(kind, tmp_path / kind)
    return_rows(kind, path, original, session, Q1, tmp_path / kind / "backup-q1")
    changed = [{**Q1[0], "text": "changed target q1"}, Q1[1], *Q2]
    with pytest.raises(ValueError):
        return_rows(kind, path, original, session, changed, tmp_path / kind / "backup-changed")
    assert public_texts(kind, home, path, session) == [row["text"] for row in BASE + Q1]


@pytest.mark.parametrize("kind", ["dsh", "kimi", "agy", "aider"])
def test_cumulative_return_rejects_unrelated_native_append(kind, tmp_path):
    home, project, session, path, original = make_case(kind, tmp_path / kind)
    return_rows(kind, path, original, session, Q1, tmp_path / kind / "backup-q1")
    if kind == "dsh":
        records = DshSession._decode(path.read_bytes(), DshSession._zstd())
        seq = max(record["seq"] for record in records if "seq" in record) + 1
        turn = max((record.get("data", {}).get("turn", 0) for record in records), default=0)
        extra = DshSession._events(session, [{"id": "native", "kind": "message", "role": "user",
                                             "text": "synthetic unrelated native write"}], seq=seq, turn=turn)
        path.write_bytes(path.read_bytes() + DshSession._encode(extra, DshSession._zstd()))
    elif kind == "kimi":
        record = {"type": "context.append_message", "message": {
            "role": "user", "content": [{"type": "text", "text": "synthetic unrelated native write"}],
            "toolCalls": [], "id": "native"}}
        with path.open("ab") as stream:
            stream.write((json.dumps(record, separators=(",", ":")) + "\n").encode())
    elif kind == "agy":
        with closing(sqlite3.connect(path)) as db, db:
            trajectory, = db.execute("SELECT trajectory_id FROM trajectory_meta").fetchone()
            index, = db.execute("SELECT COALESCE(MAX(idx), -1) + 1 FROM steps").fetchone()
            row = {"kind": "message", "role": "user", "text": "synthetic unrelated native write"}
            db.execute("INSERT INTO steps(idx, step_type, status, metadata, step_payload) VALUES (?, ?, ?, ?, ?)",
                       AgySession.step(index, row, session, trajectory,
                                       AgySession.timestamp(datetime.now(timezone.utc))))
    else:
        with path.open("ab") as stream:
            stream.write(b"#### synthetic unrelated native write\n\n")

    with pytest.raises(ValueError):
        return_rows(kind, path, original, session, Q1 + Q2, tmp_path / kind / "backup-with-native-write")

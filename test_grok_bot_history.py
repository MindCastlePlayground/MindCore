import json

import pytest

from grok_bot_history import GrokBotHistory


def doc(value):
    return json.dumps({"schemaVersion": 4 if "rows" in value else 1, "value": value}).encode()


def msg(identity, seq, kind, role=None, content=None, streaming=False):
    result = {"id": identity, "seq": seq, "timestampMs": seq, "kind": kind, "isStreaming": streaming}
    if kind == "message":
        result.update(role=role, content=content)
    else:
        if not streaming:
            del result["isStreaming"]
        result["message"] = {"type": "text", "content": content}
    return result


def test_select_returns_original_unique_messages_blob(tmp_path):
    (tmp_path / "nested").mkdir()
    index = doc({"rows": [{"id": "sid", "newestEntryId": "end", "lastActivityAt": 4, "isGroup": False}]})
    messages = doc({"entries": [msg("u", 2, "message", "user", "hello"),
                                 msg("end", 4, "send-message", content="world")]})
    (tmp_path / "index.blob").write_bytes(index)
    (tmp_path / "nested" / "messages.blob").write_bytes(messages)
    assert GrokBotHistory.select(tmp_path, "sid") == messages


def test_select_rejects_duplicate_index_and_group(tmp_path):
    index = doc({"rows": [{"id": "sid", "newestEntryId": "end", "lastActivityAt": 4, "isGroup": True}]})
    (tmp_path / "index.blob").write_bytes(index)
    with pytest.raises(ValueError):
        GrokBotHistory.select(tmp_path, "sid")


def test_sidebar_time_resolves_entry_id_reused_across_bots(tmp_path):
    (tmp_path / "index.blob").write_bytes(doc({"rows": [
        {"id": "first", "newestEntryId": "2", "lastActivityAt": 100, "isGroup": False},
        {"id": "second", "newestEntryId": "3", "lastActivityAt": 300, "isGroup": False}]}))
    first = doc({"entries": [{"id": "2", "timestampMs": 100}]})
    (tmp_path / "one.blob").write_bytes(first)
    (tmp_path / "two.blob").write_bytes(doc({"entries": [
        {"id": "2", "timestampMs": 200}, {"id": "3", "timestampMs": 300}]}))
    assert GrokBotHistory.select(tmp_path, "first") == first
    (tmp_path / "one.blob").unlink()
    with pytest.raises(ValueError):
        GrokBotHistory.select(tmp_path, "first")


def test_parse_projects_visible_text_and_counts_other_events():
    raw = doc({"entries": [
        {"kind": "event", "id": "event1", "seq": 1},
        msg("greeting", 3, "send-message", content="Hi"),
        msg("u", 8, "message", "user", "Question"),
        msg("a1", 10, "send-message", content="Part one"),
        msg("a2", 11, "send-message", content="Part two"),
        {"kind": "send-message", "message": {"type": "widget"}, "id": "w", "seq": 12},
    ]})
    sid, rows, opaque, invalid = GrokBotHistory.parse(raw, "original-sid")
    assert sid == "original-sid"
    assert [(row["role"], row["text"]) for row in rows] == [
        ("assistant", "Hi"), ("user", "Question"), ("assistant", "Part one"), ("assistant", "Part two")]
    assert (opaque, invalid) == (2, [])


@pytest.mark.parametrize("entries", [
    [msg("u", 1, "message", "user", "Q"), msg("a", 2, "send-message", content="A", streaming=True)],
    [msg("u", 2, "message", "user", "Q"), msg("a", 1, "send-message", content="A")],
    [msg("u", 1, "message", "user", "Q"), msg("u", 2, "send-message", content="A")],
    [msg("u", 1, "message", "user", "Q")],
])
def test_parse_reports_invalid_or_incomplete_transcript(entries):
    _, rows, _, invalid = GrokBotHistory.parse(doc({"entries": entries}), "sid")
    assert invalid


def test_parse_requires_original_native_hint():
    with pytest.raises(ValueError):
        GrokBotHistory.parse(doc({"entries": []}), "")


@pytest.mark.parametrize('conflict', ['two-owners', 'stale', 'two-blobs', 'two-indexes'])
def test_never_guess_chat_from_ambiguous_or_stale_cache(tmp_path, conflict):
    rows = [{"id": "selected", "newestEntryId": "end", "lastActivityAt": 2, "isGroup": False}]
    entries = [msg("q", 1, "message", "user", "hello"), msg("end", 2, "send-message", content="ok")]
    if conflict == "two-owners":
        rows.append({**rows[0], "id": "another"})
    if conflict == "stale":
        entries.append(msg("extra", 3, "send-message", content="more"))
    index = doc({"rows": rows})
    history = doc({"entries": entries})
    (tmp_path / "index.blob").write_bytes(index)
    (tmp_path / "history.blob").write_bytes(history)
    if conflict in {"two-blobs", "two-indexes"}:
        (tmp_path / "copy.blob").write_bytes(history if conflict == "two-blobs" else index)
    with pytest.raises(ValueError):
        GrokBotHistory.select(tmp_path, "selected")

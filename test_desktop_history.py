"""Regression cases for Kimi Desktop 1.4.3 and DSH Desktop 0.2.3-alpha.2."""
import json
import shutil
import uuid

import pytest

from dsh_session import DshSession
from kimi_session import KimiSession
from session_flow import SessionFlow
from test_void_desktop import matches_history


def wire(events):
    return b"".join(json.dumps(event).encode() + b"\n" for event in events)


def loop(name, **fields):
    return {"type": "context.append_loop_event", "event": {"type": name, **fields}}


def answer():
    return [
        {"type": "context.append_message", "message": {"id": "q", "role": "user", "content": "Question"}},
        {"type": "context.append_message", "message": {"role": "user", "content": "Tools",
                                                       "origin": {"kind": "injection"}}},
        loop("step.begin", uuid="a"),
        loop("content.part", stepUuid="a", part={"type": "think", "text": "Private", "signature": "opaque"}),
        loop("content.part", stepUuid="a", part={"type": "text", "text": "First"}),
        loop("content.part", stepUuid="a", part={"type": "text", "text": "Second"}),
        loop("step.end", uuid="a", finishReason="end_turn"),
    ]


def test_loop_replay_prefers_cli_history_and_keeps_repeated_and_interrupted_turns():
    cli = {"type": "agent.message.appended", "message": {
        "message": {"role": "assistant", "content": "First\nSecond"}}}
    events = [*answer(), cli, {"type": "turn.ended"}, *answer()[2:-1]]
    projection = SessionFlow.projection(wire(events), "kimi-desktop", "ses_test")
    assert projection["invalid_lines"] == []
    assert projection["opaque_record_count"] == 2
    assert [r["text"] for r in projection["records"]] == ["Question", "First\nSecond", "First\nSecond"]
    assert projection["records"][1]["id"] == "line:8"
    assert SessionFlow.parse("kimi", wire(events[:8]), "ses_test", desktop_events=False)[1] == \
        projection["records"][:2]


def test_summary_only_has_an_index_preview_without_a_user_turn(tmp_path):
    rows = [SessionFlow.row("c", None, "Summary", "compact")]
    old = "ses_" + uuid.uuid5(KimiSession._NAMESPACE, "fixture").hex
    sid, path = KimiSession.import_rows(tmp_path, tmp_path, rows, "fixture", "Preview")
    assert sid != old
    assert json.loads((path.parents[2] / "state.json").read_bytes())["lastPrompt"] == "Preview"
    assert [e["type"] for e in map(json.loads, path.read_bytes().splitlines())] == [
        "metadata", "context.apply_compaction"]
    assert KimiSession.import_rows(tmp_path, tmp_path, rows, "fixture", "Preview") == (sid, path)


def dsh_wire():
    return wire([{"type": "session", "version": 4, "id": "test"}] + [
        {"seq": i, "type": "user/message",
         "data": {"role": "user", "source": {"kind": source}, "content": [{"type": "text", "text": text}]}}
        for i, (source, text) in enumerate([
            ("user", "Question"), ("agent-instructions", "Instructions"), ("runtime-context", "Project"),
            ("skill-catalog", "Tools"), ("time-context", "Time")])])


@pytest.mark.parametrize("provider,raw,expected", [
    ("kimi-desktop", wire(answer()), ["Question", "First\nSecond"]),
    ("dsh-desktop", dsh_wire(), ["Question"]),
])
def test_previous_snapshot_keeps_its_prefix_but_new_transfer_uses_actual_turns(tmp_path, provider, raw, expected):
    path = tmp_path / "source" / "session.json"
    snapshot = SessionFlow.capture_raw(raw, provider, path.parent, "test")
    previous = SessionFlow.parse(SessionFlow.FORMATS[provider], raw, "test", desktop_events=False)[1]
    assert previous != snapshot["records"]
    path.write_text(json.dumps({**snapshot, "records": previous}), encoding="utf-8")
    assert SessionFlow.verify(path)["records"] == previous
    assert [r["text"] for r in SessionFlow.verify(path, current=True)["records"]] == expected
    assert path.with_name(snapshot["raw_file"]).read_bytes() == raw


@pytest.mark.skipif(not shutil.which("zstd"), reason="DSH requires zstd")
def test_old_dsh_import_repair_and_retry_keep_original(tmp_path):
    class Earlier(DshSession):
        IMPORT_REVISION = 2

        @classmethod
        def _events(cls, *args, **kwargs):
            events = super()._events(*args, **kwargs)
            for event in events:
                if event["type"] == "turn/end":
                    del event["data"]["reason"]
            return events

    rows = [SessionFlow.row(1, "user", "First"), SessionFlow.row(2, "assistant", "Reply"),
            SessionFlow.row(3, None, "Summary", "compact")]
    args = (tmp_path, tmp_path, rows, "import", "Test")
    sid, old_path = Earlier.import_rows(*args)
    original = old_path.read_bytes()
    new_id, new_path = DshSession.import_rows(*args)
    assert sid != new_id and DshSession.source(tmp_path, sid)[0] == old_path
    assert old_path.read_bytes() == original
    assert DshSession.import_rows(*args) == (new_id, new_path)
    events = DshSession._decode(new_path.read_bytes(), DshSession._zstd())
    assert [e["data"]["reason"]["kind"] for e in events if e["type"] == "turn/end"] == ["completed"] * 2
    Earlier.return_rows(old_path, original, sid, rows, tmp_path)
    returned = old_path.read_bytes()
    DshSession.return_rows(old_path, original, sid, rows, tmp_path)
    assert old_path.read_bytes() == returned and returned.startswith(original)


def test_gateway_only_admits_ordered_marker_history():
    expected = [("user", "Marker"), ("assistant", "Reply"), ("user", "Question")]
    actual = [*expected, ("user", "Environment")]
    assert matches_history(actual, expected, allow_context=True)
    assert not matches_history(actual, expected)
    assert not matches_history(actual[1:], expected, allow_context=True)
    assert not matches_history(actual[::-1], expected, allow_context=True)

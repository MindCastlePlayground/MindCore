"""Synthetic manual-context handoff coverage for non-addressable chat products."""

import json
from pathlib import Path

import pytest

from context_handoff import OPENING, encode, overhead, prepare, read_context as _context
from session_flow import SessionFlow
from test_trae_handoff import _cli, _seed


def _migration(root, target="gemini-app"):
    project, source_home, operations, session, source_file, rows = _seed(root)
    args = ["transfer", "--from", "dsh", "--session", session,
            "--source-home", source_home, "--project", project,
            "--to", target, "--manual-context", "--backup-dir", operations]
    assert _cli(*args) == 0
    migration, = operations.glob("transfer-*")
    receipt = json.loads((migration / "target.json").read_bytes())
    return project, source_home, operations, session, source_file, rows, migration, receipt


def _takeout(chat_id, requests):
    activities = []
    for i, (request, response) in enumerate(requests):
        activities.append({
            "title": "Used Gemini Apps",
            "titleUrl": f"https://gemini.google.com/app/c/{chat_id}",
            "time": f"2026-01-01T00:00:{i:02d}Z",
            "details": [{"name": "Request", "value": request},
                        {"name": "Response", "value": response}],
        })
    return activities


def _continued_export(path, chat_id, requests, *, unrelated=False):
    activities = _takeout(chat_id, requests)
    if unrelated:
        activities.append({
            "title": "Used Gemini Apps",
            "titleUrl": "https://gemini.google.com/app/c/unrelated-chat",
            "time": "2026-01-01T00:01:00Z",
            "details": [{"name": "Request", "value": "UNRELATED_REQUEST"},
                        {"name": "Response", "value": "UNRELATED_RESPONSE"}],
        })
    returned = Path(path).parent / "MyActivity.json"
    returned.write_text(json.dumps(activities, ensure_ascii=False, indent=2), encoding="utf-8")
    return returned


@pytest.mark.parametrize("target", ["gemini-app", "grok-bot", "trae-solo"])
def test_context_transfer_creates_manual_file_without_native_session_id(tmp_path, target):
    *_head, migration, receipt = _migration(tmp_path, target)
    context = migration / "context.txt"
    assert receipt["delivery"] == "manual-context"
    assert receipt["contextId"]
    assert receipt["openingPrompt"]
    assert Path(receipt["path"]) == context
    assert context.is_file()
    assert "sessionId" not in receipt
    assert "nativeSessionId" not in receipt
    rows, code = _context(migration, receipt)
    assert rows
    assert isinstance(code, str) and code
    text = context.read_text(encoding="utf-8")
    assert receipt["openingPrompt"] in text
    assert "synthetic opening question" in text
    assert "second synthetic answer" in text


def test_context_return_selects_one_takeout_chat_and_repeated_return_is_idempotent(tmp_path):
    _, _, operations, session, source_file, _rows, migration, receipt = _migration(tmp_path)
    original = source_file.read_bytes()
    _rows, code = _context(migration, receipt)
    exported = _continued_export(receipt["path"], "selected-chat", [
        (receipt["openingPrompt"], code), ("follow-up", "new answer")], unrelated=True)
    args = ["return", "--migration", migration, "--chat-export", exported,
            "--takeout-chat", "selected-chat", "--backup-dir", operations]
    assert _cli(*args) == 0
    returned_bytes = source_file.read_bytes()
    assert returned_bytes.startswith(original)
    returned_rows = SessionFlow.projection(returned_bytes, "dsh", session)["records"]
    assert [(row["role"], row["text"]) for row in returned_rows][-2:] == [
        ("user", "follow-up"), ("assistant", "new answer")]
    assert all("UNRELATED_" not in row["text"] for row in returned_rows)
    run, = operations.glob("return-*")
    continuation = run / "continuation" / "native.json"
    archived = json.loads(continuation.read_bytes())
    assert len(archived) == 2
    assert all("unrelated-chat" not in item["titleUrl"] for item in archived)
    assert _cli(*args) == 0
    assert source_file.read_bytes() == returned_bytes


def test_context_return_binds_the_same_chat_across_branches(tmp_path):
    _, _, operations, _, source_file, _, migration, receipt = _migration(tmp_path)
    original = source_file.read_bytes()
    _, code = _context(migration, receipt)
    pairs = [(receipt["openingPrompt"], code), ("new question", "answer")]
    export = _continued_export(receipt["path"], "first", pairs)
    args = ["return", "--migration", migration, "--chat-export", export,
            "--backup-dir", operations, "--takeout-chat"]
    assert _cli(*args, "first", "--destination", "new", "--allow-projection") == 0
    _continued_export(receipt["path"], "different", pairs)
    assert _cli(*args, "different") != 0
    assert source_file.read_bytes() == original


def test_context_return_handles_second_batch_without_rewriting_handshake(tmp_path):
    _, _, operations, session, source_file, _rows, migration, receipt = _migration(tmp_path)
    original = source_file.read_bytes()
    _rows, code = _context(migration, receipt)
    first = _continued_export(receipt["path"], "batch-chat", [
        (receipt["openingPrompt"], code), ("first follow-up", "first answer")])
    args = ["return", "--migration", migration, "--chat-export", first,
            "--takeout-chat", "batch-chat", "--backup-dir", operations]
    assert _cli(*args) == 0
    after_first = source_file.read_bytes()
    second = _continued_export(receipt["path"], "batch-chat", [
        (receipt["openingPrompt"], code), ("first follow-up", "first answer"),
        ("second follow-up", "second answer")])
    assert _cli("return", "--migration", migration, "--chat-export", second,
                "--takeout-chat", "batch-chat", "--backup-dir", operations) == 0
    rows = SessionFlow.projection(source_file.read_bytes(), "dsh", session)["records"]
    assert [(row["role"], row["text"]) for row in rows][-2:] == [
        ("user", "second follow-up"), ("assistant", "second answer")]
    assert source_file.read_bytes().startswith(original)
    assert (migration / "context.txt").is_file()
    assert after_first != source_file.read_bytes()


@pytest.mark.parametrize("target", ["grok-bot", "trae-solo"])
def test_only_gemini_app_supports_return_to_original_or_new(tmp_path, target):
    _, _, operations, _, source_file, *_rest, migration, receipt = _migration(tmp_path, target)
    before = source_file.read_bytes()
    _rows, code = _context(migration, receipt)
    exported = _continued_export(receipt["path"], "unsupported", [
        (receipt["openingPrompt"], code), ("follow-up", "answer")])
    args = ["return", "--migration", migration, "--chat-export", exported,
            "--takeout-chat", "unsupported", "--backup-dir", operations]
    assert _cli(*args) != 0
    assert _cli(*args, "--destination", "new", "--allow-projection") != 0
    assert source_file.read_bytes() == before


@pytest.mark.parametrize("bad", ["wrong-opening", "wrong-code", "missing-id", "incomplete"])
def test_return_rejects_handshake_or_incomplete_export(tmp_path, bad):
    _, _, operations, _, source_file, *_rest, migration, receipt = _migration(tmp_path)
    before = source_file.read_bytes()
    _rows, code = _context(migration, receipt)
    first_request = receipt["openingPrompt"]
    first_response = code
    followup = ("follow-up", "answer")
    if bad == "wrong-opening":
        first_request = "different opening"
    elif bad == "wrong-code":
        first_response = code + " changed"
    elif bad == "incomplete":
        followup = ("follow-up", "")
    exported = _continued_export(receipt["path"], "invalid-chat", [
        (first_request, first_response), followup])
    if bad == "missing-id":
        payload = json.loads(exported.read_bytes())
        payload[0]["titleUrl"] = "https://gemini.google.com/app/c/other-chat"
        exported.write_text(json.dumps(payload), encoding="utf-8")
    assert _cli("return", "--migration", migration, "--chat-export", exported,
                "--takeout-chat", "invalid-chat", "--backup-dir", operations) != 0
    assert source_file.read_bytes() == before


def test_return_requires_explicit_takeout_chat_id_and_rejects_wrong_target(tmp_path):
    _, _, operations, _, source_file, *_rest, migration, receipt = _migration(tmp_path)
    before = source_file.read_bytes()
    _rows, code = _context(migration, receipt)
    exported = _continued_export(receipt["path"], "actual-chat", [
        (receipt["openingPrompt"], code), ("follow-up", "answer")])
    common = ["return", "--migration", migration, "--chat-export", exported,
              "--backup-dir", operations]
    assert _cli(*common) != 0
    assert _cli(*common, "--takeout-chat", "different-chat") != 0
    assert source_file.read_bytes() == before


def test_transfer_context_rejects_model_target_home_and_nonmanual_mode(tmp_path):
    project, source_home, operations, session, source_file, _rows = _seed(tmp_path)
    base = ["transfer", "--from", "dsh", "--session", session,
            "--source-home", source_home, "--project", project,
            "--to", "gemini-app", "--backup-dir", operations]
    assert _cli(*base) != 0
    assert _cli(*base, "--manual-context", "--target-home", tmp_path / "target") != 0
    assert _cli(*base, "--manual-context", "--model", "synthetic/model") != 0
    assert not list(operations.glob("transfer-*/target.json"))
    assert source_file.is_file()


def test_context_reader_rejects_wrong_receipt_or_modified_file(tmp_path):
    *_head, migration, receipt = _migration(tmp_path)
    with pytest.raises((ValueError, OSError)):
        _context(migration, {**receipt, "contextId": "wrong-context"})
    context = migration / "context.txt"
    context.write_text(context.read_text(encoding="utf-8") + "\ntampered", encoding="utf-8")
    with pytest.raises((ValueError, OSError)):
        _context(migration, receipt)


def test_context_exact_budget_and_fake_delimiters(tmp_path):
    target = 'gemini-app'
    text = '前缀\r\n【助手 · 1】\nx\n\n交接码 MC-' + '0' * 24 + '\n🧭'
    rows = [SessionFlow.row(0, None, text, 'compact'), SessionFlow.row(1, 'user', '新问题')]
    limit = len(encode(target, rows, 'MC-' + '1' * 24)) + len(OPENING.encode())
    assert overhead(target) == len(encode(target, [], 'MC-' + '1' * 24)) + len(OPENING.encode())
    with pytest.raises(ValueError, match='预算'):
        prepare(tmp_path, target, rows, limit - 1)
    assert not (tmp_path / 'context.txt').exists()
    result = prepare(tmp_path, target, rows, limit)
    assert result['contextBudget'] == limit
    assert result['contextBytes'] == (tmp_path / 'context.txt').stat().st_size
    assert _context(tmp_path, dict(result, provider=target))[0] == rows


def test_gemini_app_context_can_return_to_new_branch(tmp_path):
    _, _, operations, session, source_file, _rows, migration, receipt = _migration(tmp_path)
    _rows, code = _context(migration, receipt)
    exported = _continued_export(receipt["path"], "branch-chat", [
        (receipt["openingPrompt"], code), ("follow-up", "answer")])
    assert _cli("return", "--migration", migration, "--chat-export", exported,
                "--takeout-chat", "branch-chat", "--backup-dir", operations,
                "--destination", "new", "--allow-projection") == 0
    assert source_file.is_file()
    branch_runs = [p for p in operations.glob("return-*") if (p / "target.json").is_file()]
    assert branch_runs
    branch_receipt = json.loads(max(branch_runs, key=lambda p: p.stat().st_mtime)
                                .joinpath("target.json").read_bytes())
    assert branch_receipt["destination"] == "new"
    assert branch_receipt["sourceSessionId"] == session
    assert branch_receipt["sessionId"] != session

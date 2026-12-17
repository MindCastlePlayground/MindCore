"""Synthetic DSH to TRAE IDE manual chat handoff and return coverage."""

import hashlib
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from dsh_session import DshSession
from mindskiff import Cli
from session_flow import SessionFlow


def _seed(root):
    project = root / "project"
    source_home = root / "dsh-home"
    operations = root / "operations"
    for path in (project, source_home, operations):
        path.mkdir(parents=True, exist_ok=True)
    rows = [SessionFlow.row("u0", "user", "synthetic opening question"),
            SessionFlow.row("a0", "assistant", "synthetic opening answer"),
            SessionFlow.row("u1", "user", "second synthetic question"),
            SessionFlow.row("a1", "assistant", "second synthetic answer")]
    session, source_file = DshSession.import_rows(
        source_home, project, rows, "synthetic-trae-handoff", "Synthetic TRAE handoff")
    return project, source_home, operations, session, source_file, rows


def _cli(*args):
    with patch.object(sys, "argv", ["mindskiff.py", *map(str, args)]):
        return Cli.main()


def _migration(root, *, manual=True):
    project, source_home, operations, session, source_file, rows = _seed(root)
    args = ["transfer", "--from", "dsh", "--session", session,
            "--source-home", source_home, "--project", project,
            "--to", "trae-ide", "--backup-dir", operations]
    if manual:
        args.append("--manual-chat-file")
    assert _cli(*args) == 0
    migration, = operations.glob("transfer-*")
    receipt = json.loads((migration / "target.json").read_bytes())
    return project, source_home, operations, session, source_file, rows, migration, receipt


def _continued_export(path, *, alter_prefix=False, alter_first_request_id=False):
    payload = json.loads(path.read_bytes())
    if alter_prefix:
        payload["requests"][0]["message"] = "changed synthetic prefix"
    if alter_first_request_id:
        payload["requests"][0]["requestId"] = "wrong-first-request"
    payload["requests"].append({
        "requestId": "followup",
        "message": "follow-up",
        "response": [{"value": "new answer"}],
    })
    returned = path.parent / "continued.chat.json"
    returned.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return returned


@pytest.mark.parametrize("phase", ["before", "after"])
def test_trae_summary_return_excludes_header_and_rejects_edits(tmp_path, phase):
    project, home, operations, session, source, _ = _seed(tmp_path)
    original = source.read_bytes()
    with patch("go_provider.complete", return_value={"text": "synthetic summary"}) as go:
        assert _cli("transfer", "--from", "dsh", "--session", session, "--source-home", home,
                    "--project", project, "--to", "trae-ide", "--manual-chat-file",
                    "--backup-dir", operations, "--compact", phase, "--keep-recent", "0",
                    "--compact-provider", "opencode-go", "--compact-model", "kimi-k3") == 0
    go.assert_called_once()
    migration, = operations.glob("transfer-*")
    assert (migration / "incoming.json").exists() == (phase == "after")
    returned = _continued_export(migration / "chat.json")
    args = ("return", "--migration", migration, "--chat-export", returned, "--backup-dir", operations)
    valid = returned.read_bytes()
    assert b"synthetic summary" in valid
    returned.write_bytes(valid.replace(b"synthetic summary", b"altered summary"))
    assert _cli(*args) != 0
    assert source.read_bytes() == original
    returned.write_bytes(valid)
    assert _cli(*args) == 0
    updated = source.read_bytes()
    assert updated.startswith(original)
    rows = SessionFlow.projection(updated, "dsh", session)["records"]
    assert [row["text"] for row in rows[4:]] == ["follow-up", "new answer"]
    assert _cli(*args) == 0 and source.read_bytes() == updated


def test_dsh_to_trae_manual_export_return_to_original_and_new_branch(tmp_path):
    project, source_home, operations, session, source_file, original_rows, migration, receipt = _migration(tmp_path)
    original_bytes = source_file.read_bytes()
    target = migration / "chat.json"
    assert Path(receipt["path"]) == target
    assert receipt["sessionId"] == "trae-export:sha256:" + hashlib.sha256(target.read_bytes()).hexdigest()
    assert receipt["delivery"] == "manual-chat-file"
    assert receipt["returnPoint"]

    exported = _continued_export(target)
    continued = json.loads(exported.read_bytes())
    continued["requests"][-1]["response"].append({"kind": "thinking", "value": "PRIVATE-TEST"})
    continued["requests"][-1]["modelState"] = {"value": 1}
    exported.write_text(json.dumps(continued), encoding="utf-8")
    return_args = ["return", "--migration", migration, "--chat-export", exported,
                   "--backup-dir", operations]
    assert _cli(*return_args) == 0
    saved, = operations.glob("return-*/continuation/native.json")
    assert saved.read_bytes() == exported.read_bytes()
    returned_bytes = source_file.read_bytes()
    assert returned_bytes.startswith(original_bytes)
    returned_rows = SessionFlow.projection(returned_bytes, "dsh", session)["records"]
    assert [(row["role"], row["text"]) for row in returned_rows] == [
        ("user", "synthetic opening question"), ("assistant", "synthetic opening answer"),
        ("user", "second synthetic question"), ("assistant", "second synthetic answer"),
        ("user", "follow-up"), ("assistant", "new answer")]
    assert [(row["role"], row["text"]) for row in original_rows] == [
        ("user", "synthetic opening question"), ("assistant", "synthetic opening answer"),
        ("user", "second synthetic question"), ("assistant", "second synthetic answer")]

    assert _cli(*return_args) == 0
    assert source_file.read_bytes() == returned_bytes

    assert _cli("return", "--migration", migration, "--chat-export", exported,
                "--backup-dir", operations, "--destination", "new", "--allow-projection") == 0
    branch_runs = sorted((path for path in operations.glob("return-*")
                          if (path / "target.json").is_file()), key=lambda path: path.stat().st_mtime)
    branch_receipt = json.loads(branch_runs[-1].joinpath("target.json").read_bytes())
    assert branch_receipt["destination"] == "new"
    assert (branch_runs[-1] / "continuation/native.json").read_bytes() == exported.read_bytes()
    assert branch_receipt["sourceSessionId"] == session
    assert branch_receipt["sessionId"] != session
    branch_bytes = Path(branch_receipt["path"]).read_bytes()
    branch_rows = SessionFlow.projection(branch_bytes, "dsh", branch_receipt["sessionId"])["records"]
    assert [(row["role"], row["text"]) for row in branch_rows] == [
        ("user", "synthetic opening question"), ("assistant", "synthetic opening answer"),
        ("user", "second synthetic question"), ("assistant", "second synthetic answer"),
        ("user", "follow-up"), ("assistant", "new answer")]


def test_trae_handoff_requires_explicit_manual_mode_and_export_file(tmp_path, capsys):
    project, source_home, operations, session, *_ = _seed(tmp_path)
    assert _cli("transfer", "--from", "dsh", "--session", session,
                "--source-home", source_home, "--project", project,
                "--to", "trae-ide", "--backup-dir", operations) != 0
    assert not list(operations.glob("transfer-*/target.json"))

    *_, migration, _receipt = _migration(tmp_path / "second")
    with patch.object(sys, "argv", ["mindskiff.py", "return", "--migration", str(migration),
                                     "--backup-dir", str(operations)]):
        assert Cli.main() != 0
    assert capsys.readouterr().err


@pytest.mark.parametrize("tamper", ["prefix", "first-request-id"])
def test_trae_return_rejects_changed_export_prefix(tmp_path, tamper):
    *_, operations, _session, _source_file, _rows, migration, receipt = _migration(tmp_path)
    target = migration / "chat.json"
    returned = _continued_export(target, alter_prefix=tamper == "prefix",
                                 alter_first_request_id=tamper == "first-request-id")
    assert receipt["delivery"] == "manual-chat-file"
    assert _cli("return", "--migration", migration, "--chat-export", returned,
                "--backup-dir", operations) != 0


@pytest.mark.parametrize("tamper", ["missing-first-id", "duplicate-id", "empty-reply", "reordered-prefix",
                                    "cancelled", "interrupted", "hidden"])
def test_trae_return_rejects_invalid_continuation_without_touching_dsh(tmp_path, tamper):
    *_, operations, _session, source_file, _rows, migration, _receipt = _migration(tmp_path)
    original_bytes = source_file.read_bytes()
    target = migration / "chat.json"
    returned = _continued_export(target)
    payload = json.loads(returned.read_bytes())
    if tamper == "missing-first-id":
        del payload["requests"][0]["requestId"]
    elif tamper == "duplicate-id":
        payload["requests"][-1]["requestId"] = payload["requests"][0]["requestId"]
    elif tamper == "empty-reply":
        payload["requests"][-1]["response"] = []
    elif tamper == "cancelled":
        payload["requests"][-1]["modelState"] = {"value": 2}
    elif tamper == "interrupted":
        payload["requests"][-1]["result"] = {"errorDetails": {"message": "synthetic error"}}
    elif tamper == "hidden":
        payload["requests"][-1]["shouldBeRemovedOnSend"] = {"requestId": "followup"}
    else:
        payload["requests"][0], payload["requests"][1] = payload["requests"][1], payload["requests"][0]
    returned.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    assert _cli("return", "--migration", migration, "--chat-export", returned,
                "--backup-dir", operations) != 0
    assert source_file.read_bytes() == original_bytes


def test_trae_return_rejects_modified_packaged_chat_and_preserves_source(tmp_path):
    *_, operations, _session, source_file, _rows, migration, _receipt = _migration(tmp_path)
    original_bytes = source_file.read_bytes()
    target = migration / "chat.json"
    returned = _continued_export(target)
    target.write_bytes(target.read_bytes() + b" ")

    assert _cli("return", "--migration", migration, "--chat-export", returned,
                "--backup-dir", operations) != 0
    assert source_file.read_bytes() == original_bytes

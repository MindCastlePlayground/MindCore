import json
import sys
from pathlib import Path

import pytest

from claude_session import ClaudeSession
from session_flow import SessionFlow
from test_transfer_matrix import ROOT, canonical, run_cli, safe_env


def test_owned_assets_are_archived_and_verified(tmp_path):
    home = tmp_path / "claude"
    workspace = home / "projects" / "-fixture"
    workspace.mkdir(parents=True)
    session = "11111111-1111-4111-8111-111111111111"
    transcript = workspace / f"{session}.jsonl"
    entry = {"type": "user", "uuid": "u", "sessionId": session, "cwd": str(tmp_path),
             "message": {"role": "user", "content": "hello"}}
    raw = (json.dumps(entry) + "\n").encode()
    transcript.write_bytes(raw)
    assets = {
        f"projects/-fixture/{session}/subagents/agent-synthetic.jsonl": b'{"synthetic":true}\n',
        f"file-history/{session}/blob.bin": b"\x00\xff\x10",
    }
    for name, data in assets.items():
        path = home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    (home / "credentials.json").write_bytes(b"synthetic-do-not-copy")
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"synthetic-do-not-follow")
    try:
        (workspace / session / "outside.bin").symlink_to(outside)
    except OSError:
        pass  # Windows hosts may lack unprivileged symlink creation.

    output = tmp_path / "snapshot"
    snapshot = SessionFlow.capture(transcript, "claude-code", output)
    manifest = output / "session.json"
    assert SessionFlow.verify(manifest) == snapshot
    assert (output / snapshot["raw_file"]).read_bytes() == raw
    assert {asset["path"] for asset in snapshot["owned_assets"]} == set(assets)
    for name, data in assets.items():
        assert (output / "assets" / name).read_bytes() == data

    copied = output / "assets" / next(iter(assets))
    captured = copied.read_bytes()
    copied.write_bytes(b"tampered")
    with pytest.raises(ValueError, match="资产校验失败"):
        SessionFlow.verify(manifest)
    copied.write_bytes(captured)
    copied.unlink()
    with pytest.raises(ValueError, match="资产路径无效或缺失"):
        SessionFlow.verify(manifest)

    snapshot["owned_assets"][0]["path"] = "../../outside.bin"
    manifest.write_text(json.dumps(snapshot), encoding="utf-8")
    with pytest.raises(ValueError, match="资产路径无效或缺失"):
        SessionFlow.verify(manifest)

    legacy = tmp_path / "legacy"
    plain = SessionFlow.capture_raw(raw, "claude-code", legacy)
    assert "owned_assets" not in plain
    assert SessionFlow.verify(legacy / "session.json") == plain


def test_claude_long_project_suffix():
    assert ClaudeSession.project_suffix("C:/Project/" + "x" * 210) == "pnzfym"


@pytest.mark.parametrize("selector", ("file", "id", "long", "legacy", "worktree"))
def test_desktop_code_index_roundtrip(tmp_path, selector):
    project = tmp_path / "project"
    if selector in ("long", "legacy"):
        project = project / ("x" * 80)
        project = project / ("y" * max(1, 221 - len(str(project))))
    project.mkdir(parents=True)
    cli_home, desktop_home = tmp_path / "claude", tmp_path / "desktop"
    rows = [{"id": "fixture-user", "kind": "message", "role": "user", "text": "原桌面会话"}]
    delta = [{"id": "fixture-reply", "kind": "message", "role": "assistant", "text": "目标新增内容"}]
    session, transcript = ClaudeSession.import_rows(cli_home, project, rows, "desktop-index", "fixture")
    if selector in ("long", "legacy"):
        key = ClaudeSession.project_key(project)
        assert transcript.parent.name.startswith(key[:200] + "-")
        assert len(transcript.parent.name) <= 207
        if selector == "legacy":
            previous = transcript.parent.with_name(key)
            transcript.parent.rename(previous)
            transcript = previous / transcript.name
            retry = ClaudeSession.import_rows(cli_home, project, rows, "desktop-index", "fixture")
            assert retry == (session, transcript)
            from argparse import Namespace
            from mindskiff import Migration
            options = Namespace(project=project, source_dir=None, claude_home=cli_home, session=None)
            assert Migration.source_files(options)[2] == [transcript]
    baseline = transcript.read_bytes()
    local_id = "local_aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    index = desktop_home / "claude-code-sessions" / "account" / "org" / f"{local_id}.json"
    index.parent.mkdir(parents=True)
    fields = {"cwd": str(project)}
    if selector == "worktree":
        fields = {"cwd": str(tmp_path / "checkout"), "worktreePath": str(project)}
    index_data = json.dumps({"sessionId": local_id, "cliSessionId": session,
                             **fields, "title": "Desktop fixture"}).encode()
    index.write_bytes(index_data)
    sources = (["--source-file", str(index)] if selector == "file" else
               ["--session", local_id, "--source-home", str(desktop_home)])
    env = safe_env(tmp_path / "codex")
    cli = [sys.executable, str(ROOT / "mindskiff.py")]
    result = run_cli([*cli, "transfer", "--from", "claude-desktop", *sources,
                      "--claude-home", str(cli_home), "--to", "claude-code",
                      "--target-home", str(tmp_path / "target"), "--backup-dir", str(tmp_path / "operations")],
                     project, env, tmp_path / "transfer.json")
    assert result["returncode"] == 0, result["stderr"]
    receipt_path, = (tmp_path / "operations").glob("transfer-*/target.json")
    receipt = json.loads(receipt_path.read_bytes())
    assert receipt["sessionId"] != session
    assert receipt["returnPoint"]["originalFile"] == str(transcript.resolve())
    assert transcript.read_bytes() == baseline
    target = Path(receipt["path"])
    tip = ClaudeSession.tip(target.read_bytes(), receipt["sessionId"])
    with target.open("ab") as stream:
        stream.write(ClaudeSession.encode(ClaudeSession.entries(delta, receipt["sessionId"], project, tip)))
    target_after = target.read_bytes()

    returned = run_cli([*cli, "return", "--migration", str(receipt_path.parent),
                        "--backup-dir", str(tmp_path / "returns")], project, env, tmp_path / "return.json")
    assert returned["returncode"] == 0, returned["stderr"]
    reopened, opened_project, title = ClaudeSession.desktop_by_id(cli_home, local_id, desktop_home)
    observed = SessionFlow.projection(reopened.read_bytes(), "claude-desktop")
    assert observed["native_session_id"] == session
    assert opened_project == project and title == "Desktop fixture"
    assert canonical(observed["records"]) == canonical(rows + delta)
    assert reopened.read_bytes().startswith(baseline)
    assert index.read_bytes() == index_data
    assert target.read_bytes() == target_after


@pytest.mark.skipif(sys.platform != "win32", reason="Windows desktop profile layout")
def test_desktop_profile_mirrors_and_conflicts(tmp_path, monkeypatch):
    local, roaming, cli = tmp_path / "local", tmp_path / "roaming", tmp_path / "cli"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("APPDATA", str(roaming))
    project = tmp_path / "project"
    project.mkdir()
    native = "local_aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    rows = [SessionFlow.row("user", "user", "fixture")]
    sid, transcript = ClaudeSession.import_rows(cli, project, rows, "first", "fixture")
    profile = local / "Claude-3p"
    def index(root, session, title):
        path = root / "claude-code-sessions" / "account" / "org" / (native + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(dict(sessionId=native, cliSessionId=session,
                                        cwd=str(project), title=title)), encoding="utf8")
    index(profile, sid, "personal")
    assert ClaudeSession.desktop_by_id(cli, native) == (transcript, project, "personal")
    other = local / "Packages/Claude_fixture/LocalCache/Roaming/Claude"
    index(other, sid, "alternative")
    assert ClaudeSession.desktop_by_id(cli, native) == (transcript, project, None)
    sid2, transcript2 = ClaudeSession.import_rows(cli, project, rows, "second", "other")
    index(other, sid2, "other")
    with pytest.raises(ValueError, match="--source-home"):
        ClaudeSession.desktop_by_id(cli, native)
    assert ClaudeSession.desktop_by_id(cli, native, profile)[0] == transcript
    assert ClaudeSession.desktop_by_id(cli, native, other)[0] == transcript2

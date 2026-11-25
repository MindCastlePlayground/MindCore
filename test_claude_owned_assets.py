import json

import pytest

from session_flow import SessionFlow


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

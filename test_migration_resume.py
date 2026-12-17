"""Exercise receipt-based continuation with isolated local session stores."""

import hashlib
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from agent_runner import Runner
from dsh_session import DshSession
from migration_resume import MigrationResume
from mindskiff import Cli
from mindskiff_mcp import Jobs, Server
from session_flow import SessionFlow


def _cli(*args):
    with patch.object(sys, "argv", ["mindskiff.py", *map(str, args)]):
        return Cli.main()


def _transfer(root, target, directory=None):
    source_project = root / "source-project"
    project = root / "target-project"
    source_project.mkdir()
    project.mkdir()
    source_home = root / "source-home"
    target_home = root / (directory or ("antigravity" if target == "agy-desktop" else "target"))
    operations = root / "operations"
    rows = [
        SessionFlow.row("question", "user", "Synthetic opening question"),
        SessionFlow.row("answer", "assistant", "Synthetic opening answer"),
    ]
    source_session, _ = DshSession.import_rows(
        source_home, source_project, rows, "source-fixture", "Receipt fixture"
    )
    assert _cli(
        "transfer", "--from", "dsh", "--source-home", source_home, "--session", source_session,
        "--to", target, "--target-home", target_home, "--project", project, "--backup-dir", operations,
    ) == 0
    migration, = operations.glob("transfer-*")
    receipt = json.loads((migration / "target.json").read_bytes())
    assert receipt["sessionId"] != source_session
    return project, target_home, migration, receipt


@pytest.mark.parametrize("destination", ["original", "new"])
def test_return_receipt_binds_project_store_and_delta(tmp_path, destination):
    _, _, migration, receipt = _transfer(tmp_path, "dsh")
    path = Path(receipt["path"])
    delta = [SessionFlow.row("u", "user", "Follow-up question"),
             SessionFlow.row("a", "assistant", "Follow-up answer")]
    backup = tmp_path / "backup"
    backup.mkdir()
    DshSession.return_rows(path, path.read_bytes(), receipt["sessionId"], delta, backup)
    home = tmp_path / ("source-home" if destination == "original" else "branch-home")
    extra = ["--branch-home", home, "--allow-projection"] if destination == "new" else []
    assert _cli("return", "--migration", migration, "--backup-dir", tmp_path / "back",
                "--destination", destination, *extra) == 0
    back, = (tmp_path / "back").glob("return-*")
    returned = json.loads((back / "target.json").read_bytes())
    assert (returned["sessionId"] == receipt["sourceSessionId"]) == (destination == "original")
    command = ("call", "--state", tmp_path / "jobs.sqlite", "--mode", "resume",
               "--to", "dsh", "--migration", back, "--text", "continue")
    with (patch.object(Runner, "executable", return_value=sys.executable),
          patch.object(Server, "enqueue", return_value={"job_id": "fixture", "status": "queued"}) as enqueue):
        assert _cli(*command) == 0
        spec = enqueue.call_args.args[1]
        assert spec["resume_session"] == returned["sessionId"]
        assert Path(spec["cwd"]) == tmp_path / "source-project"
        assert Path(spec["profile"]["env"]["DSH_HOME"]) == home
        log = Path(returned["path"])
        zstd = DshSession._zstd()
        records = DshSession._decode(log.read_bytes(), zstd)
        last = [record for record in records if record["type"] == "user/message"][-1]
        last["data"]["content"][0]["text"] = "Changed after return"
        log.write_bytes(DshSession._encode(records, zstd))
        assert _cli(*command) == 1
        enqueue.assert_called_once()


@pytest.mark.parametrize(("target", "agent"), [("dsh", "dsh"), ("agy-desktop", "agy")])
def test_call_resumes_migration_target_in_receipt_project_and_store(tmp_path, monkeypatch, target, agent):
    project, target_home, migration, receipt = _transfer(tmp_path, target)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DSH_HOME", str(tmp_path / "unrelated-dsh"))
    monkeypatch.setenv("AGY_HOME", str(tmp_path / "unrelated-agy"))
    with (patch.object(Runner, "executable", return_value=sys.executable),
          patch.object(Server, "enqueue", return_value={"job_id": "fixture", "status": "queued"}) as enqueue):
        assert _cli(
            "call", "--state", tmp_path / "jobs.sqlite", "--mode", "resume",
            "--to", agent, "--migration", migration, "--text", "continue",
        ) == 0

    enqueue.assert_called_once()
    _, spec = enqueue.call_args.args[:2]
    assert spec["agent"] == agent
    assert spec["mode"] == "resume"
    assert spec["resume_session"] == receipt["sessionId"]
    assert Path(spec["cwd"]) == project.resolve()
    assert spec["prompt"] == "continue"
    assert Runner.prompt(spec) == "continue"
    delegated = {k: v for k, v in spec.items() if k != "migration"}
    assert Runner.DELEGATION_RULES in Runner.prompt(delegated)
    if agent == "dsh":
        assert Path(spec["profile"]["env"]["DSH_HOME"]) == target_home.resolve()
    else:
        assert Path(spec["profile"]["home"]) == target_home.resolve()
        assert Runner.agy_directories(spec["profile"]["args"]) == [
            ("--gemini-dir", str(target_home.parent.resolve())),
            ("--app-data-dir", target_home.name),
        ]


@pytest.mark.parametrize("mismatch", ["cwd", "target", "prefix", "mode"])
def test_call_rejects_mismatched_migration_before_enqueuing(tmp_path, mismatch):
    _, _, migration, receipt = _transfer(tmp_path, "dsh")
    extra = ["--cwd", tmp_path] if mismatch == "cwd" else []
    agent = "agy" if mismatch == "target" else "dsh"
    mode = "new" if mismatch == "mode" else "resume"
    if mismatch == "prefix":
        log = Path(receipt["path"])
        zstd = DshSession._zstd()
        records = DshSession._decode(log.read_bytes(), zstd)
        question = next(record for record in records if record["type"] == "user/message")
        question["data"]["content"][0]["text"] = "Edited opening question"
        log.write_bytes(DshSession._encode(records, zstd))

    with (patch.object(Runner, "executable", return_value=sys.executable),
          patch.object(Server, "enqueue") as enqueue):
        try:
            result = _cli(
                "call", "--state", tmp_path / "jobs.sqlite", "--mode", mode, "--to", agent,
                "--migration", migration, "--text", "continue", *extra,
            )
        except SystemExit as error:
            assert error.code == 2
        else:
            assert result == 1
        enqueue.assert_not_called()


def test_resume_job_id_preserves_migration_binding(tmp_path, monkeypatch):
    project, _, migration, receipt = _transfer(tmp_path, "dsh")
    state = tmp_path / "jobs.sqlite"
    original_model = "fixture/model-v1"
    jobs = Jobs(state)
    created_ids = []

    def fake_enqueue(store, spec, *args, **kwargs):
        job_id, _ = store.create(spec)
        created_ids.append(job_id)
        return {"job_id": job_id, "status": "queued"}

    with (patch.object(Runner, "executable", return_value=sys.executable),
          patch.object(Server, "enqueue", side_effect=fake_enqueue) as enqueue):
        assert _cli("call", "--state", state, "--mode", "resume", "--to", "dsh",
                    "--migration", migration, "--model", original_model,
                    "--text", "first background continuation") == 0
        first_spec = enqueue.call_args.args[1]
        first_job_id = created_ids[0]
        jobs.session(first_job_id, receipt["sessionId"])
        jobs.finish(first_job_id, "completed", "synthetic result", "completed")

        enqueue.reset_mock()
        monkeypatch.chdir(tmp_path)
        assert _cli("call", "--state", state, "--mode", "resume", "--to", "dsh",
                    "--resume-job-id", first_job_id,
                    "--text", "second background continuation") == 0

    enqueue.assert_called_once()
    _, resumed = enqueue.call_args.args[:2]
    assert Path(resumed["cwd"]) == project.resolve()
    assert resumed["resume_session"] == receipt["sessionId"]
    assert resumed["model"] == original_model
    assert resumed["migration"] == first_spec["migration"]
    assert Runner.prompt(resumed) == "second background continuation"
    assert resumed["profile"]["store_paths"] == first_spec["profile"]["store_paths"]


def test_resume_job_id_rejects_changed_migration_receipt(tmp_path, capsys):
    _, _, migration, receipt = _transfer(tmp_path, "dsh")
    state = tmp_path / "jobs.sqlite"
    jobs = Jobs(state)
    spec = {
        "agent": "dsh", "mode": "resume", "cwd": receipt["projectMapping"]["primary"],
        "profile": {"transport": "subprocess"}, "model": "fixture/model-v1",
        "resume_session": receipt["sessionId"],
        "migration": {"directory": str(migration.resolve()),
                       "sha256": hashlib.sha256((migration / "target.json").read_bytes()).hexdigest()},
    }
    job_id, _ = jobs.create(spec)
    jobs.session(job_id, receipt["sessionId"])
    jobs.finish(job_id, "completed", "synthetic result", "completed")
    target_receipt = migration / "target.json"
    changed = json.loads(target_receipt.read_bytes())
    changed["sessionId"] = "changed-session"
    target_receipt.write_text(json.dumps(changed), encoding="utf-8")

    with (patch.object(Runner, "executable", return_value=sys.executable),
          patch.object(Server, "enqueue") as enqueue):
        assert _cli("call", "--state", state, "--mode", "resume", "--to", "dsh",
                    "--resume-job-id", job_id, "--text", "continue") == 1
    enqueue.assert_not_called()
    assert "迁移回执与上一次任务不一致" in capsys.readouterr().err


@pytest.mark.parametrize("directory", [".gemini", "unaddressable"])
def test_gemini_resume_uses_the_same_native_store(tmp_path, directory):
    _, home, migration, receipt = _transfer(tmp_path, "gemini-cli", directory)
    with (patch.object(Runner, "executable", return_value=sys.executable),
          patch.object(Server, "enqueue", return_value={}) as enqueue):
        status = _cli("call", "--state", tmp_path / "jobs.sqlite", "--mode", "resume",
                      "--to", "gemini-cli", "--migration", migration, "--text", "continue")
    if directory == ".gemini":
        assert status == 0
        spec = enqueue.call_args.args[1]
        assert Path(spec["profile"]["env"]["GEMINI_CLI_HOME"]) / ".gemini" == home
        assert spec["resume_session"] == receipt["sessionId"]
    else:
        assert status == 1
        enqueue.assert_not_called()


def test_kimi_receipt_inherits_only_configured_variable_names(tmp_path, monkeypatch):
    _, home, migration, _ = _transfer(tmp_path, "kimi-code")
    (home / "config.toml").write_text(
        '[models.fixture]\nprovider = "local"\n[providers.local]\napi_key_env = "FIXTURE_TOKEN"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("FIXTURE_TOKEN", "must-not-be-stored")
    with (patch.object(Runner, "executable", return_value=sys.executable),
          patch.object(Server, "enqueue", return_value={}) as enqueue):
        for model in ("fixture", "opencode-go/fixture"):
            assert _cli("call", "--state", tmp_path / "jobs.sqlite", "--mode", "resume",
                        "--to", "kimi-code", "--migration", migration, "--text", "continue",
                        "--model", model) == 0
            spec = enqueue.call_args.args[1]
            assert ("FIXTURE_TOKEN" in spec["profile"]["inherit_env"]) == (model == "fixture")
            assert "must-not-be-stored" not in json.dumps(spec)


def test_model_selection_stays_with_migrated_provider(tmp_path):
    _, _, migration, _ = _transfer(tmp_path, "dsh")
    plan = MigrationResume(migration, "dsh")
    with pytest.raises(RuntimeError, match="不支持直接注入"):
        plan.model("opencode-go/test")
    plan.kind = "codex"
    with pytest.raises(RuntimeError, match="提供方"):
        plan.model("opencode-go/test")
    plan.receipt["requestedModel"] = "opencode-go/test"
    assert plan.model(None) == "opencode-go/test"
    with pytest.raises(RuntimeError, match="提供方"):
        plan.model("native")
    with pytest.raises(RuntimeError, match="模型 ID"):
        plan.model("opencode-go/")


@pytest.mark.parametrize("failure", ["missing-validation", "handoff", "malformed", "conflicting-config"])
def test_migration_rejects_missing_validation_or_handoff(tmp_path, failure):
    _, _, migration, _ = _transfer(tmp_path, "dsh")
    if failure == "missing-validation":
        path = migration / "target.json"
        receipt = json.loads(path.read_bytes())
        receipt.pop("returnPoint", None)
        receipt.pop("resumePoint", None)
        path.write_text(json.dumps(receipt), encoding="utf-8")
    args = ["call", "--state", tmp_path / "jobs.sqlite", "--mode", "resume",
            "--to", "dsh", "--migration", migration, "--text", "continue"]
    if failure == "malformed":
        path = migration / "target.json"
        receipt = json.loads(path.read_bytes())
        receipt["projectMapping"] = None
        path.write_text(json.dumps(receipt), encoding="utf-8")
    if failure == "conflicting-config":
        config = tmp_path / "config.json"
        config.write_text(json.dumps({"agents": {"dsh": {"env": {"DSH_HOME": str(tmp_path)}}}}))
        args.extend(["--config", config])
    if failure == "handoff":
        handoff = tmp_path / "handoff.json"
        handoff.write_text("{}", encoding="utf-8")
        args.extend(["--handoff", handoff])

    with (patch.object(Runner, "executable", return_value=sys.executable),
          patch.object(Server, "enqueue") as enqueue):
        assert _cli(*args) == 1
    enqueue.assert_not_called()

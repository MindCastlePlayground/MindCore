"""Profile model catalogs are read-only projections of isolated configurations."""

import json
import sqlite3

import pytest

from agent_runner import AgentError
import workbuddy_runner
import zcode_runner
from zcode_history import ZCodeHistory
from test_zcode_store_fixture import init_zcode_home


def test_workbuddy_lists_only_unique_enabled_models(tmp_path):
    home = tmp_path / "profile" / ".workbuddy"
    home.mkdir(parents=True)
    source = home / "models.json"
    source.write_text(json.dumps({
        "models": [{"id": "enabled", "name": "Enabled", "apiKey": "secret"},
                   {"id": "disabled"}, {"id": "duplicate"}, {"id": "duplicate"}],
        "availableModels": ["enabled", "duplicate", "duplicate"],
    }), encoding="utf-8")
    before = source.read_bytes()
    result = workbuddy_runner.models({"agent": "workbuddy", "cwd": str(tmp_path),
                                      "profile": {"home": str(home)}})
    assert result["source"] == "profile"
    assert result["model_id"] == "enabled"
    assert result["model"]["options"] == [{"value": "enabled", "name": "Enabled"}]
    assert result["thought_level"] is None and result["effort"] is None
    assert source.read_bytes() == before
    assert "secret" not in json.dumps(result)


def test_zcode_catalog_exposes_only_the_configured_model_and_effort(tmp_path):
    home = tmp_path / "profile" / ".zcode"
    config = home / "v2" / "provider_config.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"config": {
        "defaultModelSelection": {"providerId": "custom", "modelId": "one",
                                  "options": {"reasoningLevel": "medium"}},
        "providerConfigRules": {"providerRules": [{"providerId": "custom", "config": {
            "personalModelIds": ["one"], "apiKey": "secret"}}]},
    }}), encoding="utf-8")
    before = config.read_bytes()
    job = {"agent": "zcode", "cwd": str(tmp_path), "profile": {"home": str(home)}}
    result = zcode_runner.models(job)
    assert result["source"] == "profile"
    assert result["model_id"] == "custom/one"
    assert result["effort"] == "medium"
    assert result["thought_level"]["currentValue"] == "medium"
    assert config.read_bytes() == before
    assert "secret" not in json.dumps(result)
    with pytest.raises(AgentError, match="reasoningLevel"):
        zcode_runner.models({**job, "effort": "high"})
    with pytest.raises(AgentError, match="默认模型"):
        zcode_runner.models({**job, "model": "custom/two"})


def test_zcode_rejects_a_default_not_enabled_in_the_profile(tmp_path):
    home = tmp_path / ".zcode"
    config = home / "v2" / "provider_config.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"config": {
        "defaultModelSelection": {"providerId": "custom", "modelId": "one"},
        "providerConfigRules": {"providerRules": [{"providerId": "custom", "config": {
            "personalModelIds": ["two"]}}]},
    }}), encoding="utf-8")
    with pytest.raises(AgentError, match="未在独立配置中启用"):
        zcode_runner.models({"agent": "zcode", "cwd": str(tmp_path), "profile": {"home": str(home)}})


def test_zcode_rejects_level_the_runtime_would_replace(tmp_path, monkeypatch):
    bundled = tmp_path / "config/provider/zcode-builtin.json"
    bundled.parent.mkdir(parents=True)
    monkeypatch.setattr(zcode_runner.zcode_runtime, "entrypoint", lambda: tmp_path / "glm/zcode.cjs")
    bundled.write_text(json.dumps({"config": {"modelConfigRules": {
        "modelRules": [{"modelMatch": ".*k3", "config": {"optionSpecs": {
            "reasoningLevel": {"values": ["low", "high", "max"]}}}}],
        "providerSiteRules": [{"modelMatch": "kimi-k3", "apiTypeMatch": "openai-chat-completions",
                               "baseUrlMatch": "https://example.com", "config": {"optionSpecs": {
                                   "reasoningLevel": {"values": ["max"]}}}}],
    }}}), encoding="utf-8")
    api = {"type": "openai-chat-completions", "baseUrl": "http://localhost"}
    zcode_runner._check_level("kimi-k3", api, "high")
    with pytest.raises(AgentError, match="reasoningLevel"):
        zcode_runner._check_level("kimi-k3", api, "medium")
    with pytest.raises(AgentError, match="reasoningLevel"):
        zcode_runner._check_level("kimi-k3", {**api, "baseUrl": "https://example.com"}, "high")


def test_zcode_effort_is_checked_for_new_and_resumed_sessions(tmp_path):
    home = tmp_path / "profile" / ".zcode"
    home.mkdir(parents=True)
    config = home / "v2" / "provider_config.json"
    config.parent.mkdir()
    config.write_text(json.dumps({"config": {
        "defaultModelSelection": {"providerId": "custom", "modelId": "one",
                                  "options": {"reasoningLevel": "medium"}},
        "providerConfigRules": {"providerRules": [{"providerId": "custom", "config": {
            "personalModelIds": ["one"]}}]},
    }}), encoding="utf-8")
    cwd = tmp_path / "project"
    cwd.mkdir()
    base = {"agent": "zcode", "cwd": str(cwd), "profile": {"home": str(home)},
            "model": "custom/one"}
    zcode_runner.validate({**base, "effort": "medium"}, home)
    with pytest.raises(AgentError, match="reasoningLevel"):
        zcode_runner.validate({**base, "effort": "high"}, home)

    init_zcode_home(home)
    session, _ = ZCodeHistory.import_rows(
        home, cwd,
        [{"kind": "message", "role": "user", "text": "Prior question"},
         {"kind": "message", "role": "assistant", "text": "Prior answer"}],
        "profile-effort-resume", "Profile effort resume", model="custom/one")
    database = sqlite3.connect(home / "cli" / "db" / "db.sqlite")
    try:
        database.execute(
            "UPDATE session_entry SET data=? WHERE session_id=? AND type='runtime/model_selection'",
            (json.dumps({"modelSelection": {"providerId": "custom", "modelId": "one",
                                             "options": {"reasoningLevel": "medium"}}}), session),
        )
        database.commit()
    finally:
        database.close()
    zcode_runner.validate({**base, "effort": "medium", "resume_session": session}, home)
    with pytest.raises(AgentError, match="reasoningLevel"):
        zcode_runner.validate({**base, "effort": "high", "resume_session": session}, home)

"""Isolated loopback gateway configuration for native continuation checks."""

from __future__ import annotations

import json
import os
import secrets
import threading
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from test_zcode_replay import Gateway


@contextmanager
def gateway(root: Path, home: Path, target: str):
    """Prepare an isolated profile and yield ``(server, model, config)``.

    ``server.expected`` is a list of ``(role, text)`` pairs; requests must
    include those rows in order. Inspect ``called``, ``failed``, ``rejected``
    and ``reply`` after the caller performs its real continuation.
    """
    root, home = Path(root), Path(home)
    target = target.lower()
    if target not in {"dsh", "dsh-desktop", "workbuddy", "zcode", "grok"}:
        raise ValueError(f"unsupported gateway target: {target}")
    if home.exists():
        raise FileExistsError(home)
    if not (root / "project").is_dir() and not (root.parent / "project").is_dir():
        raise FileNotFoundError(root / "project")
    profile = root / "profile"
    for path in (profile / "AppData/Local", profile / "AppData/Roaming", root / "temp", home):
        path.mkdir(parents=True, exist_ok=True)
    upstream_model = "kimi-k3"
    model = {"dsh": '["mindcore-fixture","kimi-k3"]',
             "dsh-desktop": '["mindcore-fixture","kimi-k3"]',
             "workbuddy": upstream_model, "zcode": "mindcore/" + upstream_model, "grok": "mcgateway"}[target]
    token = secrets.token_urlsafe(32)
    keep = {"SYSTEMROOT", "WINDIR", "PATH", "COMSPEC", "OS", "PROCESSOR_ARCHITECTURE",
            "NUMBER_OF_PROCESSORS", "PROGRAMFILES", "PROGRAMFILES(X86)", "COMMONPROGRAMFILES",
            "PUBLIC", "PROGRAMDATA", "PATHEXT", "SYSTEMDRIVE", "USERNAME"}
    env = {key: value for key, value in os.environ.items() if key.upper() in keep}
    env.update(HOME=str(profile), USERPROFILE=str(profile),
               LOCALAPPDATA=str(profile / "AppData/Local"), APPDATA=str(profile / "AppData/Roaming"),
               TEMP=str(root / "temp"), TMP=str(root / "temp"),
               NO_PROXY="localhost,127.0.0.1", HTTP_PROXY="http://127.0.0.1:1",
               HTTPS_PROXY="http://127.0.0.1:1")
    config = None
    server = ThreadingHTTPServer(("127.0.0.1", 0), Gateway)
    server.daemon_threads = True
    server.local_token = token
    server.model = upstream_model
    server.expected = []
    server.reply = None
    server.session = "mindcore-" + secrets.token_hex(12)
    server.called = server.failed = server.rejected = False
    server.lock = threading.Lock()
    base = f"http://127.0.0.1:{server.server_port}/v1"
    if target == "grok":
        (home / "config.toml").write_text(
            '[models]\ndefault = "mcgateway"\n[model.mcgateway]\nname = "MC Test"\n'
            f'model = "{upstream_model}"\nbase_url = "{base}"\n'
            f'api_key = "{token}"\napi_backend = "chat_completions"\ncontext_window = 32768\n',
            encoding="utf-8")
    elif target == "workbuddy":
        env["MINDSKIFF_WORKBUDDY_API_KEY"] = token
        definition = {"id": upstream_model, "name": "MindCore Test", "vendor": "openai", "provider": "openai",
                      "apiKey": "${MINDSKIFF_WORKBUDDY_API_KEY}", "supportsToolCall": False,
                      "url": base + "/chat/completions", "maxInputTokens": 32768, "maxOutputTokens": 1024}
        (home / "models.json").write_text(json.dumps(
            {"models": [definition], "availableModels": [upstream_model]}), encoding="utf-8")
    elif target == "zcode":
        provider = home / "v2/provider_config.json"
        provider.parent.mkdir(parents=True, exist_ok=True)
        provider.write_text(json.dumps({"schemaVersion": 1, "config": {
            "providerConfigRules": {"providerRules": [{"providerId": "mindcore", "providerName": "MindCore",
                "config": {"group": "standard-personal", "access": {"type": "api-key", "apiKey": token},
                           "api": {"type": "openai-chat-completions", "baseUrl": base},
                           "personalModelIds": [upstream_model]}}]},
            "modelConfigRules": {"providerModelRules": [], "manualProviderModelRules": []},
            "defaultModelSelection": {"providerId": "mindcore", "modelId": upstream_model}}}), encoding="utf-8")
    else:
        env.update(DSH_HOME=str(home), DSH_TELEMETRY_DISABLED="1", MINDSKIFF_DSH_TEST_KEY=token)
        (home / "cordis.patch.yml").write_text(
            "- id: llm-pi-ai\n  config:\n    providers:\n      mindcore-fixture:\n"
            "        apiKeyEnv: MINDSKIFF_DSH_TEST_KEY\n        api: openai-completions\n"
            f"        baseURL: {base}\n        models:\n          - id: {upstream_model}\n"
            "            name: MindCore Test\n            contextWindow: 32768\n"
            "- id: agent-default-model\n  config:\n    provider: mindcore-fixture\n"
            f"    model: {upstream_model}\n- id: session-title-llm\n  disabled: true\n", encoding="utf-8")
    if target in {"dsh", "dsh-desktop", "grok"}:
        config = root / "gateway-settings.json"
        config.write_text(json.dumps({"agents": {target: {"env": env, "omit_env": ["ALL_PROXY", "XAI_API_KEY"]}}}),
                          encoding="utf-8")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with patch.dict(os.environ, {k: v for k, v in env.items() if k == "MINDSKIFF_WORKBUDDY_API_KEY"}):
            yield server, model, config
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

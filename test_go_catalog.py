import json
import os
import unittest
from unittest.mock import patch

import go_provider
from aider_runner import AiderRunError, _model_settings


class _Response:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return json.dumps(self.body).encode()


CATALOG = {"data": [
    {"id": "kimi-k3", "name": "Kimi K3", "api": {"chat-completions": {}},
     "capabilities": {"reasoning": {"supported": True, "effort": ["max"]}}},
    {"id": "codex-x", "name": "Codex X", "api": {"responses": {}},
     "capabilities": {"reasoning": {"supported": True, "effort": ["low", "high"]}}},
]}


class GoCatalogTests(unittest.TestCase):
    @patch.dict(os.environ, {"OPENCODE_GO_API_KEY": "unit-test-secret"})
    @patch("go_provider.urllib.request.build_opener")
    def test_agent_protocol_filter_and_request(self, build):
        build.return_value.open.return_value = _Response(CATALOG)
        found = go_provider.models({"agent": "aider", "cwd": "/project"})
        self.assertEqual(found["model"]["options"], [{"value": "opencode-go/kimi-k3", "name": "Kimi K3"}])
        request = build.return_value.open.call_args.args[0]
        self.assertEqual(request.full_url, go_provider.BASE_URL + "/models")
        self.assertEqual(request.get_header("Authorization"), "Bearer unit-test-secret")
        self.assertEqual(request.get_header("X-opencode-session"), "mindskiff-model-catalog")

    @patch.dict(os.environ, {"OPENCODE_GO_API_KEY": "unit-test-secret"})
    @patch("go_provider.urllib.request.build_opener")
    def test_requested_model_and_effort_are_catalog_only(self, build):
        build.return_value.open.return_value = _Response(CATALOG)
        result = go_provider.models({"agent": "codex", "cwd": "/project",
                                     "model": "opencode-go/codex-x", "effort": "high"})
        self.assertEqual(result["model"]["currentValue"], "opencode-go/codex-x")
        self.assertEqual(result["thought_level"]["currentValue"], "high")
        self.assertIsNone(result["model_id"])
        self.assertIsNone(result["effort"])

    @patch.dict(os.environ, {"OPENCODE_GO_API_KEY": "unit-test-secret"})
    @patch("go_provider.urllib.request.build_opener")
    def test_unknown_model_effort_and_empty_catalog_fail(self, build):
        build.return_value.open.return_value = _Response(CATALOG)
        with self.assertRaisesRegex(ValueError, "not available"):
            go_provider.models({"agent": "aider", "cwd": "/p", "model": "opencode-go/codex-x"})
        with self.assertRaisesRegex(ValueError, "effort"):
            go_provider.models({"agent": "aider", "cwd": "/p", "model": "opencode-go/kimi-k3", "effort": "high"})
        build.return_value.open.return_value = _Response({"data": []})
        with self.assertRaisesRegex(RuntimeError, "empty"):
            go_provider.models({"agent": "aider", "cwd": "/p"})

    def test_aider_effort_is_quoted_and_validated(self):
        settings = _model_settings("kimi-k3", "session-id", "high")
        self.assertIn('    extra_body:\n      reasoning_effort: "high"', settings)
        with self.assertRaises(AiderRunError):
            _model_settings("kimi-k3", "session-id", 'high\n  unsafe: "yes')


if __name__ == "__main__":
    unittest.main()

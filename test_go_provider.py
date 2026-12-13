import json
import os
import unittest
from unittest.mock import patch

import go_provider


class _Response:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return json.dumps(self.body).encode()


class GoProviderTests(unittest.TestCase):
    @patch.dict(os.environ, {"OPENCODE_GO_API_KEY": "unit-test-secret"})
    @patch("go_provider.urllib.request.build_opener")
    def test_rate_limit_exposes_only_retry_seconds(self, build):
        for header, expected in [('9806', 9806), ('sensitive', None), (None, None)]:
            build.return_value.open.side_effect = go_provider.urllib.error.HTTPError(
                'https://example.invalid', 429, 'private error', {'Retry-After': header}, None)
            with self.assertRaises(go_provider.RateLimited) as caught:
                go_provider.complete("sample", model="fixture", session_id="test", max_tokens=32)
            self.assertEqual(caught.exception.retry_after, expected)
            self.assertEqual(str(caught.exception), "OpenCode Go returned HTTP 429")

    @patch.dict(os.environ, {"OPENCODE_GO_API_KEY": "unit-test-secret"})
    @patch("go_provider.urllib.request.build_opener")
    def test_request_and_result_shape(self, build_opener):
        opener = build_opener.return_value
        opener.open.return_value = _Response({
            "model": "go/test-model",
            "choices": [{"message": {"content": "marker-42"}}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7},
        })
        result = go_provider.complete("return marker-42", model="go/test-model",
                                      session_id="mindcore:test", max_tokens=32)
        request = opener.open.call_args.args[0]
        payload = json.loads(request.data)
        self.assertEqual(result, {
            "text": "marker-42", "model": "go/test-model",
            "usage": {"input_tokens": 3, "output_tokens": 4, "total_tokens": 7},
        })
        self.assertEqual(request.full_url, go_provider.BASE_URL + "/chat/completions")
        self.assertEqual(request.get_header("Authorization"), "Bearer unit-test-secret")
        self.assertEqual(request.get_header("X-opencode-session"), "mindcore:test")
        self.assertEqual(payload["messages"][0]["content"], "return marker-42")

    def test_invalid_session_rejected_before_network(self):
        with self.assertRaisesRegex(ValueError, "session_id"):
            go_provider.complete("x", model="m", session_id="bad\r\nheader", max_tokens=1)


if __name__ == "__main__":
    unittest.main()

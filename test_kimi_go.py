import unittest
from unittest.mock import patch

from kimi_go import KIMI_ENV_MODEL_ID, inject


class KimiGoInjectionTests(unittest.TestCase):
    def setUp(self):
        self.profile = {"transport": "acp", "command": "kimi", "args": ["acp"],
                        "env": {"KIMI_CODE_HOME": "synthetic-home"},
                        "inherit_env": ["KIMI_CODE_HOME"]}
        self.job = {"resume_session": "ses_synthetic_123", "model": "native-model",
                    "profile": self.profile}

    @patch("kimi_go.api_key", return_value="synthetic-secret")
    def test_process_only_go_injection_keeps_session_id(self, _key):
        with inject(self.profile, self.job, model="opencode-go/kimi-k3") as (profile, job):
            self.assertEqual(job["resume_session"], "ses_synthetic_123")
            self.assertEqual(job["model"], KIMI_ENV_MODEL_ID)
            self.assertEqual(profile["env"]["KIMI_MODEL_NAME"], "kimi-k3")
            self.assertEqual(profile["env"]["KIMI_MODEL_API_KEY"], "synthetic-secret")
            self.assertEqual(profile["env"]["KIMI_MODEL_BASE_URL"],
                             "https://opencode.ai/inference/go/v1")
            self.assertEqual(profile["env"]["KIMI_CODE_CUSTOM_HEADERS"],
                             "x-opencode-session: ses_synthetic_123")
            self.assertIn("KIMI_MODEL_API_KEY", profile["inherit_env"])
            self.assertNotIn("synthetic-secret", repr(job.get("args", [])))
            self.assertNotIn("synthetic-secret", job.get("prompt", ""))
        self.assertNotIn("KIMI_MODEL_API_KEY", profile["env"])
        self.assertEqual(self.profile["env"], {"KIMI_CODE_HOME": "synthetic-home"})

    @patch("kimi_go.api_key", return_value="synthetic-secret")
    def test_rejects_non_kimi_profile_and_bad_model(self, _key):
        with self.assertRaises(ValueError):
            with inject({**self.profile, "command": "other"}, self.job,
                        model="opencode-go/kimi-k3"):
                pass
        with self.assertRaises(ValueError):
            with inject(self.profile, self.job, model="opencode-go/"):
                pass


if __name__ == "__main__":
    unittest.main()

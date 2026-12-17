import re
import unittest
from unittest.mock import patch

from go_material import TARGETS, build_prompt, check_response, run_material_checks


class GoMaterialTests(unittest.TestCase):
    def test_manual_context_replays_the_attachment_and_only_gemini_returns(self):
        def local_answer(prompt, **kwargs):
            self.assertTrue(prompt.startswith("MindSkiff / "))
            token = re.search(r"DOCKET-[A-F0-9]+", prompt).group()
            code = re.search(r"MC-[A-F0-9]{24}", prompt).group()
            challenge = re.search(r"本轮校验串 ([A-F0-9]{16})", prompt)
            if challenge:
                self.assertIn("助手：" + code, prompt)
                return {"text": token + " " + challenge[1]}
            return {"text": code}

        with patch("go_material.go_provider.complete", side_effect=local_answer) as model:
            results = run_material_checks(("gemini-app", "grok-bot", "trae-solo"))
        self.assertEqual(model.call_count, 6)
        self.assertTrue(results[0]["simulated_reexport"] and results[0]["idempotent_return"])
        self.assertEqual([r["delta_rows"] for r in results], [2, 0, 0])
        self.assertFalse(any(r["native_answer_rows"] for r in results))

    def test_grok_and_chat_file_return_use_only_the_synthetic_pair(self):
        def local_answer(prompt, **kwargs):
            self.assertNotIn("PRIVATE", prompt)
            self.assertNotIn("UNRELATED", prompt)
            token = re.search(r"DOCKET-[A-F0-9]+", prompt).group()
            challenge = prompt.split("One-time challenge: ")[-1]
            return {"text": f"{token} {challenge}"}

        with patch("go_material.go_provider.complete", side_effect=local_answer) as model:
            results = run_material_checks(("grok-ide", "grok-agents", "trae-ide"))
        self.assertEqual(model.call_count, 3)
        self.assertEqual([r["delta_rows"] for r in results], [2, 2, 2])
        self.assertTrue(results[-1]["simulated_reexport"])
        self.assertEqual(results[-1]["native_answer_rows"], 0)
        self.assertTrue(all(r["exact_source_backup"] and r["idempotent_return"] for r in results))

    def test_prompt_uses_only_portable_material_and_synthetic_challenge(self):
        rows = [{"id": "ignored-id", "kind": "message", "role": "user",
                 "text": "Synthetic docket token: DOCKET-ABC123."}]
        prompt = build_prompt(rows, "0123456789ABCDEF")
        self.assertIn("DOCKET-ABC123", prompt)
        self.assertIn("0123456789ABCDEF", prompt)
        self.assertNotIn("ignored-id", prompt)

    def test_response_requires_both_material_and_random_challenge(self):
        self.assertTrue(check_response("DOCKET-ABC123 / 0123456789ABCDEF",
                                       "DOCKET-ABC123", "0123456789ABCDEF"))
        self.assertFalse(check_response("DOCKET-ABC123", "DOCKET-ABC123", "0123456789ABCDEF"))

    def test_invalid_targets_are_rejected_before_any_live_call(self):
        with self.assertRaises(ValueError):
            run_material_checks(("codex",))
        self.assertEqual(TARGETS, ("claude-code", "claude-desktop", "agy-desktop"))


if __name__ == "__main__":
    unittest.main()

import re
import unittest
from unittest.mock import patch

from go_material import TARGETS, build_prompt, check_response, run_material_checks


class GoMaterialTests(unittest.TestCase):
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

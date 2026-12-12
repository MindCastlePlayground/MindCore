import unittest

from go_material import TARGETS, build_prompt, check_response, run_material_checks


class GoMaterialTests(unittest.TestCase):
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

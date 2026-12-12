"""Synthetic isolated tests for TRAE's installed Chat JSON export shape."""

import hashlib
import json
import unittest

from trae_history import TraeHistory


def build_trae_export(*, question="Synthetic user prompt") -> bytes:
    """Build an isolated synthetic export matching the installed native shape."""
    payload = {
        "responderUsername": "Synthetic assistant",
        "responderAvatarIconUri": None,
        "initialLocation": "chat",
        "requests": [
            {
                "requestId": "synthetic-request-1",
                "message": {"text": question, "parts": []},
                "response": ["Synthetic assistant answer"],
                "timestamp": 1785580800000,
                "variableData": None,
            },
            {
                "requestId": "synthetic-request-2",
                "message": {"text": "Second synthetic prompt", "parts": [{"kind": "file"}]},
                "response": ["Second synthetic answer", {"kind": "treeData", "label": "synthetic"}],
                "timestamp": 1785580860000,
                "variableData": None,
            },
        ],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")


class TraeHistoryTests(unittest.TestCase):
    def test_synthetic_export_has_ordered_user_assistant_rows_and_explicit_hash_handle(self):
        raw = build_trae_export()
        identity, rows, opaque, invalid = TraeHistory.parse(raw)
        expected = "trae-export:sha256:" + hashlib.sha256(raw).hexdigest()
        self.assertEqual(identity, expected)
        self.assertNotIn("sessionId", json.loads(raw))
        self.assertEqual([(row["role"], row["text"]) for row in rows], [
            ("user", "Synthetic user prompt"),
            ("assistant", "Synthetic assistant answer"),
            ("user", "Second synthetic prompt"),
            ("assistant", "Second synthetic answer"),
        ])
        self.assertEqual(opaque, 2)
        self.assertEqual(invalid, [])
        self.assertEqual(TraeHistory.parse(raw, identity), (identity, rows, opaque, invalid))

    def test_identity_depends_on_exact_export_bytes_and_rejects_wrong_hint(self):
        raw = build_trae_export()
        changed = raw + b"\n"
        first = TraeHistory.parse(raw)[0]
        second = TraeHistory.parse(changed)[0]
        self.assertNotEqual(first, second)
        with self.assertRaisesRegex(ValueError, "does not match"):
            TraeHistory.parse(raw, second)

    def test_rejects_unverified_or_empty_shapes(self):
        with self.assertRaisesRegex(ValueError, "unsupported TRAE chat export shape"):
            TraeHistory.parse(b'{"messages":[]}')
        empty = json.dumps({"responderUsername": "Fixture", "requests": []}).encode()
        with self.assertRaisesRegex(ValueError, "no portable messages"):
            TraeHistory.parse(empty)


if __name__ == "__main__":
    unittest.main()

"""Synthetic isolated tests for TRAE's installed Chat JSON export shape."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from trae_history import TraeHistory
from session_flow import SessionFlow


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


def markdown(value, **fields):
    return {
        "value": value,
        "isTrusted": False,
        "supportThemeIcons": False,
        "supportHtml": False,
        "supportAlertSyntax": False,
        **fields,
    }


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

    def test_projects_native_markdown_objects_and_multiple_parts(self):
        payload = json.loads(build_trae_export())
        payload["requests"] = [{
            "requestId": "native-1",
            "message": {"text": "Question", "parts": []},
            "response": [markdown("**First**"), markdown("\nSecond")],
        }]
        _, rows, opaque, invalid = TraeHistory.parse(json.dumps(payload).encode())
        self.assertEqual([(r["role"], r["text"]) for r in rows], [
            ("user", "Question"), ("assistant", "**First**\nSecond"),
        ])
        self.assertEqual((opaque, invalid), (0, []))

    def test_structured_or_private_response_objects_are_opaque(self):
        payload = json.loads(build_trae_export())
        payload["requests"] = [{
            "requestId": "native-1", "message": "Question",
            "response": [
                {"kind": "treeData", "treeData": {"label": "not answer text"}},
                markdown("private", internalToolCall={"command": "hidden"}),
                markdown("trusted", isTrusted=True),
                markdown("html", supportHtml=True),
            ],
        }]
        _, rows, opaque, invalid = TraeHistory.parse(json.dumps(payload).encode())
        self.assertEqual([(r["role"], r["text"]) for r in rows], [
            ("user", "Question"), ("assistant", "trustedhtml"),
        ])
        self.assertEqual((opaque, invalid), (2, []))

    def test_legacy_true_preserves_string_only_projection(self):
        payload = json.loads(build_trae_export())
        payload["requests"] = [{
            "requestId": "native-1", "message": "Question",
            "response": [markdown("native markdown"), {"kind": "treeData"}],
        }]
        raw = json.dumps(payload).encode()
        _, strict_rows, strict_opaque, _ = TraeHistory.parse(raw)
        _, legacy_rows, legacy_opaque, _ = TraeHistory.parse(raw, legacy=True)
        self.assertEqual([r["text"] for r in strict_rows], ["Question", "native markdown"])
        self.assertEqual([r["text"] for r in legacy_rows], ["Question"])
        self.assertEqual((strict_opaque, legacy_opaque), (1, 2))

    def test_encode_produces_importable_chat_json_and_stable_bound_request_ids(self):
        identity = "manual:run.name"
        rows = [
            {"kind": "message", "role": "user", "text": "问题一"},
            {"kind": "message", "role": "assistant", "text": "**答复一**"},
            {"kind": "message", "role": "user", "text": "问题二"},
            {"kind": "message", "role": "assistant", "text": "答复二"},
        ]
        raw = TraeHistory.encode(rows, identity)
        payload = json.loads(raw.decode("utf-8"))
        self.assertNotIn("sessionId", payload)
        self.assertEqual([r["message"] for r in payload["requests"]], ["问题一", "问题二"])
        self.assertEqual([r["response"][0]["value"] for r in payload["requests"]], ["**答复一**", "答复二"])
        self.assertTrue(all(r["response"][0]["isTrusted"] is False for r in payload["requests"]))
        ids = TraeHistory.request_ids(raw)
        self.assertEqual(ids, [r["requestId"] for r in payload["requests"]])
        self.assertEqual(ids, TraeHistory.request_ids(TraeHistory.encode(rows, identity)))
        other = TraeHistory.encode(rows, identity[:-1] + ("0" if identity[-1] != "0" else "1"))
        self.assertNotEqual(ids, TraeHistory.request_ids(other))

    def test_encode_rejects_incomplete_compressed_nontext_and_misordered_rows(self):
        identity = "manual:run.name"
        with self.assertRaisesRegex(ValueError, "complete"):
            TraeHistory.encode([{"role": "user", "text": "only question"}], identity)
        for rows in (
            [{"role": "user", "text": "q"}, {"kind": "summary", "role": "assistant", "text": "s"}],
            [{"role": "user", "text": "q"}, {"role": "assistant", "text": "a"}, {"role": "user", "text": "trailing"}, {"role": "assistant", "text": ""}],
            [{"role": "assistant", "text": "a"}, {"role": "user", "text": "q"}],
        ):
            with self.assertRaises(ValueError):
                TraeHistory.encode(rows, identity)

    def test_encode_preserves_leading_summary_as_a_separate_turn(self):
        rows = [
            {"kind": "compact", "role": None, "text": "Keep project K-22 and the open issue."},
            {"kind": "message", "role": "user", "text": "Continue with the fix."},
            {"kind": "message", "role": "assistant", "text": "I will address it."},
        ]
        payload = json.loads(TraeHistory.encode(rows, "compact:run"))
        self.assertEqual(len(payload["requests"]), 2)
        self.assertEqual(payload["requests"][0]["message"], TraeHistory.summary_prompt(
            "Keep project K-22 and the open issue."))
        self.assertEqual(payload["requests"][0]["response"][0]["value"],
                         "Keep project K-22 and the open issue.")
        self.assertEqual(payload["requests"][1]["message"], "Continue with the fix.")
        self.assertEqual(payload["requests"][1]["response"][0]["value"], "I will address it.")
        _, parsed, _, _ = TraeHistory.parse(TraeHistory.encode(rows, "compact:run"))
        self.assertEqual([(row["kind"], row["role"], row["text"]) for row in parsed], [
            ("compact", None, "Keep project K-22 and the open issue."),
            ("message", "user", "Continue with the fix."),
            ("message", "assistant", "I will address it."),
        ])

    def test_encode_and_parse_round_trip_compact_only_as_valid_chat_turn(self):
        rows = [{"kind": "compact", "role": None, "text": "Only the summary remains."}]
        raw = TraeHistory.encode(rows, "compact:only")
        payload = json.loads(raw)
        self.assertEqual(len(payload["requests"]), 1)
        self.assertEqual(len(payload["requests"][0]["response"]), 1)
        _, parsed, _, invalid = TraeHistory.parse(raw)
        self.assertEqual(invalid, [])
        self.assertEqual([(row["kind"], row["role"], row["text"]) for row in parsed], [
            ("compact", None, "Only the summary remains."),
        ])

    def test_version_two_snapshot_and_unmatched_summary_text_stay_as_question_pairs(self):
        raw = TraeHistory.encode([{"kind": "compact", "role": None, "text": "checkpoint"}], "old-pair")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "snapshot" / "session.json"
            saved = SessionFlow.capture_raw(raw, "trae-ide", path.parent)
            saved["trae_projection"] = 2
            saved["records"] = TraeHistory.parse(raw, summaries=False)[1]
            path.write_text(json.dumps(saved), encoding="utf-8")
            self.assertEqual([r["role"] for r in SessionFlow.verify(path)["records"]], ["user", "assistant"])
            self.assertEqual(SessionFlow.verify(path, current=True)["records"][0]["kind"], "compact")
        changed = json.loads(raw)
        changed["requests"][0]["response"][0]["value"] = "another answer"
        rows = TraeHistory.parse(json.dumps(changed).encode())[1]
        self.assertEqual([r["role"] for r in rows], ["user", "assistant"])

    def test_request_ids_reject_missing_or_repeated_ids(self):
        payload = json.loads(build_trae_export())
        payload["requests"][1]["requestId"] = payload["requests"][0]["requestId"]
        with self.assertRaisesRegex(ValueError, "duplicate"):
            TraeHistory.request_ids(json.dumps(payload).encode())
        del payload["requests"][1]["requestId"]
        with self.assertRaisesRegex(ValueError, "no valid requestId"):
            TraeHistory.request_ids(json.dumps(payload).encode())

    def test_unversioned_legacy_snapshot_verifies_as_saved_and_can_show_current_projection(self):
        payload = json.loads(build_trae_export())
        payload["requests"] = [{
            "requestId": "native-legacy",
            "message": {"text": "Question", "parts": []},
            "response": [markdown("Native Markdown answer")],
        }]
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        with tempfile.TemporaryDirectory() as directory:
            snapshot_path = Path(directory) / "snapshot" / "session.json"
            manifest = SessionFlow.capture_raw(raw, "trae-ide", snapshot_path.parent)
            legacy_id, legacy_records, legacy_opaque, legacy_invalid = SessionFlow.parse(
                "trae-export", raw, legacy=True,
            )
            self.assertEqual(legacy_id, manifest["native_session_id"])
            self.assertEqual(legacy_invalid, manifest["invalid_lines"])
            manifest["records"] = legacy_records
            manifest["opaque_record_count"] = legacy_opaque
            del manifest["trae_projection"]
            snapshot_path.write_text(json.dumps(manifest), encoding="utf-8")

            saved = SessionFlow.verify(snapshot_path)
            current = SessionFlow.verify(snapshot_path, current=True)
            self.assertEqual(saved["records"], legacy_records)
            self.assertEqual(saved["opaque_record_count"], legacy_opaque)
            self.assertEqual([(r["role"], r["text"]) for r in current["records"]], [
                ("user", "Question"), ("assistant", "Native Markdown answer"),
            ])
            self.assertEqual(SessionFlow.transfer(snapshot_path)["records"], current["records"])
            self.assertEqual(snapshot_path.with_name(manifest["raw_file"]).read_bytes(), raw)

    def test_trae_snapshot_rejects_unknown_projection_and_tampered_records(self):
        payload = json.loads(build_trae_export())
        payload["requests"] = [{
            "requestId": "native-current", "message": "Question",
            "response": [markdown("Answer")],
        }]
        raw = json.dumps(payload).encode("utf-8")
        with tempfile.TemporaryDirectory() as directory:
            snapshot_path = Path(directory) / "snapshot" / "session.json"
            manifest = SessionFlow.capture_raw(raw, "trae-ide", snapshot_path.parent)
            manifest["trae_projection"] = SessionFlow.TRAE_PROJECTION + 1
            snapshot_path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "投影版本"):
                SessionFlow.verify(snapshot_path)

            manifest["trae_projection"] = SessionFlow.TRAE_PROJECTION
            manifest["records"][0]["text"] = "tampered snapshot content"
            snapshot_path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "公开投影"):
                SessionFlow.verify(snapshot_path)
            self.assertEqual(snapshot_path.with_name(manifest["raw_file"]).read_bytes(), raw)


if __name__ == "__main__":
    unittest.main()

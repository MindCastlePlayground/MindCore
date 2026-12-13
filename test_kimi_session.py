import json
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timezone

from kimi_session import KimiSession
from session_flow import SessionFlow


class KimiCompactionImportTests(unittest.TestCase):
    def test_model_env_returns_default_and_only_environment_variable_names(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            (home / "config.toml").write_text(
                'default_model = "default-alias"\n'
                '[models.default-alias]\nprovider = "default-provider"\n'
                '[models.selected-alias]\nprovider = "selected-provider"\n'
                '[models.unsafe-alias]\nprovider = "unsafe-provider"\n'
                '[providers.default-provider]\napi_key_env = "DEFAULT_TOKEN"\n'
                '[providers.selected-provider]\napi_key_env = "selected_secret"\n'
                '[providers.unsafe-provider]\napi_key_env = "TOKEN=value"\n',
                encoding="utf-8",
            )

            default, names = KimiSession.model_env(home, "selected-alias")

            self.assertEqual(default, "default-alias")
            self.assertEqual(names, ("DEFAULT_TOKEN", "SELECTED_SECRET"))

    def test_context_message_count_folds_loop_steps_tools_and_compaction(self):
        records = [
            {"type": "context.append_message", "message": {"role": "user"}},
            {"type": "context.append_message", "message": {"role": "assistant"}},
            {"type": "context.append_loop_event", "event": {"type": "step.begin", "uuid": "step-1"}},
            {"type": "context.append_loop_event", "event": {
                "type": "content.part", "stepUuid": "step-1", "part": {"type": "text", "text": "one"},
            }},
            {"type": "context.append_loop_event", "event": {
                "type": "content.part", "stepUuid": "step-1", "part": {"type": "text", "text": "two"},
            }},
            {"type": "context.append_loop_event", "event": {
                "type": "tool.call", "stepUuid": "step-1", "toolCallId": "call-1",
            }},
            # Messages written while a tool is pending are deferred until all
            # matching tool results have been recorded.
            {"type": "context.append_message", "message": {"role": "user"}},
            # Repeated calls with the same ID share one pending result slot.
            {"type": "context.append_loop_event", "event": {
                "type": "tool.call", "stepUuid": "step-1", "toolCallId": "call-1",
            }},
            {"type": "context.append_loop_event", "event": {
                "type": "tool.result", "toolCallId": "call-1", "result": {"output": "ok"},
            }},
            # An already settled or unrelated result adds no history item.
            {"type": "context.append_loop_event", "event": {
                "type": "tool.result", "toolCallId": "call-1", "result": {"output": "duplicate"},
            }},
            {"type": "context.append_loop_event", "event": {"type": "step.end", "uuid": "step-1"}},
            {"type": "context.append_loop_event", "event": {"type": "step.begin", "uuid": "step-2"}},
            {"type": "context.append_loop_event", "event": {
                "type": "tool.call", "stepUuid": "step-2", "toolCallId": "interrupted"}},
            {"type": "context.append_loop_event", "event": {"type": "step.end", "uuid": "step-2"}},
            # Starting another step closes the prior pending tool with one
            # synthetic error result, then adds the new assistant step.
            {"type": "context.append_loop_event", "event": {"type": "step.begin", "uuid": "step-3"}},
            {"type": "context.append_loop_event", "event": {"type": "step.end", "uuid": "step-3"}},
            {"type": "context.apply_compaction", "summary": "summary", "compactedCount": 8},
            {"type": "context.append_loop_event", "event": {"type": "step.begin", "uuid": "step-4"}},
            {"type": "context.append_loop_event", "event": {
                "type": "tool.call", "stepUuid": "step-4", "toolCallId": "unfinished-at-end"}},
            {"type": "context.append_loop_event", "event": {"type": "step.end", "uuid": "step-4"}},
        ]

        # Two legacy append_message entries + step-1, its tool result and the
        # deferred message = 5.  Step-2 adds one; its interrupted call closes
        # at step-3, which adds another result and assistant entry, reaching 8. Compaction
        # leaves its summary, and replay finish closes the final pending tool.
        self.assertEqual(KimiSession._context_message_count(records), 3)

    def test_context_message_count_supports_legacy_compaction_count_field(self):
        records = [
            {"type": "context.append_message", "message": {"role": "user"}},
            {"type": "context.append_message", "message": {"role": "assistant"}},
            {"type": "context.apply_compaction", "summary": "summary", "count": 1},
        ]

        self.assertEqual(KimiSession._context_message_count(records), 2)

    def test_import_writes_native_checkpoint_at_source_position(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            home = root / "kimi-home"
            project = root / "project"
            rows = []
            for index in range(7):
                rows.extend((
                    {"kind": "message", "role": "user", "text": f"question {index}"},
                    {"kind": "message", "role": "assistant", "text": f"answer {index}"},
                ))
            rows.extend((
                {"kind": "compact", "role": None, "text": "summary of the first seven turns"},
                {"kind": "message", "role": "user", "text": "continue"},
                {"kind": "message", "role": "assistant", "text": "continued"},
            ))

            session_id, wire_path = KimiSession.import_rows(
                home, project, rows, "codex:source-thread", "Compaction fixture"
            )

            records = [json.loads(line) for line in wire_path.read_text(encoding="utf-8").splitlines()]
            checkpoints = [r for r in records if r.get("type") == "context.apply_compaction"]
            self.assertEqual(len(checkpoints), 1)
            checkpoint = checkpoints[0]
            self.assertEqual(checkpoint["summary"], "summary of the first seven turns")
            self.assertEqual(checkpoint["compactedCount"], 14)
            self.assertEqual(checkpoint["agentId"], "main")

            checkpoint_index = records.index(checkpoint)
            before = records[:checkpoint_index]
            after = records[checkpoint_index + 1:]
            self.assertEqual(sum(r.get("type") == "context.append_message" for r in before), 14)
            self.assertEqual(sum(r.get("type") == "context.append_message" for r in after), 2)
            self.assertEqual(sum(r.get("type") == "turn.ended" for r in before), 7)
            self.assertEqual(sum(r.get("type") == "turn.prompt" for r in after), 1)
            self.assertFalse(any(
                "迁移前的上下文压缩点" in json.dumps(r, ensure_ascii=False)
                or "mindcoreCompact" in r
                for r in records
            ))

            restored = []
            for line, record in enumerate(records, 1):
                parsed = SessionFlow.kimi(record, line)
                if parsed is not None:
                    restored.append(parsed)
            self.assertEqual(len(restored), len(rows))
            self.assertEqual(restored[14]["kind"], "compact")
            self.assertEqual(restored[15]["text"], "continue")
            self.assertTrue(session_id.startswith("ses_"))

    def test_empty_summary_marks_boundary_without_dropping_history(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            rows = [
                {"kind": "message", "role": "user", "text": "before"},
                {"kind": "message", "role": "assistant", "text": "answer"},
                {"kind": "compact", "role": None, "text": ""},
                {"kind": "message", "role": "user", "text": "after"},
            ]
            _, wire_path = KimiSession.import_rows(
                root / "kimi-home", root / "project", rows,
                "codex:encrypted-compaction-fixture", "Empty summary fixture"
            )

            records = [json.loads(line) for line in wire_path.read_text(encoding="utf-8").splitlines()]
            checkpoint_index = next(i for i, r in enumerate(records)
                                    if r.get("type") == "context.apply_compaction")
            checkpoint = records[checkpoint_index]
            self.assertEqual(checkpoint["summary"], "")
            self.assertEqual(checkpoint["compactedCount"], 0)
            self.assertEqual(sum(r.get("type") == "context.append_message"
                                 for r in records[:checkpoint_index]), 2)

            restored = [SessionFlow.kimi(record, line) for line, record in enumerate(records, 1)]
            restored = [row for row in restored if row is not None]
            self.assertEqual([row["text"] for row in restored if row["kind"] == "message"],
                             ["before", "answer", "after"])

    def test_repeat_import_of_legacy_fake_bubble_gets_stable_repaired_id(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            home, project = root / "kimi-home", root / "project"
            identity = "codex:legacy-compaction-fixture"
            rows = [
                {"kind": "message", "role": "user", "text": "before"},
                {"kind": "message", "role": "assistant", "text": "answer"},
                {"kind": "compact", "role": None, "text": "summary"},
                {"kind": "message", "role": "user", "text": "after"},
                {"kind": "message", "role": "assistant", "text": "continued"},
            ]
            legacy_id, legacy_wire = KimiSession.import_rows(home, project, rows, identity, "Legacy fixture")
            legacy_messages = []
            for row in rows:
                if row["kind"] == "compact":
                    text = "[迁移前的上下文压缩点]\n" + row["text"]
                    legacy_messages.append({
                        "type": "context.append_message",
                        "message": {"role": "user", "content": [{"type": "text", "text": text}], "toolCalls": []},
                        "mindcoreCompact": row["text"],
                    })
                else:
                    legacy_messages.append({"type": "context.append_message", "message": {
                        "role": row["role"], "content": [{"type": "text", "text": row["text"]}], "toolCalls": [],
                    }})
            stamp = int(datetime.now(timezone.utc).timestamp() * 1000)
            legacy_records = [
                {"type": "metadata", "protocol_version": "1.0", "created_at": stamp},
                *KimiSession._turn_records(legacy_messages, stamp),
            ]
            legacy_wire.write_text(
                "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in legacy_records),
                encoding="utf-8",
            )
            original_legacy_bytes = legacy_wire.read_bytes()

            repaired_id, repaired_wire = KimiSession.import_rows(home, project, rows, identity, "Legacy fixture")
            repeated_id, repeated_wire = KimiSession.import_rows(home, project, rows, identity, "Legacy fixture")

            self.assertNotEqual(repaired_id, legacy_id)
            self.assertEqual(repeated_id, repaired_id)
            self.assertEqual(repeated_wire, repaired_wire)
            self.assertEqual(legacy_wire.read_bytes(), original_legacy_bytes)
            repaired_records = [json.loads(line) for line in repaired_wire.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(sum(r.get("type") == "context.apply_compaction" for r in repaired_records), 1)
            self.assertFalse(any("mindcoreCompact" in record for record in repaired_records))
            index_records = [json.loads(line) for line in (home / "session_index.jsonl").read_text().splitlines()]
            self.assertEqual(sum(r.get("sessionId") == legacy_id for r in index_records), 1)
            self.assertEqual(sum(r.get("sessionId") == repaired_id for r in index_records), 1)


if __name__ == "__main__":
    unittest.main()

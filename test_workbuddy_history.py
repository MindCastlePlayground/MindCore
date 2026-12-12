"""Synthetic-only tests for WorkBuddy 5.4.4 JSONL history."""

import json
import tempfile
import unittest
from pathlib import Path

from workbuddy_history import WorkBuddyHistory


SESSION = "12345678-1234-5678-1234-567812345678"


def build_workbuddy_fixture(home, project, question="Synthetic question"):
    """Write a two-message WorkBuddy fixture under the supplied home directory."""
    home, project = Path(home), Path(project)
    slug = project.name
    directory = home / "projects" / slug
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{SESSION}.jsonl"
    messages = [
        {
            "type": "message", "role": "user", "sessionId": SESSION,
            "id": "message-user", "parentId": None, "cwd": str(project),
            "timestamp": 1785580800000,
            "content": [{"type": "input_text", "text": question}], "providerData": {},
        },
        {
            "type": "message", "role": "assistant", "sessionId": SESSION,
            "id": "message-assistant", "parentId": "message-user", "cwd": str(project),
            "timestamp": 1785580801000,
            "content": [{"type": "output_text", "text": "Synthetic answer"}],
            "providerData": {}, "status": "completed",
        },
    ]
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in messages), encoding="utf-8")
    return SESSION, path


def record(role, identity, parent, content, *, session=SESSION, timestamp=1785580800000,
           provider_data=None, status=None, record_type="message"):
    item = {
        "type": record_type, "role": role, "sessionId": session,
        "id": identity, "parentId": parent, "cwd": "C:/synthetic/project",
        "timestamp": timestamp, "content": content,
        "providerData": provider_data or {},
    }
    if status is not None:
        item["status"] = status
    return item


def encode(*records):
    return "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in records).encode("utf-8")


class WorkBuddyHistoryTests(unittest.TestCase):
    def test_desktop_wrapper_internal_compaction_tools_and_snapshot_are_not_user_speech(self):
        def user(uid, previous, query, **flags):
            return record("user", uid, previous, [{"type": "input_text", "text": query}], provider_data=flags)

        wrapped = "synthetic system context example <user_query>\n<user_query>actual question</user_query>\n"
        raw = encode(
            user("u", None, wrapped),
            record("assistant", "c", "u", [], record_type="function_call"),
            record("assistant", "c", "c", [], record_type="function_call"),
            record("assistant", "tool", "c", [{"text": "private-tool"}], record_type="function_call_result"),
            user("i", "old-id", "private-compact-instructions", isCompactInternal=True),
            record("assistant", "r", "i", [{"type": "output_text", "text": "private summary"}]),
            user("reset", "old-id", "<previous_tool_call>private</previous_tool_call>", isCompacted=True),
            user("u2", "reset", "second<image_local_path>private</image_local_path>"),
        )
        _, rows, _, _ = WorkBuddyHistory.parse(raw)
        self.assertEqual([(row["role"], row["text"]) for row in rows],
                         [("user", "actual question"), (None, ""), ("user", "second")])
        for malformed in ("prefix\n<user_query>unfinished", wrapped + "<user_query>other</user_query>"):
            with self.assertRaises(ValueError):
                WorkBuddyHistory.parse(encode(user("u", None, malformed)))

    def test_write_boundaries_conflicts_and_compact_role(self):
        with self.assertRaises(ValueError):
            WorkBuddyHistory.writable_home(Path.home() / ".workbuddy")
        with self.assertRaises(ValueError):
            WorkBuddyHistory.writable_home(None)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            with self.assertRaises(ValueError):
                WorkBuddyHistory.source(root, "../" + SESSION)
            rows = [dict(kind="compact", role=None, text="public summary")]
            sid, path = WorkBuddyHistory.import_rows(root, project, rows, "origin", "title")
            raw = path.read_bytes()
            self.assertEqual(json.loads(raw)["role"], "assistant")
            self.assertEqual(WorkBuddyHistory.parse(raw, sid)[1][0]["kind"], "compact")
            with self.assertRaises(ValueError):
                WorkBuddyHistory.import_rows(root, project, [dict(rows[0], text="changed")], "origin", "title")
            path.write_bytes(raw + b" \n")
            with self.assertRaises(ValueError):
                WorkBuddyHistory.return_rows(path, raw, sid, rows, root)
            self.assertEqual(path.read_bytes(), raw + b" \n")

    def test_native_summary_requires_explicit_profile_and_model(self):
        from compaction import TextTurn
        from workbuddy_runner import _environment
        from unittest.mock import patch
        import os
        with self.assertRaises(ValueError):
            TextTurn.run("workbuddy", "sample", "sample", 2)
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / ".workbuddy"
            with self.assertRaises(ValueError):
                TextTurn.run("workbuddy", None, "sample", 2, home)
            with patch.dict(os.environ, OPENCODE_GO_API_KEY="synthetic"):
                self.assertNotIn("OPENCODE_GO_API_KEY", _environment(home))

    def test_synthetic_source_and_parse_preserve_project_and_order(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            home, project = root / ".workbuddy", root / "sample-project"
            project.mkdir()
            session, path = build_workbuddy_fixture(home, project)
            raw, found_project, title = WorkBuddyHistory.source(home, session)
            self.assertEqual(found_project, project)
            self.assertIsNone(title)
            self.assertEqual(raw, path.read_bytes())
            identity, rows, _, invalid = WorkBuddyHistory.parse(raw, session)
            self.assertEqual(identity, session)
            self.assertEqual([(row["role"], row["text"]) for row in rows], [
                ("user", "Synthetic question"), ("assistant", "Synthetic answer"),
            ])
            self.assertEqual(invalid, [])

    def test_rejects_duplicate_message_ids_and_wrong_session_or_parent_chain(self):
        user = record("user", "same", None, [{"type": "input_text", "text": "question"}])
        assistant = record("assistant", "same", "same", [{"type": "output_text", "text": "answer"}],
                           timestamp=1785580801000, status="completed")
        with self.assertRaises(ValueError):
            WorkBuddyHistory.parse(encode(user, assistant))

        with self.assertRaises(ValueError):
            WorkBuddyHistory.parse(encode(record("user", "u", None,
                [{"type": "input_text", "text": "question"}], session="different-session")))
        broken = record("user", "u", "missing-parent", [{"type": "input_text", "text": "question"}])
        with self.assertRaises(ValueError):
            WorkBuddyHistory.parse(encode(broken))

    def test_source_rejects_same_session_id_across_projects(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            home = root / ".workbuddy"
            _, first = build_workbuddy_fixture(home, root / "project-one")
            second = home / "projects" / "project-two" / first.name
            second.parent.mkdir(parents=True)
            second.write_bytes(first.read_bytes())
            with self.assertRaises(ValueError):
                WorkBuddyHistory.source(home, SESSION)

    def test_skips_image_blob_ref_and_archives_reasoning_and_function_events(self):
        raw = encode(
            record("user", "u", None, [
                {"type": "input_text", "text": "question"},
                {"type": "image_blob_ref", "blobId": "synthetic-image"},
            ]),
            record("assistant", "r", "u", [{"type": "reasoning", "text": "private synthetic thought"}],
                   timestamp=1785580800100),
            record("assistant", "call", "r", [{"type": "function_call", "name": "synthetic_tool"}],
                   timestamp=1785580800200),
            record("assistant", "result", "call", [{"type": "function_call_result", "text": "tool result"}],
                   timestamp=1785580800300),
            record("assistant", "a", "result", [{"type": "output_text", "text": "answer"}],
                   timestamp=1785580800400, status="completed"),
        )
        _, rows, _, _ = WorkBuddyHistory.parse(raw)
        visible = [(row["role"], row["text"]) for row in rows if row["kind"] == "message"]
        self.assertEqual(visible, [("user", "question"), ("assistant", "answer")])
        self.assertNotIn("synthetic-image", repr(rows))
        self.assertNotIn("private synthetic thought", repr(rows))

    def test_skips_file_snapshot_without_session_id_without_breaking_parent(self):
        raw = encode(
            record("user", "u", None, [{"type": "input_text", "text": "question"}]),
            record("user", "snapshot", "u", [], session=None, record_type="file-history-snapshot",
                   timestamp=1785580800100),
            record("assistant", "a", "u", [{"type": "output_text", "text": "answer"}],
                   timestamp=1785580800200, status="completed"),
        )
        _, rows, _, _ = WorkBuddyHistory.parse(raw)
        self.assertEqual([(row["role"], row["text"]) for row in rows], [
            ("user", "question"), ("assistant", "answer"),
        ])

    def test_compaction_and_incomplete_response_projection(self):
        raw = encode(
            record("user", "u", None, [{"type": "input_text", "text": "question"}]),
            record("user", "compact", "unrelated-prior-id", [],
                   provider_data={"isCompacted": True}, timestamp=1785580800100),
            record("assistant", "a", "compact", [{"type": "output_text", "text": "answer"}],
                   timestamp=1785580800200, status="completed"),
            record("assistant", "internal-compact", "a", [],
                   provider_data={"isCompactInternal": True}, timestamp=1785580800300),
            record("assistant", "partial", "internal-compact",
                   [{"type": "output_text", "text": "partial"}], timestamp=1785580800400,
                   status="incomplete"),
        )
        _, rows, _, _ = WorkBuddyHistory.parse(raw)
        self.assertTrue(any(row.get("kind") == "compact" and row.get("role") is None for row in rows))
        self.assertIn(("assistant", "answer"), [(row.get("role"), row.get("text")) for row in rows])

    def test_rejects_unknown_content_and_nonempty_malformed_line(self):
        unknown = record("user", "u", None, [{"type": "unknown-synthetic-content"}])
        with self.assertRaises(ValueError):
            WorkBuddyHistory.parse(encode(unknown))
        malformed = encode(record("user", "u", None, [{"type": "input_text", "text": "question"}])) + b"{broken}\n"
        with self.assertRaises(ValueError):
            WorkBuddyHistory.parse(malformed)


if __name__ == "__main__":
    unittest.main()

import hashlib
import json
import sqlite3
import struct
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from grok_agents_history import GrokAgentsHistory


class GrokAgentsHistoryTests(unittest.TestCase):
    def fixture(self, root, *, question="synthetic question", missing_prompt=False, archived=False, id_mismatch=False,
                turns=False, missing_turn=False, archived_question="archived question"):
        home = root / "grok-home"
        session_id = "synthetic-agent-session"
        directory = home / "agent-host-daemon" / "sessions" / session_id
        directory.mkdir(parents=True)
        project = root / "synthetic-project"
        project.mkdir()
        database = directory / "agent-store.sqlite"
        metadata = {
            "schemaVersion": 1,
            "sessionId": "different-session" if id_mismatch else session_id,
            "origin": "host-native",
            "createdAtMs": 10,
            "updatedAtMs": 20,
            "title": "Synthetic Agents Window fixture",
            "isArchived": False,
            "workspacePaths": [str(project)],
            "latestRootBlobIdHex": "a" * 64,
        }
        metadata_raw = (json.dumps(metadata, separators=(",", ":")) + "\n").encode()
        metadata_path = directory / "session.json"
        metadata_path.write_bytes(metadata_raw)

        root_header = {
            "version": 1,
            "promptPrefix": ["b" * 64],
            "summarySlot": ["e" * 64] if archived else [],
            "body": [0, 2],
            "turns": [0, 1] if turns or missing_turn else [0, 0],
            "archives": [0, 1] if archived else [0, 0],
            "structureId": "c" * 64,
        }
        if turns or missing_turn:
            root_header["lastTurn"] = "d" * 64
        root_json = json.dumps(root_header, separators=(",", ":")).encode()
        root_blob = struct.pack("<I", len(root_json)) + root_json + b"synthetic-scalars"
        prefix = {
            "id": "prefix-native-id",
            "role": "system",
            "content": [{"type": "text", "text": "private prefix fixture"}],
        }
        messages = [
            {"id": "z-native-id", "role": "user",
             "content": [{"type": "text", "text": question}]},
            {"id": "a-native-id", "role": "assistant",
             "content": [{"type": "text", "text": "synthetic answer"},
                         {"type": "reasoning", "text": "private fixture"}]},
        ]
        with sqlite3.connect(database) as connection:
            connection.execute("CREATE TABLE ItemTable (key TEXT PRIMARY KEY, value TEXT)")
            connection.execute("CREATE TABLE cursorDiskKV (key TEXT PRIMARY KEY, value BLOB)")
            manifest = {
                "manifestVersion": 2,
                "sessionId": session_id,
                "latestRootBlobIdHex": "a" * 64,
                "latestStructureIdHex": "c" * 64,
                "listHeads": {"prompt": root_header["body"][1], "turns": root_header["turns"][1],
                              "archives": 1 if archived else 0},
            }
            connection.execute("INSERT INTO ItemTable VALUES (?, ?)",
                               ("agentHost:sessionManifest", json.dumps(manifest)))
            connection.execute("INSERT INTO cursorDiskKV VALUES (?, ?)",
                               ("agentKv:blob:" + "a" * 64, root_blob))
            connection.execute("INSERT INTO cursorDiskKV VALUES (?, ?)",
                               ("agentKv:blob:" + "b" * 64, json.dumps(prefix).encode()))
            if archived:
                old_messages = [
                    {"id": "archive-user", "role": "user", "content": [{"type": "text", "text": archived_question}]},
                    {"id": "archive-assistant", "role": "assistant", "content": [{"type": "text", "text": "archived answer"}]},
                ]
                archive_refs = []
                for index, message in enumerate(old_messages, 10):
                    blob_id = format(index, "064x")
                    archive_refs.append(bytes.fromhex(blob_id))
                    connection.execute("INSERT INTO cursorDiskKV VALUES (?, ?)",
                                       ("agentKv:blob:" + blob_id, json.dumps(message).encode()))
                summary_message = bytes.fromhex("e" * 64)
                archive_raw = b"".join(b"\x0a\x20" + reference for reference in archive_refs)
                archive_raw += b"\x22\x20" + summary_message
                archive_id = "9" * 64
                connection.execute("INSERT INTO cursorDiskKV VALUES (?, ?)",
                                   ("agentKv:blob:" + archive_id, archive_raw))
                archive_row = bytes.fromhex(archive_id) + struct.pack("<H", 1) + bytes.fromhex("e" * 64)
                archive_row += struct.pack("<II", 0, 2)
                connection.execute("INSERT INTO cursorDiskKV VALUES (?, ?)",
                                   ("agentHost:archives:000000000000", archive_row))
                summary_message_blob = {"id": "summary-carrier", "role": "user",
                                        "content": [{"type": "text", "text": "summary text"}],
                                        "providerOptions": {"cursor": {"isSummary": True}}}
                connection.execute("INSERT INTO cursorDiskKV VALUES (?, ?)",
                                   ("agentKv:blob:" + "e" * 64,
                                    json.dumps(summary_message_blob).encode()))
            if turns or missing_turn:
                turn_id = "d" * 64
                connection.execute("INSERT INTO cursorDiskKV VALUES (?, ?)",
                                   ("agentHost:turns:000000000000", bytes.fromhex(turn_id)))
                if not missing_turn:
                    connection.execute("INSERT INTO cursorDiskKV VALUES (?, ?)",
                                       ("agentKv:blob:" + turn_id, b"opaque-turn-binary"))
            for index, message in enumerate(messages[:1] if missing_prompt else messages):
                blob_id = format(index + 1, "064x")
                connection.execute("INSERT INTO cursorDiskKV VALUES (?, ?)",
                                   ("agentHost:prompt:" + f"{index:012d}", bytes.fromhex(blob_id)))
                connection.execute("INSERT INTO cursorDiskKV VALUES (?, ?)",
                                   ("agentKv:blob:" + blob_id,
                                    json.dumps(message, separators=(",", ":")).encode()))
        connection.close()
        return home, directory, session_id, database, metadata_path, project, metadata_raw

    def test_source_snapshots_original_database_and_parse_preserves_order(self):
        with tempfile.TemporaryDirectory() as temporary:
            home, directory, session_id, database, metadata_path, project, metadata_raw = self.fixture(Path(temporary))
            before = hashlib.sha256(database.read_bytes()).digest()
            raw, found_project, title = GrokAgentsHistory.source(home, session_id)
            self.assertEqual(found_project, project)
            self.assertEqual(title, "Synthetic Agents Window fixture")
            self.assertEqual(hashlib.sha256(database.read_bytes()).digest(), before)
            with ZipFile(BytesIO(raw)) as archive:
                names = archive.namelist()
                database_entry = next(name for name in names if name.endswith("session.sqlite"))
                metadata_entry = next(name for name in names if name.endswith("session.json"))
                self.assertEqual(archive.read(database_entry), database.read_bytes())
                self.assertEqual(archive.read(metadata_entry), metadata_raw)
            self.assertEqual(GrokAgentsHistory.parse(raw, session_id), (
                session_id,
                [
                    {"id": "z-native-id", "kind": "message", "role": "user", "text": "synthetic question"},
                    {"id": "a-native-id", "kind": "message", "role": "assistant", "text": "synthetic answer"},
                ],
                2,
                [],
            ))

    def test_snapshot_is_deterministic_for_identical_native_bytes(self):
        with tempfile.TemporaryDirectory() as temporary:
            home, _, session_id, *_ = self.fixture(Path(temporary))
            first, _, _ = GrokAgentsHistory.source(home, session_id)
            second, _, _ = GrokAgentsHistory.source(home, session_id)
            self.assertEqual(first, second)

    def test_source_requires_session_id_to_match_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            home, _, session_id, *_ = self.fixture(Path(temporary), id_mismatch=True)
            with self.assertRaisesRegex(ValueError, "does not match"):
                GrokAgentsHistory.source(home, session_id)

    def test_source_rejects_missing_prompt_reference(self):
        with tempfile.TemporaryDirectory() as temporary:
            home, _, session_id, *_ = self.fixture(Path(temporary), missing_prompt=True)
            with self.assertRaisesRegex(ValueError, "sequence has missing references"):
                GrokAgentsHistory.source(home, session_id)

    def test_parse_exports_archived_messages_before_live_prompt_and_skips_summary_carrier(self):
        with tempfile.TemporaryDirectory() as temporary:
            home, _, session_id, *_ = self.fixture(Path(temporary), archived=True)
            raw, _, _ = GrokAgentsHistory.source(home, session_id)
            parsed_id, records, _, _ = GrokAgentsHistory.parse(raw, session_id)
            self.assertEqual(parsed_id, session_id)
            self.assertEqual([(row["role"], row["text"]) for row in records], [
                ("user", "archived question"), ("assistant", "archived answer"),
                ("user", "synthetic question"), ("assistant", "synthetic answer"),
            ])

    def test_parse_rejects_wrong_native_hint(self):
        with tempfile.TemporaryDirectory() as temporary:
            home, _, session_id, *_ = self.fixture(Path(temporary))
            raw, _, _ = GrokAgentsHistory.source(home, session_id)
            with self.assertRaisesRegex(ValueError, "session ID mismatch"):
                GrokAgentsHistory.parse(raw, "another-session")

    def test_multi_root_requires_explicit_primary_and_preserves_other_paths(self):
        from argparse import Namespace
        from mindskiff import PortableMigration
        from session_flow import SessionFlow
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            home, _, sid, _, metadata, project, _ = self.fixture(root)
            entry = json.loads(metadata.read_bytes())
            extra = root / "other"
            entry["workspacePaths"].append(str(extra))
            metadata.write_text(json.dumps(entry))
            raw, selected, _ = GrokAgentsHistory.source(home, sid)
            self.assertIsNone(selected)
            data = SessionFlow.capture_raw(raw, "grok-agents", root / "source")
            args = Namespace(provider="grok-agents", project=None)
            with self.assertRaises(ValueError):
                PortableMigration.project_mapping(args, selected, data, root)
            args.project = project
            _, mapping = PortableMigration.project_mapping(args, selected, data, root)
            self.assertEqual(mapping["unmounted"], [str(extra.resolve())])
            self.assertFalse(extra.exists())

    def test_turn_references_are_validated_but_not_guessed_as_messages(self):
        with tempfile.TemporaryDirectory() as temporary:
            home, _, session_id, *_ = self.fixture(Path(temporary), turns=True)
            raw, _, _ = GrokAgentsHistory.source(home, session_id)
            identity, rows, opaque, invalid = GrokAgentsHistory.parse(raw, session_id)
            self.assertEqual(identity, session_id)
            self.assertEqual([row["text"] for row in rows], ["synthetic question", "synthetic answer"])
            self.assertEqual(opaque, 4)
            self.assertEqual(invalid, [])

    def test_parse_rejects_missing_turn_reference(self):
        with tempfile.TemporaryDirectory() as temporary:
            home, _, session_id, *_ = self.fixture(Path(temporary), missing_turn=True)
            with self.assertRaisesRegex(ValueError, "turn reference is missing"):
                GrokAgentsHistory.source(home, session_id)


if __name__ == "__main__":
    unittest.main()

import json
import tempfile
import unittest
from pathlib import Path

from gemini_session import GeminiSession


class GeminiSessionTests(unittest.TestCase):
    def test_import_source_and_parse(self):
        with tempfile.TemporaryDirectory() as temp:
            root, project = Path(temp), Path(temp) / "project"
            project.mkdir()
            rows = [{"id": "u1", "kind": "message", "role": "user", "text": "你好"},
                    {"id": "c1", "kind": "compact", "role": None, "text": "摘要"},
                    {"id": "a1", "kind": "message", "role": "assistant", "text": "回答"}]
            sid, path = GeminiSession.import_rows(root, project, rows, "fixture", "Fixture")
            self.assertEqual(GeminiSession.source(root, sid), (path, project.resolve(), "Fixture"))
            baseline = path.read_bytes()
            native, observed, opaque, bad = GeminiSession.parse(baseline)
            self.assertEqual((native, opaque, bad), (sid, 0, []))
            self.assertEqual([{key: value for key, value in row.items() if key != "id"} for row in observed],
                             [{key: value for key, value in row.items() if key != "id"} for row in rows])
            self.assertTrue(path.name.endswith(f"-{sid[:8]}.jsonl"))
            _, messages, _, _ = GeminiSession.load(baseline)
            self.assertEqual((messages[1]["type"], messages[1]["content"]), ("gemini", [{"text": "摘要"}]))
            self.assertEqual(GeminiSession.import_rows(root, project, rows, "fixture", "Ignored title"), (sid, path))
            self.assertEqual(path.read_bytes(), baseline)
            slug = "project-1"
            moved = path.parents[2] / slug / "chats" / path.name
            moved.parent.mkdir(parents=True)
            moved.write_bytes(baseline)
            (root / "projects.json").write_text(json.dumps({"projects": {str(project): slug}}))
            self.assertEqual(GeminiSession.import_rows(root, project, rows, "fixture", "Fixture"), (sid, moved))
            self.assertEqual(path.read_bytes(), baseline)

    def test_old_json_and_jsonl_rewind_checkpoint_and_patch(self):
        metadata = {"sessionId": "session-id", "projectHash": "hash"}
        initial = {"id": "a", "type": "user", "content": "first"}
        legacy = json.dumps({**metadata, "messages": [initial]}, indent=2).encode()
        self.assertEqual(GeminiSession.parse(legacy)[1][0]["text"], "first")
        entries = [
            metadata, initial, {"id": "b", "type": "gemini", "content": "deleted"},
            {"id": "c", "type": "user", "content": "also deleted"}, {"$rewindTo": "b"},
            {"$set": {"messages": [initial, {"id": "d", "type": "gemini", "content": [{"text": "旧"}]}]}},
            {"$patch": {"id": "d", "content": [{"text": "改"}, {"text": "正"}], "orderIds": ["a"]}},
        ]
        raw = "\n".join(map(json.dumps, entries)).encode()
        self.assertEqual([(row["id"], row["text"]) for row in GeminiSession.parse(raw)[1]],
                         [("d", "改正"), ("a", "first")])

    def test_jsonl_preserves_unknown_as_opaque(self):
        raw = b'{"sessionId":"s1","projectHash":"x","startTime":"t","lastUpdated":"t"}\n{"id":"u","type":"user","content":"hi"}\n{"type":"tool","payload":{"x":1}}\n'
        native, rows, opaque, bad = GeminiSession.parse(raw)
        self.assertEqual((native, rows[0]["role"], opaque, bad), ("s1", "user", 1, []))

    def test_return_preserves_original_bytes_id_and_unknown_metadata(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            project = root / "project"
            project.mkdir()
            initial = [{"kind": "message", "role": "user", "text": "原事实"}]
            session, path = GeminiSession.import_rows(root, project, initial, "return-origin", "Fixture")
            private = b'{"unknownRecord":{"test":true}}'
            original = path.read_bytes() + private
            path.write_bytes(original)
            backup = root / "backup"
            backup.mkdir()
            delta = [{"kind": "compact", "role": None, "text": "压缩摘要"},
                     {"kind": "message", "role": "assistant", "text": "新增事实"}]
            GeminiSession.return_rows(path, original, session, delta, backup)
            after = path.read_bytes()
            self.assertTrue(after.startswith(original + b"\n"))
            self.assertEqual((backup / path.name).read_bytes(), original)
            native, rows, opaque, bad = GeminiSession.parse(after)
            self.assertEqual((native, opaque, bad), (session, 1, []))
            self.assertEqual([{key: row[key] for key in ("kind", "role", "text")} for row in rows],
                             initial + delta)
            GeminiSession.return_rows(path, original, session, delta, backup)
            self.assertEqual(path.read_bytes(), after)
            with self.assertRaisesRegex(ValueError, "在迁出后修改"):
                GeminiSession.return_rows(path, original, session, delta[:1], backup)
            self.assertEqual(path.read_bytes(), after)


if __name__ == "__main__":
    unittest.main()

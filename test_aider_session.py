import tempfile
import unittest
from pathlib import Path

from aider_session import AiderSession


class AiderSessionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.home = self.root / "isolated"
        self.project = self.root / "project"
        self.project.mkdir()
        self.rows = [
            {"id": "u1", "kind": "message", "role": "user", "text": "Please inspect this."},
            {"id": "a1", "kind": "message", "role": "assistant", "text": "I found a small issue."},
            {"id": "s1", "kind": "compact", "role": None, "text": "Summary to retain."},
        ]

    def tearDown(self):
        self.temp.cleanup()

    def test_import_source_and_parse_preserve_rows_idempotently(self):
        sid, path = AiderSession.import_rows(self.home, self.project, self.rows, "source-1", "Title")
        again, same = AiderSession.import_rows(self.home, self.project, self.rows, "source-1", "Title")
        self.assertEqual((sid, path), (again, same))
        self.assertEqual(AiderSession.source(self.home, sid), (path, self.project.resolve(), "Title"))
        identity, rows, opaque, invalid = AiderSession.parse(path.read_bytes())
        self.assertEqual(identity, sid)
        self.assertEqual(rows, self.rows)
        self.assertEqual((opaque, invalid), (0, []))

    def test_imported_history_parse_orders_new_native_delta_after_source(self):
        _, path = AiderSession.import_rows(self.home, self.project, self.rows, "source", "Title")
        with path.open("a", encoding="utf-8") as stream:
            stream.write("#### Follow-up\n\nNew answer.\n")
        AiderSession.verify_import_prefix(path)
        _, rows, opaque, invalid = AiderSession.parse(path.read_bytes())
        self.assertEqual([row["text"] for row in rows],
                         ["Please inspect this.", "I found a small issue.", "Summary to retain.",
                          "Follow-up", "New answer."])
        self.assertEqual((opaque, invalid), (0, []))

    def test_import_prefix_rejects_changed_markdown_with_identical_portable_rows(self):
        _, path = AiderSession.import_rows(self.home, self.project, self.rows, "source", "Title")
        original = path.read_bytes()
        for text in (b"Please inspect this.", b"I found a small issue.", b"Summary to retain."):
            with self.subTest(text=text):
                edited = original.replace(text, b"Changed Markdown")
                path.write_bytes(edited)
                self.assertEqual(AiderSession.parse(edited)[1], self.rows)
                with self.assertRaisesRegex(ValueError, "Markdown"):
                    AiderSession.verify_import_prefix(path)

    def test_import_prefix_requires_import_header_and_end_marker(self):
        native = self.root / "native.md"
        native.write_bytes(b"#### Native prompt\n\nNative answer.\n")
        with self.assertRaisesRegex(ValueError, "MindCore 导入头"):
            AiderSession.verify_import_prefix(native)

        _, path = AiderSession.import_rows(self.home, self.project, self.rows, "source", "Title")
        original = path.read_bytes()
        path.write_bytes(original.removesuffix(b"# mindcore-imported-history-end\n"))
        with self.assertRaisesRegex(ValueError, "MindCore 导入结束标记"):
            AiderSession.verify_import_prefix(path)

    def test_real_aider_tool_block_banner_and_token_lines_are_not_reply_text(self):
        sid, path = AiderSession.import_rows(self.home, self.project, self.rows[:2], "source", "Title")
        with path.open("a", encoding="utf-8") as stream:
            stream.write("\n".join(f"> synthetic tool record {index}" for index in range(13)))
            stream.write("\n#### Return the remembered value\n\nThe synthetic answer is blue.\n")
            stream.write("> synthetic trailing tool metadata\nAider v0.86.2\nTokens: 120 sent, 8 received\n")
        identity, rows, opaque, invalid = AiderSession.parse(path.read_bytes())
        self.assertEqual(identity, sid)
        self.assertEqual([row["text"] for row in rows],
                         ["Please inspect this.", "I found a small issue.",
                          "Return the remembered value", "The synthetic answer is blue."])
        self.assertEqual((opaque, invalid), (0, []))

    def test_imported_return_delta_is_not_duplicated(self):
        sid, path = AiderSession.import_rows(self.home, self.project, self.rows, "source", "Title")
        original = path.read_bytes()
        appended = [{"id": "u2", "kind": "message", "role": "user", "text": "Returned prompt"},
                    {"id": "a2", "kind": "message", "role": "assistant", "text": "Returned reply"}]
        AiderSession.return_rows(path, original, sid, appended)
        AiderSession.return_rows(path, original, sid, appended)
        identity, rows, opaque, invalid = AiderSession.parse(path.read_bytes())
        self.assertEqual(identity, sid)
        self.assertEqual([row["text"] for row in rows],
                         ["Please inspect this.", "I found a small issue.", "Summary to retain.",
                          "Returned prompt", "Returned reply"])
        self.assertEqual((opaque, invalid), (0, []))

    def test_import_native_and_return_rows_keep_three_part_order(self):
        sid, path = AiderSession.import_rows(self.home, self.project, self.rows, "source", "Title")
        with path.open("a", encoding="utf-8") as stream:
            stream.write("#### Native follow-up\n\nNative answer.\n")
        snapshot = path.read_bytes()
        returned = [{"id": "r1", "kind": "message", "role": "user", "text": "Returned later"}]
        AiderSession.return_rows(path, snapshot, sid, returned)
        _, rows, _, _ = AiderSession.parse(path.read_bytes())
        self.assertEqual([row["text"] for row in rows],
                         ["Please inspect this.", "I found a small issue.", "Summary to retain.",
                          "Native follow-up", "Native answer.", "Returned later"])

    def test_import_refuses_to_overwrite_different_file(self):
        sid, path = AiderSession.import_rows(self.home, self.project, self.rows, "source-1", "Title")
        path.write_text("unrelated history", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "different data"):
            AiderSession.import_rows(self.home, self.project, self.rows, "source-1", "Title")

    def test_native_parse_and_file_based_return(self):
        raw = "#### Explain this\n\nHere is the answer.\n"
        identity, rows, opaque, invalid = AiderSession.parse(raw, native_hint="local-file")
        self.assertEqual(identity, "local-file")
        self.assertEqual([(r["role"], r["text"]) for r in rows],
                         [("user", "Explain this"), ("assistant", "Here is the answer.")])
        self.assertEqual((opaque, invalid), (0, []))
        path = self.home / "history.md"
        path.parent.mkdir(parents=True)
        original = raw.encode()
        path.write_bytes(original)
        returned = [{"kind": "message", "role": "user", "text": "Continue here."}]
        AiderSession.return_rows(path, original, "aider-file:history.md", returned)
        result = path.read_text(encoding="utf-8")
        self.assertIn("#### Continue here.", result)
        _, after, _, _ = AiderSession.parse(result)
        self.assertEqual([row["text"] for row in after], ["Explain this", "Here is the answer.", "Continue here."])
        AiderSession.return_rows(path, original, "aider-file:history.md", returned)
        self.assertEqual(path.read_text(encoding="utf-8"), result)

    def test_create_has_matching_identity_and_empty_rows(self):
        sid, path = AiderSession.create(self.home, self.project, "new")
        identity, rows, opaque, invalid = AiderSession.parse(path.read_bytes())
        self.assertEqual(identity, sid)
        self.assertEqual((rows, opaque, invalid), ([], 0, []))

    def test_return_then_native_chat_then_return_is_chronological(self):
        sid, path = AiderSession.import_rows(self.home, self.project, self.rows, "source", "Title")
        expected = [row["text"] for row in self.rows]
        for turn in (1, 2):
            returned = [dict(self.rows[0], text=f"back {turn}\nsecond line"),
                        dict(self.rows[1], text=f"answer {turn}")]
            AiderSession.return_rows(path, path.read_bytes(), sid, returned)
            with path.open("ab") as stream:
                stream.write(f"\n# Aider chat started\n#### local {turn}\n\nreply {turn}\n".encode())
            expected.extend([row["text"] for row in returned] + [f"local {turn}", f"reply {turn}"])
            identity, rows, opaque, invalid = AiderSession.parse(path.read_bytes())
            self.assertEqual((identity, opaque, invalid), (sid, 0, []))
            self.assertEqual([r["text"] for r in rows], expected)
        edited = path.read_bytes().replace(b"#### back 1", b"#### edited")
        self.assertTrue(AiderSession.parse(edited)[3])

    def test_source_blocks_traversal_and_accepts_explicit_file(self):
        self.home.mkdir()
        with self.assertRaises(ValueError):
            AiderSession.source(self.home, "aider-file:../outside.md")
        explicit = self.root / "external.md"
        explicit.write_text("#### prompt\n", encoding="utf-8")
        self.assertEqual(AiderSession.source(self.home, source_file=explicit), (explicit.resolve(), None, None))



if __name__ == "__main__":
    unittest.main()

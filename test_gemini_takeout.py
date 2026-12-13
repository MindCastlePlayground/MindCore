"""Synthetic, isolated tests for single-chat Gemini Takeout handling."""

import json
import tempfile
import unittest
from pathlib import Path

from gemini_takeout import GeminiTakeout


TARGET = "mc123"


def build_takeout_export(question="Synthetic prompt") -> bytes:
    """Return interleaved synthetic activities with an unrelated-chat sentinel."""
    rows = [
        {
            "header": "Gemini", "title": "Prompted " + question,
            "titleUrl": "https://gemini.google.com/app/c/mc123?source=synthetic#turn",
            "time": "2026-01-01T00:00:00Z",
            "safeHtmlItem": "<p>First <strong>answer</strong></p><script>hidden script</script>",
            "fixtureKeep": {"untouched": True},
        },
        {
            "header": "Gemini", "title": "Prompted UNRELATED_CHAT",
            "titleUrl": "https://gemini.google.com/app/c/other",
            "time": "2026-01-01T00:00:01Z", "safeHtmlItem": "UNRELATED_CHAT",
        },
        {
            "header": "Gemini", "title": "Used Gemini Apps",
            "titleUrl": "https://gemini.google.com/app/mc123#later",
            "time": "2026-01-01T00:00:02+00:00",
            "products": ["Gemini Apps"],
            "details": [
                {"name": "Request", "value": "Second prompt"},
                {"name": "Response", "value": "Second answer"},
            ],
            "rawExtra": "preserved exactly as a JSON value",
        },
    ]
    return json.dumps(rows, ensure_ascii=False, indent=2).encode("utf-8")


class GeminiTakeoutTests(unittest.TestCase):
    def test_select_preserves_only_matching_raw_objects(self):
        raw = build_takeout_export()
        selected = GeminiTakeout.select(raw, TARGET)
        payload = json.loads(selected)
        self.assertEqual(len(payload), 2)
        self.assertTrue(all("mc123" in obj["titleUrl"] for obj in payload))
        self.assertNotIn(b"UNRELATED_CHAT", selected)
        self.assertIn(b'"fixtureKeep": {\n      "untouched": true\n    }', selected)
        self.assertEqual(payload[0]["title"], "Prompted Synthetic prompt")

    def test_parse_supported_variants_order_roles_and_html(self):
        selected = GeminiTakeout.select(build_takeout_export(), TARGET)
        identity, rows, opaque, invalid = GeminiTakeout.parse(selected)
        self.assertEqual(identity, "gemini-takeout:mc123")
        self.assertEqual([(row["role"], row["text"]) for row in rows], [
            ("user", "Synthetic prompt"), ("assistant", "First answer"),
            ("user", "Second prompt"), ("assistant", "Second answer"),
        ])
        self.assertEqual((opaque, invalid), (0, []))
        self.assertEqual(GeminiTakeout.parse(selected, identity), (identity, rows, 0, []))
        reversed_export = json.dumps(json.loads(selected)[::-1]).encode()
        ordered = GeminiTakeout.parse(reversed_export)[1]
        self.assertEqual([row["text"] for row in ordered], [row["text"] for row in rows])

    def test_rejects_bad_or_ambiguous_urls(self):
        for url in (
            "http://gemini.google.com/app/c/mc123",
            "https://evil.example/app/c/mc123",
            "https://user@gemini.google.com/app/c/mc123",
            "https://gemini.google.com.evil.example/app/c/mc123",
            "https://gemini.google.com/app/c/mc123/extra",
        ):
            raw = json.dumps([{"titleUrl": url}]).encode()
            with self.subTest(url=url), self.assertRaises(ValueError):
                GeminiTakeout.select(raw, TARGET)
        with self.assertRaisesRegex(ValueError, "invalid Gemini chat ID"):
            GeminiTakeout.select(b"[]", "https://gemini.google.com/app/c/mc123")

    def test_rejects_invalid_array_delimiters_and_duplicate_keys(self):
        for raw in (b"[,,{}]", b"[{}{}]", b"[{},]",
                    b'[{"titleUrl":"https://gemini.google.com/app/c/mc123",'
                    b'"titleUrl":"https://gemini.google.com/app/c/other"}]'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                GeminiTakeout.select(raw, TARGET)

    def test_html_keeps_code_indentation_and_details_metadata_can_coexist(self):
        obj = {
            "title": "Prompted Code question",
            "titleUrl": "https://gemini.google.com/app/c/mc123",
            "time": "2026-01-01T00:00:00Z",
            "details": [{"name": "Model", "value": "Synthetic model"}],
            "safeHtmlItem": "<p>Example:</p><pre>  first\n    second</pre>",
        }
        rows = GeminiTakeout.parse(json.dumps([obj]).encode())[1]
        self.assertEqual(rows[1]["text"], "Example:\n  first\n    second")
        obj["safeHtmlItem"] = "<pre>    code\n\n  more</pre>"
        self.assertEqual(GeminiTakeout.parse(json.dumps([obj]).encode())[1][1]["text"], "    code\n\n  more")

    def test_parse_rejects_missing_response_nonchat_and_tied_times(self):
        base = json.loads(GeminiTakeout.select(build_takeout_export(), TARGET))
        missing = dict(base[0])
        missing.pop("safeHtmlItem")
        with self.assertRaisesRegex(ValueError, "unrecognized or incomplete"):
            GeminiTakeout.parse(json.dumps([missing]).encode())
        nonchat = dict(base[0], title="Used Gemini Apps")
        with self.assertRaisesRegex(ValueError, "unrecognized or non-conversation"):
            GeminiTakeout.parse(json.dumps([nonchat]).encode())
        tied = [dict(base[0], time=base[1]["time"]), base[1]]
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            GeminiTakeout.parse(json.dumps(tied).encode())

    def test_rejects_wrong_hint_invalid_time_and_mixed_chat(self):
        selected = json.loads(GeminiTakeout.select(build_takeout_export(), TARGET))
        with self.assertRaisesRegex(ValueError, "does not match"):
            GeminiTakeout.parse(json.dumps(selected).encode(), "gemini-takeout:other")
        bad_time = [dict(selected[0], time="2026-01-01T00:00:00")]
        with self.assertRaisesRegex(ValueError, "timezone-free"):
            GeminiTakeout.parse(json.dumps(bad_time).encode())
        mixed = selected + [dict(selected[0], titleUrl="https://gemini.google.com/app/c/other")]
        with self.assertRaisesRegex(ValueError, "exactly one"):
            GeminiTakeout.parse(json.dumps(mixed).encode())

    def test_select_file_matches_raw_reader_byte_for_byte_and_filters_chat(self):
        raw = build_takeout_export()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "MyActivity.json"
            path.write_bytes(raw)
            self.assertEqual(GeminiTakeout.select_file(path, TARGET), GeminiTakeout.select(raw, TARGET))
            selected = GeminiTakeout.select_file(path, TARGET)
            self.assertNotIn(b"UNRELATED_CHAT", selected)
            self.assertEqual(len(json.loads(selected)), 2)

    def test_select_file_handles_bom_unicode_split_and_json_string_delimiters(self):
        # The file reader consumes 64 KiB blocks. Place UTF-8 sequences across
        # two boundaries, with JSON escaped quotes and structural characters in
        # the same long string so they cannot be mistaken for JSON delimiters.
        chunk = 64 * 1024
        prefix = b'[{"titleUrl":"https://gemini.google.com/app/c/mc123","opaque":"'
        suffix = b'\\\" {braces} [array] \\u96ea\\\\tail","time":"2026-01-01T00:00:00Z",'
        suffix += b'"title":"Prompted Boundary test","safeHtmlItem":"Boundary answer"}]'
        body = bytearray(prefix)
        # Account for the three-byte UTF-8 BOM preceding the JSON text.
        for boundary in (chunk - 1 - 3, 2 * chunk - 1 - 3):
            body.extend(b"x" * (boundary - len(body)))
            body.extend("中".encode("utf-8"))
        body.extend(suffix)
        raw = b"\xef\xbb\xbf" + bytes(body)
        expected = b"[" + bytes(body)[1:-1] + b"]"  # Drop the leading array bracket and its final bracket.
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "MyActivity.json"
            path.write_bytes(raw)
            selected = GeminiTakeout.select_file(path, TARGET)
        self.assertEqual(selected, expected)
        self.assertIn("中".encode(), selected)
        self.assertIn(b'\\\" {braces} [array] \\u96ea\\\\tail', selected)
        self.assertEqual(json.loads(selected)[0]["opaque"].count("中"), 2)

    def test_select_file_rejects_invalid_or_incomplete_trailing_record(self):
        valid = build_takeout_export()
        malformed = valid[:-1] + b',{"titleUrl":"https://gemini.google.com/app/c/mc123"'
        for raw in (b"not json", malformed, b'[{"titleUrl":"https://gemini.google.com/app/c/mc123",}]'):
            with self.subTest(raw=raw[:80]), tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "MyActivity.json"
                path.write_bytes(raw)
                with self.assertRaises(ValueError):
                    GeminiTakeout.select_file(path, TARGET)

    def test_select_file_rejects_missing_chat_id_or_no_matching_conversation(self):
        exports = (
            b'[{"title":"Prompted no link"}]',
            b'[{"titleUrl":"https://gemini.google.com/app/c/other"}]',
        )
        for raw in exports:
            with self.subTest(raw=raw), tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "MyActivity.json"
                path.write_bytes(raw)
                with self.assertRaisesRegex(ValueError, "not found"):
                    GeminiTakeout.select_file(path, TARGET)


if __name__ == "__main__":
    unittest.main()

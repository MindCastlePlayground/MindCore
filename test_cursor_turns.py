import hashlib
import json
import unittest

from cursor_state import _children, collect, decode_head
from cursor_turns import _bytes_field, append_turns, text_field


class CursorTurnsTests(unittest.TestCase):
    def test_appended_state_is_deterministic_and_incremental(self):
        head = b"\x88\x01\x00"
        first = {"role": "user", "text": "question one"}
        answer1 = {"role": "assistant", "text": "answer one"}
        second = {"role": "user", "text": "question two"}
        answer2 = {"role": "assistant", "text": "answer two"}
        all_head, all_bubbles, all_blobs = append_turns(
            head, "session-A", [first, answer1, second, answer2])
        middle, bubbles1, blobs1 = append_turns(head, "session-A", [first, answer1])
        final, bubbles2, blobs2 = append_turns(middle, "session-A", [second, answer2])
        self.assertEqual(final, all_head)
        self.assertEqual(bubbles1 + bubbles2, all_bubbles)
        self.assertEqual({**blobs1, **blobs2}, all_blobs)
        self.assertTrue(all_head.startswith(head))
        for digest, payload in all_blobs.items():
            self.assertEqual(hashlib.sha256(payload).hexdigest(), digest)
        heads = [bubble["conversationState"] for bubble in all_bubbles]
        lookup = lambda digest: all_blobs.get(digest)
        collected, issues = collect(all_head.hex(), heads, lookup)
        self.assertEqual(issues, {})
        self.assertEqual(set(collected), set(all_blobs))

    def test_bubbles_expose_only_public_text_fields(self):
        _, bubbles, _ = append_turns(b"\x88\x01\x00", "session-A", [
            {"role": "user", "text": "hi"}, {"role": "assistant", "text": "hello"}])
        self.assertEqual(set(bubbles[0]), {"bubbleId", "type", "text", "conversationState"})
        self.assertEqual(set(bubbles[1]), {"bubbleId", "type", "text", "conversationState"})
        self.assertEqual([item["type"] for item in bubbles], [1, 2])
        self.assertNotEqual(bubbles[0]["bubbleId"], bubbles[1]["bubbleId"])

    def test_host_prompt_replays_every_visible_message_including_repetitions(self):
        pairs = [{"role": "user", "text": "重复问题"}, {"role": "assistant", "text": "答复"}] * 2
        head, bubbles, blobs = append_turns(b"\x88\x01\x00", "session-A", pairs)
        for index, bubble in enumerate(bubbles):
            snapshot = decode_head(bubble["conversationState"])
            refs = [value for kind, value in _children("state", snapshot) if kind == "*raw"]
            messages = [json.loads(blobs[digest.hex()]) for digest in refs]
            end = index + index % 2
            self.assertEqual(messages, [
                {"id": b["bubbleId"], "role": row["role"], "content": [{"type": "text", "text": row["text"]}]}
                for b, row in zip(bubbles[:end], pairs[:end])])
        self.assertEqual(snapshot, head)
        self.assertEqual(len(set(refs)), len(pairs))

    def test_accepts_session_flow_message_rows(self):
        rows = [
            {"id": "old-user", "kind": "message", "role": "user", "text": "hi"},
            {"id": "old-assistant", "kind": "message", "role": "assistant", "text": "hello"},
        ]
        head, bubbles, _ = append_turns(b"\x88\x01\x00", "session-A", rows)
        self.assertTrue(head.startswith(b"\x88\x01\x00"))
        self.assertEqual(len(bubbles), 2)

    def test_summary_reference_stays_ahead_of_appended_original_turns(self):
        from grok_agents_history import GrokAgentsHistory

        summary = "synthetic compact summary"
        summary_raw = json.dumps(GrokAgentsHistory.summary_message(summary), ensure_ascii=False,
                                 separators=(",", ":")).encode()
        summary_hash = hashlib.sha256(summary_raw).digest()
        initial = text_field(9, "file:///synthetic/project") + _bytes_field(1, summary_hash)
        rows = [{"role": "user", "text": "question"}, {"role": "assistant", "text": "answer"}]

        extended, bubbles, blobs = append_turns(initial, "session-summary", rows)
        references = [value.hex() for name, value in _children("state", extended) if name == "*raw"]
        self.assertEqual(references[0], summary_hash.hex())
        self.assertNotIn(summary_hash.hex(), blobs)
        self.assertTrue(extended.startswith(initial))
        self.assertEqual(decode_head(bubbles[0]["conversationState"]), initial)
        self.assertEqual(json.loads(summary_raw)["content"], summary)

    def test_summary_only_is_a_valid_initial_head(self):
        from grok_agents_history import GrokAgentsHistory

        summary = "summary without retained turns"
        raw = json.dumps(GrokAgentsHistory.summary_message(summary), ensure_ascii=False,
                         separators=(",", ":")).encode()
        state = text_field(9, "file:///synthetic/project") + _bytes_field(
            1, hashlib.sha256(raw).digest())
        self.assertEqual(decode_head(state.hex()), state)
        self.assertEqual(list(_children("state", state))[0][1], hashlib.sha256(raw).digest())

    def test_rejects_incomplete_or_non_public_turn_rows(self):
        cases = [
            [],
            [{"role": "user", "text": "only question"}],
            [{"role": "assistant", "text": "answer"}, {"role": "user", "text": "question"}],
            [{"role": "user", "text": "question"}, {"role": "tool", "text": "output"}],
            [{"role": "user", "text": " "}, {"role": "assistant", "text": "answer"}],
            [{"role": "user", "text": "question", "type": "compression"},
             {"role": "assistant", "text": "answer"}],
            [{"id": "x", "kind": "compression", "role": "user", "text": "question"},
             {"role": "assistant", "text": "answer"}],
        ]
        for rows in cases:
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                append_turns(b"\x88\x01\x00", "session-A", rows)


if __name__ == "__main__":
    unittest.main()

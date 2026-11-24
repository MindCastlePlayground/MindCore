import json
import tempfile
import unittest
from pathlib import Path

from session_flow import SessionFlow


class SnapshotCompatibilityTests(unittest.TestCase):
    def test_codex_pre_merge_snapshot_keeps_original_projection_and_supports_delta(self):
        session = 'ed171930-441a-5557-93db-72c631c1e969'
        summary = 'Synthetic compact summary.'
        previous_text = 'Another language model started to solve this problem.\n' + summary
        events = [
            {'type': 'session_meta', 'payload': {'id': session}},
            {'type': 'response_item', 'payload': {'type': 'message', 'role': 'user',
                                                 'content': [{'type': 'input_text', 'text': 'Original request.'}]}},
            {'type': 'response_item', 'payload': {'type': 'message', 'role': 'assistant',
                                                 'content': [{'type': 'output_text', 'text': summary}],
                                                 'internal_chat_message_metadata_passthrough': {'turn_id': 'turn-1'}}},
            {'type': 'compacted', 'payload': {'message': previous_text,
                                             'resume_metadata': {'last_started_turn_id': 'turn-1'}}},
        ]
        delta = {'type': 'response_item', 'payload': {'type': 'message', 'role': 'user',
                                                    'content': [{'type': 'input_text', 'text': 'New turn.'}]}}
        raw = b''.join(json.dumps(event).encode() + b'\n' for event in events)
        raw_after = raw + json.dumps(delta).encode() + b'\n'
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            start = root / 'start' / 'session.json'
            after = root / 'after' / 'session.json'
            SessionFlow.capture_raw(raw, 'codex', start.parent)
            SessionFlow.capture_raw(raw_after, 'codex', after.parent)
            # The v1 receipt stored both the compactor reply and its checkpoint.
            old = json.loads(start.read_bytes())
            old['records'] = [
                {'id': 'line:2', 'kind': 'message', 'role': 'user', 'text': 'Original request.'},
                {'id': 'line:3', 'kind': 'message', 'role': 'assistant', 'text': summary},
                {'id': 'line:4', 'kind': 'compact', 'role': None, 'text': previous_text},
            ]
            start.write_text(json.dumps(old), encoding='utf-8')

            self.assertEqual(SessionFlow.verify(start)['records'], old['records'])
            current = SessionFlow.verify(start, current=True)
            self.assertEqual(current['native_session_id'], session)
            self.assertEqual([(row['kind'], row['text']) for row in current['records']],
                             [('message', 'Original request.'), ('compact', summary)])
            handoff = SessionFlow.transfer(start, start, after)
            self.assertEqual([row['text'] for row in handoff['records']], ['New turn.'])
            self.assertEqual(start.with_name(old['raw_file']).read_bytes(), raw)


if __name__ == '__main__':
    unittest.main()

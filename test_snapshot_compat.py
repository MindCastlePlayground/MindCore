import json
import tempfile
import unittest
from pathlib import Path

from mindcore import PortableMigration
from session_flow import SessionFlow


class SnapshotCompatibilityTests(unittest.TestCase):
    def test_codex_return_accepts_runtime_context_but_detects_conflicting_text(self):
        session = 'ed171930-441a-5557-93db-72c631c1e969'

        def message(role, text, kinds, metadata):
            return {'type': 'response_item', 'metadata': metadata, 'payload': {
                'type': 'message', 'role': role,
                'content': [{'type': 'output_text' if role == 'assistant' else 'input_text', 'text': text}],
                'internal_chat_message_metadata_passthrough': {
                    'turn_id': 'auto-compact-1', 'content_item_kinds': kinds,
                },
            }}

        context = [
            {'type': 'event_msg', 'payload': {'type': 'thread_settings_applied', 'thread_id': session}},
            {'type': 'response_item', 'metadata': {'client_authored': False},
             'payload': {'type': 'additional_tools', 'role': 'developer', 'tools': []}},
            message('developer', 'Runtime context', ['model.base_instructions'], {'client_authored': False}),
            message('developer', 'Generated tools context', ['tools.deferred_namespaces'], {'client_authored': False}),
            message('user', 'Workspace context', ['agents_md.instructions'], {'client_authored': False}),
            {'type': 'world_state', 'payload': {'full': True, 'state': {}}},
            {'type': 'turn_context', 'payload': {'turn_id': 'auto-compact-1'}},
        ]
        delta = [message('user', 'Added question', ['unknown'], {'client_authored': False}),
                 message('assistant', 'Added answer', ['unknown'], {'client_authored': False})]

        def encode(events):
            return b''.join(json.dumps(event).encode() + b'\n' for event in events)

        self.assertEqual(PortableMigration.codex_return_suffix(encode(context + delta), session),
                         [('user', 'Added question'), ('assistant', 'Added answer')])
        for event in context:
            event.pop('metadata', None)
        self.assertEqual(PortableMigration.codex_return_suffix(encode(context + delta), session),
                         [('user', 'Added question'), ('assistant', 'Added answer')])
        conflict = message('user', 'Other question', ['agents_md.instructions'], {'client_authored': True})
        self.assertEqual(PortableMigration.codex_return_suffix(encode(context + [conflict] + delta), session, 1),
                         [('user', 'Other question')])

    def test_archive_keeps_opaque_and_non_text_events_and_rejects_tampering(self):
        session = 'ed171930-441a-5557-93db-72c631c1e969'
        events = [
            {'type': 'session_meta', 'payload': {'id': session, 'extension': {'tags': ['archive']}}},
            {'type': 'response_item', 'payload': {'type': 'message', 'role': 'user',
                                                 'content': [{'type': 'input_text', 'text': 'Original request.'},
                                                             {'type': 'input_image', 'image_url': 'fixture:image'}]}},
            {'type': 'response_item', 'payload': {'type': 'reasoning',
                                                 'encrypted_content': 'synthetic-reasoning'}},
            {'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'tool-1',
                                                 'name': 'fixture_tool', 'arguments': '{"sample":true}'}},
            {'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'tool-1',
                                                 'output': 'synthetic-tool-output'}},
            {'type': 'response_item', 'payload': {'type': 'compaction',
                                                 'encrypted_content': 'synthetic-compaction'}},
        ]
        raw = b''.join(json.dumps(event).encode() + b'\r\n' for event in events)
        with tempfile.TemporaryDirectory() as directory:
            snapshot_path = Path(directory) / 'source' / 'session.json'
            SessionFlow.capture_raw(raw, 'codex', snapshot_path.parent)
            snapshot = SessionFlow.verify(snapshot_path)
            self.assertEqual(snapshot['native_session_id'], session)
            self.assertEqual(snapshot['opaque_record_count'], 2)
            self.assertEqual([(row['kind'], row['text']) for row in snapshot['records']],
                             [('message', 'Original request.'), ('compact', '')])

            archive = snapshot_path.with_name(snapshot['raw_file'])
            self.assertEqual(archive.read_bytes(), raw)
            archive.write_bytes(raw.replace(b'synthetic-tool-output', b'changed-tool-output'))
            with self.assertRaisesRegex(ValueError, 'SHA-256'):
                SessionFlow.verify(snapshot_path)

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

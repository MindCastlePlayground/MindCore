import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from grok_session import GrokSession
from session_flow import SessionFlow


class GrokSessionTests(unittest.TestCase):
    def test_import_retries_transient_windows_rename_denial(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            rows = [SessionFlow.row('1', 'user', 'retry me')]
            real_rename = Path.rename
            attempts = 0

            def flaky_rename(path, target):
                nonlocal attempts
                if '.tmp-' in path.name and attempts < 2:
                    attempts += 1
                    error = PermissionError('access denied')
                    error.winerror = 5
                    raise error
                return real_rename(path, target)

            with patch.object(Path, 'rename', new=flaky_rename):
                sid, source = GrokSession.import_rows(home, home, rows, 'rename-retry', 'Grok history')
            self.assertEqual(attempts, 2)
            self.assertEqual(GrokSession.parse(*SessionFlow.read(source, 'grok'))[:2], (sid, rows))

    def test_native_checkpoint_is_portable_without_mindcore_metadata(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp).resolve()
            rows = [SessionFlow.row('1', 'user', '压缩前'),
                    SessionFlow.row('2', None, '保留摘要', 'compact'),
                    SessionFlow.row('3', 'user', '压缩后')]
            sid, source = GrokSession.import_rows(home, home, rows, 'native-checkpoint', 'Grok history')
            self.assertEqual(SessionFlow.read(source, 'grok')[0], SessionFlow.read(source, 'grok')[0])
            self.assertEqual(GrokSession.source(home, sid), (source, home, 'Grok history'))

            records = [json.loads(line) for line in source.read_bytes().splitlines()]
            for record in records:
                record['params'].pop('_meta')
            raw = ''.join(json.dumps(record) + '\n' for record in records).encode()
            source.write_bytes(raw)
            old = SessionFlow.projection(raw, 'grok')
            self.assertEqual(old['records'][1]['text'], '')

            out = home / 'store'
            saved = SessionFlow.capture(source, 'grok', out)
            self.assertEqual(saved['native_session_id'], sid)
            self.assertEqual([row['text'] for row in saved['records']], ['压缩前', '保留摘要', '压缩后'])
            with ZipFile(out / saved['raw_file']) as archive:
                self.assertEqual(archive.read('updates.jsonl'), raw)
            self.assertEqual(SessionFlow.verify(out / 'session.json'), saved)

    def test_empty_checkpoint_keeps_previous_model_history(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            rows = [SessionFlow.row('1', 'user', 'first'),
                    SessionFlow.row('2', None, kind='compact'),
                    SessionFlow.row('3', 'assistant', 'last')]
            target = GrokSession.import_rows(home, home, rows, 'empty-checkpoint', 'Grok history')
            self.assertEqual(GrokSession.import_rows(home, home, rows, 'empty-checkpoint', 'Grok history'), target)
            sid, source = target
            history = [json.loads(line) for line in source.with_name('chat_history.jsonl').read_bytes().splitlines()]
            self.assertEqual(history[0]['content'][0]['text'], 'first')
            self.assertEqual(history[1]['content'], 'last')
            self.assertEqual(GrokSession.parse(*SessionFlow.read(source, 'grok'))[:2], (sid, rows))

    def test_return_rows_preserves_unknown_updates_and_checkpoints(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            home = root / 'home'
            home.mkdir()
            rows = [SessionFlow.row('u1', 'user', '原始问题'),
                    SessionFlow.row('a1', 'assistant', '原始回答'),
                    SessionFlow.row('c1', None, '已有检查点', 'compact'),
                    SessionFlow.row('b1', 'assistant', '压缩后 B')]
            sid, source = GrokSession.import_rows(home, home, rows, 'return-fixture', 'Grok history')
            unknown = {'method': '_x.ai/session/update', 'params': {'sessionId': sid,
                       'update': {'sessionUpdate': 'provider_private_fixture', 'payload': {'keep': True}}},
                       'timestamp': 1700000000}
            with source.open('ab') as stream:
                stream.write(json.dumps(unknown, separators=(',', ':')).encode() + b'\n')
            prior_updates = source.read_bytes()
            snapshot = GrokSession.snapshot(source, prior_updates)
            old_native, old_rows, _, _ = GrokSession.parse(snapshot)
            checkpoints = {p.name: p.read_bytes() for p in (source.parent / 'compaction_checkpoints').glob('*.json')}
            added = [SessionFlow.row('new-u', 'user', '回迁消息 Ω')]
            backup = root / 'backup'
            backup.mkdir()
            GrokSession.return_rows(source, snapshot, sid, added, backup)

            self.assertTrue(source.read_bytes().startswith(prior_updates))
            self.assertEqual((backup / 'original-grok-snapshot.bin').read_bytes(), snapshot)
            self.assertIn(b'provider_private_fixture', source.read_bytes())
            self.assertEqual({p.name: p.read_bytes() for p in (source.parent / 'compaction_checkpoints').glob('*.json')
                              if p.name in checkpoints}, checkpoints)
            native, parsed, _, bad = GrokSession.parse(GrokSession.snapshot(source, source.read_bytes()))
            self.assertEqual(native, old_native)
            self.assertEqual(parsed[:len(old_rows)], old_rows)
            self.assertEqual(parsed[-len(added):], added)
            self.assertEqual(bad, [])
            chat = [json.loads(line) for line in source.with_name('chat_history.jsonl').read_bytes().splitlines()]
            self.assertIn('压缩后 B', json.dumps(chat, ensure_ascii=False))
            self.assertIn('回迁消息 Ω', json.dumps(chat, ensure_ascii=False))
            GrokSession.return_rows(source, snapshot, sid, added, backup)
            self.assertEqual(len(source.read_bytes().splitlines()), len(prior_updates.splitlines()) + len(added))

    def test_return_compaction_creates_native_checkpoint_and_resets_model_history(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            home = root / 'home'
            home.mkdir()
            rows = [SessionFlow.row('u1', 'user', '前文'), SessionFlow.row('a1', 'assistant', '回答')]
            sid, source = GrokSession.import_rows(home, home, rows, 'return-compact-fixture', 'Grok history')
            original = GrokSession.snapshot(source, source.read_bytes())
            backup = root / 'backup'
            backup.mkdir()
            added = [SessionFlow.row('c2', None, '回迁压缩摘要', 'compact')]

            GrokSession.return_rows(source, original, sid, added, backup)

            native, records, _, _ = GrokSession.parse(GrokSession.snapshot(source, source.read_bytes()))
            self.assertEqual(native, sid)
            self.assertEqual(records[-1], added[0])
            checkpoints = list((source.parent / 'compaction_checkpoints').glob('*.json'))
            self.assertEqual(len(checkpoints), 1)
            chat = [json.loads(line) for line in source.with_name('chat_history.jsonl').read_bytes().splitlines()]
            self.assertEqual(chat[0]['content'][0]['text'], '回迁压缩摘要')
            self.assertEqual(len(chat), 1)
            time.sleep(1.05)
            GrokSession.return_rows(source, original, sid, added, backup)
            self.assertEqual(len(list((source.parent / 'compaction_checkpoints').glob('*.json'))), 1)


if __name__ == '__main__':
    unittest.main()

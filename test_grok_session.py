import json
import tempfile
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


if __name__ == '__main__':
    unittest.main()

import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile
from io import BytesIO

from cursor_history import CursorHistory


class CursorHistoryTests(unittest.TestCase):
    def fixture(self, root, *, bubble_type=2, missing_bubble=False, question="synthetic prompt"):
        home = root / 'Cursor'
        database = home / 'User' / 'globalStorage' / 'state.vscdb'
        database.parent.mkdir(parents=True)
        connection = sqlite3.connect(database)
        connection.execute('CREATE TABLE composerHeaders (composerId TEXT PRIMARY KEY, workspaceId TEXT, createdAt INTEGER, lastUpdatedAt INTEGER, isArchived INTEGER, isSubagent INTEGER, recency INTEGER, checkpointAt INTEGER, subagentTypeName TEXT, value TEXT)')
        connection.execute('CREATE TABLE cursorDiskKV (key TEXT PRIMARY KEY, value TEXT)')
        connection.execute('CREATE TABLE remoteAgentHeaders (id TEXT PRIMARY KEY, value TEXT)')
        cid, wid = 'composer-fixture', 'workspace-fixture'
        header = {'composerId': cid, 'name': 'Synthetic Cursor fixture', 'subtitle': 'Synthetic subtitle'}
        header_raw = (json.dumps(header, ensure_ascii=False, indent=2) + '\n').encode()
        connection.execute('INSERT INTO composerHeaders VALUES (?, ?, 1, 2, 0, 0, 1, 0, NULL, ?)',
                           (cid, wid, header_raw.decode()))
        refs = [{'bubbleId': 'bubble-user', 'type': 1}, {'bubbleId': 'bubble-assistant', 'type': bubble_type}]
        composer = {'composerId': cid, 'fullConversationHeadersOnly': refs, 'conversationMap': {}}
        composer_raw = (json.dumps(composer, ensure_ascii=False, indent=2) + '\n').encode()
        connection.execute('INSERT INTO cursorDiskKV VALUES (?, ?)', ('composerData:' + cid, composer_raw.decode()))
        user_raw = b'{ "bubbleId": "bubble-user", "type": 1, "text": "", "richText": "synthetic prompt" }\n'
        user_raw = user_raw.replace(b'"synthetic prompt"', json.dumps(question).encode())
        assistant_raw = (json.dumps({'bubbleId': 'bubble-assistant', 'type': bubble_type,
                                     'text': 'synthetic answer',
                                     'allThinkingBlocks': [{'type': 'thinking', 'text': 'private fixture'}]},
                                    ensure_ascii=False, separators=(',', ':')) + '\n').encode()
        connection.execute('INSERT INTO cursorDiskKV VALUES (?, ?)',
                           ('bubbleId:workspace-fixture:bubble-user', user_raw.decode()))
        if not missing_bubble:
            connection.execute('INSERT INTO cursorDiskKV VALUES (?, ?)',
                               ('bubbleId:workspace-fixture:bubble-assistant', assistant_raw.decode()))
        connection.commit()
        connection.close()
        workspace_dir = home / 'User' / 'workspaceStorage' / wid
        workspace_dir.mkdir(parents=True)
        (workspace_dir / 'workspace.json').write_text(json.dumps({'folder': 'file:///C%3A/Code/Test%20Project'}), encoding='utf-8')
        return home, database, cid, header_raw, composer_raw, user_raw, assistant_raw

    def test_source_snapshots_exact_associated_bubbles_and_parses_roles(self):
        with tempfile.TemporaryDirectory() as temp:
            home, database, cid, header_raw, composer_raw, user_raw, assistant_raw = self.fixture(Path(temp))
            before = hashlib.sha256(database.read_bytes()).digest()
            raw, project, title = CursorHistory.source(home, cid)
            self.assertEqual(project, Path('C:/Code/Test Project'))
            self.assertEqual(title, 'Synthetic Cursor fixture')
            self.assertEqual(hashlib.sha256(database.read_bytes()).digest(), before)
            with ZipFile(BytesIO(raw)) as archive:
                self.assertEqual(archive.read(CursorHistory._HEADER), header_raw)
                self.assertEqual(archive.read(CursorHistory._COMPOSER), composer_raw)
                self.assertEqual(archive.read('bubbles/000001.json'), user_raw)
                self.assertEqual(archive.read('bubbles/000002.json'), assistant_raw)
            self.assertEqual(CursorHistory.parse(raw, cid), (cid, [
                {'id': 'bubble-user', 'kind': 'message', 'role': 'user', 'text': 'synthetic prompt'},
                {'id': 'bubble-assistant', 'kind': 'message', 'role': 'assistant', 'text': 'synthetic answer'},
            ], 1, []))
            with self.assertRaisesRegex(ValueError, 'does not match'):
                CursorHistory.parse(raw, 'another-composer')

    def test_source_fails_when_composer_references_missing_bubble(self):
        with tempfile.TemporaryDirectory() as temp:
            home, _, cid, *_ = self.fixture(Path(temp), missing_bubble=True)
            with self.assertRaisesRegex(ValueError, 'missing bubble'):
                CursorHistory.source(home, cid)

    def test_parse_fails_on_unknown_bubble_type(self):
        with tempfile.TemporaryDirectory() as temp:
            home, _, cid, *_ = self.fixture(Path(temp), bubble_type=99)
            raw, _, _ = CursorHistory.source(home, cid)
            with self.assertRaisesRegex(ValueError, 'unsupported Cursor bubble type'):
                CursorHistory.parse(raw, cid)

    def test_composer_scoped_bubbles_take_precedence_over_legacy_keys(self):
        with tempfile.TemporaryDirectory() as temp:
            home, database, cid, *_ = self.fixture(Path(temp))
            connection = sqlite3.connect(database)
            connection.execute('INSERT INTO cursorDiskKV VALUES (?, ?)', (
                'bubbleId:composer-fixture:bubble-user',
                json.dumps({'bubbleId': 'bubble-user', 'type': 1, 'text': 'composer-scoped'})))
            connection.commit()
            connection.close()
            raw, _, _ = CursorHistory.source(home, cid)
            _, records, _, _ = CursorHistory.parse(raw, cid)
            self.assertEqual(records[0]['text'], 'composer-scoped')

    def test_workspace_path_traversal_is_rejected(self):
        self.assertIsNone(CursorHistory._project_from_workspace(Path('/tmp/cursor'), '../outside'))

    def test_header_workspace_identifier_resolves_file_uri_when_metadata_missing(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            result = CursorHistory._project_from_workspace(home, 'workspace-fixture', {
                'workspaceIdentifier': {'id': 'workspace-fixture', 'uri': {
                    'scheme': 'file', 'path': '/H:/Projects/Test'}}})
            self.assertEqual(result, Path('H:/Projects/Test'))
            mismatch = CursorHistory._project_from_workspace(home, 'workspace-fixture', {
                'workspaceIdentifier': {'id': 'other', 'uri': {
                    'scheme': 'file', 'path': '/H:/Projects/Test'}}})
            self.assertIsNone(mismatch)

    def test_same_bubble_id_in_two_composers_uses_each_composer_key(self):
        with tempfile.TemporaryDirectory() as temp:
            home, database, cid, *_ = self.fixture(Path(temp))
            connection = sqlite3.connect(database)
            other = 'composer-other'
            header = {'composerId': other, 'name': 'other'}
            composer = {'composerId': other, 'fullConversationHeadersOnly': [
                {'bubbleId': 'bubble-user', 'type': 1}]}
            connection.execute('INSERT INTO composerHeaders VALUES (?, ?, 1, 2, 0, 0, 1, 0, NULL, ?)',
                               (other, 'workspace-fixture', json.dumps(header)))
            connection.execute('INSERT INTO cursorDiskKV VALUES (?, ?)',
                               ('composerData:' + other, json.dumps(composer)))
            connection.execute('INSERT INTO cursorDiskKV VALUES (?, ?)',
                               ('bubbleId:' + other + ':bubble-user',
                                json.dumps({'composerId': other, 'bubbleId': 'bubble-user',
                                            'type': 1, 'text': 'other session'})))
            connection.commit()
            connection.close()
            raw, _, _ = CursorHistory.source(home, other)
            _, records, _, _ = CursorHistory.parse(raw, other)
            self.assertEqual(records[0]['text'], 'other session')

    def test_corrupt_composer_key_does_not_fall_back_to_workspace_key(self):
        with tempfile.TemporaryDirectory() as temp:
            home, database, cid, *_ = self.fixture(Path(temp))
            connection = sqlite3.connect(database)
            connection.execute('INSERT INTO cursorDiskKV VALUES (?, ?)',
                               ('bubbleId:' + cid + ':bubble-user', '{broken'))
            connection.commit()
            connection.close()
            with self.assertRaisesRegex(ValueError, 'invalid Cursor bubble'):
                CursorHistory.source(home, cid)

    def test_conflicting_or_multi_root_workspace_metadata_is_not_bound(self):
        with tempfile.TemporaryDirectory() as temp:
            home, _, _, *_ = self.fixture(Path(temp))
            header = {'workspaceIdentifier': {'id': 'workspace-fixture', 'uri': {
                'scheme': 'file', 'path': '/C:/Different'}}}
            self.assertIsNone(CursorHistory._project_from_workspace(home, 'workspace-fixture', header))
            workspace = home / 'User' / 'workspaceStorage' / 'workspace-fixture' / 'workspace.json'
            workspace.write_text(json.dumps({'folder': 'file:///C:/Code/Test%20Project',
                                              'workspace': 'file:///C:/multi.code-workspace'}),
                                 encoding='utf-8')
            self.assertIsNone(CursorHistory._project_from_workspace(home, 'workspace-fixture'))

    def test_invalid_workspace_identifiers_do_not_resolve(self):
        for workspace_id in ('../outside', 'nested/id', 'bad\\id', '.', '..', 'bad.'):
            with self.subTest(workspace_id=workspace_id):
                self.assertIsNone(CursorHistory._project_from_workspace(Path('/tmp/cursor'), workspace_id))

    def test_old_composer_without_conversation_head_still_exports(self):
        with tempfile.TemporaryDirectory() as temp:
            home, database, cid, *_ = self.fixture(Path(temp))
            connection = sqlite3.connect(database)
            row = connection.execute('SELECT value FROM cursorDiskKV WHERE key = ?',
                                     ('composerData:' + cid,)).fetchone()
            composer = json.loads(row[0])
            composer.pop('conversationState', None)
            connection.execute('UPDATE cursorDiskKV SET value = ? WHERE key = ?',
                               (json.dumps(composer), 'composerData:' + cid))
            connection.commit()
            connection.close()
            assets = {}
            raw, _, _ = CursorHistory.source(home, cid, assets=assets)
            self.assertEqual(CursorHistory.parse(raw, cid)[0], cid)
            from cursor_archive import state_report
            self.assertEqual(state_report(assets)['issues'].get('no-head'), 1)


if __name__ == '__main__':
    unittest.main()

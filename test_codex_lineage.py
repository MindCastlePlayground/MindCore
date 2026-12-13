import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from uuid import uuid4

from session_flow import SessionFlow
from mindcore import Codex, PortableMigration


def test_copied_index_never_resumes_a_thread_in_another_profile(tmp_path):
    home = tmp_path / 'isolated'
    home.mkdir()
    path = tmp_path / 'isolated-old' / 'sessions' / 'rollout.jsonl'
    path.parent.mkdir(parents=True)
    session = str(uuid4())
    initial = make_thread(session, 'original')
    path.write_bytes(initial)
    assert Codex.rollout_path(path.parent.parent, str(path)) == path.resolve()
    args = SimpleNamespace(codex_home=home, timeout=1)
    thread = {'status': {'type': 'idle'}, 'path': str(path), 'cwd': str(tmp_path)}
    with patch.object(Codex, '__init__', return_value=None), patch.object(Codex, '__enter__') as enter, \
            patch.object(Codex, '__exit__', return_value=False):
        server = enter.return_value
        server.read.return_value = thread
        with pytest.raises(ValueError, match='其他配置'):
            PortableMigration.codex_source(home, session, 1)
        with pytest.raises(ValueError, match='其他配置'):
            delta = {'format': SessionFlow.HANDOFF, 'records': []}
            PortableMigration.return_to_codex(args, tmp_path, initial, session, delta, 'unused')
        server.call.assert_not_called()
    assert path.read_bytes() == initial


def make_thread(sid, label, start=0, parent=None, size=0):
    meta = {'id': sid}
    if parent:
        meta['history_base'] = {'thread_id': parent, 'end_byte_offset': size, 'end_ordinal_exclusive': start}
    events = [{'ordinal': start, 'type': 'session_meta', 'payload': meta},
              {'ordinal': start + 1, 'type': 'response_item', 'payload':
               {'type': 'message', 'role': 'user', 'content': label}}]
    return b''.join(json.dumps(event).encode() + b'\n' for event in events)


def test_parent_prefixes_and_offline_replay(tmp_path):
    a, b, c = (str(uuid4()) for _ in range(3))
    parent = make_thread(a, 'root')
    child = make_thread(b, 'branch-1', 2, a, len(parent))
    tip = make_thread(c, 'branch-2', 4, b, len(child))
    refs = {a: parent + b'{"type":"compacted","payload":{"message":"later"}}\n', b: child}
    out = tmp_path / 'snapshot'
    capture = SessionFlow.capture_raw(tip, 'codex-desktop', out, codex_parent=refs.__getitem__)
    assert [r['text'] for r in capture['records']] == ['root', 'branch-1', 'branch-2']
    assert capture['native_session_id'] == c
    assert SessionFlow.verify(out / 'session.json') == capture
    assert (out / 'native.jsonl').read_bytes() == tip
    assert (out / 'parent-1.jsonl').read_bytes() == parent
    (out / 'parent-0.jsonl').write_bytes(parent)
    with pytest.raises(ValueError, match='校验失败'):
        SessionFlow.verify(out / 'session.json')


def test_resume_branch_uses_only_the_inherited_part_of_the_parent(tmp_path):
    parent, child = str(uuid4()), str(uuid4())
    initial = make_thread(parent, 'at fork')
    paths = {sid: tmp_path / (sid + '.jsonl') for sid in (parent, child)}
    paths[parent].write_bytes(initial + b'{"type":"compacted","payload":{"message":"not inherited"}}\n')
    paths[child].write_bytes(make_thread(child, 'returned', 2, parent, len(initial)))
    def source(home, sid, timeout, *, profile):
        assert home == tmp_path and profile == {'command': 'fixture'}
        return paths[sid], tmp_path, None
    with patch.object(PortableMigration, 'codex_source', side_effect=source):
        rows = PortableMigration.target_history(
            {'provider': 'codex', 'threadId': child},
            {'targetHome': str(tmp_path), 'project': str(tmp_path)}, 60,
            resume_profile={'command': 'fixture'})
    assert [r['text'] for r in rows] == ['at fork', 'returned']


def test_missing_or_inconsistent_parent_never_migrates_partial_thread(tmp_path):
    a, b = str(uuid4()), str(uuid4())
    parent = make_thread(a, 'root')
    tip = make_thread(b, 'branch', 2, a, len(parent))
    out = tmp_path / 'snapshot'
    with pytest.raises(ValueError, match='--session'):
        SessionFlow.capture_raw(tip, 'codex', out)
    with pytest.raises(ValueError, match='不匹配'):
        SessionFlow.capture_raw(tip, 'codex', out, codex_parent=lambda _: parent[:-5])
    with pytest.raises(ValueError, match='引用循环'):
        SessionFlow.capture_raw(make_thread(b, 'loop', 2, b, 90), 'codex', out, codex_parent=lambda _: tip)
    assert not out.exists()

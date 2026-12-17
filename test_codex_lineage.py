import hashlib
import json
import codex_lineage
import codex_turns
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from uuid import uuid4

from session_flow import SessionFlow
from mindskiff import Codex, PortableMigration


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


def test_display_events_only_match_the_original_injected_messages(tmp_path):
    session = str(uuid4())
    original = make_thread(session, 'base')
    path = tmp_path / 'test.jsonl'
    rows = [('user', 'Question'), ('assistant', 'First'), ('assistant', 'Second')]
    injected = b''.join(json.dumps({
        'ordinal': i, 'type': 'response_item', 'payload': {
            'type': 'message', 'role': role, 'content': [{
                'type': 'input_text' if role == 'user' else 'output_text', 'text': text}]
        }}).encode() + b'\n' for i, (role, text) in enumerate(rows, 2))
    base = original + injected
    path.write_bytes(base)
    result = codex_turns.append(path, base, session, rows)
    suffix = result[len(original):]
    seen = []
    assert PortableMigration.codex_return_suffix(suffix, session, len(rows), seen) == rows
    assert len(seen) == 1 and seen[0][1] == 3
    assert SessionFlow.projection(base, 'codex') == SessionFlow.projection(result, 'codex')
    changed = injected + result[len(base):].replace(b'Second', b'Other')
    for forged in (changed, suffix.rsplit(b'\n', 2)[0], suffix.replace(session.encode(), b'unrelated')):
        with pytest.raises(ValueError, match='回迁轮次'):
            PortableMigration.codex_return_suffix(forged, session)
    with pytest.raises(ValueError, match='变化'):
        codex_turns.append(path, base, session, rows)
    assert path.read_bytes() == result
    with pytest.raises(ValueError, match='分页日志'):
        codex_turns.validate_source(original, str(uuid4()))
    for incomplete in (rows[:1], rows[1:], rows + rows[:1]):
        with pytest.raises(ValueError):
            codex_turns.groups(incomplete)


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


def test_fork_cutoff_does_not_discard_injections_or_inherit_later_turns():
    parent, child = str(uuid4()), str(uuid4())
    original = make_thread(parent, 'baseline') + (
        b'{"ordinal":2,"type":"event_msg","payload":{"type":"task_complete","turn_id":"t1"}}\n')
    assert codex_lineage.completed_tip(original) == 't1'
    later = original + b'{"ordinal":3,"type":"response_item","payload":{"type":"reasoning"}}\n'
    assert codex_lineage.completed_tip(later) is None
    expected = [hashlib.sha256(original).hexdigest()]
    correct = make_thread(child, 'answer', 3, parent, len(original))
    assert codex_lineage.verify_fork(correct, child, lambda _: later, parent, expected) == original
    for unexpected in (make_thread(child, 'wrong cutoff', 4, parent, len(later)),
                       make_thread(child, 'no lineage')):
        with pytest.raises(ValueError, match='历史边界'):
            codex_lineage.verify_fork(unexpected, child, lambda _: later, parent, expected)
    with pytest.raises(ValueError, match='历史边界'):
        codex_lineage.verify_fork(correct, child, lambda _: later.replace(b'baseline', b'changed!'), parent, expected)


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


def test_previously_injected_tip_only_inherits_exact_cumulative_prefix():
    parent = str(uuid4())
    def message(text):
        return json.dumps({'type': 'response_item', 'payload': {'type': 'message', 'role': 'user',
                          'content': [{'type': 'input_text', 'text': text}]}}).encode() + b'\n'
    baseline = make_thread(parent, 'start') + message('prior handoff')
    delta = {'records': [SessionFlow.row('1', 'user', 'first'), SessionFlow.row('2', 'user', 'second')]}
    count = PortableMigration.codex_inherited_count
    assert count(baseline, baseline + message('first'), parent, delta) == 1
    both = baseline + message('first') + message('second')
    assert count(baseline, both, parent, delta) == 2
    with pytest.raises(ValueError, match='迁出前历史'):
        count(baseline, both.replace(b'start', b'edit'), parent, delta)
    for changed in (baseline + message('second'), both + message('independent edit')):
        with pytest.raises(ValueError, match='另有新增内容'):
            count(baseline, changed, parent, delta)


def test_codex_abort_notice_preserves_native_bytes_user_text_and_old_receipts(tmp_path):
    sid = str(uuid4())
    notice = {'type': 'response_item', 'payload': {'type': 'message', 'role': 'user',
              'content': [{'type': 'input_text', 'text': '<turn_aborted>interrupted</turn_aborted>'}],
              'internal_chat_message_metadata_passthrough': {
                  'content_item_kinds': ['generic.turn_aborted'],
                  'content_item_metadata': [{'provenance': {'type': 'harness', 'hook': False}}]}}}
    actual = {**notice, 'metadata': {'client_authored': True}}
    rows = [notice, {'type': 'event_msg', 'payload': {'type': 'turn_aborted'}}, actual]
    raw = make_thread(sid, 'start') + b''.join(json.dumps(row).encode() + b'\n' for row in rows)
    old = SessionFlow.capture_raw(raw, 'codex', tmp_path / 'old',
                                  codex_version=SessionFlow.CODEX_BEFORE_ABORT_FILTER)
    current = SessionFlow.capture_raw(raw, 'codex', tmp_path / 'new')
    assert 'codex_projection' not in old and current['codex_projection'] == SessionFlow.CODEX_PROJECTION
    assert len(old['records']) == 3 and current['records'] == [old['records'][0], old['records'][2]]
    path = tmp_path / 'old/session.json'
    assert SessionFlow.verify(path)['records'] == old['records']
    assert SessionFlow.verify(path, current=True)['records'] == current['records']
    assert (tmp_path / 'new/native.jsonl').read_bytes() == raw
    receipt = {'provider': 'codex', 'threadId': sid}
    with patch.object(PortableMigration, 'codex_source', return_value=(tmp_path / 'new/native.jsonl', tmp_path, None)):
        locator = {'targetHome': str(tmp_path)}
        assert PortableMigration.target_history(receipt, locator, 1) == old['records']
        locator['codexProjection'] = SessionFlow.CODEX_PROJECTION
        assert PortableMigration.target_history(receipt, locator, 1) == current['records']


def test_imported_assistant_opening_preserves_old_projection_and_real_user_messages(tmp_path):
    sid = str(uuid4())
    note = SessionFlow.codex_opening('Hello')
    def transcript(turn='external-import-turn-1', greeting='Hello'):
        events = [{'type': 'session_meta', 'payload': {'id': sid}},
                  {'type': 'event_msg', 'payload': {'type': 'task_started', 'turn_id': turn}}]
        for role, text in [('user', note), ('assistant', greeting), ('user', note), ('assistant', 'Hello')]:
            events.append({'type': 'response_item', 'payload': {'type': 'message', 'role': role,
                           'content': [{'type': 'input_text' if role == 'user' else 'output_text', 'text': text}]}})
        return b''.join(json.dumps(event).encode() + b'\n' for event in events)

    raw = transcript()
    old = SessionFlow.capture_raw(raw, 'codex', tmp_path / 'old', codex_version=4)
    current = SessionFlow.capture_raw(raw, 'codex', tmp_path / 'new')
    assert [row['text'] for row in current['records']] == ['Hello', note, 'Hello']
    assert old['records'][1:] == current['records']
    assert SessionFlow.verify(tmp_path / 'old/session.json')['records'] == old['records']
    assert SessionFlow.verify(tmp_path / 'old/session.json', current=True)['records'] == current['records']
    assert (tmp_path / 'new/native.jsonl').read_bytes() == raw
    for alternate in (transcript('regular'), transcript(greeting='Other')):
        assert len(SessionFlow.parse('codex', alternate)[1]) == 4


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

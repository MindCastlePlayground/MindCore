"""Offline checks for continuous dispatch and durable paid-route deduplication."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sqlite3
from threading import Barrier, Event
from unittest.mock import patch

from agent_matrix import continuation_model, matrix, render
from receipt_matrix import checkpoint, routes, schedule, worker


def test_busy_temporary_file_retries_cleanup_without_replaying_the_model(tmp_path):
    def completed(*_):
        for _ in range(2):
            print('{"step": "recall"}')
    with (patch('receipt_matrix.tempfile.TemporaryDirectory') as temporary,
          patch('receipt_matrix.time.sleep'), patch('receipt_matrix.run_case', side_effect=completed) as run):
        temporary.return_value.name = str(tmp_path)
        temporary.return_value.cleanup.side_effect = [PermissionError(), None]
        error, _, turns = worker(tmp_path, {}, 'marker', ('dsh', 'grok-app'))
        assert (error, turns) == ('', 2)
        assert temporary.return_value.cleanup.call_count == 2
        run.assert_called_once()


def test_local_matrix_requires_two_real_turns_and_matching_model(tmp_path):
    path = tmp_path / 'checks.sqlite'
    names = ['grok-ide', 'grok-app', 'opencode', 'dsh', 'gemini-app', 'agy', 'kimi-code', 'codex']
    with patch('agent_matrix.RECEIPT_DB', path), patch('agent_matrix.inventory', return_value=dict.fromkeys(names)):
        assert not matrix('opencode', 'dsh', local=True)[0]['migration_resume_replay']
        assert not path.exists()
        with closing(sqlite3.connect(path)) as db, db:
            checkpoint(db)
            for src, dst, status, turns, model in [
                    ('opencode', 'dsh', 'passed', 2, continuation_model('dsh')),
                    ('grok-ide', 'grok-app', 'passed', 2, continuation_model('grok-app')),
                    ('gemini-app', 'agy', 'passed', 2, 'native'),
                    ('kimi-code', 'dsh', 'failed', 2, continuation_model('dsh')),
                    ('kimi-code', 'agy', 'passed', 1, 'native'),
                    ('kimi-code', 'codex', 'passed', 2, 'unexpected')]:
                db.execute("INSERT INTO checks VALUES (?,?,?,?,1797140330,10,?,'')", (src,dst,status,model,turns))
        rows = matrix(local=True)
        tested = {(row['source'], row['target']): row['migration_resume_replay'] for row in rows
                  if (row['migration_resume_replay'] or {}).get('evidence') == 'local-checkpoint'}
        assert len(tested) == 3
        assert tested['opencode', 'dsh']['return_delivery'] == 'queued'
        assert tested['grok-ide', 'grok-app']['return_branch'] is None
        assert tested['grok-ide', 'grok-app']['return_batches'] == 1
        assert tested['gemini-app', 'agy']['return_delivery'] == 'read-only'
        assert set(tested) <= set(routes(rows))
        assert not matrix('opencode', 'dsh')[0]['migration_resume_replay']
        assert '测试网关·原队列' in render(rows)


def test_selection_excludes_prior_evidence_and_unavailable_targets():
    rows = [dict(source='s', target=target, migration_resume_via=via, migration_resume_replay=evidence)
            for target, via, evidence in [('done', ['cli'], {'turns': 2}), ('new', ['cli'], None),
                                          ('manual', [], None)]]
    assert routes(rows) == [('s', 'new')]
    assert routes(rows, ['another']) == []
    assert routes(rows, targets=['done']) == []


def test_next_route_starts_without_waiting_for_slowest_worker(tmp_path):
    db_path = tmp_path / 'test.sqlite'
    work = [('a', 'slow'), ('b', 'fast'), ('c', 'slow'), ('d', 'next')]
    released = Event()
    calls = []

    def run(pair):
        calls.append(pair)
        if pair == work[0]:
            assert released.wait(5)
        if pair == work[-1]:
            released.set()
        return '', .1, 2

    with closing(sqlite3.connect(db_path)) as db, ThreadPoolExecutor(2) as executor:
        assert checkpoint(db) == {}
        assert schedule(db, work, executor, run, 2) == 0
        assert calls.index(work[-1]) < calls.index(work[2])
    with closing(sqlite3.connect(db_path)) as db, ThreadPoolExecutor(2) as executor:
        assert checkpoint(db) == dict.fromkeys(work, 'passed')
        assert schedule(db, work, executor, run, 2, retry=True) == 0
        assert len(calls) == 4


def test_zcode_can_use_two_independent_profiles_without_another_launch():
    slots = Barrier(2, timeout=5)
    def check(pair):
        slots.wait()
        return '', .1, 2
    pending = [('s1', 'zcode'), ('s2', 'zcode')]
    with closing(sqlite3.connect(':memory:')) as db, ThreadPoolExecutor(2) as executor:
        checkpoint(db)
        assert schedule(db, pending, executor, check, 2) == 0
        assert checkpoint(db) == dict.fromkeys(pending, 'passed')


def test_failure_is_local_and_retries_are_explicit():
    work = [('a', 'agy'), ('b', 'agy-desktop'), ('c', 'agy'), ('d', 'aider')]
    with closing(sqlite3.connect(':memory:')) as db, ThreadPoolExecutor(2) as executor:
        checkpoint(db)
        def run(pair):
            return ('error' if pair[1].startswith('agy') else '', .1, 0)
        assert schedule(db, work, executor, run, 2) == 1
        assert checkpoint(db) == {work[0]: 'failed', work[1]: 'failed', work[-1]: 'passed'}
        calls = []
        def fixed(pair):
            calls.append(pair)
            return '', .1, 2
        schedule(db, work[:2], executor, fixed, 2)
        assert calls == []
        assert schedule(db, work[:3], executor, fixed, 2, retry=True) == 0
        assert checkpoint(db) == dict.fromkeys(work, 'passed')
        assert calls == work[:3]

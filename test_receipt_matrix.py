"""Offline checks for continuous dispatch and durable paid-route deduplication."""

from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import closing
import sqlite3
from threading import Barrier, Event
from unittest.mock import patch

from agent_matrix import continuation_model, matrix, render
from receipt_matrix import checkpoint, initialize_worker, routes, run_pair, schedule, worker


def test_timeout_keeps_worker_database_until_cancel_is_acknowledged():
    from test_receipt_replay import cancel_and_wait
    from unittest.mock import Mock
    jobs = Mock()
    jobs.cancel.return_value = {'status': 'running'}
    jobs.snapshot.side_effect = [{'status': 'running'}, {'status': 'cancelled'}]
    with patch('test_receipt_replay.time.sleep'):
        cancel_and_wait(jobs, 'test')
    jobs.cancel.assert_called_once_with('test')
    assert jobs.snapshot.call_count == 2


def _offline_process(root, pool, marker):
    import receipt_matrix

    def offline_case(case, origins, code, source, target):
        assert case.parent == root and case.is_dir() and not any(case.iterdir())
        assert origins is pool and code == marker and origins[source] == target
        (case / 'isolated').touch()
        for _ in range(2):
            print('{"step": "recall"}')

    receipt_matrix.run_case = offline_case
    initialize_worker(root, pool, marker)


def test_process_reuses_fixtures_but_isolates_each_route(tmp_path):
    pairs = [('a', 'codex'), ('b', 'agy')]
    with ProcessPoolExecutor(1, initializer=_offline_process, initargs=(tmp_path, dict(pairs), 'demo')) as pool:
        results = list(pool.map(run_pair, pairs, timeout=30))
    assert [(error, turns) for error, _, turns in results] == [('', 2), ('', 2)]
    assert not list(tmp_path.glob('case-*'))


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
    names = ['grok-ide', 'grok-app', 'opencode', 'dsh', 'gemini-app', 'agy', 'kimi-code', 'codex', 'claude-code']
    with patch('agent_matrix.RECEIPT_DB', path), patch('agent_matrix.inventory', return_value=dict.fromkeys(names)):
        assert not matrix('opencode', 'dsh', local=True)[0]['migration_resume_replay']
        assert not path.exists()
        with closing(sqlite3.connect(path)) as db, db:
            checkpoint(db)
            for src, dst, status, turns, model in [
                    ('opencode', 'dsh', 'passed', 2, continuation_model('dsh')),
                    ('grok-ide', 'grok-app', 'passed', 2, continuation_model('grok-app')),
                    ('gemini-app', 'agy', 'passed', 2, 'native'),
                    ('gemini-app', 'codex', 'passed', 2, 'gpt-6-luna'),
                    ('gemini-app', 'claude-code', 'passed', 2, 'claude-opus-5-5'),
                    ('gemini-app', 'dsh', 'passed', 2, 'gpt-6-luna'),
                    ('kimi-code', 'dsh', 'failed', 2, continuation_model('dsh')),
                    ('kimi-code', 'agy', 'passed', 1, 'native'),
                    ('kimi-code', 'codex', 'passed', 2, 'unexpected')]:
                db.execute("INSERT INTO checks VALUES (?,?,?,?,1797140330,10,?,'')", (src,dst,status,model,turns))
        rows = matrix(local=True)
        tested = {(row['source'], row['target']): row['migration_resume_replay'] for row in rows
                  if (row['migration_resume_replay'] or {}).get('evidence') == 'local-checkpoint'}
        assert len(tested) == 5
        assert tested['gemini-app', 'claude-code']['inference_via'] == 'native'
        native = tested['gemini-app', 'codex']
        assert native['scope'] == 'native-profile-background'
        assert native['inference_via'] == 'native' and native['continuation_model'] == 'gpt-6-luna'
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


def test_shared_go_limit_leaves_unstarted_routes_pending_and_native_running(tmp_path):
    import go_provider
    work = [('a', 'dsh'), ('b', 'codex'), ('c', 'agy'), ('d', 'zcode')]

    def gateway(*args):
        try:
            go_provider.complete('synthetic')
        except go_provider.RateLimited:
            raise RuntimeError('worker') from None

    with (patch('receipt_matrix.run_case', side_effect=gateway),
          patch.object(go_provider, 'complete', side_effect=go_provider.RateLimited('123'))):
        result = worker(tmp_path, {}, 'marker', work[0])
    assert result[0] == 'Go HTTP 429 retry-after=123s'
    with closing(sqlite3.connect(':memory:')) as db, ThreadPoolExecutor(1) as executor:
        checkpoint(db)
        def run(pair):
            return result if pair == work[0] else ('', .1, 2)
        assert schedule(db, work, executor, run, 1) == 1
        assert checkpoint(db) == {work[0]: 'failed', work[2]: 'passed'}
        calls = []
        def passed(pair):
            calls.append(pair)
            return '', .1, 2
        assert schedule(db, work, executor, passed, 1, retry=True) == 1
        assert not calls
        assert schedule(db, [work[1]], executor, passed, 1, native_profile=True) == 0
        assert calls == [work[1]]
        with patch('receipt_matrix.time.time', return_value=10**10):
            assert schedule(db, work, executor, passed, 1, retry=True) == 0
        assert calls == [work[1], work[0], work[3]]


def test_timed_resume_runs_native_first_and_only_releases_unclaimed_pairs():
    work = [('a', 'dsh'), ('b', 'codex'), ('c', 'agy'), ('d', 'aider')]
    calls, sleeps = [], []
    clock = [100.]

    def sleep(delay):
        sleeps.append(delay)
        clock[0] += delay

    def run(pair):
        calls.append((pair, clock[0]))
        if pair == work[0]:
            return 'Go HTTP 429 retry-after=20s', .1, 1
        return '', .1, 2

    with (closing(sqlite3.connect(':memory:')) as db, ThreadPoolExecutor(1) as executor,
          patch('receipt_matrix.time.time', lambda: clock[0]),
          patch('receipt_matrix.time.monotonic', lambda: clock[0]),
          patch('receipt_matrix.time.sleep', sleep)):
        checkpoint(db)
        assert schedule(db, work, executor, run, 1, retry=True, wait_deadline=140) == 1
        assert sleeps == [20]
        assert calls[:2] == [(work[0], 100), (work[2], 100)]
        assert sorted(calls[2:]) == [(work[1], 120), (work[3], 120)]
        assert checkpoint(db) == {work[0]: 'failed', **dict.fromkeys(work[1:], 'passed')}


def test_cooldown_extension_respects_wait_window_and_never_claims_early():
    from receipt_matrix import hold_go
    with (closing(sqlite3.connect(':memory:')) as db, ThreadPoolExecutor(1) as executor,
          patch('receipt_matrix.time.time', side_effect=[100, 100, 100, 400]),
          patch('receipt_matrix.time.monotonic', return_value=100),
          patch('receipt_matrix.time.sleep', side_effect=lambda _: hold_go(db, 2000)) as pause):
        checkpoint(db)
        hold_go(db, 450)
        assert schedule(db, [('s', 'dsh')], executor, None, 1, wait_deadline=500) == 1
        pause.assert_called_once_with(300)
        assert not checkpoint(db)


def test_waiting_runner_does_not_retry_another_runners_new_failure():
    with closing(sqlite3.connect(':memory:')) as db, ThreadPoolExecutor(1) as executor:
        checkpoint(db)
        db.execute("INSERT INTO checks VALUES ('s','dsh','failed','model',110,1,0,'error')")
        calls = []
        assert schedule(db, [('s', 'dsh')], executor, calls.append, 1,
                        retry=True, retry_before=100) == 1
        assert not calls
        assert db.execute('SELECT started FROM checks').fetchone() == (110,)


def test_pool_errors_drain_live_jobs_without_stranding_claims():
    work = [('s', 'dsh'), ('s', 'agy'), ('s', 'codex'), ('s', 'aider')]
    with closing(sqlite3.connect(':memory:')) as db, ThreadPoolExecutor(3) as executor:
        checkpoint(db)
        def run(pair):
            if pair == work[1]:
                raise ValueError('private detail')
            return '', .1, 2
        submit = executor.submit
        def limited(fn, pair):
            if pair == work[2]:
                raise RuntimeError('private detail')
            return submit(fn, pair)
        with patch.object(executor, 'submit', side_effect=limited):
            assert schedule(db, work, executor, run, 3) == 1
        assert checkpoint(db) == {work[0]: 'passed', work[1]: 'failed', work[2]: 'failed'}
        assert {r[0] for r in db.execute('SELECT error FROM checks')} == {
            '', 'worker/ValueError', 'submit/RuntimeError'}

"""Offline checks for continuous dispatch and durable paid-route deduplication."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sqlite3
from threading import Event

from receipt_matrix import checkpoint, routes, schedule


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
        schedule(db, work, executor, run, 2, retry=True)
        assert len(calls) == 4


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

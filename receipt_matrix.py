"""Run real two-turn receipt checks continuously. Default is a non-billable plan."""

import argparse
from collections import Counter, deque
from concurrent.futures import ProcessPoolExecutor, wait, FIRST_COMPLETED
from contextlib import ExitStack, closing, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import secrets
import sqlite3
import sys
import tempfile
import time
import traceback

from agent_matrix import matrix
from live_acceptance import ROOT
from mindcore import PortableMigration
from session_flow import SessionFlow
from test_compact_matrix import invoke
from test_receipt_replay import isolated_target, turns

DEFAULT_DB = ROOT / '.mindcore' / 'receipt-matrix.sqlite'
NATIVE = {'agy', 'agy-desktop'}
CODEX = {'codex', 'codex-desktop'}


def via(target):
    if target in NATIVE:
        return 'native'
    return 'opencode-go/' + ('gpt-6-luna' if target in CODEX else 'kimi-k3')


def routes(rows, sources=(), targets=()):
    pairs = [(r['source'], r['target']) for r in rows
             if r['migration_resume_via'] and not r['migration_resume_replay']
             and (not sources or r['source'] in sources) and (not targets or r['target'] in targets)]
    # Rotate the first source for each client so a broken reader is detected early.
    a = list(dict.fromkeys(s for s, t in pairs))
    b = list(dict.fromkeys(t for s, t in pairs))
    return sorted(pairs, key=lambda pair: (a.index(pair[0]) - b.index(pair[1]) - 1) % len(a))


def run_case(root, pool, marker, source, target):
    from receipt_sources import Source
    origin = Source(pool, source, root)
    project = pool['project']
    home = root / {'agy-desktop': 'antigravity', 'workbuddy': 'profile/.workbuddy',
                   'zcode': 'profile/.zcode'}.get(target, 'target')
    app = target == 'grok-app'
    agent = 'agy' if target == 'agy-desktop' else target
    model = None if target in NATIVE or app else via(target)
    writable = source not in ('gemini-app', 'trae-ide')
    with ExitStack() as stack:
        if not app:
            server, model, config, env = stack.enter_context(isolated_target(root, home, target, marker, model))
        options = ['--model', model] if target in CODEX | {'opencode', 'opencode-desktop', 'zcode'} else []
        invoke('transfer', '--from', source, *origin.address, '--to', target, '--target-home', home,
               '--project', project, '--backup-dir', root, '--codex-home', root / 'codex',
               '--opencode-cli', pool['cli'], *options)
        migration, = root.glob('transfer-*')
        receipt = json.loads((migration / 'target.json').read_bytes())
        point = receipt['returnPoint' if writable else 'resumePoint']
        initial = PortableMigration.target_history(receipt, point, 60)
        expected = [(r['role'], r['text']) for r in pool['origins'][source]['rows']]
        assert [(r['role'], r['text']) for r in initial] == expected
        assert marker in initial[0]['text']
        assert SessionFlow.verify(migration / 'source/session.json')['native_session_id'] == origin.session
        origin.unchanged()
        if app:
            from receipt_app_fixture import app_target
            server = stack.enter_context(app_target(root, project, home, receipt, initial, marker))
            config = env = None
        for index, current in turns(root, project, migration, receipt, point, initial, marker,
                                    agent, model, server, config, env):
            delta = current[len(initial):]
            if not writable:
                assert 'returnPoint' not in receipt
                origin.unchanged()
            elif not app:
                origin.check_return(migration, delta)
        assert index == 2
    if app and writable:
        origin.check_return(migration, delta)


def worker(root, pool, marker, pair):
    start = time.monotonic()
    error = ''
    with redirect_stdout(StringIO()) as output:
        try:
            with tempfile.TemporaryDirectory(dir=root, prefix='case-') as folder:
                run_case(Path(folder), pool, marker, *pair)
        except Exception as exc:
            frame = traceback.extract_tb(exc.__traceback__)[-1]
            error = f'{type(exc).__name__}@{Path(frame.filename).name}:{frame.lineno}'
            if isinstance(exc, RuntimeError) and str(exc) in ('worker', 'enqueue'):
                error += '/' + str(exc)
        completed = output.getvalue().count('"step": "recall"')
    return error, round(time.monotonic() - start, 2), completed


def checkpoint(db):
    db.execute("""CREATE TABLE IF NOT EXISTS checks (
        src TEXT, dst TEXT, status TEXT, model TEXT, started REAL, seconds REAL,
        turns INTEGER, error TEXT, PRIMARY KEY (src,dst))""")
    return {(a, b): status for a, b, status in db.execute('SELECT src,dst,status FROM checks')}


def progress(db, selected):
    selected = set(selected)
    statuses = Counter()
    busy, turns_done, first, end = 0, 0, None, 0
    for src, dst, state, start, seconds, turns_count, reason in db.execute(
            'SELECT src,dst,status,started,seconds,turns,error FROM checks ORDER BY started'):
        if (src, dst) not in selected:
            continue
        statuses[state] += 1
        if state == 'failed':
            print(f'failed {src}->{dst} completed_turns={turns_count} {reason}')
        if state == 'passed':
            busy += seconds
            turns_done += turns_count
        first = start if first is None else first
        end = max(end, start + seconds)
    elapsed = (time.time() if statuses['running'] else end) - first if first else 0
    print(f'passed={statuses["passed"]} verified_turns={turns_done} active={statuses["running"]} '
          f'failed={statuses["failed"]} unclaimed={len(selected)-statuses.total()} '
          f'elapsed={elapsed:.1f}s passed_work={busy:.1f}s', flush=True)
    return statuses


def schedule(db, pending, executor, submit, workers, *, retry=False):
    # Hold only live work in the executor. A slow client cannot stall the next free slot.
    todo, active = deque(pending), {}
    streak, blocked = Counter(), set()
    done = failures = 0
    busy_seconds = 0
    total = len(todo)
    started = time.monotonic()
    while todo or active:
        busy = {pair[1] for pair in active.values()}
        for _ in range(len(todo)):
            if len(active) >= workers:
                break
            pair = todo.popleft()
            src, dst = pair
            lane = 'agy' if dst in NATIVE else dst
            if lane in blocked:
                continue
            if dst in busy or (dst in NATIVE and busy & NATIVE):
                todo.append(pair)
                continue
            with db:
                claim = db.execute("""INSERT INTO checks VALUES (?,?,'running',?,?,0,0,'')
                    ON CONFLICT(src,dst) DO UPDATE SET status='running',started=excluded.started,
                    model=excluded.model,seconds=0,turns=0,error=''
                    WHERE checks.status='failed' AND ?""", (src, dst, via(dst), time.time(), retry))
            if not claim.rowcount:
                continue
            active[executor.submit(submit, pair)] = pair
            busy.add(dst)
        if not active:
            break
        ready, _ = wait(active, timeout=30, return_when=FIRST_COMPLETED)
        if not ready:
            print(f'{done}/{total} active={list(active.values())} elapsed={time.monotonic()-started:.0f}s', flush=True)
        for job in ready:
            src, dst = active.pop(job)
            error, seconds, completed = job.result()
            busy_seconds += seconds
            status = 'failed' if error else 'passed'
            with db:
                db.execute('UPDATE checks SET status=?,seconds=?,turns=?,error=? WHERE src=? AND dst=?',
                           (status, seconds, completed, error, src, dst))
            done += 1
            failures += bool(error)
            lane = 'agy' if dst in NATIVE else dst
            streak[lane] = streak[lane] + 1 if error else 0
            if streak[lane] >= 2:
                blocked.add(lane)
                print(f'holding {lane} after consecutive failures', flush=True)
            elapsed = time.monotonic() - started
            print(f'{done}/{total} {src}->{dst} {status} {seconds}s {error} '
                  f'elapsed={elapsed:.1f}s work={busy_seconds:.1f}s', flush=True)
    elapsed = time.monotonic() - started
    print(f'passed={done-failures} failed={failures} deferred={total-done} elapsed={elapsed:.1f}s', flush=True)
    return 0 if done == total and not failures else 1


def main():
    from functools import partial
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-billable', action='store_true')
    parser.add_argument('--workers', type=int, choices=range(1, 9), default=6)
    parser.add_argument('--source', action='append')
    parser.add_argument('--target', action='append')
    parser.add_argument('--retry-failed', action='store_true')
    parser.add_argument('--state', type=Path, default=DEFAULT_DB)
    args = parser.parse_args()
    if not __debug__:
        parser.error('assertions must be enabled')
    all_rows = matrix(local=True)
    selected = routes(all_rows, args.source, args.target)
    if (args.source or args.target) and not selected and not any(
            r['migration_resume_via'] and (not args.source or r['source'] in args.source)
            and (not args.target or r['target'] in args.target) for r in all_rows):
        parser.error('no matching installed receipt routes')
    args.state.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(args.state, timeout=30)) as db:
        known = checkpoint(db)
        pending = [pair for pair in selected if pair not in known or
                   (args.retry_failed and known[pair] == 'failed')]
        print(f'eligible={sum(bool(r["migration_resume_via"]) for r in all_rows)} '
              f'selected={len(selected)} pending={len(pending)} '
              f'checkpoints={dict(Counter(known[p] for p in selected if p in known))} '
              f'max_turns={len(pending)*2} workers={args.workers}', flush=True)
        if not args.run_billable:
            progress(db, selected)
            return 0
        if not pending:
            return int(any(known[p] != 'passed' for p in selected))
        from receipt_sources import seed_pool
        with tempfile.TemporaryDirectory(prefix='mcr-') as temp:
            root = Path(temp).resolve()
            marker = 'MC' + secrets.token_hex(6).upper()
            print('Preparing isolated source stores once', flush=True)
            pool = seed_pool(root, marker)
            with ProcessPoolExecutor(max_workers=args.workers) as executor:
                result = schedule(db, pending, executor, partial(worker, root, pool, marker), args.workers,
                                  retry=args.retry_failed)
            current = checkpoint(db)
            return result or int(any(current.get(p) != 'passed' for p in selected))


if __name__ == '__main__':
    sys.exit(main())

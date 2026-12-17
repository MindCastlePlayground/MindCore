"""Run real two-turn receipt checks continuously. Default is a non-billable plan."""

import argparse
from collections import Counter, deque
from concurrent.futures import Future, ProcessPoolExecutor, wait, FIRST_COMPLETED
from contextlib import ExitStack, closing, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import re
import secrets
import sqlite3
import sys
import tempfile
import time
import traceback
from unittest.mock import patch

import go_provider

from agent_matrix import PROFILE_MODELS, READ_ONLY, RECEIPT_DB, continuation_model, matrix
from mindskiff import PortableMigration
from session_flow import SessionFlow
from test_compact_matrix import invoke
from test_receipt_replay import WorkerFailure, isolated_target, turns

DEFAULT_DB = RECEIPT_DB
NATIVE = {'agy', 'agy-desktop'}
CODEX = {'codex', 'codex-desktop'}


def routes(rows, sources=(), targets=()):
    pairs = [(r['source'], r['target']) for r in rows
             if r['migration_resume_via'] and (not r['migration_resume_replay'] or
                r['migration_resume_replay'].get('evidence') == 'local-checkpoint')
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
    native_profile = target in PROFILE_MODELS and bool(pool.get('native_home'))
    model = None if target in NATIVE or app else continuation_model(target, native_profile=native_profile)
    writable = source not in READ_ONLY
    with ExitStack() as stack:
        if native_profile:
            home = pool['native_home']
            server = config = env = None
            if target not in CODEX:
                config = root / 'claude.json'
                config.write_text(json.dumps({'agents': {target: {
                    'args': ['--tools', '', '--strict-mcp-config', '--mcp-config', '{"mcpServers":{}}'],
                    'env': {'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1'}}}}))
        elif not app:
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


def initialize_worker(root, pool, marker):
    # Windows spawns a fresh interpreter. Send the read-only fixtures once per
    # process, not through the work queue on every submission.
    global _fixtures
    _fixtures = root, pool, marker


def run_pair(pair):
    return worker(*_fixtures, pair)


def native_profile_pair(pair):
    from receipt_sources import seed_pool
    base, home, _ = _fixtures
    source, target = pair
    # Both aliases share a library. Give each its own project and challenge
    # so the native importer cannot reuse the other alias's thread.
    root = base / target / source
    marker = 'MC' + secrets.token_hex(6).upper()
    pool = seed_pool(root, marker, sources={source})
    pool['native_home'] = home
    return worker(root, pool, marker, pair)


def worker(root, pool, marker, pair):
    start = time.monotonic()
    error = ''
    limited = None
    complete = go_provider.complete

    def gateway_complete(*args, **kwargs):
        nonlocal limited
        if limited is not None:
            raise limited
        try:
            return complete(*args, **kwargs)
        except go_provider.RateLimited as exc:
            limited = exc
            raise

    with redirect_stdout(StringIO()) as output:
        case = tempfile.TemporaryDirectory(dir=root, prefix='case-')
        try:
            # Loopback gateways run in threads of this isolated worker.
            with patch.object(go_provider, 'complete', gateway_complete):
                run_case(Path(case.name), pool, marker, *pair)
        except Exception as exc:
            frame = traceback.extract_tb(exc.__traceback__)[-1]
            error = f'{type(exc).__name__}@{Path(frame.filename).name}:{frame.lineno}'
            if isinstance(exc, WorkerFailure):
                error += '/' + exc.category
            elif isinstance(exc, RuntimeError) and str(exc) in ('worker', 'enqueue'):
                error += '/' + str(exc)
        finally:
            # Windows can briefly retain a handle after a detached worker exits.
            # The outer temporary root will retry any remaining files at shutdown.
            for delay in (0, .25, 1, 2):
                time.sleep(delay)
                try:
                    case.cleanup()
                    break
                except PermissionError:
                    continue
            else:
                print(f'{pair[0]}->{pair[1]} cleanup deferred until shutdown',
                      file=sys.stderr, flush=True)
        completed = output.getvalue().count('"step": "recall"')
        if limited is not None:
            error = 'Go HTTP 429'
            if limited.retry_after is not None:
                error += f' retry-after={limited.retry_after}s'
        if not error and completed != 2:
            error = 'missing verified turns'
    return error, round(time.monotonic() - start, 2), completed


def checkpoint(db):
    db.execute('CREATE TABLE IF NOT EXISTS cooldown (provider TEXT PRIMARY KEY, until REAL NOT NULL)')
    db.execute("""CREATE TABLE IF NOT EXISTS checks (
        src TEXT, dst TEXT, status TEXT, model TEXT, started REAL, seconds REAL,
        turns INTEGER, error TEXT, PRIMARY KEY (src,dst))""")
    return {(a, b): status for a, b, status in db.execute('SELECT src,dst,status FROM checks')}


def hold_go(db, until):
    with db:
        db.execute("""INSERT INTO cooldown VALUES ('opencode-go', ?)
                      ON CONFLICT(provider) DO UPDATE SET until=max(until,excluded.until)""", (until,))


def go_resume_at(db):
    limit = db.execute("SELECT until FROM cooldown WHERE provider='opencode-go'").fetchone()
    return limit[0] if limit else 0


def uses_go(dst, native_profile):
    return dst not in NATIVE and not (native_profile and dst in PROFILE_MODELS)


def runnable(db, pairs, native_profile=False):
    until = go_resume_at(db)
    if until <= time.time():
        return pairs
    ready = [(src, dst) for src, dst in pairs if not uses_go(dst, native_profile)]
    if len(ready) < len(pairs):
        resume = time.strftime('%Y-%m-%d %H:%M:%S %Z', time.localtime(until))
        print(f'OpenCode Go: held={len(pairs)-len(ready)} retry_at={resume}', flush=True)
    return ready


def wait_for_go(db, deadline):
    """Never exceed the invocation's wait window, even if another runner extends it."""
    while True:
        delay = go_resume_at(db) - time.time()
        if delay <= 0:
            return True
        remaining = deadline - time.monotonic()
        if delay > remaining:
            print(f'Go cooldown exceeds wait window ({delay:.0f}s > {max(0, remaining):.0f}s)', flush=True)
            return False
        print(f'Waiting for Go cooldown: {delay:.0f}s left', flush=True)
        time.sleep(min(300, delay))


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


def schedule(db, pending, executor, submit, workers, *, retry=False, native_profile=False,
             wait_deadline=None, retry_before=None):
    # Hold only live work in the executor. A slow client cannot stall the next free slot.
    todo, active = deque(pending), {}
    streak, blocked = Counter(), set()
    go_limited = False
    done = failures = 0
    busy_seconds = 0
    total = len(todo)
    started = time.monotonic()
    if retry_before is None:
        retry_before = time.time()
    accepting = True
    while (todo and accepting) or active:
        cooling = go_resume_at(db) > time.time()
        busy = Counter('agy' if dst in NATIVE else dst for _, dst in active.values())
        for _ in range(len(todo)):
            if not accepting or len(active) >= workers:
                break
            pair = todo.popleft()
            src, dst = pair
            lane = 'agy' if dst in NATIVE else dst
            if lane in blocked:
                continue
            if (go_limited or cooling) and uses_go(dst, native_profile):
                if not go_limited and wait_deadline is not None:
                    todo.append(pair)
                continue
            # ZCode isolates the runtime and SQLite store in each case's own
            # profile. Do not apply that concurrency to a shared desktop host.
            if busy[lane] >= (2 if lane == 'zcode' else 1):
                todo.append(pair)
                continue
            with db:
                claim = db.execute("""INSERT INTO checks VALUES (?,?,'running',?,?,0,0,'')
                    ON CONFLICT(src,dst) DO UPDATE SET status='running',started=excluded.started,
                    model=excluded.model,seconds=0,turns=0,error=''
                    WHERE checks.status='failed' AND ? AND checks.started <= ?""",
                    (src, dst, continuation_model(dst, native_profile=native_profile), time.time(), retry,
                     retry_before))
            if not claim.rowcount:
                continue
            try:
                active[executor.submit(submit, pair)] = pair
            except Exception as exc:
                # Drain earlier jobs so a failed pool cannot strand paid checks as running.
                accepting = False
                failed = Future()
                failed.set_result(('submit/' + type(exc).__name__, 0, 0))
                active[failed] = pair
            busy[lane] += 1
        if not active:
            if todo and accepting and cooling and wait_deadline is not None and wait_for_go(db, wait_deadline):
                continue
            break
        ready, _ = wait(active, timeout=30, return_when=FIRST_COMPLETED)
        if not ready:
            print(f'{done}/{total} active={list(active.values())} elapsed={time.monotonic()-started:.0f}s', flush=True)
        for job in ready:
            src, dst = active.pop(job)
            try:
                error, seconds, completed = job.result()
            except Exception as exc:
                error, seconds, completed = 'worker/' + type(exc).__name__, 0, 0
            if match := re.fullmatch(r'Go HTTP 429 retry-after=([0-9]{1,9})s', error):
                hold_go(db, time.time() + int(match[1]))
            if error.startswith('Go HTTP 429') and not go_limited:
                # Never resubmit a claimed pair within this invocation.
                go_limited = wait_deadline is None or not match or int(match[1]) == 0
                print('OpenCode Go limited: holding unstarted Go routes, continuing native routes', flush=True)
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
    # Another process can finish a pair between planning and claiming it.
    final = checkpoint(db)
    remaining = sum(final.get(pair) != 'passed' for pair in pending)
    print(f'local_passed={done-failures} local_failed={failures} remaining={remaining} '
          f'elapsed={elapsed:.1f}s', flush=True)
    return int(bool(remaining))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-billable', action='store_true')
    parser.add_argument('--workers', type=int, choices=range(1, 9), default=6)
    parser.add_argument('--source', action='append')
    parser.add_argument('--target', action='append')
    parser.add_argument('--retry-failed', action='store_true')
    parser.add_argument('--wait-go', type=int, default=0, metavar='SECONDS',
                        help='Allow waiting for Go Retry-After within this window from launch. '
                             'Does not resubmit requests made by this run.')
    parser.add_argument('--native-home', type=Path,
                        help='Use a signed-in Codex or Claude profile for synthetic threads. '
                             'Keeps test projects and threads. Choose a single client family.')
    parser.add_argument('--state', type=Path, default=DEFAULT_DB)
    args = parser.parse_args()
    if args.wait_go < 0 or (args.wait_go and (not args.run_billable or args.native_home)):
        parser.error('--wait-go requires nonnegative seconds, --run-billable and no --native-home')
    deadline = time.monotonic() + args.wait_go if args.wait_go else None
    retry_before = time.time()
    if args.native_home:
        if not args.source or not args.target or not any(
                set(args.target) <= group for group in (CODEX, PROFILE_MODELS.keys() - CODEX)):
            parser.error('--native-home requires explicit sources and targets from one family (Codex or Claude)')
        if not args.native_home.is_dir():
            parser.error('Native profile directory not found')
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
        ready = runnable(db, pending, bool(args.native_home))
        if deadline is None:
            pending = ready
        workers = 1 if args.native_home else args.workers
        eligible = [r for r in all_rows if r['migration_resume_via']]
        verified = sum(bool(r['migration_resume_replay']) for r in eligible)
        print(f'eligible={len(eligible)} local_verified={verified}/{len(eligible)} '
              f'selected={len(selected)} pending={len(pending)} '
              f'ready={len(ready)} '
              f'checkpoints={dict(Counter(known[p] for p in selected if p in known))} '
              f'max_turns={len(pending)*2} workers={workers}', flush=True)
        if not args.run_billable:
            progress(db, selected)
            return 0
        if pending and not ready:
            # No fixtures, worker processes or client profiles while the entire queue is held.
            if not wait_for_go(db, deadline):
                return 1
            current = checkpoint(db)
            pending = [pair for pair in pending if pair not in current or
                       (args.retry_failed and current[pair] == 'failed')]
            known = current
        if not pending:
            return int(any(known.get(p) != 'passed' for p in selected))
        if args.native_home:
            base = Path(tempfile.mkdtemp(prefix='native-receipt-', dir=args.state.resolve().parent))
            print(f'Native {PROFILE_MODELS[args.target[0]]}, synthetic projects under {base}', flush=True)
            # Serialize imports into the same signed-in profile.
            with ProcessPoolExecutor(max_workers=1, initializer=initialize_worker,
                                     initargs=(base, args.native_home.resolve(), None)) as executor:
                schedule(db, pending, executor, native_profile_pair, 1, retry=args.retry_failed,
                         native_profile=True, retry_before=retry_before)
            current = checkpoint(db)
            return int(any(current.get(p) != 'passed' for p in selected))
        from receipt_sources import seed_pool
        with tempfile.TemporaryDirectory(prefix='mcr-') as temp:
            root = Path(temp).resolve()
            marker = 'MC' + secrets.token_hex(6).upper()
            print('Preparing isolated source stores once', flush=True)
            pool = seed_pool(root, marker, sources={src for src, dst in pending})
            with ProcessPoolExecutor(max_workers=min(args.workers, len(pending)),
                                     initializer=initialize_worker, initargs=(root, pool, marker)) as executor:
                schedule(db, pending, executor, run_pair, args.workers,
                         retry=args.retry_failed, wait_deadline=deadline, retry_before=retry_before)
            current = checkpoint(db)
            return int(any(current.get(p) != 'passed' for p in selected))


if __name__ == '__main__':
    sys.exit(main())

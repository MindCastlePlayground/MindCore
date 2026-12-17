"""Verify return receipt routing in isolated native stores. Model calls require opt-in."""

import argparse
from concurrent.futures import ProcessPoolExecutor
from contextlib import ExitStack, closing
import json
from pathlib import Path
import secrets
import sqlite3
import tempfile
import time
import traceback

from agent_matrix import continuation_model, receipt_runners
from agent_runner import Runner
from dsh_session import DshSession
from migration_resume import MigrationResume
from receipt_matrix import checkpoint, schedule
from receipt_sources import seed_pool, Source
from session_flow import SessionFlow
from test_compact_matrix import invoke
from test_receipt_replay import CLAUDE, GATEWAYS, isolated_target, turns


SOURCES = (*CLAUDE, *GATEWAYS, 'agy', 'agy-desktop', 'codex', 'codex-desktop',
           'kimi-code', 'kimi-desktop', 'opencode', 'opencode-desktop', 'aider', 'grok-app')


def transfer(root, source, address, project, cli, marker):
    invoke('transfer', '--from', source, *address, '--to', 'dsh', '--project', project,
           '--backup-dir', root, '--codex-home', root / 'unused', '--target-home', root / 'out',
           '--opencode-cli', cli)
    migration, = root.glob('transfer-*')
    receipt = json.loads((migration / 'target.json').read_bytes())
    path = Path(receipt['path'])
    rows = [SessionFlow.row('u', 'user', f'Remember the verification code {marker} for later.'),
            SessionFlow.row('a', 'assistant', 'OK')]
    backup = root / 'backup'
    backup.mkdir()
    DshSession.return_rows(path, path.read_bytes(), receipt['sessionId'], rows, backup)
    return migration, rows


def returned(root, migration, src, destination, session, project, home, *, branch_home=None):
    options = []
    if destination == 'new':
        options = ['--allow-projection']
        if branch_home:
            options += ['--branch-home', branch_home]
        if src.startswith('opencode'):
            options += ['--branch-model', 'opencode-go/kimi-k3']
        if src == 'zcode':
            options += ['--branch-model', 'mindcore/kimi-k3']
    output = root / destination
    invoke('return', '--migration', migration, '--backup-dir', output, '--destination', destination, *options)
    folder, = output.glob('return-*')
    binding = MigrationResume(folder, receipt_runners(src)[0])
    archive = binding.receipt['continuation']
    snapshot = SessionFlow.verify(folder / archive['snapshot'])
    inbound = json.loads((migration / 'target.json').read_bytes())
    assert snapshot['provider'] == archive['provider'] == 'dsh'
    assert snapshot['native_session_id'] == archive['sessionId'] == inbound['sessionId']
    assert snapshot['raw_sha256'] == archive['rawSha256']
    assert (folder / 'continuation' / snapshot['raw_file']).read_bytes() == Path(inbound['path']).read_bytes()
    assert binding.home == (branch_home or home) and binding.project == project
    assert (binding.session == session) == (destination == 'original')
    return binding


def diagnose(src, dest, exc):
    frame = traceback.extract_tb(exc.__traceback__)[-1]
    print(src, dest, type(exc).__name__, Path(frame.filename).name, frame.lineno, flush=True)


def offline(root, pool, src, destinations):
    case = root / src
    origin = Source(pool, src, case)
    if src in ('workbuddy', 'zcode'):
        home = origin.home.with_name('.' + src)
        origin.home.rename(home)
        origin.home = home
        origin.address[origin.address.index('--source-home') + 1] = str(home)
    migration, _ = transfer(case, src, origin.address, pool['project'], pool['cli'], 'MC' + secrets.token_hex(6).upper())
    passed = 0
    for dest in destinations:
        try:
            binding = returned(case, migration, src, dest, origin.session, pool['project'], origin.home)
            agent = binding.agent
            if src == 'zcode' and dest == 'original':
                # The synthetic source has no provider. Check the store, never invent a model.
                binding.verify(Runner.profile(agent, {**Runner.DEFAULTS[agent], 'home': str(origin.home)}))
            else:
                model = {'kimi': 'opencode-go/kimi-k3', 'opencode': 'opencode-go/kimi-k3',
                         'aider': 'opencode-go/kimi-k3', 'workbuddy': 'kimi-k3'}.get(binding.kind)
                binding.profile(Runner.DEFAULTS[agent], binding.model(model))
            print(src, dest, 'matched', flush=True)
            passed += 1
        except Exception as exc:
            diagnose(src, dest, exc)
    return passed


def offline_checks(root, pool, sources, destinations, workers):
    # Each invocation changes sys.argv. Separate processes keep CLI state private,
    # and both destinations for a source share one isolated migration.
    sources = sorted(sources, key=lambda src: not src.startswith(('opencode', 'codex')))
    if workers == 1 or len(sources) <= 1:
        return sum(offline(root, pool, src, destinations) for src in sources)
    with ProcessPoolExecutor(max_workers=min(workers, len(sources))) as executor:
        checks = []
        for src in sources:
            keys = (src, 'claude-code') if src.startswith('codex') else (src,)
            fixtures = {**pool, 'origins': {key: pool['origins'][key] for key in keys}}
            checks.append(executor.submit(offline, root, fixtures, src, destinations))
        return sum(check.result() for check in checks)


def live(root, src, dest):
    import os
    import subprocess
    from opencode_session import OpenCodeSession
    marker = 'MC' + secrets.token_hex(6).upper()
    project = root / 'project'
    project.mkdir(parents=True)
    env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_CONFIG_')}
    subprocess.run(['git', 'init', '-q', str(project)], check=True, env=env)
    cli = Path(OpenCodeSession.executable(None, desktop=True)).resolve(strict=True)
    home = root / {'agy-desktop': 'antigravity', 'workbuddy': 'profile/.workbuddy',
                   'zcode': 'profile/.zcode'}.get(src, 'origin')
    model = None if src in ('agy', 'agy-desktop', 'grok-app') else continuation_model(src)
    initial = [SessionFlow.row('start', 'user', 'Begin our task.'),
               SessionFlow.row('ready', 'assistant', 'Ready.')]
    with ExitStack() as stack:
        app = src == 'grok-app'
        server = selection = config = env = None
        if not app:
            server, selection, config, env = stack.enter_context(isolated_target(root, home, src, marker, model))
        if src in ('dsh', 'dsh-desktop'):
            session, _ = DshSession.import_rows(home, project, initial, str(root), 'Synthetic')
        else:
            seed = root / 'initial'
            sid, _ = DshSession.import_rows(seed, project, initial, str(root), 'Synthetic')
            options = ['--model', selection] if src.startswith(('codex', 'opencode', 'zcode')) else []
            invoke('transfer', '--from', 'dsh', '--source-home', seed, '--session', sid, '--to', src,
                   '--target-home', home, '--project', project, '--backup-dir', root / 'setup',
                   '--opencode-cli', cli, *options)
            setup, = (root / 'setup').glob('transfer-*/target.json')
            session = json.loads(setup.read_bytes())['threadId' if src.startswith('codex') else 'sessionId']
        split = src.startswith('codex') and dest == 'new'
        if split and src == 'codex-desktop':
            # Start the new transfer at a prior injection, which has no task_complete turn ID.
            prior = root / 'prior'
            prior_migration, prior_rows = transfer(prior, src, ['--session', session, '--source-home', home],
                                                   project, cli, 'PREVIOUS')
            returned(prior, prior_migration, src, 'original', session, project, home)
            initial += prior_rows
        migration, delta = transfer(root, src, ['--session', session, '--source-home', home], project, cli,
                                    'FIRST' if split else marker)
        if split:
            from mindskiff import PortableMigration
            returned(root, migration, src, 'original', session, project, home)
            original_path = PortableMigration.codex_source(home, session, 60)[0]
            before = original_path.read_bytes()
            receiver = json.loads((migration / 'target.json').read_bytes())
            history = Path(receiver['path'])
            extra = [SessionFlow.row('new-user', 'user', f'Replace the verification code with {marker}.'),
                     SessionFlow.row('new-reply', 'assistant', 'Updated.')]
            backup = root / 'extra'
            backup.mkdir()
            DshSession.return_rows(history, history.read_bytes(), receiver['sessionId'], extra, backup)
            delta += extra
        # The real, single-instance app fixture opens exactly one synthetic session.
        branch = root / 'branch' if app and dest == 'new' else None
        binding = returned(root, migration, src, dest, session, project, home, branch_home=branch)
        if split:
            retry = returned(root / 'retry', migration, src, dest, session, project, home)
            assert retry.session == binding.session and original_path.read_bytes() == before
            print(src, 'split return and branch retry matched', flush=True)
        if app:
            from receipt_app_fixture import app_target
            server = stack.enter_context(app_target(root, project, binding.home, binding.receipt, initial + delta, marker))
        (turn, _), = turns(root, project, binding.folder, binding.receipt, binding.point, initial + delta,
                           marker, binding.agent, selection, server, config, env, returned=binding)
        assert turn == 1
        if split:
            assert original_path.read_bytes() == before
        print(src, dest, 'recalled and rechecked', flush=True)


def run_case(pair):
    # The scheduler serializes calls to each host, including both agy aliases.
    dest, src = pair
    started = time.monotonic()
    print(src, dest, 'starting', flush=True)
    try:
        with tempfile.TemporaryDirectory(prefix='mcback-') as tmp:
            live(Path(tmp).resolve(), src, dest)
    except Exception as exc:
        frame = traceback.extract_tb(exc.__traceback__)[-1]
        return f'{type(exc).__name__}@{Path(frame.filename).name}:{frame.lineno}', round(time.monotonic()-started, 2), 0
    return '', round(time.monotonic()-started, 2), 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', action='append', choices=SOURCES)
    parser.add_argument('--all-local', action='store_true', help='Exercise all 17 local return routes')
    parser.add_argument('--workers', type=int, choices=range(1, 9), default=4)
    parser.add_argument('--state', type=Path, help='Separate SQLite checkpoint for return checks')
    parser.add_argument('--retry-failed', action='store_true')
    parser.add_argument('--run-billable', action='store_true')
    parser.add_argument('--destination', choices=('original', 'new'), action='append')
    args = parser.parse_args()
    if not __debug__:
        parser.error('assertions must be enabled')
    if (args.state or args.retry_failed) and not args.run_billable:
        parser.error('checkpoints apply to --run-billable only')
    if args.all_local and args.source:
        parser.error('choose --all-local or --source')
    requested = list(dict.fromkeys(args.destination or ('new', 'original')))
    destinations = [dest for dest in ('new', 'original') if dest in requested]
    if args.run_billable:
        sources = SOURCES if args.all_local else list(dict.fromkeys(
            args.source or ['dsh', 'opencode', 'kimi-code', 'aider']))
        selected = [(dest, src) for dest in requested for src in sources]
        if args.state:
            args.state.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(args.state or ':memory:', timeout=30)) as db:
            known = checkpoint(db)
            pending = [pair for pair in selected if pair not in known or
                       (args.retry_failed and known[pair] == 'failed')]
            if pending:
                with ProcessPoolExecutor(max_workers=min(args.workers, len(pending))) as pool:
                    schedule(db, pending, pool, run_case, args.workers, retry=args.retry_failed)
            final = checkpoint(db)
            passed = sum(final.get(pair) == 'passed' for pair in selected)
            print(f'recalled={passed}/{len(selected)}')
            return int(passed != len(selected))
    with tempfile.TemporaryDirectory(prefix='mcback-') as tmp:
        root = Path(tmp).resolve()
        started = time.monotonic()
        print('Preparing isolated return fixtures', flush=True)
        sources = list(dict.fromkeys(args.source or SOURCES))
        pool = seed_pool(root, 'MC' + secrets.token_hex(6).upper(), sources=sources)
        expected = len(destinations) * len(sources)
        ready = time.monotonic()
        print(f'cases={expected} workers={min(args.workers, len(sources))} setup={ready-started:.1f}s', flush=True)
        checked = offline_checks(root, pool, sources, destinations, args.workers)
        print(f'matched={checked}/{expected} checks={time.monotonic()-ready:.1f}s')
        return int(checked != expected)


if __name__ == '__main__':
    raise SystemExit(main())

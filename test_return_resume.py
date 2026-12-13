"""Verify return receipt routing in isolated native stores. Model calls require opt-in."""

import argparse
import json
from pathlib import Path
import secrets
import tempfile
import traceback

from agent_matrix import receipt_runners
from agent_runner import Runner
from dsh_session import DshSession
from migration_resume import MigrationResume
from receipt_sources import seed_pool, Source
from session_flow import SessionFlow
from test_compact_matrix import invoke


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


def returned(root, migration, src, destination, session, project, home):
    options = []
    if destination == 'new':
        options = ['--allow-projection']
        if src.startswith('opencode'):
            options += ['--branch-model', 'opencode-go/kimi-k3']
        if src == 'zcode':
            options += ['--branch-model', 'mindcore/kimi-k3']
    output = root / destination
    invoke('return', '--migration', migration, '--backup-dir', output, '--destination', destination, *options)
    folder, = output.glob('return-*')
    binding = MigrationResume(folder, receipt_runners(src)[0])
    assert binding.home == home and binding.project == project
    assert (binding.session == session) == (destination == 'original')
    return binding


def diagnose(src, dest, exc):
    frame = traceback.extract_tb(exc.__traceback__)[-1]
    print(src, dest, type(exc).__name__, Path(frame.filename).name, frame.lineno, flush=True)


def offline(root, pool, src):
    case = root / src
    origin = Source(pool, src, case)
    if src in ('workbuddy', 'zcode'):
        home = origin.home.with_name('.' + src)
        origin.home.rename(home)
        origin.home = home
        origin.address[origin.address.index('--source-home') + 1] = str(home)
    migration, _ = transfer(case, src, origin.address, pool['project'], pool['cli'], 'MC' + secrets.token_hex(6).upper())
    passed = 0
    for dest in ('new', 'original'):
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


def live(root, src, destinations):
    import os
    import subprocess
    from aider_session import AiderSession
    from kimi_session import KimiSession
    from opencode_session import OpenCodeSession
    from test_receipt_replay import isolated_target, queued, QUESTION
    marker = 'MC' + secrets.token_hex(6).upper()
    project = root / 'project'
    project.mkdir(parents=True)
    env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_CONFIG_')}
    subprocess.run(['git', 'init', '-q', str(project)], check=True, env=env)
    cli = Path(OpenCodeSession.executable(None, desktop=True)).resolve(strict=True)
    home = root / 'origin'
    model = 'opencode-go/gpt-6-luna' if src == 'codex' else 'opencode-go/kimi-k3'
    initial = [SessionFlow.row('start', 'user', 'Begin our task.'),
               SessionFlow.row('ready', 'assistant', 'Ready.')]
    with isolated_target(root, home, src, marker, model) as (server, selection, config, env):
        if src == 'codex':
            seed = root / 'initial'
            sid, _ = DshSession.import_rows(seed, project, initial, str(root), 'Synthetic')
            invoke('transfer', '--from', 'dsh', '--source-home', seed, '--session', sid, '--to', 'codex',
                   '--target-home', home, '--project', project, '--backup-dir', root / 'setup', '--model', model)
            setup, = (root / 'setup').glob('transfer-*/target.json')
            session = json.loads(setup.read_bytes())['threadId']
        elif src == 'opencode':
            session, _ = OpenCodeSession.import_rows(home, project, initial, str(root), 'Synthetic', model, root, cli)
        else:
            adapter = {'dsh': DshSession, 'kimi-code': KimiSession, 'aider': AiderSession}[src]
            session, _ = adapter.import_rows(home, project, initial, str(root), 'Synthetic')
        migration, delta = transfer(root, src, ['--session', session, '--source-home', home], project, cli, marker)
        for dest in destinations:
            binding = returned(root, migration, src, dest, session, project, home)
            if server:
                server.expected = [(r['role'], r['text']) for r in initial + delta] + [('user', QUESTION)]
                server.called = server.failed = server.rejected = False
                server.reply = None
            result = queued(root, project, binding.folder, src, selection, None, config, env)
            assert result['session_id'] == binding.session and result['reply'].strip() == marker
            if server:
                assert server.called and not server.failed and not server.rejected and server.reply == marker
            binding.profile(Runner.DEFAULTS[src], binding.model(selection))
            print(src, dest, 'recalled and rechecked', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', action='append')
    parser.add_argument('--run-billable', action='store_true')
    parser.add_argument('--destination', choices=('original', 'new'), action='append')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='mcback-') as tmp:
        root = Path(tmp).resolve()
        if args.run_billable:
            failed = 0
            for src in args.source or ['dsh', 'opencode', 'kimi-code', 'aider']:
                if src not in {'dsh', 'opencode', 'kimi-code', 'aider', 'codex'}:
                    parser.error('unsupported live source')
                try:
                    live(root / src, src, args.destination or ('new', 'original'))
                except Exception as exc:
                    diagnose(src, 'live', exc)
                    failed += 1
            return int(bool(failed))
        pool = seed_pool(root, 'MC' + secrets.token_hex(6).upper())
        sources = args.source or [s for s in pool['origins'] if receipt_runners(s) and s != 'gemini-cli']
        # CLI invocation changes sys.argv, so run the in-process checks serially.
        checked = sum(offline(root, pool, src) for src in sources)
        print(f'matched={checked}/{2*len(sources)}')
        return int(checked != 2*len(sources))


if __name__ == '__main__':
    raise SystemExit(main())

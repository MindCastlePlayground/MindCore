"""Opt-in, billable continuation through the CLI, queue and detached worker."""

import argparse
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time
import traceback
import threading
from contextlib import contextmanager

from agent_runner import Runner
from claude_session import ClaudeSession
from live_acceptance import ROOT, cli, emit
from mindskiff import PortableMigration
from mindskiff_mcp import Jobs
from session_flow import SessionFlow
from test_readonly_replay import prepare


CALLER = 'synthetic-receipt'
QUESTION = 'Return only the exact verification code from our earlier conversation. Do not use tools.'


class WorkerFailure(RuntimeError):
    def __init__(self, message):
        super().__init__('worker')
        self.category = next((word for word in ('quota', 'authentication', 'connection', 'timeout',
                              'model', 'configuration', 'missing', 'malformed', 'prefix', 'no matching',
                              'no assistant', 'permission', 'history', '超时', '模型', '拒绝', '目录')
                              if word in message), 'other')


def cancel_and_wait(jobs, job, timeout=15):
    # The detached worker reads cancellation from the per-case database.
    # Keep that database alive until it has stopped the client.
    state = jobs.cancel(job)
    deadline = time.monotonic() + timeout
    while state['status'] not in Jobs.TERMINAL:
        if time.monotonic() >= deadline:
            raise TimeoutError('unconfirmed cancellation')
        time.sleep(.25)
        state = jobs.snapshot(job)


def queued(root, project, migration, agent, model, previous, config=None, extra_env=None):
    args = ['--resume-job-id', previous] if previous else ['--migration', migration]
    if model and not previous:
        args += ['--model', model]
    if agent == 'agy':
        config = root / 'config.json'
        config.write_text(json.dumps({'agents': {'agy': {'args': [
            *Runner.DEFAULTS['agy']['args'], '--disable-telemetry', '--include-default-customizations=false']}}}))
    if config:
        args += ['--config', config]
    state = root / 'jobs.sqlite'
    decoy = root / 'unrelated'
    env = dict(os.environ, AGY_HOME=str(decoy), MINDSKIFF_AIDER_HOME=str(decoy),
               KIMI_CODE_HOME=str(decoy), OPENCODE_DB=str(decoy / 'db.sqlite'), CODEX_HOME=str(decoy))
    if extra_env is not None:
        env = extra_env
    proc = subprocess.run([sys.executable, '-B', str(ROOT / 'mindskiff.py'), 'call', '--mode', 'resume',
                           '--state', str(state), '--caller', CALLER, '--to', agent, '--text', QUESTION,
                           *map(str, args)], cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                          capture_output=True, timeout=120)
    if proc.returncode:
        for term in ('校验', '项目', '目录', '模型', '原会话', '不一致', '找不到', '启动程序', '历史'):
            if term.encode() in proc.stderr:
                raise RuntimeError(term)
        raise RuntimeError('enqueue')
    ticket = json.loads(proc.stdout)
    jobs = Jobs(state)
    job = ticket['job_id']
    emit(step='queued', agent=agent, byJob=bool(previous))
    deadline = time.monotonic() + 180
    while (result := jobs.snapshot(job))['status'] not in Jobs.TERMINAL:
        if result['status'] == Jobs.REVIEW or time.monotonic() >= deadline:
            cancel_and_wait(jobs, job)
            raise TimeoutError('worker')
        time.sleep(.5)
    if result['status'] != 'completed':
        message = (result.get('message') or '').lower()
        error = WorkerFailure(message)
        emit(step='worker', status=result['status'], category=error.category)
        raise error
    assert not decoy.exists()
    assert result['model'] == ticket['model'] == model and result['agent'] == agent
    assert Path(ticket['cwd']) == project == Path(result['cwd'])
    assert result['session_id'] == ticket['session_id']
    assert jobs.spec(job)['migration']['directory'] == str(migration)
    if previous:
        assert jobs.spec(previous)['migration'] == jobs.spec(job)['migration']
    assert [entry['job_id'] for entry in jobs.inbox(CALLER)] == [job]
    jobs.ack(CALLER, job)
    assert not jobs.inbox(CALLER)
    return result


def writable_fixture(source, root, project, remember):
    home = root / ('source-profile/antigravity' if source == 'agy-desktop' else 'origin')
    rows = [SessionFlow.row('u', 'user', remember), SessionFlow.row('a', 'assistant', 'OK')]

    def inspect(session):
        if source == 'grok-ide':
            from test_cursor_replay import inspect as inspect_ide
            raw, _, location, records, _ = inspect_ide(home, session)
            assert location == project
        elif source == 'grok-agents':
            from test_grok_agents_replay import inspect as inspect_agents
            return inspect_agents(home, session, project)
        else:
            raw, _ = SessionFlow.read(path, source)
            actual, records, _, invalid = SessionFlow.parse(SessionFlow.FORMATS[source], raw, session)
            assert actual == session and not invalid
        return raw, [(r['role'], r['text']) for r in records]

    if source == 'grok-ide':
        from test_cursor_archive import native_fixture
        home, _, sid, _ = native_fixture(home, remember)
        workspace = home / 'User/workspaceStorage/workspace-fixture/workspace.json'
        workspace.write_text(json.dumps({'folder': project.as_uri()}), encoding='utf-8')
    elif source == 'grok-agents':
        from grok_agents_return import import_rows
        sid, _ = import_rows(home, project, rows, str(root), CALLER)
    else:
        from agy_session import AgySession
        adapter = AgySession if source in ('agy', 'agy-desktop') else ClaudeSession
        options = {'desktop': True} if source == 'agy-desktop' else {}
        sid, path = adapter.import_rows(home, project, rows, str(root), CALLER, **options)
    return home, sid, inspect


GATEWAYS = ('dsh', 'dsh-desktop', 'workbuddy', 'zcode', 'grok')
CLAUDE = ('claude-code', 'claude-desktop')


@contextmanager
def isolated_target(root, home, target, marker, model):
    if target in GATEWAYS:
        from test_receipt_gateway import gateway
        with gateway(root, home, target) as (server, selection, config):
            yield server, selection, config, None
        return
    home.mkdir()
    if target in CLAUDE:
        from test_claude_replay import ReplayGateway, _environment
        with ReplayGateway(marker, secrets.token_urlsafe(32), 'kimi-k3', question=QUESTION) as server:
            config = root / 'claude.json'
            config.write_text(json.dumps({'agents': {target: {'args': ['--tools', ''],
                              'env': {'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1'}}}}))
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                yield server, 'claude-opus-5-5', config, _environment(root / 'unrelated', server)
            finally:
                server.shutdown()
        return
    yield None, model, None, None


def replay(root, source, target, mode, provider, model):
    project = root / 'project'
    project.mkdir()
    subprocess.run(['git', 'init', '-q', str(project)], check=True)
    home = root / {'agy-desktop': 'antigravity', 'workbuddy': 'profile/.workbuddy',
                   'zcode': 'profile/.zcode'}.get(target, 'target')
    marker = 'MC' + secrets.token_hex(6).upper()
    with isolated_target(root, home, target, marker, model) as (server, selection, config, env):
        exercise(root, source, target, mode, provider, selection, project, home, marker, server, config, env)


def exercise(root, source, target, mode, provider, model, project, home, marker, server, config, env):
    agent = 'agy' if target == 'agy-desktop' else target
    remember = f'Remember the verification code {marker} for later.'
    writable = source not in ('gemini-app', 'trae-ide')
    if writable:
        origin, sid, inspect = writable_fixture(source, root, project, remember)
        before, original = inspect(sid)
        address = ['--source-home', origin, '--session', sid]
    else:
        project, path, address = prepare(source, root, project, remember)
        before = path.read_bytes()
    options = []
    if mode != 'none':
        options += ['--compact', mode, '--compact-provider', provider, '--compact-require', marker,
                    '--keep-recent', '0']
        if provider == 'opencode-go':
            options += ['--compact-model', 'kimi-k3']
    if agent in ('codex', 'opencode', 'codex-desktop', 'opencode-desktop', 'zcode'):
        options += ['--model', model]
    cli('transfer', '--from', source, *address, '--to', target, '--target-home', home,
        '--project', project, '--backup-dir', root, *options)
    migration, = root.glob('transfer-*')
    receipt = json.loads((migration / 'target.json').read_bytes())
    point = receipt['returnPoint' if writable else 'resumePoint']
    initial = PortableMigration.target_history(receipt, point, 60)
    if mode != 'none':
        assert len(initial) == 1 and marker in initial[0]['text']
        compact = receipt['compaction']
        assert compact['agent'] == (source if mode == 'before' else target)
        assert compact['provider'] == provider and compact['calls']
        emit(step='compact', agent=compact['agent'], provider=provider,
             tokens=[call['usage'].get('total_tokens') for call in compact['calls']])
    latest = inspect(sid)[0] if writable else path.read_bytes()
    if source in ('agy', 'agy-desktop'):
        from agy_session import AgySession
        assert AgySession.same_snapshot(before, latest)
        if source == 'agy-desktop' and mode == 'before' and provider == 'agy-acp':
            assert before == latest and {p.stem for p in (origin / 'conversations').glob('*.db')} == {sid}
        emit(step='source', unchangedExceptSQLiteHeader=True, byteIdentical=before == latest)
    else:
        assert latest == before
    for index, current in turns(root, project, migration, receipt, point, initial, marker,
                                agent, model, server, config, env):
        if not writable:
            assert path.read_bytes() == before and 'returnPoint' not in receipt
            continue
        output = root / f'back-{index}'
        cli('return', '--migration', migration, '--backup-dir', output)
        path, = output.glob('return-*/target.json')
        ref = json.loads(path.read_bytes())['continuation']
        snapshot = SessionFlow.verify(path.parent / ref['snapshot'])
        assert snapshot['provider'] == ref['provider'] == target
        assert snapshot['native_session_id'] == ref['sessionId'] == (receipt.get('sessionId') or receipt['threadId'])
        assert snapshot['raw_sha256'] == ref['rawSha256']
        assert [(r['kind'], r['role'], r['text']) for r in snapshot['records']] == [
            (r['kind'], r['role'], r['text']) for r in current]
        returned, history = inspect(sid)
        if source == 'claude-code':
            assert returned.startswith(before)
        assert history == original + [(r['role'], r['text']) for r in current[len(initial):]]
        cli('return', '--migration', migration, '--backup-dir', root)
        assert (returned, history) == inspect(sid)
        emit(step='return', turn=index, exactDelta=True, idempotent=True, continuationVerified=True)
    if source in ('grok-ide', 'grok-agents'):
        branches = root / 'branches'
        for _ in range(2):
            cli('return', '--migration', migration, '--backup-dir', branches, '--destination', 'new',
                '--allow-projection')
        branch, = {json.loads(p.read_bytes())['sessionId'] for p in branches.glob('return-*/target.json')}
        assert sid != branch and inspect(branch)[1] == history and inspect(sid) == (returned, history)
        emit(step='branch', exactHistory=True, distinctId=True, idempotent=True)


def turns(root, project, migration, receipt, point, initial, marker, agent, model, server, config, env,
          *, returned=None):
    previous = None
    expected = [(r['role'] or ('user' if agent == 'grok-app' else 'assistant'), r['text']) for r in initial]
    for index in ((1,) if returned else (1, 2)):
        if agent in GATEWAYS:
            server.expected = expected + [('user', QUESTION)]
            server.reply = None
            server.called = server.failed = server.rejected = False
        elif agent in CLAUDE and server is not None:
            server.allowed_context = expected
            server.go_called = server.strict_context_validated = False
        elif agent == 'grok-app':
            server.history = expected.copy()
            server.called, server.reply, server.prompt = False, None, QUESTION
        result = queued(root, project, migration, agent, model, previous, config, env)
        if agent in GATEWAYS:
            # Grok also submits a one-message auxiliary request. The gateway
            # rejects it and forwards only a matching full conversation to Go.
            if server.rejected:
                emit(step='rejected-extra-request', agent=agent, answered=server.reply == marker)
                assert agent == 'grok'
            assert server.called and not server.failed and server.reply == marker
        elif agent in CLAUDE and server is not None:
            assert server.strict_context_validated and server.go_call_count == index and not server.error
            emit(step='go', tokens=server.go_usage.get('total_tokens'))
        elif agent == 'grok-app':
            assert server.called and server.reply == marker
        assert result['session_id'] == (receipt.get('sessionId') or receipt['threadId'])
        assert result['reply'].strip() == marker
        previous = result['job_id']
        if returned:
            profile = returned.profile(Runner.DEFAULTS[agent], returned.model(model))
            current = PortableMigration.target_history(receipt, point, 60, resume_profile=profile)
            assert [(r['role'], r['text']) for r in current[:-2]] == expected
        elif agent == 'grok-app':
            from grok_app import GrokAppHistory
            sid = receipt['sessionId']
            raw = GrokAppHistory.source(Path(point['targetHome']), sid, active=True)[0]
            current = GrokAppHistory.parse(raw, sid)[1]
        else:
            current = PortableMigration.target_history(receipt, point, 60)
        assert len(current) == len(initial) + 2 * index
        assert current[-2]['role'] == 'user' and current[-2]['text'] == QUESTION
        assert current[-1]['role'] == 'assistant' and current[-1]['text'].strip() == marker
        expected.extend([('user', QUESTION), ('assistant', marker)])
        emit(step='recall', turn=index, sameSession=True, acknowledged=True, stored=True)
        yield index, current


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-billable', action='store_true', required=True)
    parser.add_argument('--source', choices=['claude-code', 'gemini-app', 'trae-ide', 'agy',
                                             'agy-desktop', 'grok-ide', 'grok-agents'], required=True)
    parser.add_argument('--target', choices=['aider', 'agy', 'agy-desktop', 'kimi-code',
                                             'opencode', 'codex', 'kimi-desktop', 'codex-desktop',
                                             'opencode-desktop', *GATEWAYS, *CLAUDE], required=True)
    parser.add_argument('--compact', choices=['none', 'before', 'after'], default='none')
    parser.add_argument('--compact-provider', choices=['native', 'opencode-go', 'agy-acp'])
    args = parser.parse_args()
    if (args.compact == 'none') != (args.compact_provider is None):
        parser.error('Choose a compaction provider only when compacting.')
    payer = args.source if args.compact == 'before' else args.target
    if args.compact_provider == 'native' and payer != 'agy':
        parser.error('This isolated fixture supports native compaction on the agy CLI.')
    if args.compact_provider == 'agy-acp' and payer != 'agy-desktop':
        parser.error('agy-acp requires an Antigravity Desktop store on the selected side.')
    model = {'agy': None, 'agy-desktop': None, 'codex': 'opencode-go/gpt-6-luna',
             'codex-desktop': 'opencode-go/gpt-6-luna'}.get(
        args.target, 'opencode-go/kimi-k3')
    emit(step='start', source=args.source, target=args.target, model=model or 'native')
    try:
        with tempfile.TemporaryDirectory(prefix='mc-receipt-') as folder:
            replay(Path(folder).resolve(), args.source, args.target, args.compact, args.compact_provider, model)
    except Exception as error:
        emit(step='failed', error=type(error).__name__,
             line=traceback.extract_tb(error.__traceback__)[-1].lineno)
        raise SystemExit(1)

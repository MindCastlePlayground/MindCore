import sys
import json
import threading
import http.client
from unittest.mock import patch
from http.server import ThreadingHTTPServer

import pytest
from agent_runner import AgentError
from mindskiff import Cli, PortableMigration
from mindskiff_mcp import Jobs
from console_app import forecast, Console, handler, summary_stats
from session_flow import SessionFlow
import test_cursor_history


@pytest.mark.parametrize('destination', ['original', 'new'])
def test_console_receipt_continuation_is_bound_and_private(tmp_path, destination):
    from pathlib import Path
    from dsh_session import DshSession
    from mindskiff_mcp import Server
    from test_migration_resume import _cli, _transfer

    project, _, migration, receipt = _transfer(tmp_path, 'dsh')
    log = Path(receipt['path'])
    delta = [SessionFlow.row('follow-up-user', 'user', 'Synthetic returned question'),
             SessionFlow.row('follow-up-assistant', 'assistant', 'Synthetic returned answer')]
    DshSession.return_rows(log, log.read_bytes(), receipt['sessionId'], delta, tmp_path / 'operations')
    extra = []
    if destination == 'new':
        extra = ['--branch-home', tmp_path / 'branch-home', '--allow-projection']
    assert _cli('return', '--migration', migration, '--backup-dir', tmp_path / 'operations',
                '--destination', destination, *extra) == 0
    returned, = (tmp_path / 'operations').glob('return-*')
    returned_receipt = json.loads((returned / 'target.json').read_bytes())

    jobs = Jobs(tmp_path / 'console-jobs.sqlite')
    with patch('agent_matrix.inventory', return_value={'dsh': {}}):
        view = Console(jobs, project, tmp_path / 'operations')
        returned_view = Console(jobs, tmp_path / 'source-project', tmp_path / 'operations')
    returned_records = {row['name']: row for row in returned_view.transfers()}
    assert returned_records[returned.name]['id'] == returned_receipt['sessionId']
    assert returned_records[returned.name]['canReturn'] is False
    records = {row['name']: row for row in view.transfers()}
    assert records[migration.name]['canReturn'] is True

    data = {'name': migration.name, 'sha256': records[migration.name]['sha256'],
            'agent': 'dsh', 'model': 'fixture/model-v1', 'prompt': 'Synthetic continuation one'}

    def enqueue(store, spec):
        job_id, created = store.create(spec)
        assert created
        return {'job_id': job_id, 'status': 'queued'}

    with patch.object(Server, 'enqueue', side_effect=enqueue) as queued:
        with pytest.raises(ValueError, match='记录不可用'):
            view.post('resume', {**data, 'sha256': '0' * 64})
        first = view.post('resume', data)
    queued.assert_called_once()
    first_id = first['job_id']
    first_spec = jobs.spec(first_id)
    assert first['status'] == 'queued'
    assert first_spec['prompt'] == 'Synthetic continuation one'
    assert first_spec['resume_session'] == receipt['sessionId']
    assert first_spec['agent'] == 'dsh' and first_spec['model'] == 'fixture/model-v1'
    assert first_spec['migration']['directory'] == str((tmp_path / 'operations' / migration.name).resolve())
    assert first_spec['migration']['sha256'] == records[migration.name]['sha256']
    assert first_spec['cwd'] == str(project.resolve())

    jobs.session(first_id, receipt['sessionId'])
    jobs.finish(first_id, 'completed', 'Synthetic private result', 'completed')
    with pytest.raises(ValueError, match='记录不可用'):
        returned_view.post('result', data)
    result = view.post('result', {'name': migration.name, 'sha256': records[migration.name]['sha256']})
    assert result == {'job_id': first_id, 'status': 'completed', 'agent': 'dsh',
                      'model': 'fixture/model-v1', 'reply': 'Synthetic private result',
                      'worker_stale': None}
    state = json.dumps(view.state(), ensure_ascii=False)
    assert 'Synthetic private result' not in state
    assert 'Synthetic continuation one' not in state

    with patch.object(Server, 'enqueue', side_effect=enqueue) as queued:
        with pytest.raises(ValueError, match='沿用原执行端和模型'):
            view.post('resume', {**data, 'job_id': first_id, 'model': 'fixture/model-v2'})
        second = view.post('resume', {**data, 'job_id': first_id,
                                      'prompt': 'Synthetic continuation two'})
    queued.assert_called_once()
    second_spec = jobs.spec(second['job_id'])
    assert second_spec['prompt'] == 'Synthetic continuation two'
    assert second_spec['resume_job_id'] == first_id
    assert second_spec['migration'] == first_spec['migration']
    assert second_spec['resume_session'] == receipt['sessionId']
    with pytest.raises(ValueError, match='新任务'):
        view.post('resume', data)


def test_agy_desktop_summary_channel(tmp_path):
    with patch('agent_matrix.inventory', return_value={'dsh': {}, 'agy': {}, 'agy-desktop': {}}):
        view = Console(Jobs(tmp_path / 'jobs.db'), tmp_path, tmp_path / 'backup')
    request = dict(source='agy-desktop', target='dsh', compact='before', session='example')
    with pytest.raises(ValueError, match='明确选择'):
        view.command('transfer', request)
    request['compact-provider'] = 'agy-acp'
    assert '--compact-provider=agy-acp' in view.command('transfer', request)[0]
    request['compact'] = 'after'
    with pytest.raises(ValueError, match='当前压缩端'):
        view.command('transfer', request)


def test_fixed_cycle():
    now = 10 * 86400
    sample = dict(total=100, used=55, days=7, reset=now+4*86400, updated=now)
    p = forecast(sample, now)
    assert round(p['expected'], 2) == 42.86 and round(p['difference'], 2) == 12.14
    assert p['daily'] == 11.25 and round((p['exhausted'] - now)/86400, 2) == 2.45
    assert forecast(sample, now + 5*86400)['exhausted'] is None
    assert forecast({**sample, 'used': 0}, now)['exhausted'] is None
    with pytest.raises(ValueError):
        forecast({**sample, 'total': float('inf')}, now)


def test_desktop_evidence_follows_the_source_and_does_not_open_an_unconfigured_route(tmp_path):
    jobs = Jobs(tmp_path / 'jobs.db')
    with patch('agent_matrix.inventory', return_value={'dsh': {}, 'kimi-code': {}, 'void': {}, 'zcode': {}}):
        routes = Console(jobs, tmp_path, tmp_path / 'backup').state()['routes']
    to_void = {r['source']: r for r in routes if r['target'] == 'void'}
    assert to_void['dsh']['desktop_replay']['tested_version'] == '1.99.30044'
    assert to_void['dsh']['relation'] == 'unverified' and not to_void['dsh']['live']
    assert to_void['kimi-code']['desktop_replay'] is None
    assert to_void['dsh']['dispatch_desktop_replay'] is None
    delegated = [r for r in routes if r['dispatch_desktop_replay']]
    assert len(delegated) == 4
    assert all(r['target'] == 'zcode' and not r['live'] and r['relation'] == 'unverified' for r in delegated)


def test_console_visible_copy_requires_explicit_codex_source(tmp_path):
    clients = {'dsh': {}, 'codex-desktop': {}, 'codex': {}, 'claude-code': {}}
    with patch('agent_matrix.inventory', return_value=clients):
        view = Console(Jobs(tmp_path / 'jobs.db'), tmp_path, tmp_path / 'backup')
    routes = view.state()['routes']
    row, = [r for r in routes if r['host_copy_replay']]
    assert (row['source'], row['target'], row['codex_visible_copy']) == (
        'codex-desktop', 'dsh', '--codex-visible-copy')
    item = dict(name='transfer-demo', source='codex-desktop', target='dsh',
                canReturn=True, sha256='current')
    request = dict(name=item['name'], destination='codex-visible-copy', sha256='current')
    with patch.object(view, 'transfers', return_value=[item]):
        command, source, target = view.command('return', request)
        assert (source, target) == ('dsh', 'codex-desktop')
        assert '--destination=new' in command and '--codex-visible-copy' in command
        for destination in ('original', 'new'):
            ordinary = view.command('return', dict(request, destination=destination))[0]
            assert '--codex-visible-copy' not in ordinary and '--destination=' + destination in ordinary
            assert '--codex-visible-turns' not in ordinary
            visible = dict(request, destination=destination, visibleTurns=True)
            command = view.command('return', visible)[0]
            assert '--codex-visible-turns' in command and '--destination=' + destination in command
        assert row['codex_visible_turns'] == '--codex-visible-turns'
        for invalid in (dict(request, visibleTurns=True), dict(visible, visibleTurns='false'),
                        dict(visible, projection=True), {**visible, 'branch-model': 'other/model'}):
            with pytest.raises(ValueError, match='显示回迁轮次'):
                view.command('return', invalid)
        with pytest.raises(ValueError, match='回执已变化'):
            view.command('return', dict(request, sha256='old'))
        with pytest.raises(ValueError, match='原提供方'):
            view.command('return', {**request, 'branch-model': 'other/model'})
        item['source'] = 'claude-code'
        with pytest.raises(ValueError, match='显示回迁轮次'):
            view.command('return', visible)
        with pytest.raises(ValueError, match='Codex'):
            view.command('return', request)


def test_console_claude_desktop_index_home_only_for_local_ids(tmp_path):
    desktop = tmp_path / 'Claude-3p'
    (desktop / 'claude-code-sessions').mkdir(parents=True)
    jobs = Jobs(tmp_path / 'jobs.db')
    with patch('agent_matrix.inventory', return_value={'dsh': {}, 'claude-desktop': {}}):
        view = Console(jobs, tmp_path, tmp_path / 'backup', claude_desktop_home=desktop)
        with pytest.raises(ValueError, match='claude-code-sessions'):
            Console(jobs, tmp_path, tmp_path / 'backup', claude_desktop_home=tmp_path)
    data = dict(source='claude-desktop', target='dsh', compact='none', session='local_123')
    cmd = view.command('transfer', data)[0]
    assert cmd[cmd.index('--source-home') + 1] == str(desktop)
    assert '--source-home' not in view.command('transfer', dict(data, session='123'))[0]


def test_summary_form_and_host_scope(tmp_path):
    clients = {'dsh': {}, 'codex-desktop': {}, 'codex': {}, 'aider': {}}
    with patch('agent_matrix.inventory', return_value=clients):
        view = Console(Jobs(tmp_path / 'jobs.db'), tmp_path, tmp_path / 'backup')
    routes = view.state()['routes']
    assert [(r['source'], r['target']) for r in routes if r['host_live']] == [('codex-desktop', 'codex-desktop')]
    assert next(r for r in routes if r['host_replay'])['source'] == 'dsh'
    assert next(r for r in routes if r['host_return_replay'])['target'] == 'aider'
    data = dict(source='dsh', target='aider', compact='after', session='demo',
                **{'context-window': 8192, 'reserve-tokens': 0, 'compact-window': '',
                   'compact-reserve-tokens': 0, 'compact-output': '1024', 'keep-recent': 0,
                   'compact-provider': 'opencode-go', 'compact-model': 'kimi-k3',
                   'compact-require': 'MC-502\r\n \n--model=literal\n'})
    cmd = view.command('transfer', data)[0]
    assert {'--context-window=8192', '--reserve-tokens=0', '--compact-reserve-tokens=0',
            '--compact-output=1024', '--keep-recent=0', '--compact-provider=opencode-go',
            '--compact-model=kimi-k3'} <= set(cmd)
    assert [s for s in cmd if s.startswith('--compact-require=')] == [
        '--compact-require=MC-502', '--compact-require=--model=literal']
    assert not any(s.startswith('--compact-window') for s in cmd)
    plain = view.command('transfer', {**data, 'compact': 'none'})[0]
    assert not any(s.startswith(('--compact-', '--keep-recent')) for s in plain)
    for stage in ('迁出正文', '压缩后的迁入内容'):
        with patch('console_app.subprocess.run') as run:
            run.return_value.returncode = 1
            run.return_value.stdout = b''
            run.return_value.stderr = (stage + '缺少 --compact-require 第 2 项，未写入目标会话 secret').encode()
            with pytest.raises(ValueError, match='第 2 项') as exc:
                view.post('transfer', data)
            assert ('未调用摘要模型' in str(exc.value)) == (stage == '迁出正文')
            assert 'secret' not in str(exc.value)


def test_summary_stats_do_not_charge_hits_or_count_unknown_as_zero():
    assert summary_stats(None) is None
    assert 'tokens' not in summary_stats({'mode': 'after'})
    plan = dict(mode='before', calls=[{'reused': True, 'usage': {'total_tokens': 71}}])
    assert summary_stats(plan)['tokens'] == 0
    plan['calls'].append({'usage': None, 'prompt': 'private'})
    assert summary_stats(plan)['tokens'] is None
    plan['calls'] += [{'usage': {'input_tokens': 9, 'output_tokens': 3, 'cached_input_tokens': 2}},
                      {'usage': {'total_tokens': 100, 'input_tokens': 88, 'output_tokens': 12}}]
    result = summary_stats(plan)
    assert (result['tokens'], result['unknown'], result['requests'], result['reused']) == (112, 1, 3, 1)
    assert 'private' not in json.dumps(result)


@pytest.mark.parametrize('target', ['void', 'workbuddy', 'grok-app'])
def test_offline_console_uses_only_configured_profile(tmp_path, target):
    jobs = Jobs(tmp_path / 'jobs.db')
    profile = tmp_path / 'isolated-profile'
    data = dict(source='dsh', target=target, compact='none', session='demo', **{'target-home': 'untrusted'})
    with patch('agent_matrix.inventory', return_value={'dsh': {}, target: {}}):
        view = Console(jobs, tmp_path, tmp_path / 'backup')
        with pytest.raises(ValueError):
            view.command('transfer', data)
        assert not next(r for r in view.routes if r['source']==target and r['target']=='dsh')['return_mode']
        view = Console(jobs, tmp_path, tmp_path / 'backup', **{target.replace('-', '_') + '_home': profile})
        cmd = view.command('transfer', data)[0]
        assert cmd[cmd.index('--target-home')+1] == str(profile.resolve())
        assert 'untrusted' not in cmd
        cmd = view.command('transfer', dict(data, source=target, target='dsh'))[0]
        assert cmd[cmd.index('--source-home')+1] == str(profile.resolve())


def test_zcode_console_uses_only_configured_profile(tmp_path):
    from zcode_history import ZCodeHistory
    jobs = Jobs(tmp_path / 'jobs.db')
    profile = tmp_path / '.zcode'
    data = dict(source='dsh', target='zcode', compact='none', session='demo',
                **{'target-home': 'untrusted'})
    with patch('agent_matrix.inventory', return_value={'dsh': {}, 'zcode': {}}):
        with patch.object(ZCodeHistory, 'writable_home', create=True,
                          side_effect=lambda home: profile.resolve()):
            view = Console(jobs, tmp_path, tmp_path / 'backup')
            assert not view.state()['zcodeProfile']
            with pytest.raises(ValueError):
                view.command('transfer', data)
            assert not next(r for r in view.routes if r['source'] == 'zcode'
                            and r['target'] == 'dsh')['return_mode']

            view = Console(jobs, tmp_path, tmp_path / 'backup', zcode_home=profile)
            assert view.state()['zcodeProfile']
            cmd = view.command('transfer', data)[0]
            assert cmd[cmd.index('--target-home') + 1] == str(profile.resolve())
            assert 'untrusted' not in cmd
            assert '--model' not in cmd
            cmd = view.command('transfer', dict(data, **{'model': 'provider/model'}))[0]
            assert '--model=provider/model' in cmd
            cmd = view.command('transfer', dict(data, source='zcode', target='dsh'))[0]
            assert cmd[cmd.index('--source-home') + 1] == str(profile.resolve())


def test_chat_export_is_scoped_to_project(tmp_path):
    jobs = Jobs(tmp_path / 'jobs.db')
    with patch('agent_matrix.inventory', return_value={'trae-ide': {}, 'dsh': {}}):
        view = Console(jobs, tmp_path, tmp_path / 'backup')
        path = tmp_path / 'sample.chat.json'
        path.write_text('{}')
        data = dict(source='trae-ide', target='dsh', compact='none', session=path.name)
        cmd = view.command('transfer', data)[0]
        assert cmd[cmd.index('--source-file') + 1] == str(path.resolve())
        for invalid in ('../other.chat.json', str(path.resolve()), 'sample.txt', 'other.chat.json'):
            with pytest.raises(ValueError):
                view.command('transfer', dict(data, session=invalid))


def test_manual_context_and_bound_takeout_return(tmp_path):
    from test_context_handoff import _migration
    project, _, backup, session, _, _, migration, _ = _migration(tmp_path)
    path = tmp_path / 'MyActivity.json'
    path.write_text('[]')
    jobs = Jobs(tmp_path / 'jobs.db')
    clients = {key: {} for key in ('dsh', 'gemini-app', 'grok-bot', 'trae-solo')}
    with patch('agent_matrix.inventory', return_value=clients):
        pending = Console(jobs, project, backup)
        item, = pending.transfers()
        assert item['needsTakeout'] and not item['canReturn']
        view = Console(jobs, project, backup, gemini_takeout=path)
        item, = view.transfers()
        assert item['canReturn'] and not item['id'] and item['openingPrompt']
        assert item['contextFile'] == str(migration / 'context.txt')
        for target in ('gemini-app', 'grok-bot', 'trae-solo'):
            data = dict(source='dsh', target=target, compact='none', session=session)
            with pytest.raises(ValueError):
                view.command('transfer', data)
            data.update(delivery='manual-context')
            cmd = view.command('transfer', data)[0]
            assert '--manual-context' in cmd and '--target-home' not in cmd
            with pytest.raises(ValueError):
                view.command('transfer', dict(data, compact='after'))
        data = {'destination': 'original', 'name': item['name'], 'takeout-chat': 'chat-123',
                'chat-export': 'ignored.json'}
        cmd = view.command('return', data)[0]
        assert cmd[cmd.index('--chat-export') + 1] == str(path.resolve())
        assert '--takeout-chat=chat-123' in cmd and 'ignored.json' not in cmd
        with pytest.raises(ValueError):
            view.command('return', {**data, 'takeout-chat': '../another.json'})
        with pytest.raises(ValueError):
            pending.command('return', data)


def test_bot_requires_bound_cache_and_only_accepts_sidebar_id(tmp_path):
    jobs = Jobs(tmp_path / 'jobs.db')
    directory = tmp_path / 'sand-client-persistence'
    directory.mkdir()
    data = dict(source='grok-bot', target='dsh', compact='none', session='bot-id')
    with patch('agent_matrix.inventory', return_value={'grok-bot': {}, 'dsh': {}}):
        unbound = Console(jobs, tmp_path, tmp_path / 'backup')
        with pytest.raises(ValueError):
            unbound.command('transfer', data)
        view = Console(jobs, tmp_path, tmp_path / 'backup', grok_bot_cache=directory)
        cmd = view.command('transfer', dict(data, **{'source-home': 'other'}))[0]
        assert cmd[cmd.index('--source-home') + 1] == str(directory.resolve())
        assert '--session=bot-id' in cmd and 'other' not in cmd
        assert str(directory) not in str(view.state())


def test_takeout_requires_bound_file_and_only_accepts_chat_id(tmp_path):
    jobs = Jobs(tmp_path / 'jobs.db')
    project = tmp_path / 'project'
    project.mkdir()
    path = tmp_path / 'MyActivity.json'
    path.write_text('[]')
    data = dict(source='gemini-app', target='dsh', compact='none', session='mc123')
    with patch('agent_matrix.inventory', return_value={'gemini-app': {}, 'dsh': {}}):
        unbound = Console(jobs, project, tmp_path / 'backup')
        with pytest.raises(ValueError):
            unbound.command('transfer', data)
        view = Console(jobs, project, tmp_path / 'backup', gemini_takeout=path)
        cmd = view.command('transfer', dict(data, **{'source-file': 'other.json'}))[0]
        assert cmd[cmd.index('--source-file') + 1] == str(path.resolve())
        assert '--takeout-chat=mc123' in cmd and 'other.json' not in cmd
        assert path.name not in str(view.state())
        for bad in ('', '../archive.json', 'https://gemini.google.com/app/mc123'):
            with pytest.raises(ValueError, match='聊天链接'):
                view.command('transfer', dict(data, session=bad))


def test_tasks_are_linked_and_concurrency_is_bounded(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    monkeypatch.delenv('MINDSKIFF_MAX_JOBS', raising=False)
    store = Jobs(tmp_path/'jobs.db')
    def create(idx, **attrs):
        return store.create(dict(cwd=str(tmp_path/str(idx)),caller='master',agent='dsh', **attrs))[0]
    root = create(1)
    with pytest.raises(AgentError):
        create(1)
    sub = create(2,parent_job_id=root)
    third = create(3,parent_job_id=sub)
    assert store.snapshot(third)['root_job_id']==root
    assert store.snapshot(third)['parent_job_id']==sub
    fourth = create(4)
    with ThreadPoolExecutor(max_workers=4) as pool:
        claimed = list(pool.map(store.claim, [root, sub, third, fourth]))
    assert [state for state, job in claimed] == [store.RUNNING] * 4
    with pytest.raises(AgentError):
        create(5)
    monkeypatch.setenv('MINDSKIFF_MAX_JOBS', '6')
    store = Jobs(tmp_path/'jobs.db')
    assert store.claim(create(5))[0] == store.RUNNING
    assert store.claim(create(6))[0] == store.RUNNING
    with pytest.raises(AgentError):
        create(7)


def test_local_console_boundary(tmp_path):
    view=Console(Jobs(tmp_path/'test.db'),tmp_path,tmp_path/'history')
    with pytest.raises(ValueError):
        view.command('return', {'name':'../escape'})
    with ThreadingHTTPServer(('127.0.0.1',0),handler(view)) as server:
        worker=threading.Thread(target=server.serve_forever,daemon=True)
        worker.start()
        try:
            conn=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=5)
            for method,path,headers,status in [
                    ('GET','/',{},200),('GET','/',{'Host':'other.host'},403),
                    ('GET','/state',{},403),('POST','/transfer',{'Origin':'http://untrusted.local'},403)]:
                conn.request(method,path,headers=headers)
                response=conn.getresponse()
                assert response.status==status
                response.read()
            conn.close()
        finally:
            server.shutdown()
            worker.join()


def test_grok_ide_to_agydesktop_and_roots(tmp_path):
    home,db,cid,*_ = test_cursor_history.CursorHistoryTests().fixture(tmp_path)
    before=db.read_bytes()
    project=tmp_path/'app'
    project.mkdir()
    library=tmp_path/'lib'
    library.mkdir()
    args=['mindskiff.py','transfer','--from','grok-ide','--source-home',str(home),'--session',cid,
          '--to','agy-desktop','--target-home',str(tmp_path/'agy'),'--backup-dir',str(tmp_path),
          '--project',str(project),'--root',str(library)]
    with patch.object(sys,'argv',args):
        assert Cli.main()==0
    receipt=next(tmp_path.glob('transfer-*/target.json'))
    data=json.loads(receipt.read_bytes())
    snapshot=SessionFlow.verify(receipt.parent/'source'/'session.json')
    assert snapshot['raw_file']=='native.zip' and snapshot['native_session_id']==cid
    assert str(library) in data['projectMapping']['unmounted'] and 'returnPoint' not in data
    assert db.read_bytes()==before
    rows=PortableMigration.target_history(data,{},30)
    assert [r['text'] for r in rows]==['synthetic prompt','synthetic answer']


def _grok_console_receipt(backups, project, home, *, name='transfer-grok-test', source='grok-ide',
                          target='dsh', issues=None, return_point=True, original_file=None,
                          target_home=None):
    migration = backups / name
    migration.mkdir(parents=True)
    from cursor_return import DB
    point = {'project': str(project), 'originalCursorHome': str(home.resolve()),
             'originalFile': str(original_file or (home / DB).resolve())} if return_point else None
    if point and target == 'grok-ide':
        point['targetHome'] = str((target_home or home).resolve())
    payload = {'sourceProvider': source, 'provider': target, 'sessionId': 'target-session',
               'projectMapping': {'primary': str(project)},
               'grokIdeState': {'blobCount': 4, 'issues': issues or {}}}
    if target == 'grok-ide':
        payload['grokIdeProjection'] = 'complete-text-turns-only'
        payload['textAndCompactRows'] = 4
        payload['targetHome'] = str((target_home or home).resolve())
    if point:
        payload['returnPoint'] = point
    (migration / 'target.json').write_text(json.dumps(payload))
    return migration


def test_grok_ide_console_exposes_profile_and_conditional_route_fields(tmp_path):
    from test_cursor_archive import native_fixture
    home, *_ = native_fixture(tmp_path / 'profile')
    project = tmp_path / 'project'
    project.mkdir()
    with patch('agent_matrix.inventory', return_value={'grok-ide': {}, 'dsh': {}}):
        view = Console(Jobs(tmp_path / 'jobs.db'), project, tmp_path / 'backup', grok_ide_home=home)
    state = view.state()
    assert state['grokIdeProfile'] is True
    route = next(r for r in state['routes'] if r['source'] == 'grok-ide' and r['target'] == 'dsh')
    assert route['return_condition'] == 'explicit-offline-source-home+intact-state+complete-text-turns'
    assert route['source_read_only'] is False
    assert route['source_id_condition'] == 'cursor-composer-id-in-state.vscdb'
    target_route = next(r for r in state['routes'] if r['target'] == 'grok-ide' and r['source'] == 'dsh')
    assert target_route['target_condition'] == 'explicit-offline-target-home+registered-project+optional-leading-summary+complete-text-turns'


def test_grok_ide_console_uses_resolved_profile_and_blocks_other_receipts(tmp_path):
    from test_cursor_archive import native_fixture
    home, *_ = native_fixture(tmp_path / 'profile')
    other, *_ = native_fixture(tmp_path / 'other-profile')
    project = tmp_path / 'project'
    project.mkdir()
    backups = tmp_path / 'backup'
    backups.mkdir()
    with patch('agent_matrix.inventory', return_value={'grok-ide': {}, 'dsh': {}}):
        view = Console(Jobs(tmp_path / 'jobs.db'), project, backups, grok_ide_home=home)
        command = view.command('transfer', {'source': 'grok-ide', 'target': 'dsh',
                                            'compact': 'none', 'session': 'composer-id'})[0]
        assert command[command.index('--source-home') + 1] == str(home.resolve())
        _grok_console_receipt(backups, project, home, name='transfer-valid')
        _grok_console_receipt(backups, project, home, name='transfer-wrong-file',
                              original_file=other / 'wrong.db')
        _grok_console_receipt(backups, project, other, name='transfer-other-home')
        records = {r['name']: r for r in view.transfers()}
        assert records['transfer-valid']['canReturn'] is True
        valid_cmd = view.command('return', {'name': 'transfer-valid', 'destination': 'original'})[0]
        assert str(backups / 'transfer-valid') in valid_cmd
        for name in ('transfer-wrong-file', 'transfer-other-home'):
            with pytest.raises(ValueError, match='未找到可回迁'):
                view.command('return', {'name': name, 'destination': 'original'})
        assert sum(row['canReturn'] for row in records.values()) == 1
        unconfigured = Console(Jobs(tmp_path / 'other-jobs.db'), project, backups)
        assert not any(row['canReturn'] for row in unconfigured.transfers())


@pytest.mark.parametrize(('issues', 'return_point', 'expected'), [
    ({'snapshot-only': 1}, False, '原生状态不完整，仅迁出可读内容'),
    ({}, True, '原生状态已核对，可回迁至指定独立配置'),
    ({}, False, '本次未建立自动回迁点'),
])
def test_grok_ide_transfer_result_explains_return_scope(tmp_path, issues, return_point, expected):
    from test_cursor_archive import native_fixture
    home, *_ = native_fixture(tmp_path / 'profile')
    project = tmp_path / 'project'
    project.mkdir()
    backups = tmp_path / 'backup'
    backups.mkdir()
    _grok_console_receipt(backups, project, home, issues=issues, return_point=return_point)
    with patch('agent_matrix.inventory', return_value={'grok-ide': {}, 'dsh': {}}):
        view = Console(Jobs(tmp_path / 'jobs.db'), project, backups, grok_ide_home=home)
    view.command = lambda *args: (['mindskiff.py', 'transfer'], 'grok-ide', 'dsh')
    result = type('Completed', (), {'returncode': 0, 'stdout': '本次操作记录 transfer-grok-test'.encode()})
    with patch('console_app.subprocess.run', return_value=result):
        response = view.post('transfer', {})
    assert expected in response['message']
    assert ('仅接受完整公开问答' in response['message']) == return_point
    assert ('新会话可保留开头摘要和完整公开问答，不含 IDE 私有状态或附件' in response['message']) == return_point


def test_grok_ide_target_receipts_are_bound_to_console_profile(tmp_path):
    from test_cursor_archive import native_fixture
    home, *_ = native_fixture(tmp_path / 'profile')
    other, *_ = native_fixture(tmp_path / 'other-profile')
    project = tmp_path / 'project'
    project.mkdir()
    backups = tmp_path / 'backup'
    backups.mkdir()
    _grok_console_receipt(backups, project, home, name='transfer-target-valid', source='dsh', target='grok-ide')
    _grok_console_receipt(backups, project, home, name='transfer-target-other', source='dsh', target='grok-ide',
                          target_home=other)
    duplicate = _grok_console_receipt(backups, project, home, name='transfer-other-clone', target='grok-ide')
    receipt = duplicate / 'target.json'
    payload = json.loads(receipt.read_bytes())
    payload['returnPoint']['targetHome'] = str(other)
    receipt.write_text(json.dumps(payload))
    with patch('agent_matrix.inventory', return_value={'grok-ide': {}, 'dsh': {}}):
        view = Console(Jobs(tmp_path / 'jobs.db'), project, backups, grok_ide_home=home)
    records = {row['name']: row for row in view.transfers()}
    assert records['transfer-target-valid']['canReturn'] is True
    assert records['transfer-target-other']['canReturn'] is False
    assert records['transfer-other-clone']['canReturn'] is False
    command = view.command('transfer', {'source': 'dsh', 'target': 'grok-ide',
                                       'compact': 'none', 'session': 'demo'})[0]
    assert command[command.index('--target-home') + 1] == str(home.resolve())
    with pytest.raises(ValueError, match='未找到可回迁'):
        view.command('return', {'name': 'transfer-target-other', 'destination': 'original'})
    view.command = lambda *args: (['mindskiff.py', 'transfer'], 'dsh', 'grok-ide')
    result = type('Completed', (), {'returncode': 0,
                                    'stdout': '本次操作记录 transfer-target-valid'.encode()})
    with patch('console_app.subprocess.run', return_value=result):
        response = view.post('transfer', {})
    assert '启动时指定的独立配置' in response['message']
    assert '2 轮完整公开问答' in response['message']
    assert '窗口显示待验证' in response['message']


@pytest.mark.parametrize('count, expected', [(1, '1 条上下文摘要和 0 轮完整问答'),
                                            (3, '1 条上下文摘要和 1 轮完整问答'),
                                            (2, '未能确认')])
def test_ide_summary_billing_and_receipt_counts(tmp_path, count, expected):
    from test_cursor_archive import native_fixture
    home, *_ = native_fixture(tmp_path / 'profile')
    project = tmp_path / 'project'
    project.mkdir()
    backups = tmp_path / 'backup'
    migration = _grok_console_receipt(backups, project, home, source='dsh', target='grok-ide')
    receipt = migration / 'target.json'
    payload = json.loads(receipt.read_bytes())
    payload.update(grokIdeProjection='summary-and-complete-text-turns', textAndCompactRows=count)
    receipt.write_text(json.dumps(payload))
    with patch('agent_matrix.inventory', return_value={'grok-ide': {}, 'dsh': {}}):
        view = Console(Jobs(tmp_path / 'jobs.db'), project, backups, grok_ide_home=home)
    request = {'source': 'dsh', 'target': 'grok-ide', 'compact': 'after', 'session': 'demo'}
    with pytest.raises(ValueError, match='OpenCode Go'):
        view.command('transfer', request)
    request.update({'compact-provider': 'opencode-go', 'compact-model': 'kimi-k3'})
    command = view.command('transfer', request)[0]
    assert '--compact-provider=opencode-go' in command and '--compact-model=kimi-k3' in command
    result = type('Completed', (), {'returncode': 0, 'stdout': f'本次操作记录 {migration.name}'.encode()})
    with patch('console_app.subprocess.run', return_value=result):
        response = view.post('transfer', request)
    assert expected in response['message']


@pytest.fixture
def grok_installations():
    with patch('agent_matrix.inventory', return_value={'dsh': {}, 'grok-ide': {}, 'grok-agents': {}}):
        yield


def test_grok_agents_console_passes_profile_and_rejects_compressed_target(tmp_path, grok_installations):
    home = tmp_path / 'agents-home'
    home.mkdir()
    project = tmp_path / 'project'
    project.mkdir()
    view = Console(Jobs(tmp_path / 'jobs.db'), project, tmp_path / 'backup', grok_agents_home=home)
    assert view.state()['grokAgentsProfile'] is True
    command = view.command('transfer', {'source': 'dsh', 'target': 'grok-agents',
                                        'compact': 'none', 'session': 'demo'})[0]
    assert command[command.index('--target-home') + 1] == str(home.resolve())
    assert not any(arg.startswith('--model=') for arg in command)
    before = view.command('transfer', {'source': 'dsh', 'target': 'grok-agents',
                                       'compact': 'before', 'session': 'demo'})[0]
    assert '--compact=before' in before
    with pytest.raises(ValueError, match='OpenCode Go'):
        view.command('transfer', {'source': 'dsh', 'target': 'grok-agents',
                                  'compact': 'after', 'session': 'demo'})
    after = view.command('transfer', {'source': 'dsh', 'target': 'grok-agents',
                                      'compact': 'after', 'session': 'demo',
                                      'compact-provider': 'opencode-go', 'compact-model': 'kimi-k3'})[0]
    assert '--compact-provider=opencode-go' in after and '--compact-model=kimi-k3' in after


def test_grok_agents_console_passes_source_profile(tmp_path, grok_installations):
    home = tmp_path / 'agents-home'
    home.mkdir()
    project = tmp_path / 'project'
    project.mkdir()
    view = Console(Jobs(tmp_path / 'jobs.db'), project, tmp_path / 'backup', grok_agents_home=home)
    command = view.command('transfer', {'source': 'grok-agents', 'target': 'dsh',
                                        'compact': 'before', 'session': 'demo'})[0]
    assert command[command.index('--source-home') + 1] == str(home.resolve())


@pytest.mark.parametrize(('direction', 'mismatch'), [
    ('agents-to-ide', 'source-home'), ('agents-to-ide', 'session-id'),
    ('agents-to-ide', 'target-home'), ('ide-to-agents', 'source-home'),
    ('ide-to-agents', 'target-home'),
])
def test_grok_agents_and_ide_returns_require_matching_receipt_bindings(tmp_path, direction, mismatch, grok_installations):
    from grok_agents_return import DATABASE, SESSIONS
    from cursor_return import DB
    from test_cursor_archive import native_fixture

    project = tmp_path / 'project'
    project.mkdir()
    agents_home = tmp_path / 'agents-home'
    agents_home.mkdir()
    other_agents_home = tmp_path / 'other-agents-home'
    other_agents_home.mkdir()
    ide_home, *_ = native_fixture(tmp_path / 'ide-home')
    other_ide_home, *_ = native_fixture(tmp_path / 'other-ide-home')
    backups = tmp_path / 'backup'
    backups.mkdir()

    if direction == 'agents-to-ide':
        source, target, session_id = 'grok-agents', 'grok-ide', 'agents-session'
        source_home, target_home = agents_home, ide_home
        original_file = agents_home / SESSIONS / session_id / DATABASE
        state_key, state = 'grokAgentsState', {'issues': {}}
        source_home_key = 'originalGrokAgentsHome'
    else:
        source, target, session_id = 'grok-ide', 'grok-agents', 'ide-session'
        source_home, target_home = ide_home, agents_home
        original_file = ide_home / DB
        state_key, state = 'grokIdeState', {'issues': {}}
        source_home_key = 'originalCursorHome'

    def receipt(name, bad=None):
        migration = backups / name
        migration.mkdir()
        bound_source = other_agents_home if direction == 'agents-to-ide' else other_ide_home
        bound_target = other_ide_home if target == 'grok-ide' else other_agents_home
        bound_id = 'different-session' if bad == 'session-id' else session_id
        point = {'project': str(project), 'originalFile': str(original_file),
                 source_home_key: str(bound_source if bad == 'source-home' else source_home),
                 'targetHome': str(bound_target if bad == 'target-home' else target_home)}
        data = {'sourceProvider': source, 'provider': target, 'sourceSessionId': bound_id,
                'sessionId': 'target-session', 'targetHome': point['targetHome'],
                'projectMapping': {'primary': str(project)}, state_key: state, 'returnPoint': point}
        (migration / 'target.json').write_text(json.dumps(data))
        return migration

    valid = receipt('transfer-valid')
    invalid = receipt('transfer-invalid', mismatch)
    kwargs = {'grok_agents_home': agents_home, 'grok_ide_home': ide_home}
    view = Console(Jobs(tmp_path / f'{direction}-{mismatch}.db'), project, backups, **kwargs)
    records = {row['name']: row for row in view.transfers()}
    assert records[valid.name]['canReturn'] is True
    assert records[invalid.name]['canReturn'] is False
    with pytest.raises(ValueError, match='未找到可回迁'):
        view.command('return', {'name': invalid.name, 'destination': 'original'})

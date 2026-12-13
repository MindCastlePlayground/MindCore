import sys
import json
import threading
import http.client
from unittest.mock import patch
from http.server import ThreadingHTTPServer

import pytest
from agent_runner import AgentError
from mindcore import Cli, PortableMigration
from mindcore_mcp import Jobs
from console_app import forecast, Console, handler, summary_stats
from session_flow import SessionFlow
import test_cursor_history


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
    monkeypatch.delenv('MINDCORE_MAX_JOBS', raising=False)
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
    monkeypatch.setenv('MINDCORE_MAX_JOBS', '6')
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
    args=['mindcore.py','transfer','--from','grok-ide','--source-home',str(home),'--session',cid,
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

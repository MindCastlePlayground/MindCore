"""Offline end-to-end regression for ACP model and effort selection."""

import json
import sqlite3
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path
from textwrap import dedent
from unittest.mock import Mock, patch

import pytest

from agent_runner import Acp, AgentError
from mindskiff_mcp import Cli, Jobs, Server
from test_mcp_reconnect import payload, run_rpc


ROOT = Path(__file__).resolve().parent


def _fixture(tmp_path):
    state = tmp_path / 'jobs.sqlite'
    config = tmp_path / 'config.json'
    acp = tmp_path / 'fake_acp.py'
    trace = tmp_path / 'acp.jsonl'
    acp.write_text(dedent('''\
        import json
        import os
        import sys

        trace = os.environ['FAKE_ACP_TRACE']
        model, effort = 'gemini-2.5-flash', 'low'
        options = [
            {
                'id': 'model-choice', 'category': 'model', 'type': 'select',
                'currentValue': model,
                'options': [
                    {'value': 'gemini-2.5-flash', 'name': 'Flash'},
                    {'value': 'gemini-4-hydrogen', 'name': 'Hydrogen'},
                ],
            },
            {
                'id': 'thought-choice', 'category': 'thought_level', 'type': 'select',
                'currentValue': effort,
                'options': [
                    {'value': 'low', 'name': 'Low'},
                    {'value': 'high', 'name': 'High'},
                ],
            },
        ]

        for line in sys.stdin:
            request = json.loads(line)
            method = request['method']
            params = request.get('params', {})
            result = {}

            if method == 'initialize':
                result = {'protocolVersion': 1, 'agentCapabilities': {'loadSession': True}}
            elif method == 'session/new':
                result = {'sessionId': 'native-fixture-session', 'configOptions': options}
            elif method == 'session/load':
                result = {'configOptions': options}
            elif method == 'session/set_config_option':
                if params['configId'] == 'model-choice':
                    model = params['value']
                if params['configId'] == 'thought-choice':
                    effort = params['value']
                options = [
                    {**option, 'currentValue': model if option['category'] == 'model' else effort}
                    for option in options
                ]
                result = {'configOptions': options}
            elif method == 'session/prompt':
                result = {'stopReason': 'end_turn'}

            with open(trace, 'a', encoding='utf-8') as log:
                log.write(json.dumps({
                    'method': method, 'params': params, 'model': model, 'effort': effort,
                }) + '\\n')
            if 'id' in request:
                print(json.dumps({'jsonrpc': '2.0', 'id': request['id'], 'result': result}), flush=True)
        '''), encoding='utf-8')
    config.write_text(json.dumps({'agents': {'agy': {
        'command': sys.executable, 'args': [str(acp)],
        'env': {'FAKE_ACP_TRACE': str(trace)},
    }}}), encoding='utf-8')
    return state, config, trace


def _read_trace(path):
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()] if path.exists() else []


def _compact_rpc(state, root, methods, config):
    requests = [{'jsonrpc': '2.0', 'id': i, 'method': method, 'params': params}
                for i, (method, params) in enumerate(methods, 1)]
    command = [sys.executable, str(ROOT / 'mindskiff_mcp.py'), '--state', str(state),
               'serve', '--root', str(root), '--config', str(config), '--compact-tools']
    completed = subprocess.run(command, input=''.join(json.dumps(q) + '\n' for q in requests),
                               capture_output=True, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                               timeout=15, encoding='utf-8', check=True)
    return [json.loads(line)['result'] for line in completed.stdout.splitlines()]


def _wait_status(state, cwd, config, job_id):
    result, = run_rpc(state, cwd, [('status', {'job_id': job_id, 'wait_seconds': 10})], config)
    return payload(result)


def test_agy_models_dispatch_and_resume_preserve_acp_selections(tmp_path):
    state, config, trace = _fixture(tmp_path)
    model_result, = run_rpc(state, tmp_path, [
        ('models', {'agent': 'agy', 'cwd': str(tmp_path), 'model': 'gemini-4-hydrogen-high'}),
    ], config)
    assert not model_result['isError'], payload(model_result)
    catalog = payload(model_result)
    assert catalog['model']['currentValue'] == catalog['model_id'] == 'gemini-4-hydrogen'
    assert catalog['thought_level']['currentValue'] == catalog['effort'] == 'high'
    assert any(o['value'] == 'gemini-4-hydrogen' for o in catalog['model']['options'])
    assert not any(item['method'] == 'session/prompt' for item in _read_trace(trace))

    request = {'agent': 'agy', 'cwd': str(tmp_path), 'prompt': 'fixture prompt',
               'caller': 'offline-test', 'model': 'gemini-4-hydrogen', 'effort': 'high'}
    dispatched, = run_rpc(state, tmp_path, [('dispatch', request)], config)
    job_id = payload(dispatched)['job_id']
    status = _wait_status(state, tmp_path, config, job_id)
    assert status['status'] == 'completed'
    assert status['model_id'] == 'gemini-4-hydrogen'
    assert status['effort'] == status['requested_effort'] == 'high'
    assert status['model'] == 'gemini-4-hydrogen'
    inbox, = run_rpc(state, tmp_path, [('inbox', {'caller': 'offline-test'})], config)
    delivered = payload(inbox)
    assert delivered and delivered[0]['model_id'] == 'gemini-4-hydrogen'
    assert delivered[0]['effort'] == delivered[0]['requested_effort'] == 'high'

    resumed, = run_rpc(state, tmp_path, [('dispatch', {
        'agent': 'agy', 'cwd': str(tmp_path), 'prompt': 'continue', 'caller': 'offline-test',
        'resume_job_id': job_id,
    })], config)
    resumed_id = payload(resumed)['job_id']
    resumed_status = _wait_status(state, tmp_path, config, resumed_id)
    assert resumed_status['status'] == 'completed'
    assert resumed_status['session_id'] == status['session_id'] == 'native-fixture-session'
    assert resumed_status['model_id'] == status['model_id']
    assert resumed_status['effort'] == resumed_status['requested_effort'] == 'high'
    calls = _read_trace(trace)
    prompts = [item for item in calls if item['method'] == 'session/prompt']
    loads = [item for item in calls if item['method'] == 'session/load']
    assert len(prompts) == 2 and len(loads) == 1
    assert loads[0]['params']['sessionId'] == prompts[1]['params']['sessionId'] == 'native-fixture-session'
    assert prompts[0]['model'] == prompts[1]['model'] == 'gemini-4-hydrogen'
    assert prompts[0]['effort'] == prompts[1]['effort'] == 'high'


def test_agy_compact_tools_isolate_outside_catalog_and_reject_project_dispatch(tmp_path):
    state, config, trace = _fixture(tmp_path)
    isolated = tmp_path / 'isolated'
    isolated.mkdir()
    outside = {'agent': 'agy', 'cwd': str(tmp_path)}
    listed, query, dispatch = _compact_rpc(state, isolated, [
        ('tools/list', {}),
        ('tools/call', {'name': 'models', 'arguments': outside}),
        ('tools/call', {'name': 'dispatch', 'arguments': {**outside, 'prompt': 'fixture'}}),
    ], config)
    tools = {tool['name']: tool['inputSchema'] for tool in listed['tools']}
    for name in ('models', 'dispatch'):
        assert tools[name]['properties']['effort']['type'] == 'string'
    assert not query['isError'] and dispatch['isError']
    assert payload(query)['scope'] == 'isolated' and payload(query)['cwd'] is None
    calls = _read_trace(trace)
    assert [call['method'] for call in calls] == ['initialize', 'session/new']
    assert Path(calls[-1]['params']['cwd']) != tmp_path


def test_agy_cli_models_new_and_resume_can_change_effort(tmp_path):
    state, config, _ = _fixture(tmp_path)

    def cli(*arguments):
        completed = subprocess.run(
            [sys.executable, '-B', str(ROOT / 'mindskiff.py'), *map(str, arguments)],
            cwd=ROOT, capture_output=True, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            timeout=30, encoding='utf-8', check=True,
        )
        return json.loads(completed.stdout)

    catalog = cli('models', '--to', 'agy', '--cwd', tmp_path, '--config', config,
                  '--model', 'gemini-4-hydrogen-high')
    assert catalog['model_id'] == 'gemini-4-hydrogen'
    assert catalog['effort'] == 'high'

    created = cli('call', '--to', 'agy', '--mode', 'new', '--state', state, '--cwd', tmp_path,
                  '--config', config, '--model', 'gemini-4-hydrogen-high', '--text', 'offline fixture')
    job_id = created['job_id']
    first = cli('job', '--state', state, 'status', job_id, '--wait-seconds', '10')
    assert first['status'] == 'completed'
    assert (first['model_id'], first['effort']) == ('gemini-4-hydrogen', 'high')

    resumed = cli('call', '--to', 'agy', '--mode', 'resume', '--state', state, '--cwd', tmp_path,
                  '--config', config, '--resume-job-id', job_id, '--effort', 'low',
                  '--text', 'change only the reasoning level')
    second = cli('job', '--state', state, 'status', resumed['job_id'], '--wait-seconds', '10')
    assert second['status'] == 'completed'
    assert (second['model_id'], second['effort']) == ('gemini-4-hydrogen', 'low')


def _options(current='default', level='low', levels=('low', 'high')):
    model = {'category': 'model', 'type': 'select', 'id': 'pick', 'currentValue': current,
             'options': [{'group': 'provider', 'options': [{'value': 'default'}, {'value': 'native'}]}]}
    thinking = {'category': 'thought_level', 'type': 'select', 'id': 'reasoning_effort',
                'currentValue': level, 'options': [{'value': value} for value in levels]}
    return {'configOptions': [model, thinking] if levels else [model]}


@pytest.mark.parametrize(('model', 'effort', 'responses', 'reason'), [
    ('absent', None, [], '模型'),
    ('native-high', 'low', [], '冲突'),
    ('default', 'max', [], '不支持'),
    ('native', 'high', [_options('native', levels=())], '不支持'),
    ('native', None, [{}], '未确认实际模型'),
    ('native', None, [_options()], '实际模型'),
    ('default', 'high', [_options('native', 'high')], '未确认实际模型'),
    ('default', 'high', [_options(levels=())], '未确认实际推理档位'),
    ('default', 'high', [_options()], '未确认实际推理档位'),
])
def test_agy_rejects_unconfirmed_selection_before_prompt(model, effort, responses, reason):
    store = Mock()
    client = Acp({'agent': 'agy', 'model': model, 'effort': effort, 'prompt': 'never sent'}, store)
    client.connected = nullcontext
    client.open_session = Mock(return_value=_options())
    client.call = Mock(side_effect=responses)
    with pytest.raises(AgentError, match=reason):
        client.run()
    assert all(call.args[0] == 'session/set_config_option' for call in client.call.call_args_list)
    store.selection.assert_not_called()


def test_native_id_wins_and_non_agy_uses_its_own_grouped_options():
    assert Acp.resolve_agy_model('native-high', 'low', {'native', 'native-high'}) == ('native-high', 'low')
    client = Acp({'agent': 'dsh', 'model': 'native', 'effort': 'high'})
    client.session = 'test'
    client.call = Mock(side_effect=[_options('native'), _options('native', 'high')])
    model, thought = client.configure(_options(levels=('low',)))
    assert (model['currentValue'], thought['currentValue']) == ('native', 'high')
    assert [(call.args[1]['configId'], call.args[1]['value']) for call in client.call.call_args_list] == [
        ('pick', 'native'), ('reasoning_effort', 'high')]
    with pytest.raises(AgentError, match='模型'):
        Acp({'agent': 'dsh', 'model': 'native-high'}).configure(_options(), catalog=True)


def test_catalog_and_dispatch_preserve_legacy_acp_without_fabricating_confirmation():
    legacy = {'models': {'currentModelId': 'one', 'availableModels': [{'modelId': 'one'}, {'modelId': 'two'}]}}
    client = Acp({'agent': 'legacy'})
    model, thinking = client.configure(legacy, catalog=True)
    assert model['currentValue'] == 'one' and thinking is None
    client.job['model'] = 'two'
    client.call = Mock(return_value=None)
    assert client.configure(legacy) == (None, None)
    with pytest.raises(AgentError, match='未确认实际模型'):
        client.configure(legacy, catalog=True)


def test_workspace_and_effort_restrictions(tmp_path):
    other = tmp_path / 'second'
    other.mkdir()
    server = Server(None, None, [tmp_path, other])
    with patch('agent_runner.Runner.models', return_value={}) as models:
        assert server.invoke('models', {'agent': 'agy'})['scope'] == 'isolated'
        assert Path(models.call_args.args[0]['cwd']) not in server.roots
    with pytest.raises(AgentError, match='模型目录'):
        server.invoke('models', {'agent': 'grok-app', 'cwd': str(other)})
    for agent, mode in [('workbuddy', 'new'), ('grok-app', 'new'), ('agy', 'live')]:
        with pytest.raises(AgentError, match='effort'):
            server.invoke('dispatch', {'agent': agent, 'mode': mode, 'cwd': str(other),
                                       'prompt': 'never sent', 'effort': 'high'})


def test_codex_project_scopes_authority_to_trusted_launch_directory(tmp_path, monkeypatch):
    home = tmp_path.resolve()
    project, sibling, explicit = home / 'project', home / 'other', home / 'fixed'
    client = home / 'OpenAI' / 'Codex' / 'bin'
    for path in (project, sibling, explicit, client, project / 'child'):
        path.mkdir(parents=True)
    monkeypatch.setenv('CODEX_HOME', str(home))
    monkeypatch.setenv('LOCALAPPDATA', str(home))
    monkeypatch.setattr(Path, 'home', lambda: home)
    (home / 'config.toml').write_text(''.join(
        f'[projects.{json.dumps(str(path))}]\ntrust_level = "trusted"\n'
        for path in (home, project, sibling, client)), encoding='utf-8')
    monkeypatch.chdir(project)
    assert Cli.roots([explicit], False) == [explicit]
    assert Cli.roots(None, False) == [project]
    assert Cli.roots([project], True) == [project]
    roots = Cli.roots([explicit], True)
    assert roots == [explicit, project]
    with pytest.raises(AgentError, match='允许范围'):
        Server(None, None, roots).confined(sibling)
    for denied in (home, client, project / 'child'):
        monkeypatch.chdir(denied)
        assert Cli.roots([explicit], True) == [explicit]
        assert Cli.roots(None, True) == []


def test_upgrade_job_database_keeps_old_receipts_and_unknown_selection(tmp_path):
    path = tmp_path / 'jobs.sqlite'
    with sqlite3.connect(path) as db:
        db.execute('''CREATE TABLE jobs (job_id TEXT PRIMARY KEY, caller TEXT, cwd TEXT, created REAL,
                      updated REAL, status TEXT, spec TEXT, session_id TEXT, permission TEXT, decision TEXT,
                      cancel INTEGER, message TEXT, reply TEXT, ack INTEGER)''')
        db.execute('''INSERT INTO jobs (job_id, spec, session_id, status, reply) VALUES (?,?,?,?,?)''',
                   ('old', json.dumps({'agent': 'agy', 'model': 'old-model'}), 'native-id', 'completed', 'old text'))
    row = Jobs(path).snapshot('old')
    assert (row['session_id'], row['model'], row['reply']) == ('native-id', 'old-model', 'old text')
    assert row['model_id'] is row['requested_effort'] is row['effort'] is None


def test_progress_ignores_load_history_and_unrelated_events():
    rpc = Acp({'job_id': 'job'}, Mock())
    rpc.session = 'active'
    def update(session_update, sid='active', **kwargs):
        rpc.update({'method': 'session/update', 'params': {'sessionId': sid, 'update': {
            'sessionUpdate': session_update, **kwargs}}})
    update('agent_message_chunk', content={'type': 'text', 'text': 'past'})
    rpc.progress = {}
    update('agent_message_chunk', sid='foreign', content={'type': 'text', 'text': 'unrelated'})
    update('tool_call', toolCallId='x', kind='read', rawInput={'private': 'sensitive'})
    update('tool_call_update', toolCallId='x', status='completed')
    update('plan', entries=[{'content': 'test', 'status': 'completed'}])
    update('agent_message_chunk', content={'type': 'text', 'text': 'x' * 18000})
    assert rpc.fragments == ['x' * 18000]
    assert rpc.progress == {'item': {'kind': 'read', 'toolCallId': 'x', 'status': 'completed'},
                            'plan': [{'content': 'test', 'status': 'completed'}], 'text': 'x' * 16000}

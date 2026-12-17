"""Offline tests for native catalogs, job evidence, and provider routing."""

import json
import sys
from textwrap import dedent
from unittest.mock import Mock, patch

import pytest

from agent_runner import Acp, AgentError, Runner
from mindskiff_mcp import Server
from claude_runner import ClaudeRunner
from test_mcp_reconnect import payload, run_rpc


@pytest.fixture
def cli_config(tmp_path):
    script = tmp_path / 'native.py'
    script.write_text(dedent(r'''
        import json, sys
        from pathlib import Path

        args = sys.argv[1:]
        def emit(data):
            print(json.dumps(data), flush=True)

        if 'app-server' in args:
            for line in sys.stdin:
                request = json.loads(line)
                if 'id' not in request:
                    continue
                method = request['method']
                result = {}
                if method == 'config/read':
                    assert Path(request['params']['cwd']) == Path.cwd()
                    result = {'config': {'model': 'alpha', 'model_reasoning_effort': 'low',
                                         'provider_settings': 'PRIVATE'}}
                if method == 'model/list':
                    result = {'data': [{'id': 'id-a', 'model': 'alpha', 'displayName': 'Alpha',
                              'supportedReasoningEfforts': [{'reasoningEffort': 'low'},
                                                            {'reasoningEffort': 'high'}]}]}
                thread = {'id': 'sid', 'model': 'alpha', 'cwd': str(Path.cwd()), 'reasoningEffort': 'high'}
                if method == 'thread/read':
                    result = {'thread': thread}
                if method in ('thread/start', 'thread/resume'):
                    result = {'thread': thread, **thread, 'modelProvider': 'fixture'}
                    resume = request['params'].get('threadId')
                if method == 'turn/start':
                    params = request['params']
                    with open('turns', 'a') as log:
                        print(json.dumps([resume, params['model'], params['effort']]), file=log)
                    result = {'turn': {'id': 't'}}
                    emit({'method': 'item/completed', 'params': {'threadId': 'sid', 'turnId': 't',
                          'item': {'type': 'agentMessage', 'text': 'ok'}}})
                    emit({'method': 'turn/completed', 'params': {'threadId': 'sid',
                          'turn': {'id': 't', 'status': 'completed'}}})
                emit({'id': request['id'], 'result': result})
        else:
            assert '--input-format' in args and '--output-format' in args
            request = json.loads(sys.stdin.readline())
            assert request['request']['subtype'] == 'initialize'
            emit({'type': 'control_response', 'response': {'request_id': request['request_id'],
                  'subtype': 'success', 'response': {'account': 'PRIVATE', 'models': [
                  {'value': 'opus', 'displayName': 'Alias', 'resolvedModel': 'custom',
                   'supportedEffortLevels': ['medium', 'high']}]}}})
            line = sys.stdin.readline()
            if line:
                assert json.loads(line)['type'] == 'user'
                with open('turns', 'a') as log:
                    print(json.dumps(args), file=log)
                emit({'type': 'result', 'subtype': 'success', 'session_id': 'sid', 'result': 'ok',
                      'modelUsage': {'custom': {'inputTokens': 1}}})
    '''), encoding='utf-8')
    config = tmp_path / 'agents.json'
    config.write_text(json.dumps({'agents': {
        name: {'command': sys.executable, 'args': [str(script)]}
        for name in ('codex', 'codex-desktop', 'claude-code', 'claude-desktop')}}), encoding='utf-8')
    return config


@pytest.mark.parametrize('agent', ['codex', 'codex-desktop', 'claude-code', 'claude-desktop'])
def test_native_catalog_and_worker(tmp_path, cli_config, agent):
    state = tmp_path / 'jobs.sqlite'
    codex = agent.startswith('codex')
    selected = {'agent': agent, 'model': 'alpha' if codex else 'opus', 'effort': 'high'}
    result, = run_rpc(state, tmp_path, [('models', selected)], cli_config)
    assert not result['isError'] and 'PRIVATE' not in str(result)
    catalog = payload(result)
    assert catalog['source'] == ('codex-app-server' if codex else 'claude-code')
    assert catalog['thought_level']['currentValue'] == 'high'
    assert catalog['model_id'] is None and catalog['effort'] is None
    if not codex:
        assert catalog['model']['options'][0]['resolvedModel'] == 'custom'
    request = {**selected, 'prompt': 'verify', 'cwd': str(tmp_path), 'caller': 'tester'}

    def turn(data):
        created, = run_rpc(state, tmp_path, [('dispatch', data)], cli_config)
        status, = run_rpc(state, tmp_path, [('status', {'job_id': payload(created)['job_id'],
                                                        'wait_seconds': 10})], cli_config)
        return payload(status)

    invalid = turn({**request, 'effort': 'unknown'})
    assert invalid['status'] == 'failed' and 'effort' in invalid['message']
    assert not (tmp_path / 'turns').exists()
    first = turn(request)
    assert first['status'] == 'completed' and first['requested_effort'] == 'high'
    assert (first['model_id'], first['effort']) == (('alpha', 'high') if codex else ('custom', None))
    resumed = turn({'agent': agent, 'caller': 'tester', 'cwd': str(tmp_path), 'prompt': 'continue',
                    'resume_job_id': first['job_id']})
    assert (resumed['status'], resumed['model'], resumed['requested_effort']) == (
        'completed', selected['model'], 'high')
    flags = [json.loads(line) for line in (tmp_path / 'turns').read_text().splitlines()]
    assert len(flags) == 2 and 'sid' in flags[1]
    assert first['reply'] == resumed['reply'] == 'ok'
    if codex:
        assert flags == [[None, 'alpha', 'high'], ['sid', 'alpha', 'high']]
    else:
        for args in flags:
            assert args[args.index('--model') + 1] == selected['model']
            assert args[args.index('--effort') + 1] == 'high'


def test_wake_route_uses_own_effort(tmp_path, cli_config):
    server = Server(None, cli_config, [tmp_path])
    route = {'agent': 'claude-code', 'session_id': 'session', 'cwd': str(tmp_path),
             'model': 'opus', 'effort': 'medium'}
    server.callers['cli'] = route
    with patch.object(Server, 'enqueue') as enqueue:
        request = {'agent': 'codex', 'cwd': str(tmp_path), 'caller': 'cli', 'prompt': 'go',
                   'effort': 'high', 'wake_caller': True}
        server.invoke('dispatch', request)
        spec = enqueue.call_args.args[1]
        assert spec['effort'] == 'high' and spec['wake_route']['effort'] == 'medium'
        route['mode'] = 'live'
        with pytest.raises(AgentError, match='effort'):
            server.invoke('dispatch', request)


def test_go_catalog_is_explicit_and_rechecked_before_launch(tmp_path):
    server = Server(None, None, [tmp_path], compact_tools=True)
    query = {'agent': 'codex', 'provider': 'opencode-go'}
    with patch('go_provider.models', return_value={'source': 'opencode-go'}) as discovery:
        assert server.invoke('models', query)['source'] == 'opencode-go'
        discovery.assert_called_once()
        with pytest.raises(AgentError, match='provider'):
            server.invoke('models', {**query, 'provider': 'unknown'})
        discovery.side_effect = ValueError('effort mismatch')
        for agent in ('aider', 'codex-desktop'):
            with pytest.raises(AgentError, match='effort mismatch'):
                Runner.run({'agent': agent, 'profile': Runner.DEFAULTS[agent],
                            'model': 'opencode-go/fixture', 'effort': 'low'}, None)


def test_acp_modern_model_must_be_confirmed_before_prompt():
    client = Acp({'agent': 'grok', 'model': 'two'})
    client.call = Mock(return_value={})
    with pytest.raises(AgentError, match='未确认实际模型'):
        client.configure({'configOptions': [{'id': 'model', 'currentValue': 'one',
                                            'options': [{'value': 'one'}, {'value': 'two'}]}]})


def test_defaults_and_capability_advertisement(tmp_path):
    flags = ClaudeRunner({'job_id': 'test', 'profile': Runner.DEFAULTS['claude-code']}, None).args()
    assert flags[flags.index('--model') + 1] == 'claude-opus-5-5'
    assert flags[flags.index('--effort') + 1] == 'medium'
    server = Server(None, None, [tmp_path])
    agents = {item['agent']: item for item in server.invoke('agents', {})}
    assert {name for name, info in agents.items() if info['model_catalog'] is None} == {'grok-app'}
    for agent, info in agents.items():
        row, = server.invoke('matrix', {'source': 'codex', 'target': agent})
        assert (row['model_catalog'], row['effort_mode']) == (info['model_catalog'], info['effort_mode'])

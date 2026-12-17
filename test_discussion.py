"""Exercise the public discussion flow with real workers and offline protocol peers."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from agent_runner import AgentError
from mindskiff_mcp import Jobs, Server
from test_agy_mcp import _fixture, _read_trace, _compact_rpc
from test_codex_runner import app_server, dispatch, runtime, records, wait_for
from test_mcp_reconnect import ROOT, payload


def discussion_fixture(tmp_path):
    state, config, trace = _fixture(tmp_path)
    script = tmp_path / 'fake_acp.py'
    script.write_text(script.read_text(encoding='utf-8').replace('hydrogen', 'neon').replace(
        "result = {'stopReason': 'end_turn'}", """
        sid = 'native-fixture-session'
        print(json.dumps({'method': 'session/request_permission', 'id': 'deny',
                          'params': {'sessionId': sid, 'options': []}}), flush=True)
        assert json.loads(sys.stdin.readline())['result']['outcome']['outcome'] == 'cancelled'
        update = {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'answer'}}
        print(json.dumps({'method': 'session/update', 'params': {'sessionId': sid, 'update': update}}), flush=True)
        result = {'stopReason': 'end_turn', 'usage': {'cachedReadTokens': 123}}
        """), encoding='utf-8')
    return state, config, trace


def test_four_turns_keep_one_session_and_allow_only_shared_evidence(tmp_path):
    state, config, trace = discussion_fixture(tmp_path)
    project = tmp_path / 'unrelated'
    project.mkdir()
    shared = tmp_path / 'README.md'
    shared.write_text('Business rule', encoding='utf-8')
    server = Server(Jobs(state), config, [project], compact_tools=True, evidence_files=[shared])
    args = dict(caller='tester', agent='agy', prompt='debate', mode='discuss', cwd=str(tmp_path))
    for change in ({'evidence': [str(config)]}, {'caller': ' '}, {'keep_alive_seconds': 301},
                   {'agent': 'grok'}, {'mode': 'new'}, {'resume_session': 'unknown'}):
        with pytest.raises(AgentError):
            server.invoke('dispatch', {**args, **change})
    results = []
    for n in range(4):
        data = dict(args, keep_alive_seconds=20 if n % 2 == 0 else 0)
        if n == 0:
            data.update(model='gemini-4-neon-high')
        elif n == 2:
            data.update(mode='resume', resume_session=results[1]['session_id'])
        else:
            data.pop('mode')
            data.pop('cwd')
            data['resume_job_id'] = results[-1]['job_id']
        if n == 3:
            data['evidence'] = [str(shared)]
        job = server.invoke('dispatch', data)
        done = server.invoke('wait', {'job_id': job['job_id'], 'timeout': 10, 'ack': True, 'caller': 'tester'})
        assert done['status'] == 'completed', done
        assert done['session_id'] == 'native-fixture-session'
        assert (done['model_id'], done['effort']) == ('gemini-4-neon', 'high')
        assert done['acknowledged'] and done['reply'] == 'answer'
        assert 'text' not in done['progress'] and done['progress']['usage']['cachedReadTokens'] == 123
        assert done['metrics']['reused'] == bool(n % 2)
        assert done['metrics']['startup_ms'] >= 0
        assert done['parent_job_id'] == done['resume_job_id'] == (results[-1]['job_id'] if n else None)
        results.append(done)
        assert done['root_job_id'] == results[0]['job_id']
        assert done['cwd'] == results[0]['cwd'] != str(tmp_path)
        assert server.invoke('inbox', {'caller': 'tester'}) == []
    assert results[2]['metrics']['resume_ms'] >= 0
    assert done['evidence'][0]['name'] == shared.name
    assert not list(Path(done['cwd']).iterdir())
    calls = _read_trace(trace)
    methods = [row['method'] for row in calls]
    assert methods.count('initialize') == 2 and methods.count('session/load') == 1
    prompts = [row['params']['prompt'][0]['text'] for row in calls if row['method'] == 'session/prompt']
    assert len(prompts) == 4
    assert all('Business rule' not in text for text in prompts[:3])
    assert 'Business rule' in prompts[-1] and str(tmp_path) not in prompts[-1]
    for link in (dict(resume_job_id=done['job_id']), dict(resume_session=done['session_id'])):
        with pytest.raises(AgentError, match='调用方'):
            server.invoke('dispatch', dict(args, **link, caller='other'))


@pytest.mark.parametrize('disconnect', ['idle', 'selection', 'prompt'])
def test_disconnect_restores_only_before_prompt(tmp_path, disconnect):
    state, config, trace = discussion_fixture(tmp_path)
    script = tmp_path / 'fake_acp.py'
    if disconnect == 'idle':
        with script.open('a', encoding='utf-8') as stream:
            stream.write("\n    if method == 'session/prompt': sys.exit(0)\n")
    else:
        condition = ("method == 'session/set_config_option'" if disconnect == 'selection'
                     else "method == 'session/prompt' and 'next' in params['prompt'][0]['text']")
        script.write_text(script.read_text(encoding='utf-8').replace(
            "    if 'id' in request:", f"    if {condition}: sys.exit(0)\n    if 'id' in request:"),
            encoding='utf-8')
    server = Server(Jobs(state), config, [])
    args = dict(mode='discuss', caller='tester', agent='agy', prompt='first', keep_alive_seconds=10)
    first = server.invoke('dispatch', args)
    done = server.invoke('wait', dict(job_id=first['job_id'], timeout=10))
    assert done['status'] == 'completed'
    second = server.invoke('dispatch', dict(args, resume_job_id=first['job_id'], prompt='next', keep_alive_seconds=0))
    result = server.invoke('wait', dict(job_id=second['job_id'], timeout=10))
    assert result['status'] == ('failed' if disconnect == 'prompt' else 'completed')
    assert result['session_id'] == done['session_id']
    assert result['metrics']['reused'] == (disconnect == 'prompt')
    methods = [row['method'] for row in _read_trace(trace)]
    assert methods.count('session/prompt') == 2
    assert methods.count('session/load') == (0 if disconnect == 'prompt' else 1)


def test_codex_discuss_is_read_only_and_declines_approval(tmp_path, app_server, monkeypatch):
    config, _ = app_server
    script = tmp_path / 'fake_app_server.py'
    monkeypatch.setenv('CODEX_HOME', str(tmp_path))
    (tmp_path / 'config.toml').write_text('[mcp_servers.example]\nenabled=true\n', encoding='utf-8')
    script.write_text(script.read_text(encoding='utf-8').replace(
        "Path.cwd() / 'app_server.jsonl'", "Path(__file__).parent / 'app_server.jsonl'").replace(
        "'modelProvider': 'openai', 'reasoningEffort': effort",
        "'sandbox': {'type': 'readOnly'}, 'approvalPolicy': 'never', 'modelProvider': 'openai', 'reasoningEffort': effort"),
        encoding='utf-8')
    server = Server(Jobs(tmp_path / 'jobs.sqlite'), config, [])
    args = dict(agent='codex', mode='discuss', prompt='WAIT_APPROVAL', caller='tester', model='alpha', effort='high')
    first = server.invoke('dispatch', args)
    done = server.invoke('wait', dict(job_id=first['job_id'], timeout=10))
    assert done['status'] == 'completed' and done['reply'] == 'approval decline'
    second = server.invoke('dispatch', dict(agent='codex', caller='tester', prompt='next', resume_job_id=first['job_id']))
    resumed = server.invoke('wait', dict(job_id=second['job_id'], timeout=10))
    assert resumed['status'] == 'completed' and resumed['session_id'] == done['session_id']
    assert 'text' not in resumed['progress']
    requests = records(tmp_path)
    assert 'mcp_servers.example.enabled=false' in requests[0]['argv']
    for method in ('thread/start', 'thread/resume'):
        params = next(row['params'] for row in requests if row.get('method') == method)
        assert params['approvalPolicy'] == 'never' and params['sandbox'] == 'read-only'
        assert params['model'] == 'alpha' and params['config']['model_reasoning_effort'] == 'high'


def test_stdio_wait_does_not_block_status_or_cancel(runtime):
    jobs, server, workspace = runtime
    first = dispatch(server, workspace, 'WAIT_STEER')
    identity = first['job_id']
    wait_for(jobs, identity, 'running')
    args = {'job_id': identity}
    other, _ = jobs.create({'agent': 'agy', 'cwd': str(workspace.parent / 'independent')})
    running, queried, other_cancel, cancel, result = _compact_rpc(jobs.path, workspace, [
        ('tools/call', {'name': name, 'arguments': data})
        for name, data in [('wait', dict(args, timeout=6)), ('status', args), ('status', {'job_id': other}),
                           ('cancel', {'job_id': other}), ('cancel', args)]
    ], workspace.parent / 'agents.json')
    assert payload(running)['status'] == 'running' and payload(queried)['status'] == 'queued'
    assert payload(other_cancel)['job_id'] == other and payload(other_cancel)['cancel'] == 1
    assert payload(cancel)['cancel'] == 1
    assert payload(result)['status'] == 'cancelled'


def test_cli_discuss_and_wait(tmp_path):
    state, config, trace = discussion_fixture(tmp_path)
    evidence = tmp_path / 'note.txt'
    evidence.write_text('single note', encoding='utf-8')

    def cli(*args):
        return json.loads(subprocess.check_output(
            [sys.executable, '-B', str(ROOT / 'mindskiff.py'), *map(str, args)],
            cwd=ROOT, encoding='utf-8', timeout=15, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)))

    started = cli('call', '--to', 'agy', '--mode', 'discuss', '--state', state, '--config', config,
                  '--caller', 'test', '--text', 'hello', '--evidence', evidence, '--keep-alive-seconds', '0')
    done = cli('job', '--state', state, 'wait', started['job_id'], '--caller', 'test', '--ack', '--timeout', '10')
    assert done['status'] == 'completed' and done['acknowledged']
    assert 'single note' in _read_trace(trace)[-1]['params']['prompt'][0]['text']

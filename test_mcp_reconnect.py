import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

import pytest

from agent_runner import AgentError, Runner
from mindcore_mcp import Jobs, Server


ROOT = Path(__file__).resolve().parent


@pytest.mark.parametrize('agent', ['zcode', 'dsh', 'dsh-desktop', 'kimi-code', 'kimi-desktop', 'grok-app', 'codex'])
def test_assignment_titles_retain_delegation_rules(agent):
    prompt = 'Review branch A\n\nCheck the API.'
    job = {'agent': agent, 'prompt': prompt}
    if agent == 'codex':
        assert Runner.prompt(job) == Runner.EXECUTOR + prompt
    else:
        separator = '\n' if agent == 'grok-app' else '\n\n'
        assert Runner.prompt(job) == prompt + separator + Runner.DELEGATION_RULES
    assert 'Do not delegate again.' in Runner.prompt(job)
    for mode in ('text_only', 'wake_notification'):
        assert Runner.prompt({**job, mode: True}) == prompt


def run_rpc(state, root, calls, config=None):
    requests = [
        {'jsonrpc': '2.0', 'id': index, 'method': 'tools/call',
         'params': {'name': name, 'arguments': arguments}}
        for index, (name, arguments) in enumerate(calls, start=1)
    ]
    wire = ''.join(json.dumps(request, ensure_ascii=False) + '\n' for request in requests)
    command = [sys.executable, str(ROOT / 'mindcore_mcp.py'), '--state', str(state),
               'serve', '--root', str(root)]
    if config:
        command.extend(('--config', str(config)))
    completed = subprocess.run(command, input=wire, capture_output=True,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                               timeout=15, encoding='utf-8', check=True)
    responses = [json.loads(line) for line in completed.stdout.splitlines()]
    assert [response['id'] for response in responses] == [request['id'] for request in requests]
    return [response['result'] for response in responses]


def payload(result):
    return json.loads(result['content'][0]['text'])


def test_concurrent_dispatch_respects_shared_limit_and_releases_slot(tmp_path, monkeypatch):
    monkeypatch.delenv("MINDCORE_MAX_JOBS", raising=False)
    jobs = Jobs(tmp_path / "jobs.sqlite")
    start = Barrier(6)

    def submit(index):
        start.wait(timeout=10)
        try:
            job_id, created = jobs.create({"agent": "agy", "cwd": str(tmp_path / str(index))})
        except AgentError as error:
            assert "并发上限" in str(error)
            return None
        assert created and jobs.claim(job_id)[0] == jobs.RUNNING
        return job_id

    with ThreadPoolExecutor(max_workers=6) as pool:
        accepted = [job for job in pool.map(submit, range(6)) if job]
    assert len(accepted) == 4
    jobs.finish(accepted[0], "completed", "ok", "")
    replacement, created = jobs.create({"agent": "agy", "cwd": str(tmp_path / "next")})
    assert created and jobs.claim(replacement)[0] == jobs.RUNNING


def test_higher_limit_does_not_allow_overlapping_directories(tmp_path, monkeypatch):
    for invalid in ("0", "65"):
        monkeypatch.setenv("MINDCORE_MAX_JOBS", invalid)
        with pytest.raises(ValueError, match="MINDCORE_MAX_JOBS"):
            Jobs(tmp_path / "jobs.sqlite")
    monkeypatch.setenv("MINDCORE_MAX_JOBS", "6")
    jobs = Jobs(tmp_path / "jobs.sqlite")
    for i in range(5):
        job_id, _ = jobs.create({"agent": "agy", "cwd": str(tmp_path / str(i))})
        assert jobs.claim(job_id)[0] == jobs.RUNNING
    for conflict in (tmp_path, tmp_path / "1", tmp_path / "1" / "nested"):
        with pytest.raises(AgentError):
            jobs.create({"agent": "agy", "cwd": str(conflict)})
    last, _ = jobs.create({"agent": "agy", "cwd": str(tmp_path / "independent")})
    assert jobs.claim(last)[0] == jobs.RUNNING


def test_stdio_restart_delivers_and_ack_is_idempotent(tmp_path):
    state = tmp_path / 'jobs.sqlite'
    jobs = Jobs(state)
    job_id, created = jobs.create({
        'agent': 'agy', 'cwd': str(tmp_path), 'prompt': 'fixture',
        'caller': 'reconnect-client', 'profile': {},
        'resume_session': 'synthetic-session', 'model': None,
    })
    assert created
    inbox = {'caller': 'reconnect-client'}
    ack = {**inbox, 'job_id': job_id}
    status, premature_ack = run_rpc(state, tmp_path, [('status', {'job_id': job_id}), ('ack', ack)])
    assert payload(status)['status'] == 'queued'
    assert premature_ack['isError'] is True

    jobs.finish(job_id, 'completed', 'fixture reply', 'fixture complete')
    delivered, wrong_caller, confirmed, replayed, remaining = run_rpc(state, tmp_path, [
        ('inbox', inbox), ('ack', {**ack, 'caller': 'wrong'}),
        ('ack', ack), ('ack', ack), ('inbox', inbox),
    ])
    assert [(item['job_id'], item['reply']) for item in payload(delivered)] == [(job_id, 'fixture reply')]
    assert wrong_caller['isError'] is True
    assert payload(confirmed) == payload(replayed) == {'acknowledged': True}
    assert payload(remaining) == []


def test_stdio_dispatch_outlives_client_and_resumes_native_id(tmp_path):
    state = tmp_path / 'jobs.sqlite'
    config = tmp_path / 'config.json'
    cli = tmp_path / 'fixture_cli.py'
    cli.write_text(
        "import json, sys, time\n"
        "from pathlib import Path\n"
        "sys.stdin.read()\n"
        "deadline = time.monotonic() + 12\n"
        "while not Path('complete').exists():\n"
        "    if time.monotonic() >= deadline:\n"
        "        sys.exit(1)\n"
        "    time.sleep(0.05)\n"
        "args = sys.argv\n"
        "resumed = '--resume' in args\n"
        "session = args[args.index('--resume') + 1] if resumed else 'fixture-native-id'\n"
        "print(json.dumps({'subtype': 'success', 'session_id': session, 'result': 'resumed' if resumed else 'first reply'}))\n",
        encoding='utf-8',
    )
    config.write_text(json.dumps({'agents': {'claude-code': {
        'command': sys.executable, 'args': [str(cli)],
        'omit_env': ['ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN'],
    }}}), encoding='utf-8')
    dispatch = {'agent': 'claude-code', 'cwd': str(tmp_path), 'caller': 'fixture-caller', 'prompt': 'first turn'}
    first, = run_rpc(state, tmp_path, [('dispatch', dispatch)], config)
    first_id = payload(first)['job_id']
    assert payload(first)['status'] in {'queued', 'running'}
    # The first serving process has exited. The detached worker can now
    # finish, and the new connection must find its job under the same ID.
    (tmp_path / 'complete').touch()
    status, delivered = run_rpc(state, tmp_path, [
        ('status', {'job_id': first_id, 'wait_seconds': 10}),
        ('inbox', {'caller': 'fixture-caller'}),
    ], config)
    assert (payload(status)['status'], payload(status)['session_id']) == ('completed', 'fixture-native-id')
    assert [(item['job_id'], item['reply']) for item in payload(delivered)] == [(first_id, 'first reply')]
    resumed, = run_rpc(state, tmp_path, [('dispatch', {**dispatch, 'resume_job_id': first_id})], config)
    status, = run_rpc(state, tmp_path, [('status', {'job_id': payload(resumed)['job_id'], 'wait_seconds': 10})], config)
    assert (payload(status)['status'], payload(status)['session_id'], payload(status)['reply']) == (
        'completed', 'fixture-native-id', 'resumed',
    )


def test_runner_routes_include_all_native_aliases(tmp_path):
    result, = run_rpc(tmp_path / 'jobs.sqlite', tmp_path, [('agents', {})])
    routes = payload(result)
    assert len(routes) == 17
    assert next(route for route in routes if route['agent'] == 'workbuddy')['transport'] == 'workbuddy'
    assert {route['agent'] for route in routes} == {
        'agy', 'grok', 'grok-app', 'gemini-cli', 'dsh', 'dsh-desktop', 'kimi-code', 'kimi-desktop', 'aider', 'zcode',
        'opencode', 'opencode-desktop', 'codex', 'codex-desktop', 'claude-code', 'claude-desktop', 'workbuddy',
    }


def test_matrix_mcp_schema_accepts_local_boolean(tmp_path):
    server = Server(Jobs(tmp_path / 'matrix.sqlite'), None, [tmp_path.resolve()])
    tools = server.handle('tools/list', {})['tools']
    matrix_tool = next(tool for tool in tools if tool['name'] == 'matrix')
    assert matrix_tool['inputSchema']['properties']['local'] == {'type': 'boolean'}
    with patch('mindcore_mcp.matrix', return_value=[{'source': 'fixture'}]) as matrix_call:
        response = server.handle('tools/call', {'name': 'matrix', 'arguments': {'local': True}})
    assert payload(response) == [{'source': 'fixture'}]
    matrix_call.assert_called_once_with(local=True)


def test_compact_mcp_exposes_and_enforces_allowlist(tmp_path):
    server = Server(Jobs(tmp_path / 'compact.sqlite'), None, [tmp_path.resolve()], compact_tools=True)
    shown = {tool['name'] for tool in server.handle('tools/list', {})['tools']}
    assert shown == Server.COMPACT_TOOLS
    for name, arguments in (('agents', {}), ('wake', {'caller': 'fixture', 'job_id': 'fixture'})):
        response = server.handle('tools/call', {'name': name, 'arguments': arguments})
        assert response['isError'] is True
        assert '精简 MCP 未公开' in payload(response)['error']
    with patch('mindcore_mcp.matrix', return_value=[]) as matrix_call:
        assert server.invoke('matrix', {'local': False}) == []
    matrix_call.assert_called_once_with(local=False)


def test_default_mcp_tool_set_remains_unchanged(tmp_path):
    server = Server(Jobs(tmp_path / 'default.sqlite'), None, [tmp_path.resolve()])
    shown = {tool['name'] for tool in server.handle('tools/list', {})['tools']}
    assert shown == set(Server.TOOLS)


def test_resume_dispatch_keeps_executor_and_native_session_id(tmp_path):
    state = tmp_path / 'jobs.sqlite'
    jobs = Jobs(state)
    original, _ = jobs.create({
        'agent': 'agy', 'cwd': str(tmp_path), 'prompt': 'first',
        'caller': 'caller-a', 'profile': {}, 'resume_session': None, 'model': 'fixture',
    })
    jobs.session(original, 'native-executor-42')
    jobs.finish(original, 'completed', 'done', 'complete')
    server = Server(jobs, None, [tmp_path.resolve()])
    captured = {}

    def fake_enqueue(store, spec, wake_parent=None, retry_wake=False):
        captured.update(spec)
        return {'job_id': 'resumed-job', 'status': 'queued'}

    with patch.object(Runner, 'executable', return_value=sys.executable), patch.object(
        Server, 'enqueue', side_effect=fake_enqueue
    ):
        result = server.invoke('dispatch', {
            'agent': 'agy', 'cwd': str(tmp_path), 'prompt': 'continue',
            'caller': 'caller-a', 'resume_job_id': original,
        })

    assert result['job_id'] == 'resumed-job'
    assert captured['resume_session'] == 'native-executor-42'
    assert captured['caller'] == 'caller-a'
    assert captured['agent'] == 'agy'


def test_wake_uses_configured_caller_native_id_and_isolated_route(tmp_path):
    state = tmp_path / 'jobs.sqlite'
    config = tmp_path / 'config.json'
    config.write_text(json.dumps({'callers': {
        'caller-a': {'agent': 'agy', 'cwd': str(tmp_path), 'session_id': 'caller-native-7'},
    }}), encoding='utf-8')
    jobs = Jobs(state)
    parent, _ = jobs.create({
        'agent': 'agy', 'cwd': str(tmp_path), 'prompt': 'background',
        'caller': 'caller-a', 'profile': {}, 'resume_session': 'executor-native',
        'model': None, 'wake_route': {
            'agent': 'agy', 'cwd': str(tmp_path), 'resume_session': 'caller-native-7',
            'profile': {}, 'model': None,
        },
    })
    jobs.finish(parent, 'completed', 'result text', 'complete')
    server = Server(jobs, config, [tmp_path.resolve()])
    captured = {}

    def fake_enqueue(store, spec, wake_parent=None, retry_wake=False):
        captured.update(spec)
        captured['wake_parent'] = wake_parent
        captured['retry_wake'] = retry_wake
        return {'job_id': 'wake-job', 'status': 'queued'}

    with patch.object(Server, 'enqueue', side_effect=fake_enqueue):
        result = server.invoke('wake', {'caller': 'caller-a', 'job_id': parent})

    assert result['job_id'] == 'wake-job'
    assert captured['resume_session'] == 'caller-native-7'
    assert captured['wake_parent'] == parent
    assert 'result text' in captured['prompt']
    with pytest.raises(AgentError, match='没有此任务'):
        server.invoke('wake', {'caller': 'caller-b', 'job_id': parent})


def test_cancel_and_failed_wake_retry_are_bounded_and_idempotent(tmp_path):
    jobs = Jobs(tmp_path / 'jobs.sqlite')
    parent, _ = jobs.create({
        'agent': 'agy', 'cwd': str(tmp_path), 'prompt': 'background',
        'caller': 'caller-a', 'profile': {}, 'resume_session': 'native', 'model': None,
        'wake_route': {'agent': 'agy', 'cwd': str(tmp_path), 'resume_session': 'caller-native',
                       'profile': {}, 'model': None},
    })
    cancelled = jobs.cancel(parent)
    assert cancelled['cancel'] == 1
    state, _ = jobs.claim(parent)
    assert state == 'cancelled'
    assert jobs.snapshot(parent)['status'] == 'cancelled'

    wake_one, created = jobs.create({'agent': 'agy', 'cwd': str(tmp_path), 'prompt': 'wake',
                                     'caller': 'caller-a', 'profile': {}, 'resume_session': 'caller-native'},
                                    wake_parent=parent)
    assert created
    jobs.finish(wake_one, 'failed', '', 'fixture failure')
    same, created = jobs.create({'agent': 'agy', 'cwd': str(tmp_path), 'prompt': 'wake',
                                 'caller': 'caller-a', 'profile': {}, 'resume_session': 'caller-native'},
                                wake_parent=parent)
    assert same == wake_one and not created
    retry, created = jobs.create({'agent': 'agy', 'cwd': str(tmp_path), 'prompt': 'wake',
                                  'caller': 'caller-a', 'profile': {}, 'resume_session': 'caller-native'},
                                 wake_parent=parent, retry_wake=True)
    assert created and retry != wake_one
    with pytest.raises(AgentError, match='没有这个已结束的任务'):
        jobs.ack('caller-b', parent)

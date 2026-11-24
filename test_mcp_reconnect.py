import json
import subprocess
import sys
from pathlib import Path

from mindcore_mcp import Jobs


ROOT = Path(__file__).resolve().parent


def run_rpc(state, root, calls):
    requests = [
        {'jsonrpc': '2.0', 'id': index, 'method': 'tools/call',
         'params': {'name': name, 'arguments': arguments}}
        for index, (name, arguments) in enumerate(calls, start=1)
    ]
    wire = ''.join(json.dumps(request, ensure_ascii=False) + '\n' for request in requests)
    completed = subprocess.run(
        [sys.executable, str(ROOT / 'mindcore_mcp.py'), '--state', str(state),
         'serve', '--root', str(root)], input=wire, capture_output=True,
        timeout=5, encoding='utf-8', check=True,
    )
    responses = [json.loads(line) for line in completed.stdout.splitlines()]
    assert [response['id'] for response in responses] == [request['id'] for request in requests]
    return [response['result'] for response in responses]


def payload(result):
    return json.loads(result['content'][0]['text'])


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


def test_runner_routes_include_all_native_aliases(tmp_path):
    result, = run_rpc(tmp_path / 'jobs.sqlite', tmp_path, [('agents', {})])
    routes = payload(result)
    assert len(routes) == 12
    assert {route['agent'] for route in routes} == {
        'agy', 'grok', 'dsh', 'dsh-desktop', 'kimi-code', 'kimi-desktop',
        'opencode', 'opencode-desktop', 'codex', 'codex-desktop', 'claude-code', 'claude-desktop',
    }

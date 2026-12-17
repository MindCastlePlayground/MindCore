"""Offline app-server protocol tests through the real MindSkiff worker."""

import json
import sys
import time
from pathlib import Path
from textwrap import dedent

import pytest

from mindskiff_mcp import Jobs, Server
from agent_runner import Runner


THREAD = 'thread-fixture-1'
TURN = 'turn-fixture-1'
MODEL = 'alpha'
EFFORT = 'high'


@pytest.fixture
def app_server(tmp_path):
    """A disposable JSON-RPC peer; it never launches a real Codex service."""
    script = tmp_path / 'fake_app_server.py'
    script.write_text(dedent(r'''
        import json, sys, time
        from pathlib import Path

        log = Path.cwd() / 'app_server.jsonl'
        def emit(value):
            print(json.dumps(value), flush=True)
        def record(value):
            with log.open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(value) + '\n')
        record({'argv': sys.argv[1:]})
        def event(method, params):
            emit({'method': method, 'params': params})
        def rpc(request):
            record(request)
            method, params = request['method'], request.get('params', {})
            responded = False
            if method == 'model/list':
                result = {'data': [{'id': 'id-alpha', 'model': 'alpha',
                          'supportedReasoningEfforts': [{'reasoningEffort': 'low'},
                                                        {'reasoningEffort': 'high'}]}]}
            elif method == 'config/read':
                result = {'config': {'model': 'alpha', 'model_reasoning_effort': 'high'}}
            elif method in ('thread/start', 'thread/resume'):
                effort = params.get('config', {}).get('model_reasoning_effort', 'high')
                result = {'thread': {'id': 'thread-fixture-1', 'status': {'type': 'idle'}},
                          'cwd': str(Path.cwd()), 'model': params.get('model', 'alpha'),
                          'modelProvider': 'openai', 'reasoningEffort': effort}
            elif method == 'thread/read':
                result = {'thread': {'id': params.get('threadId', 'thread-fixture-1'),
                          'cwd': str(Path.cwd()), 'model': 'alpha', 'modelProvider': 'openai',
                          'reasoningEffort': 'high'}}
            elif method == 'turn/start':
                result = {'turn': {'id': 'turn-fixture-1'}}
                emit({'id': request['id'], 'result': result})
                responded = True
                # Deliberately send unrelated traffic before the matching turn.
                event('item/completed', {'threadId': 'other-thread', 'turnId': 'turn-fixture-1',
                      'item': {'type': 'agentMessage', 'text': 'FOREIGN_THREAD'}})
                event('item/completed', {'threadId': 'thread-fixture-1', 'turnId': 'other-turn',
                      'item': {'type': 'agentMessage', 'text': 'FOREIGN_TURN'}})
                prompt = params.get('input', [{}])[0].get('text', '')
                if 'WAIT_APPROVAL' in prompt:
                    emit({'id': 900, 'method': 'item/commandExecution/requestApproval',
                          'params': {'threadId': 'thread-fixture-1', 'turnId': 'turn-fixture-1',
                          'itemId': 'item-1', 'command': 'echo fixture', 'cwd': str(Path.cwd()),
                          'reason': 'fixture approval'}})
                    answer = json.loads(sys.stdin.readline())
                    record(answer)
                    event('item/completed', {'threadId': 'thread-fixture-1', 'turnId': 'turn-fixture-1',
                          'item': {'type': 'agentMessage', 'text': 'approval ' +
                          str(answer.get('result', {}).get('decision', 'unknown'))}})
                    event('turn/completed', {'threadId': 'thread-fixture-1',
                          'turn': {'id': 'turn-fixture-1', 'status': 'completed',
                          'items': [{'type': 'agentMessage', 'text': 'approval ' +
                          str(answer.get('result', {}).get('decision', 'unknown'))}]}})
                elif 'WAIT_STEER' in prompt:
                    # Keep the live turn open until the test steers or cancels it.
                    while True:
                        line = sys.stdin.readline()
                        if not line:
                            break
                        incoming = json.loads(line)
                        record(incoming)
                        if incoming.get('method') == 'turn/steer':
                            if 'id' in incoming:
                                emit({'id': incoming['id'], 'result': {'turnId': 'turn-fixture-1'}})
                            event('item/completed', {'threadId': 'thread-fixture-1',
                                  'turnId': 'turn-fixture-1', 'item': {'type': 'agentMessage',
                                  'text': 'steered'}})
                            continue
                        if incoming.get('method') == 'turn/interrupt':
                            if 'id' in incoming:
                                emit({'id': incoming['id'], 'result': {}})
                            event('turn/completed', {'threadId': 'thread-fixture-1',
                                  'turn': {'id': 'turn-fixture-1', 'status': 'interrupted'}})
                            sys.exit(0)
                else:
                    event('item/completed', {'threadId': 'thread-fixture-1', 'turnId': 'turn-fixture-1',
                          'item': {'type': 'agentMessage', 'text': 'fixture reply'}})
                    status = 'completed'
                    model = 'beta' if 'ROUTE_FAIL' in prompt else 'alpha'
                    if 'ROUTE_FAIL' in prompt:
                        event('model/rerouted', {'threadId': 'thread-fixture-1',
                              'turnId': 'turn-fixture-1', 'fromModel': 'alpha', 'toModel': model})
                    event('turn/completed', {'threadId': 'thread-fixture-1',
                          'turn': {'id': 'turn-fixture-1', 'status': status,
                          'items': [{'type': 'agentMessage', 'text': 'fixture reply'}]}})
            elif method == 'turn/interrupt':
                result = {}
            else:
                result = {}
            if 'id' in request and not responded:
                emit({'id': request['id'], 'result': result})

        for line in sys.stdin:
            try:
                rpc(json.loads(line))
            except Exception as error:
                emit({'id': -1, 'error': {'code': -32000, 'message': type(error).__name__}})
    '''), encoding='utf-8')
    config = tmp_path / 'agents.json'
    config.write_text(json.dumps({'agents': {'codex': {
        'command': sys.executable, 'args': [str(script)]
    }}}), encoding='utf-8')
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    return config, workspace


@pytest.fixture
def runtime(tmp_path, app_server):
    config, workspace = app_server
    jobs = Jobs(tmp_path / 'jobs.sqlite')
    server = Server(jobs, config, [workspace])
    return jobs, server, workspace


def wait_for(jobs, job_id, *statuses, seconds=10):
    if len(statuses) == 1 and isinstance(statuses[0], tuple):
        statuses = statuses[0]
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        status = jobs.snapshot(job_id)
        if status['status'] in statuses:
            return status
        time.sleep(0.05)
    pytest.fail(f'job {job_id} did not reach {statuses}; last status={status}')


def dispatch(server, workspace, prompt, **overrides):
    args = {'agent': 'codex', 'cwd': str(workspace), 'caller': 'protocol-test',
            'prompt': prompt, 'model': MODEL, 'effort': EFFORT, **overrides}
    return server.dispatch(args)


def records(workspace):
    path = workspace / 'app_server.jsonl'
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()] if path.exists() else []


def test_new_and_resume_recheck_thread_selection(runtime):
    jobs, server, workspace = runtime
    assert Runner.DEFAULTS['codex']['transport'] == 'codex'
    first = dispatch(server, workspace, 'new conversation')
    done = wait_for(jobs, first['job_id'], Jobs.TERMINAL)
    assert done['status'] == 'completed'
    assert done['session_id'] == THREAD
    assert (done['model_id'], done['effort']) == (MODEL, EFFORT)

    second = dispatch(server, workspace, 'continue on a changed effort',
                      mode='resume', resume_session=THREAD, effort='low')
    resumed = wait_for(jobs, second['job_id'], Jobs.TERMINAL)
    assert resumed['status'] == 'completed'
    requests = records(workspace)
    assert requests[0]['argv'] == ['app-server', '--listen', 'stdio://']
    assert any(row.get('method') == 'thread/start' for row in requests)
    assert any(row.get('method') == 'thread/read' for row in requests)
    assert any(row.get('method') == 'thread/resume' for row in requests)
    turn_requests = [row for row in requests if row.get('method') == 'turn/start']
    assert len(turn_requests) == 2
    assert all(row['params']['model'] == MODEL for row in turn_requests)
    assert turn_requests[-1]['params']['effort'] == 'low'


@pytest.mark.parametrize('selection', [{'model': 'beta'}, {'effort': 'unsupported'}])
def test_resume_selection_mismatch_does_not_send_prompt(runtime, selection):
    jobs, server, workspace = runtime
    first = dispatch(server, workspace, 'seed')
    wait_for(jobs, first['job_id'], Jobs.TERMINAL)
    before = len([r for r in records(workspace) if r.get('method') == 'turn/start'])
    follow = dispatch(server, workspace, 'must not be sent', mode='resume',
                      resume_session=THREAD, **selection)
    failed = wait_for(jobs, follow['job_id'], Jobs.TERMINAL)
    assert failed['status'] == 'failed'
    assert len([r for r in records(workspace) if r.get('method') == 'turn/start']) == before


def test_actual_model_on_routing_failure_and_foreign_events_are_ignored(runtime):
    jobs, server, workspace = runtime
    result = dispatch(server, workspace, 'ROUTE_FAIL')
    failed = wait_for(jobs, result['job_id'], Jobs.TERMINAL)
    assert failed['status'] == 'failed'
    assert failed['model_id'] == 'beta'
    assert failed['reply'] == 'fixture reply'

    ordinary = dispatch(server, workspace, 'ordinary turn')
    done = wait_for(jobs, ordinary['job_id'], Jobs.TERMINAL)
    assert done['reply'] == 'fixture reply'
    assert 'FOREIGN_THREAD' not in done['reply'] and 'FOREIGN_TURN' not in done['reply']


@pytest.mark.parametrize('approve,expected', [(True, 'accept'), (False, 'decline')])
def test_permission_waits_for_review_and_returns_decision(runtime, approve, expected):
    jobs, server, workspace = runtime
    result = dispatch(server, workspace, 'WAIT_APPROVAL')
    params = {'job_id': result['job_id'], 'timeout': 10, 'caller': 'protocol-test', 'ack': True}
    waiting = server.invoke('wait', params)
    assert waiting['status'] == Jobs.REVIEW and 'acknowledged' not in waiting
    request_id = waiting['permission_request']['request_id']
    server.invoke('review_permission', {'job_id': result['job_id'], 'request_id': request_id,
                                        'approve': approve})
    done = server.invoke('wait', params)
    assert done['status'] == 'completed' and done['acknowledged']
    response = next(row for row in records(workspace) if row.get('id') == 900 and 'result' in row)
    assert response['result']['decision'] == expected


def test_steer_is_queued_and_original_turn_can_be_cancelled(runtime):
    jobs, server, workspace = runtime
    result = dispatch(server, workspace, 'WAIT_STEER')
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        running = jobs.snapshot(result['job_id'])
        if running['status'] == Jobs.RUNNING and running['turn_id']:
            break
        time.sleep(0.05)
    else:
        pytest.fail(f'Codex turn did not start: {running}')
    steered = server.invoke('steer', {'job_id': result['job_id'], 'prompt': 'add one instruction'})
    assert steered['status'] == 'queued'
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        state = server.invoke('status', {'job_id': result['job_id'], 'wait_seconds': 1})
        if any(item.get('status') == 'accepted' for item in state.get('steering', [])):
            break
    else:
        pytest.fail(f'steering was not accepted: {state}')
    assert state['turn_id'] == TURN
    assert server.invoke('cancel', {'job_id': result['job_id']})['cancel'] == 1
    final = wait_for(jobs, result['job_id'], Jobs.TERMINAL)
    assert final['status'] == 'cancelled'
    assert any(row.get('method') == 'turn/interrupt' for row in records(workspace))



@pytest.mark.parametrize("change", ["model", "effort", "cwd"])
def test_session_response_must_match_before_turn_start(tmp_path, change):
    from unittest.mock import Mock
    from agent_runner import AgentError
    from codex_runner import TaskServer
    store = Mock()
    store.tick.return_value = False
    rpc = TaskServer({'profile': {'command': 'codex', 'transport': 'codex'}, 'cwd': str(tmp_path), 'job_id': 'job',
                      'model': MODEL, 'effort': EFFORT}, store)
    rpc.pages = Mock(return_value=([{'id': MODEL, 'model': MODEL,
                                    'supportedReasoningEfforts': [{'reasoningEffort': EFFORT}]}], 1))
    rpc.call = Mock(return_value={'thread': {'id': THREAD, 'cwd': str(tmp_path.parent if change == 'cwd' else tmp_path)},
                                  'cwd': str(tmp_path), 'model': 'beta' if change == 'model' else MODEL,
                                  'reasoningEffort': 'low' if change == 'effort' else EFFORT})
    with pytest.raises(AgentError):
        rpc.execute()
    assert [call.args[0] for call in rpc.call.call_args_list] == ['thread/start']


def test_list_and_fork_are_scoped_to_project(tmp_path):
    from unittest.mock import Mock, patch
    from agent_runner import AgentError
    from codex_runner import threads, TaskServer
    project = str(tmp_path)
    current = {'id': THREAD, 'cwd': project, 'preview': 'private content', 'turns': ['hidden']}
    other = {'id': 'foreign', 'cwd': str(tmp_path.parent)}
    with patch('codex_runner.Codex') as server:
        remote = server.return_value.__enter__.return_value
        remote.call.return_value = {'data': [current, other], 'nextCursor': 'page-2'}
        page = threads({}, project)
        assert remote.call.call_args.args[1]['useStateDbOnly'] is True
        assert page['nextCursor'] == 'page-2'
        assert [t['id'] for t in page['threads']] == [THREAD]
        assert not {'preview', 'turns'} & set(page['threads'][0])
        remote.call.return_value = {'thread': other}
        with pytest.raises(AgentError):
            threads({}, project, 'foreign')
    rpc = TaskServer({'job_id': 'job', 'profile': {'command': 'codex', 'transport': 'codex'}, 'cwd': project,
                      'mode': 'fork', 'resume_session': THREAD}, Mock())
    rpc.call = Mock(side_effect=[{'thread': current}, {'thread': {'id': 'branch'}, 'cwd': project, 'model': MODEL}])
    rpc.open_thread()
    assert rpc.session == 'branch'
    assert [call.args[0] for call in rpc.call.call_args_list] == ['thread/read', 'thread/fork']


@pytest.mark.parametrize("kind", ["permissions", "fileChange"])
def test_review_scope_and_progress(tmp_path, kind):
    from unittest.mock import Mock
    from codex_runner import TaskServer
    store = Mock()
    rpc = TaskServer({'job_id': 'job', 'profile': {'command': 'codex', 'transport': 'codex'}, 'cwd': str(tmp_path)}, store)
    rpc.send = Mock()
    rpc.session, rpc.turn = THREAD, TURN
    params = {'threadId': THREAD, 'turnId': TURN}
    rpc.handle({'method': 'turn/plan/updated', 'params': {**params, 'plan': ['step']}})
    rpc.handle({'method': 'thread/tokenUsage/updated', 'params': {
        **params, 'tokenUsage': {'last': {'inputTokens': 5, 'outputTokens': 3}}}})
    rpc.handle({'method': 'item/started', 'params': {**params, 'item': {'id': 'i', 'type': 'fileChange',
                 'changes': [{'path': 'example', 'diff': 'private-content'}]}}})
    rpc.handle({'id': 99, 'method': 'item/' + kind + '/requestApproval', 'params': {
        **params, 'itemId': 'i', 'permissions': {'network': {'enabled': True}}}})
    rpc.review(False)
    details = store.permission.call_args.args[2]['toolCall']
    assert 'private-content' not in str(details)
    store.decision.return_value = 'accept'
    rpc.review(False)
    result = rpc.send.call_args.args[0]['result']
    if kind == 'permissions':
        assert details['scope'] == result['scope'] == 'turn'
        assert result['permissions'] == {'network': {'enabled': True}}
    else:
        assert details['paths'] == ['example']
        assert result == {'decision': 'accept'}
    assert rpc.progress['plan'] == ['step']
    assert rpc.job['usage'] == {'input_tokens': 5, 'output_tokens': 3}


def test_interrupted_delivery_is_not_replayed(runtime):
    from agent_runner import AgentError
    jobs, server, cwd = runtime
    job = dispatch(server, cwd, 'WAIT_STEER')['job_id']
    deadline = time.monotonic() + 10
    while not jobs.snapshot(job)['turn_id'] and time.monotonic() < deadline:
        time.sleep(.05)
    with pytest.raises(AgentError):
        jobs.steer(job, 'wrong turn', 'outdated')
    jobs.cancel(job)
    with pytest.raises(AgentError):
        jobs.steer(job, 'cancelled', TURN)
    assert wait_for(jobs, job, Jobs.TERMINAL)['status'] == 'cancelled'

    other, _ = jobs.create({'cwd': str(cwd), 'profile': {'transport': 'codex'}})
    jobs.claim(other)
    jobs.progress(other, {}, turn_id=TURN)
    jobs.steer(other, 'sent', TURN)
    jobs.steer(other, 'queued', TURN)
    assert jobs.take_steer(other, TURN)['prompt'] == 'sent'
    jobs.finish(other, 'failed', '', 'lost connection')
    assert [item['status'] for item in jobs.snapshot(other)['steering']] == ['unknown', 'rejected']
    assert jobs.take_steer(other, TURN) is None
    with jobs.connect() as db:
        assert db.execute('SELECT count(*) FROM steering WHERE prompt IS NOT NULL').fetchone()[0] == 0

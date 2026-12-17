"""Native Desktop sends the prompt. Exercise collection with synthetic rollouts."""

import json
from unittest.mock import patch
from uuid import uuid4

import pytest

from agent_runner import AgentError, Runner
from bridge.codex_app import Reply, prepare
from mindskiff import PortableMigration
from mindskiff_mcp import Jobs, Server


def event(kind, **fields):
    stream = 'response_item' if kind in ('function_call_output', 'message') else 'event_msg'
    return {'type': stream, 'payload': {'type': kind, **fields}}


def encode(*items):
    return b''.join(json.dumps(item).encode() + b'\n' for item in items)


def delegation(sender, prompt):
    return event('function_call_output', namespace='codex_app', name='send_message_to_thread',
                 output=f'<codex_delegation>\n  <source_thread_id>{sender}</source_thread_id>\n'
                        f'  <input>{prompt}</input>\n</codex_delegation>')


def answer(phase, text):
    return event('message', role='assistant', phase=phase, content=[{'type': 'output_text', 'text': text}])


@pytest.fixture
def client(tmp_path, monkeypatch):
    target, sender = str(uuid4()), str(uuid4())
    monkeypatch.setenv('CODEX_HOME', str(tmp_path))
    monkeypatch.setenv('CODEX_THREAD_ID', sender)
    path = tmp_path / 'sessions' / 'rollout.jsonl'
    path.parent.mkdir()
    path.write_bytes(encode({'type': 'session_meta', 'payload': {'id': target}},
                            event('task_started', turn_id='t1'), answer('final_answer', 'old'),
                            event('task_complete', turn_id='t1', last_agent_message='old')))
    server = Server(Jobs(tmp_path / 'jobs.sqlite'), None, [tmp_path], compact_tools=True)
    request = {'mode': 'live', 'agent': 'codex-desktop', 'cwd': str(tmp_path),
               'resume_session': target, 'prompt': '核实\n第二项', 'codex_app_turn': 't1'}
    with patch.object(PortableMigration, 'codex_source', return_value=(path, tmp_path, None)):
        yield server, request, path, sender


def register(server, args):
    with patch('mindskiff_mcp.subprocess.Popen') as worker:
        response = server.invoke('dispatch', args)
        worker.assert_called_once()
    assert response['host_action'] == 'send_message_to_thread' and not response['sent_by_mindskiff']
    state, job = server.store.claim(response['job_id'])
    assert state == 'running'
    return job


def test_host_live_collects_only_delegated_final_answer(client):
    server, args, path, sender = client
    before = path.read_bytes()
    job = register(server, args)
    assert path.read_bytes() == before
    content = encode(
        event('task_started', turn_id='new'),
        event('message', role='user', content=[{'type': 'input_text', 'text': 'private'}],
              internal_chat_message_metadata_passthrough={'content_item_kinds': ['agents_md.instructions']}),
        delegation(sender, args['prompt']), answer('commentary', 'working'),
        answer('final_answer', 'ok'), event('task_complete', turn_id='new', last_agent_message='ok'))
    path.write_bytes(before + content[:-2])
    with patch('bridge.codex_app.time.sleep', side_effect=lambda _: path.write_bytes(before + content)):
        status, reply, note = Runner.run(job, server.store)
    assert (status, reply) == ('completed', 'ok') and 'new' in note
    server.store.finish(job['job_id'], status, reply, note)
    entry, = server.invoke('inbox', {'caller': sender})
    assert entry['transport'] == 'codex-app' and entry['mode'] == 'live'
    assert entry['reply'] == 'ok' and entry['session_id'] == args['resume_session']
    server.invoke('ack', {'job_id': job['job_id'], 'caller': sender})
    assert not server.invoke('inbox', {'caller': sender})


@pytest.mark.parametrize('change', [
    {'mode': 'resume'}, {'agent': 'claude-desktop'}, {'model': 'forced'},
    {'codex_app_turn': 'old'}, {'resume_session': str(uuid4())}, {'wake_caller': True},
])
def test_rejects_stale_or_incompatible_registration(client, change):
    server, args, _, _ = client
    with patch('mindskiff_mcp.subprocess.Popen') as worker, pytest.raises(AgentError):
        server.invoke('dispatch', {**args, **change})
    worker.assert_not_called()


def test_refuses_wrong_project_self_and_inflight(client):
    server, args, path, sender = client
    with pytest.raises(AgentError):
        prepare(sender, path.parent.parent, 't1')
    with pytest.raises(AgentError):
        prepare(args['resume_session'], path.parent, 't1')
    with path.open('ab') as stream:
        stream.write(encode(event('task_started', turn_id='another')))
    with pytest.raises(AgentError):
        server.invoke('dispatch', args)


def test_cancel_and_changed_prefix(client):
    server, args, path, _ = client
    job = register(server, args)
    server.store.cancel(job['job_id'])
    assert Runner.run(job, server.store)[0] == 'cancelled'
    path.write_bytes(path.read_bytes().replace(b'old', b'bad'))
    with pytest.raises(AgentError, match='历史'):
        Runner.run(job, server.store)


def test_rejects_rewrite_during_wait(client):
    server, args, path, sender = client
    job = register(server, args)
    rewritten = path.read_bytes().replace(b'old', b'bad') + encode(
        event('task_started', turn_id='new'), delegation(sender, args['prompt']),
        answer('final_answer', 'ok'), event('task_complete', turn_id='new', last_agent_message='ok'))
    with patch('bridge.codex_app.time.sleep', side_effect=lambda _: path.write_bytes(rewritten)):
        with pytest.raises(AgentError, match='历史'):
            Runner.run(job, server.store)


def test_rejects_reused_turn_and_unbound_profile():
    with pytest.raises(AgentError, match='冲突'):
        Reply(str(uuid4()), 'task', 'old').accept(event('task_started', turn_id='old'))
    with pytest.raises(AgentError, match='codex_app_turn'):
        Runner.profile('codex-desktop', {'transport': 'codex-app'})


def test_rejects_other_senders_prompts_and_interleaved_turns():
    sender = str(uuid4())
    for other in [delegation(str(uuid4()), 'task'), delegation(sender, 'another task'),
                  event('task_started', turn_id='other'), event('turn_aborted'),
                  event('message', role='user', content='not delegated'), answer('final_answer', 'old')]:
        reply = Reply(sender, 'task')
        reply.accept(event('task_started', turn_id='expected'))
        with pytest.raises(AgentError):
            reply.accept(other)
    for complete in [event('task_complete', turn_id='different', last_agent_message='ok'),
                     event('task_complete', turn_id='expected', last_agent_message='other')]:
        reply = Reply(sender, 'task')
        reply.accept(event('task_started', turn_id='expected'))
        reply.accept(delegation(sender, 'task'))
        reply.accept(answer('final_answer', 'ok'))
        with pytest.raises(AgentError):
            reply.accept(complete)

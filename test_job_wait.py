import io
import json
import threading
import time

import pytest

import job_wait
from agent_runner import AgentError


class Store:
    def __init__(self, status='running', caller='alice'):
        self.status = status
        self.caller = caller
        self.acks = []
        self.changed = threading.Condition()

    def snapshot(self, job_id):
        with self.changed:
            return {'job_id': job_id, 'status': self.status, 'caller': self.caller}

    def set_status(self, status):
        with self.changed:
            self.status = status
            self.changed.notify_all()

    def ack(self, caller, job_id):
        self.acks.append((caller, job_id))


def test_waiters_complete_together_and_can_observe_cancellation():
    store = Store()
    results = []
    threads = [threading.Thread(target=lambda: results.append(job_wait.wait(store, 'j')))
               for _ in range(2)]
    for thread in threads:
        thread.start()
    time.sleep(.04)
    store.set_status('cancelled')
    for thread in threads:
        thread.join(1)
        assert not thread.is_alive()
    assert [result['status'] for result in results] == ['cancelled', 'cancelled']


def test_wait_timeout_returns_latest_state():
    store = Store()
    result = job_wait.wait(store, 'j', timeout=.02)
    assert result['status'] == 'running'
    assert store.acks == []


def test_wait_returns_for_approval_and_ack_is_terminal_only():
    store = Store('awaiting_permission')
    assert job_wait.wait(store, 'j')['status'] == 'awaiting_permission'
    assert job_wait.wait(store, 'j', caller='alice', ack=True)['status'] == 'awaiting_permission'
    assert store.acks == []
    store.set_status('completed')
    result = job_wait.wait(store, 'j', caller='alice', ack=True)
    assert result['acknowledged'] is True
    assert store.acks == [('alice', 'j')]
    with pytest.raises(AgentError):
        job_wait.wait(store, 'j', caller='bob', ack=True)


class FakeServer:
    def __init__(self):
        self.store = Store()

    def handle(self, method, params):
        if method == 'ping':
            return {'pong': True}
        if method == 'tools/call' and params['name'] == 'wait':
            result = job_wait.wait(self.store, params['arguments']['job_id'])
            return {'content': [{'type': 'text', 'text': json.dumps(result)}], 'isError': False}
        if method == 'tools/call' and params['name'] == 'cancel':
            self.store.set_status('cancelled')
            return {'cancelled': True}
        raise AssertionError(method)


class BytesOut(io.BytesIO):
    pass


def test_serve_keeps_regular_requests_responsive_during_wait(monkeypatch):
    request = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
               'params': {'name': 'wait', 'arguments': {'job_id': 'j'}}}
    ping = {'jsonrpc': '2.0', 'id': 2, 'method': 'ping'}
    cancel = {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call',
              'params': {'name': 'cancel', 'arguments': {}}}
    monkeypatch.setattr(job_wait.sys, 'stdin', type('In', (), {'buffer': io.BytesIO(
        b'\n'.join(json.dumps(item).encode() for item in (request, ping, cancel)) + b'\n')})())
    output = BytesOut()
    monkeypatch.setattr(job_wait.sys, 'stdout', type('Out', (), {'buffer': output})())
    job_wait.serve(FakeServer())
    replies = [json.loads(line) for line in output.getvalue().splitlines()]
    assert {reply['id'] for reply in replies} == {1, 2, 3}
    assert replies[0]['id'] == 2
    wait_reply = next(reply for reply in replies if reply['id'] == 1)
    assert json.loads(wait_reply['result']['content'][0]['text'])['status'] == 'cancelled'


def test_serve_cancels_wait_from_notification(monkeypatch):
    request = {'jsonrpc': '2.0', 'id': 'wait-1', 'method': 'tools/call',
               'params': {'name': 'wait', 'arguments': {'job_id': 'j'}}}
    cancelled = {'jsonrpc': '2.0', 'method': 'notifications/cancelled',
                 'params': {'requestId': 'wait-1'}}
    monkeypatch.setattr(job_wait.sys, 'stdin', type('In', (), {'buffer': io.BytesIO(
        b'\n'.join(json.dumps(item).encode() for item in (request, cancelled)) + b'\n')})())
    output = BytesOut()
    monkeypatch.setattr(job_wait.sys, 'stdout', type('Out', (), {'buffer': output})())
    job_wait.serve(FakeServer())
    replies = [json.loads(line) for line in output.getvalue().splitlines()]
    assert len(replies) == 1 and replies[0]['id'] == 'wait-1'
    assert 'error' in json.loads(replies[0]['result']['content'][0]['text'])

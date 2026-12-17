"""Long-poll job waits and a JSON-RPC server loop that keeps serving other requests."""

import json
import sys
import threading
import time
from contextlib import contextmanager

from agent_runner import AgentError


TERMINAL = frozenset({'completed', 'failed', 'cancelled'})
PENDING = frozenset({'queued', 'running', 'awaiting_permission'})
_thread_context = threading.local()
_MAX_WAIT_REQUESTS = 16


@contextmanager
def cancellation(event):
    previous = getattr(_thread_context, 'cancel_event', None)
    _thread_context.cancel_event = event
    try:
        yield
    finally:
        _thread_context.cancel_event = previous


def wait(store, job_id, *, timeout=None, caller=None, ack=False, _cancel=None):
    if _cancel is None:
        _cancel = getattr(_thread_context, 'cancel_event', None)
    if timeout is not None and (type(timeout) not in (int, float) or timeout <= 0):
        raise AgentError('timeout 须为正数')
    if ack and not caller:
        raise AgentError('ack 需要 caller')
    deadline = None if timeout is None else time.monotonic() + timeout
    while True:
        if _cancel is not None and _cancel.is_set():
            raise AgentError('等待已取消')
        result = store.snapshot(job_id)
        if ack and result.get('caller') != caller:
            raise AgentError('该调用方没有这个已结束的任务')
        if result['status'] not in PENDING or (result['status'] == 'awaiting_permission' and not result.get('cancel')):
            if ack and result['status'] in TERMINAL:
                store.ack(caller, job_id)
                result['acknowledged'] = True
            return result
        if deadline is not None and time.monotonic() >= deadline:
            return result
        # Short polling cadence lets a cancelled wait release promptly and allows
        # multiple independent waiters without holding a database connection.
        time.sleep(min(0.1, max(0, deadline - time.monotonic())) if deadline else 0.1)


def _key(identity):
    return json.dumps(identity, ensure_ascii=False, sort_keys=True)


def serve(server):
    """Serve serial requests normally; run long waits concurrently by request id."""
    output_lock = threading.Lock()
    state_lock = threading.Lock()
    pending = {}
    slots = threading.BoundedSemaphore(_MAX_WAIT_REQUESTS)

    def send(identity, body):
        wire = json.dumps({'jsonrpc': '2.0', 'id': identity, **body}, ensure_ascii=False).encode('utf-8')
        with output_lock:
            sys.stdout.buffer.write(wire + b'\n')
            sys.stdout.buffer.flush()

    def process(request, cancel_event):
        identity = request.get('id')
        try:
            with cancellation(cancel_event):
                answer = server.handle(request['method'], request.get('params', {}))
        except (TypeError, KeyError, AttributeError):
            send(identity, {'error': {'code': -32602, 'message': 'Invalid params'}})
            return
        except AgentError as error:
            answer = {'content': [{'type': 'text', 'text': json.dumps({'error': str(error)}, ensure_ascii=False)}],
                      'isError': True}
        if answer is None:
            send(identity, {'error': {'code': -32601, 'message': 'Method not found'}})
        else:
            send(identity, {'result': answer})

    def is_long_wait(request):
        if request.get('method') != 'tools/call':
            return False
        params = request.get('params')
        if not isinstance(params, dict):
            return False
        args = params.get('arguments')
        seconds = args.get('wait_seconds') if isinstance(args, dict) else None
        return params.get('name') == 'wait' or (params.get('name') == 'status'
                                                and type(seconds) is int and seconds > 0)

    def run_async(request, event):
        try:
            # Route through the normal handler to retain JSON-RPC tool semantics.
            process(request, event)
        finally:
            with state_lock:
                pending.pop(_key(request['id']), None)
            slots.release()

    for line in sys.stdin.buffer:
        try:
            request = json.loads(line)
        except ValueError:
            send(None, {'error': {'code': -32700, 'message': 'Parse error'}})
            continue
        if not isinstance(request, dict) or not isinstance(request.get('method'), str):
            send(None, {'error': {'code': -32600, 'message': 'Invalid Request'}})
            continue
        if request['method'] == 'notifications/cancelled':
            params = request.get('params') or {}
            if not isinstance(params, dict):
                continue
            with state_lock:
                event = pending.get(_key(params.get('requestId')))
            if event:
                event.set()
            continue
        if 'id' not in request:
            # JSON-RPC notifications never receive a response.
            continue
        if is_long_wait(request):
            key = _key(request['id'])
            event = threading.Event()
            if not slots.acquire(blocking=False):
                answer = {'content': [{'type': 'text', 'text': json.dumps(
                    {'error': '并行等待已达到上限'}, ensure_ascii=False)}], 'isError': True}
                send(request['id'], {'result': answer})
                continue
            with state_lock:
                if key in pending:
                    slots.release()
                    send(request['id'], {'error': {'code': -32600, 'message': 'Duplicate request id'}})
                    continue
                pending[key] = event
            threading.Thread(target=run_async, args=(request, event), daemon=True).start()
        else:
            process(request, None)

    # MCP clients often close stdin immediately after sending a request. Keep
    # stdout alive until every accepted request has produced its response.
    while True:
        with state_lock:
            events = tuple(pending.values())
        if not events:
            break
        time.sleep(0.02)

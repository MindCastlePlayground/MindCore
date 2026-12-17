"""Collect one native Codex Desktop delegation. Only the host can send it."""

import hashlib
import json
import os
import time
from pathlib import Path
from uuid import UUID

from agent_runner import AgentError
from session_flow import SessionFlow


def _thread(value):
    try:
        return str(UUID(value or ''))
    except ValueError:
        raise AgentError('需要 Codex Desktop 主控环境和有效的目标线程 UUID') from None


def prepare(session, cwd, previous):
    """Bind the read_thread checkpoint to the local, existing project and rollout."""
    from mindskiff import PortableMigration

    sender = _thread(os.environ.get('CODEX_THREAD_ID'))
    target = _thread(session)
    if target == sender or not previous.strip():
        raise AgentError('请选择另一条空闲线程，并提供最近已完成的轮次 ID')
    home = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')
    try:
        path, project, _ = PortableMigration.codex_source(home, target, 20)
        path = path.resolve(strict=True)
        # Windows app-server can give the same directory with a \\?\ prefix.
        sessions = (home / 'sessions').resolve(strict=True)
        if not project.samefile(cwd) or not any(parent.samefile(sessions) for parent in path.parents):
            raise AgentError('Codex Desktop 项目不符或会话不在本地活动目录')
        digest = hashlib.sha256()
        last = line = None
        with path.open('rb') as stream:
            for index, line in enumerate(stream):
                digest.update(line)
                item = json.loads(line)
                payload = item.get('payload') or {}
                if index == 0 and (item.get('type') != 'session_meta' or payload.get('id') != target):
                    raise AgentError('Codex Desktop 线程标识不匹配')
                if item.get('type') == 'event_msg' and payload.get('type') in (
                        'task_started', 'task_complete', 'turn_aborted'):
                    last = payload
            offset = stream.tell()
        if (not last or last.get('type') != 'task_complete' or last.get('turn_id') != previous
                or not line.endswith(b'\n')):
            raise AgentError('Codex Desktop 最近轮次不符或仍在运行，请重新检查目标')
    except AgentError:
        raise
    except (OSError, ValueError, RuntimeError, TypeError, AttributeError, KeyError):
        raise AgentError('无法核对 Codex Desktop 的本地会话记录') from None
    return {'transport': 'codex-app', 'sender': sender, 'path': str(path),
            'offset': offset, 'sha256': digest.hexdigest()}


class Reply:
    """Match the very next turn, including its originating thread and exact prompt."""

    def __init__(self, sender, prompt, previous=None):
        self.sender = sender
        self.prompt = prompt
        self.previous = previous
        self.turn = self.answer = None
        self.received = False

    def accept(self, event):
        p = event.get('payload') or {}
        kind = (event.get('type'), p.get('type'))
        if kind == ('event_msg', 'task_started'):
            if self.turn or not p.get('turn_id') or p['turn_id'] == self.previous:
                raise AgentError('Codex Desktop 新轮次发生冲突')
            self.turn = p['turn_id']
        elif kind == ('event_msg', 'turn_aborted'):
            raise AgentError('Codex Desktop 本轮已中止')
        elif kind == ('response_item', 'function_call_output') and (
                p.get('namespace') == 'codex_app' and p.get('name') in SessionFlow.CODEX_DELEGATION_TOOLS):
            output = p.get('output')
            if isinstance(output, str) and output.startswith('<codex_delegation>'):
                expected = (f'<codex_delegation>\n  <source_thread_id>{self.sender}</source_thread_id>\n'
                            f'  <input>{self.prompt}</input>\n</codex_delegation>')
                if self.received or not self.turn or p['name'] != 'send_message_to_thread' or output != expected:
                    raise AgentError('Codex Desktop 收到其他委派，无法匹配本任务')
                self.received = True
        elif kind == ('response_item', 'message'):
            row = SessionFlow.codex(event, 0)
            if row and row['role'] == 'user':
                raise AgentError('Codex Desktop 收到其他用户输入，已停止收件')
            if row and row['role'] == 'assistant' and p.get('phase') == 'final_answer':
                if not self.received or self.answer is not None:
                    raise AgentError('Codex Desktop 最终回复无法唯一归属到本任务')
                self.answer = row['text']
        elif kind == ('event_msg', 'task_complete'):
            if (not self.answer or p.get('turn_id') != self.turn
                    or p.get('last_agent_message') != self.answer):
                raise AgentError('Codex Desktop 缺少与委派匹配的已完成回复')
            return self.answer


def _check_prefix(stream, remaining, expected):
    digest = hashlib.sha256()
    while remaining:
        block = stream.read(min(remaining, 1024 * 1024))
        if not block:
            raise AgentError('Codex Desktop 历史已截断')
        digest.update(block)
        remaining -= len(block)
    if digest.hexdigest() != expected:
        raise AgentError('Codex Desktop 历史在登记后已改变')
    return digest


def run(job, store):
    profile, identity = job['profile'], job['job_id']
    reply = Reply(profile['sender'], job['prompt'], job['codex_app_turn'])
    deadline = time.monotonic() + (job.get('timeout') or 300)
    store.session(identity, job['resume_session'])
    try:
        path = Path(profile['path'])
        with path.open('rb') as stream:
            digest = _check_prefix(stream, profile['offset'], profile['sha256'])
            while time.monotonic() < deadline:
                if store.tick(identity):
                    return 'cancelled', '', '已停止收件，已投递的桌面任务可能继续执行'
                for _ in range(256):
                    start = stream.tell()
                    line = stream.readline()
                    if not line.endswith(b'\n'):
                        stream.seek(start)
                        time.sleep(0.4)
                        break
                    digest.update(line)
                    answer = reply.accept(json.loads(line))
                    if answer:
                        # A rewrite or replacement during the wait invalidates the observed answer.
                        with path.open('rb') as current:
                            _check_prefix(current, stream.tell(), digest.hexdigest())
                        return 'completed', answer, f'Codex Desktop 已确认原位委派轮次 {reply.turn}'
    except (OSError, ValueError, AttributeError, TypeError):
        raise AgentError('读取 Codex Desktop 增量失败，请核对原会话，勿自动重发') from None
    raise AgentError('等待 Codex Desktop 宿主投递或回复超时，请核对原会话，勿自动重发')

"""Codex task transport. Each worker owns the App Server connection for its entire turn."""

import json
import queue
import re
import time
import tomllib
from collections import deque
from pathlib import Path

from agent_runner import AgentError, Runner, failure
from mindskiff import Codex, Migration, RpcError
from native_models import codex_options


def summary_flags(profile, *, discussion=False):
    # Only the disposable summary reads untrusted history. Keep the selected
    # account, provider, rules and mandatory servers in the original profile.
    flags = []
    for feature in ('apps', 'plugins', 'memories', 'shell_tool', 'unified_exec', 'multi_agent'):
        flags.extend(('--disable', feature))
    if discussion:
        for feature in ('hooks', 'view_image', 'image_generation'):
            flags.extend(('--disable', feature))
        flags.extend(('-c', 'web_search="disabled"', '-c', 'project_doc_max_bytes=0'))
    home = Runner.environment(profile).get('CODEX_HOME')
    config = (Path(home) if home else Path.home() / '.codex') / 'config.toml'
    try:
        servers = tomllib.loads(config.read_text(encoding='utf-8-sig')).get('mcp_servers', {})
    except FileNotFoundError:
        return flags
    except (OSError, ValueError):
        raise AgentError('无法读取 Codex 摘要配置，请检查 config.toml') from None
    if not isinstance(servers, dict):
        raise AgentError('Codex 配置的 mcp_servers 应为表')
    for name, server in servers.items():
        if discussion:
            if not re.fullmatch(r'[A-Za-z0-9_-]+', name):
                raise AgentError('无法在讨论模式中禁用自定义名称的 MCP 服务')
            flags.extend(('-c', f'mcp_servers.{name}.enabled=false'))
            continue
        if (isinstance(server, dict) and server.get('enabled', True) and not server.get('required')
                and re.fullmatch(r'[A-Za-z0-9_-]+', name)):
            flags.extend(('-c', f'mcp_servers.{name}.enabled=false'))
    return flags


def _check_thread(rpc, cwd, session):
    thread = rpc.call('thread/read', {'threadId': session, 'includeTurns': False})['thread']
    if thread['id'] != session or not thread.get('cwd') or not Migration.same(thread['cwd'], cwd):
        raise AgentError('Codex 原生会话 ID 或所属项目与请求不符')
    return thread


def threads(profile, cwd, session=None, cursor=None):
    fields = ('id', 'name', 'model', 'modelProvider', 'reasoningEffort', 'updatedAt', 'status', 'forkedFromId')
    if session and cursor:
        raise AgentError('读取单个会话时不能传 cursor')
    try:
        with Codex(None, 30, profile, cwd) as rpc:
            if session:
                rows, cursor = [_check_thread(rpc, cwd, session)], None
            else:
                # The project picker only needs App Server's index. Scanning rollouts
                # for repairs can exceed the MCP deadline on large local histories.
                page = rpc.call('thread/list', {'cwd': cwd, 'cursor': cursor, 'limit': 50,
                                                'modelProviders': [], 'useStateDbOnly': True})
                rows, cursor = page['data'], page.get('nextCursor')
            return {'cwd': cwd, 'threads': [{k: row.get(k) for k in fields} for row in rows
                                            if row.get('cwd') and Migration.same(row['cwd'], cwd)],
                    'nextCursor': cursor}
    except (RpcError, KeyError, ValueError, OSError, TypeError, AttributeError):
        raise AgentError('Codex App Server 无法读取项目会话') from None


class Cancelled(Exception):
    pass


class TaskServer(Codex):
    """A single reader demultiplexes replies, server requests and turn notifications."""

    def __init__(self, job, store):
        profile = job['profile']
        self.discussion = job.get('mode') == 'discuss'
        if job.get('text_only') or self.discussion:
            flags = summary_flags(profile, discussion=self.discussion)
            profile = {**profile, 'args': [*profile.get('args', []), *flags]}
        super().__init__(None, 60, profile, job['cwd'])
        self.job, self.store, self.identity = job, store, job['job_id']
        self.early = deque()
        self.approvals = deque()
        self.file_changes = {}
        self.reviewing = None
        self.steer_request = None
        self.interrupt = None
        self.progress = {}
        self.reply = ''
        self.partial_id = None
        self.changed = False
        self.last_tick = 0
        self.deadline = None
        self.turn = None
        self.session = None

    def wait(self, matches, label):
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            if label != 'turn/start' and self.cancel_requested():
                raise Cancelled
            try:
                event = self.events.get(timeout=0.2)
            except queue.Empty:
                continue
            if not isinstance(event, dict):
                raise AgentError(f'Codex 在 {label} 期间断开连接')
            if matches(event):
                return event
            # A fast provider can finish before the turn/start response arrives.
            if label == 'turn/start':
                self.early.append(event)
            elif 'method' in event and 'id' in event:
                self.unsupported(event)
        raise AgentError(f'Codex {label} 等待超时')

    def cancel_requested(self, force=False):
        now = time.monotonic()
        if not force and now - self.last_tick < 0.2:
            return False
        self.last_tick = now
        return self.store.tick(self.identity)

    def unsupported(self, event):
        self.send({'id': event['id'], 'error': {'code': -32601, 'message': 'Unsupported client request'}})

    def request(self, method, params):
        self.sequence += 1
        self.send({'id': self.sequence, 'method': method, 'params': params})
        return self.sequence

    def open_thread(self):
        job = self.job
        session = job.get('resume_session')
        fork = job.get('mode') == 'fork'
        model, effort = job.get('model'), job.get('effort')
        text_only = bool(job.get('text_only'))
        if text_only and session:
            raise AgentError('Codex 临时摘要不能续接已有会话')
        params = {'cwd': self.cwd, 'sandbox': 'read-only' if text_only or self.discussion else 'workspace-write'}
        if text_only:
            params.update(ephemeral=True, approvalPolicy='never')
        if self.discussion:
            params['approvalPolicy'] = 'never'
        if session:
            started = time.monotonic()
            previous = _check_thread(self, self.cwd, session)
            if (previous.get('status') or {}).get('type') == 'active':
                raise AgentError('目标 Codex 会话正在运行，不能并发续接')
            params.update(threadId=session, excludeTurns=True)
            if not model:
                model = previous.get('model')
                if not effort:
                    effort = previous.get('reasoningEffort')
        go = job['profile'].get('go_model')
        if go:
            params['modelProvider'] = 'mindcore_go'
        elif model or effort:
            rows, _ = self.pages('model/list', {}, lambda row: row['id'])
            config = self.call('config/read', {'cwd': self.cwd})['config'] if not model else {}
            options, default, _ = codex_options(rows, config)
            if not model and not session:
                model = default
            selected = next((row for row in options if row['value'] == model), None)
            if not selected:
                selected = next((row for row in options if row['id'] == model), None)
            if selected:
                model = selected['value']
            # A provider-specific ID can be absent from the built-in catalog.
            # In that case require the server to echo it exactly before dispatch.
            if effort and ((selected and effort not in selected['efforts']) or
                           (not selected and job.get('effort'))):
                raise AgentError(f'当前 Codex 目录无法确认模型 {model} 支持 effort {effort}')
        if model:
            params['model'] = model
        if effort:
            params['config'] = {'model_reasoning_effort': effort}
        method = 'thread/fork' if fork else 'thread/resume' if session else 'thread/start'
        result = self.call(method, params)
        if session:
            job.setdefault('metrics', {})['resume_ms'] = round((time.monotonic() - started) * 1000)
        self.session = result['thread']['id']
        if (not self.session or (fork and self.session == session)
                or (session and not fork and self.session != session)
                or not result.get('cwd') or not Migration.same(result['cwd'], self.cwd)
                or (result['thread'].get('cwd') and not Migration.same(result['thread']['cwd'], self.cwd))):
            raise AgentError('Codex App Server 返回的项目或会话 ID 与请求不符')
        self.model, self.effort = result.get('model'), result.get('reasoningEffort')
        self.provider = result.get('modelProvider')
        self.store.session(self.identity, self.session)
        self.selection()
        if not self.model or (model and self.model != model) or (go and self.provider != 'mindcore_go'):
            raise AgentError('Codex 未确认指定模型或供应商，已停止发送')
        if effort and self.effort != effort:
            raise AgentError('Codex 未确认指定推理档位 effort，已停止发送')
        if text_only and (result['thread'].get('ephemeral') is not True or
                          (result.get('sandbox') or {}).get('type') != 'readOnly' or
                          result.get('approvalPolicy') != 'never'):
            raise AgentError('Codex 未确认临时只读摘要环境')
        if self.discussion and ((result.get('sandbox') or {}).get('type') != 'readOnly' or
                                result.get('approvalPolicy') != 'never'):
            raise AgentError('Codex 未确认只读讨论环境，已停止发送')
        self.progress.update(provider=self.provider, model=self.model, effort=self.effort)

    def selection(self):
        if hasattr(self.store, 'selection'):
            self.store.selection(self.identity, self.model, self.effort)

    def begin(self):
        if self.cancel_requested(force=True):
            raise Cancelled
        params = {'threadId': self.session, 'model': self.model,
                  'input': [{'type': 'text', 'text': Runner.prompt(self.job)}]}
        if self.effort:
            params['effort'] = self.effort
        result = self.call('turn/start', params)
        self.turn = result['turn']['id']
        if not self.turn:
            raise AgentError('Codex 未返回轮次 ID')
        if hasattr(self.store, 'progress'):
            self.store.progress(self.identity, self.progress, turn_id=self.turn)
        self.last_tick = 0

    def publish(self):
        if self.changed and hasattr(self.store, 'progress'):
            self.store.progress(self.identity, self.progress)
        self.changed = False

    def poll(self):
        now = time.monotonic()
        if self.deadline and now >= self.deadline:
            raise AgentError('Codex 未确认 turn/interrupt，已关闭本次连接')
        if now - self.last_tick < 0.2:
            return
        cancel = self.cancel_requested(force=True)
        self.publish()
        if cancel and not self.interrupt:
            self.interrupt = self.request('turn/interrupt', {'threadId': self.session, 'turnId': self.turn})
            self.deadline = now + 20
        if self.approvals:
            self.review(cancel)
        elif (not cancel and not self.steer_request and hasattr(self.store, 'take_steer')):
            pending = self.store.take_steer(self.identity, self.turn)
            if pending:
                seq = self.request('turn/steer', {'threadId': self.session, 'expectedTurnId': self.turn,
                                                  'input': [{'type': 'text', 'text': pending['prompt']}]})
                self.steer_request = seq, pending['id']

    def review(self, cancel):
        event = self.approvals[0]
        method, params = event['method'], event['params']
        key = str(event['id'])
        if cancel or self.discussion or self.job.get('text_only') or not hasattr(self.store, 'decision'):
            choice = 'decline'
        elif self.reviewing is None:
            # Expose only the fields needed for this decision. Never persist server metadata or tool output.
            details = {k: params[k] for k in ('command', 'reason', 'cwd', 'grantRoot', 'networkApprovalContext',
                                               'additionalPermissions', 'permissions', 'itemId') if k in params}
            label = '允许本次请求'
            if method == 'item/fileChange/requestApproval':
                details['paths'] = self.file_changes.get(params['itemId'], [])
            if method == 'item/permissions/requestApproval':
                label = '允许本轮使用所列权限'
                details['scope'] = 'turn'
            self.store.permission(self.identity, key, {
                'method': method, 'toolCall': details,
                'options': [{'optionId': 'accept', 'kind': 'allow_once', 'name': label},
                            {'optionId': 'decline', 'kind': 'reject_once', 'name': '拒绝'}]})
            self.reviewing = key
            return
        else:
            choice = self.store.decision(self.identity, key)
            if choice is None:
                return
        if method == 'item/permissions/requestApproval':
            granted = {k: v for k, v in params['permissions'].items()
                       if choice == 'accept' and k in ('fileSystem', 'network') and v is not None}
            result = {'permissions': granted, 'scope': 'turn'}
        else:
            result = {'decision': choice}
        self.send({'id': event['id'], 'result': result})
        if self.reviewing is not None:
            self.store.permission(self.identity, None, None)
            self.reviewing = None
        self.approvals.popleft()

    def response(self, event):
        if self.steer_request and event.get('id') == self.steer_request[0]:
            accepted = 'error' not in event and (event.get('result') or {}).get('turnId') == self.turn
            self.store.steered(self.identity, self.steer_request[1], accepted)
            self.steer_request = None
        elif self.interrupt and event.get('id') == self.interrupt and 'error' in event:
            self.progress['interrupt_rejected'] = True
            self.changed = True

    def handle(self, event):
        if 'method' not in event:
            self.response(event)
            return
        method, params = event['method'], event.get('params') or {}
        turn = params.get('turn') or {}
        own = (params.get('threadId') == self.session and
               (turn.get('id') if method == 'turn/completed' else params.get('turnId')) == self.turn)
        if 'id' in event:
            if own and method in ('item/commandExecution/requestApproval', 'item/fileChange/requestApproval',
                                  'item/permissions/requestApproval'):
                self.approvals.append(event)
            elif own and method == 'mcpServer/elicitation/request':
                self.send({'id': event['id'], 'result': {'action': 'decline', 'content': None, '_meta': None}})
            else:
                self.unsupported(event)
            return
        if not own:
            return
        if method == 'turn/completed':
            for item in turn.get('items') or []:
                if item.get('type') == 'agentMessage' and item.get('phase') != 'commentary':
                    self.reply = item['text']
            self.publish()
            status = turn.get('status')
            if status == 'interrupted':
                return 'cancelled', self.reply, 'Codex turn interrupted'
            if status != 'completed':
                category = failure(json.dumps(turn.get('error')), '')
                return 'failed', self.reply, f'Codex turn failed ({category})'
            if self.progress.get('rerouted'):
                return 'failed', self.reply, 'Codex 服务端更换了本轮模型，未满足原模型要求'
            return 'completed', self.reply, 'Codex App Server turn completed'
        if method == 'model/rerouted':
            self.model = params['toModel']
            self.progress['model'] = self.model
            self.progress['rerouted'] = {'from': params.get('fromModel'), 'to': self.model}
            self.selection()
        elif method == 'turn/plan/updated':
            self.progress['plan'] = params['plan']
        elif method == 'thread/tokenUsage/updated':
            last = params['tokenUsage']['last']
            usage = {k: last[v] for k, v in (('input_tokens', 'inputTokens'), ('output_tokens', 'outputTokens'),
                                             ('cached_input_tokens', 'cachedInputTokens'),
                                             ('total_tokens', 'totalTokens')) if v in last}
            self.job['usage'] = self.progress['usage'] = usage
        elif method == 'item/agentMessage/delta':
            if self.partial_id != params.get('itemId'):
                self.progress['text'] = ''
                self.partial_id = params.get('itemId')
            self.progress['text'] = (self.progress.get('text', '') + params['delta'])[-16000:]
        elif method in ('item/started', 'item/completed'):
            item = params['item']
            self.progress['item'] = {'type': item['type'], 'state': method.split('/')[1]}
            if item['type'] == 'fileChange':
                if method == 'item/started':
                    self.file_changes[item['id']] = [change['path'] for change in item.get('changes', [])]
                else:
                    self.file_changes.pop(item['id'], None)
            if method == 'item/completed' and item['type'] == 'agentMessage':
                self.progress['text'] = item['text'][-16000:]
                if item.get('phase') != 'commentary':
                    self.reply = item['text']
        else:
            return
        self.changed = True

    def execute(self):
        self.open_thread()
        self.begin()
        while True:
            self.poll()
            try:
                event = self.early.popleft() if self.early else self.events.get(timeout=0.2)
            except queue.Empty:
                continue
            if not isinstance(event, dict):
                raise AgentError('Codex App Server 在本轮完成前断开连接')
            result = self.handle(event)
            if result:
                return result


def run(job, store):
    try:
        started = time.monotonic()
        with TaskServer(job, store) as rpc:
            job.setdefault('metrics', {}).update(startup_ms=round((time.monotonic() - started) * 1000), reused=False)
            return rpc.execute()
    except Cancelled:
        return 'cancelled', '', 'cancelled before prompt'
    except RpcError as exc:
        category = failure(str(exc), '')
        raise AgentError(f'Codex App Server 请求失败（{category}）') from None
    except (ValueError, KeyError, TypeError, AttributeError, OSError):
        raise AgentError('无法启动 Codex App Server 或解析其协议消息') from None

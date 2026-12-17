"""Claude Code and WorkBuddy's bidirectional stream-json sessions."""

import time

from agent_runner import AgentError, Protocol, Runner


class StreamSession:
    def __init__(self, job, store):
        self.job, self.store = job, store
        self.identity = job['job_id']
        self.session = job.get('resume_session')
        self.partial = ''
        self.last_progress = 0
        self.actual = None
        self.cancelled = False

    def progress(self, **data):
        if hasattr(self.store, 'progress') and time.monotonic() - self.last_progress >= .2:
            self.store.progress(self.identity, data)
            self.last_progress = time.monotonic()

    def permission(self, event):
        key = event['request_id']
        request = event['request']
        reply = {'behavior': 'deny', 'message': 'Permission was not approved.'}
        if (request.get('subtype') == 'can_use_tool' and not self.job.get('text_only')
                and self.job['profile']['transport'] == 'claude' and hasattr(self.store, 'decision')):
            tool = request['tool_name']
            self.progress(tool=tool)
            params = {'toolName': tool, 'toolInput': request.get('input') or {},
                      'options': [{'optionId': 'allow_once', 'name': '允许一次', 'kind': 'allow_once'},
                                  {'optionId': 'reject_once', 'name': '拒绝', 'kind': 'reject_once'}]}
            self.store.permission(self.identity, str(key), params)
            while not self.store.tick(self.identity):
                choice = self.store.decision(self.identity, str(key))
                if choice is not None:
                    if choice == 'allow_once':
                        reply = {'behavior': 'allow', 'updatedInput': params['toolInput']}
                    break
                time.sleep(.2)
            self.store.permission(self.identity, None, None)
        self.rpc.send(type='control_response', response={'subtype': 'success', 'request_id': key, 'response': reply})

    def initialize(self):
        self.rpc.send(type='control_request', request_id='1', request={'subtype': 'initialize'})
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            event = self.rpc.next(.3)
            if not event:
                continue
            if event.get('type') == 'control_request':
                self.permission(event)
            if event.get('type') == 'control_response' and event['response'].get('request_id') == '1':
                if event['response'].get('subtype') != 'success':
                    raise AgentError('stream-json 初始化被拒绝')
                return event['response'].get('response') or {}
        raise AgentError('stream-json 初始化超时')

    def exchange(self, process, validate=None, session_id=None):
        self.rpc = Protocol(process, jsonrpc=False)
        try:
            init = self.initialize()
            if validate:
                validate(init)
            if self.store.tick(self.identity):
                self.cancelled = True
                return None
            self.rpc.send(type='user', message={'role': 'user', 'content': [
                {'type': 'text', 'text': Runner.prompt(self.job)}]}, **({'session_id': session_id} if session_id else {}))
            return self.read_turn()
        finally:
            self.rpc.close()

    def read_turn(self):
        deadline, last_tick = None, 0
        while True:
            now = time.monotonic()
            if now - last_tick >= .2:
                last_tick = now
                if self.store.tick(self.identity) and not self.cancelled:
                    self.rpc.send(type='control_request', request_id='2', request={'subtype': 'interrupt'})
                    self.cancelled, deadline = True, now + 20
            if deadline and now >= deadline:
                raise AgentError('stream-json 未确认 interrupt，已关闭本次连接')
            event = self.rpc.next(.2)
            if not event:
                continue
            kind = event.get('type')
            if kind == 'control_request':
                self.permission(event)
            elif kind == 'control_response' and self.cancelled and event['response'].get('request_id') == '2':
                if event['response'].get('subtype') != 'success':
                    raise AgentError('执行端拒绝 interrupt')
                return None
            elif kind == 'system' and event.get('subtype') == 'init':
                if self.session and event.get('session_id') != self.session:
                    raise AgentError('执行端返回了不同的会话 ID，续接失败')
                self.session = event.get('session_id')
            elif kind == 'stream_event':
                delta = (event.get('event') or {}).get('delta') or {}
                if delta.get('type') == 'text_delta':
                    self.partial += delta['text']
                    self.progress(text=self.partial[-16000:])
            elif kind == 'assistant':
                message = event.get('message') or {}
                self.actual = message.get('model') or self.actual
                text = ''.join(block['text'] for block in message.get('content', []) if block.get('type') == 'text')
                if text:
                    self.partial = text
                    self.progress(text=text[-16000:])
            elif kind == 'result':
                if self.session and event.get('session_id') != self.session:
                    raise AgentError('执行端返回了不同的会话 ID，续接失败')
                return event


class ClaudeRunner(StreamSession):
    def args(self):
        args = ['--print', '--input-format', 'stream-json', '--output-format', 'stream-json',
                '--verbose', '--include-partial-messages', '--model', self.job.get('model') or 'claude-opus-5-5',
                '--effort', self.job.get('effort') or 'medium']
        if self.job.get('text_only'):
            args += ['--tools', '', '--no-session-persistence']
        else:
            args += ['--permission-prompt-tool', 'stdio']
        if self.session:
            args += ['--resume', self.session]
        return args

    def validate(self, init):
        from native_models import catalog, claude_options
        self.expected = self.job.get('model') or 'claude-opus-5-5'
        if self.job.get('effort') or self.expected in {'default', 'opus', 'sonnet', 'haiku'}:
            options = catalog(self.job, *claude_options(init))['model']
            selected = next(item for item in options['options'] if item['value'] == options['currentValue'])
            self.expected = selected.get('resolvedModel') or selected['value']

    def run(self):
        profile = self.job['profile']
        if self.store.tick(self.identity):
            return 'cancelled', '', 'cancelled before prompt'
        process = Runner.launch(profile, [*profile.get('args', ()), *self.args()], self.job['cwd'])
        result = self.exchange(process, self.validate)
        if self.cancelled:
            return 'cancelled', self.partial, 'Claude Code interrupted'
        session = result.get('session_id')
        if session:
            self.store.session(self.identity, session)
        self.job['usage'] = result.get('usage') or {}
        usage = result.get('modelUsage') or {}
        model = result.get('model') or self.actual or (next(iter(usage)) if len(usage) == 1 else None)
        level = result.get('effort') or result.get('reasoning_effort')
        if hasattr(self.store, 'selection'):
            self.store.selection(self.identity, model, level)
        if not session or result.get('subtype') != 'success' or result.get('is_error'):
            return 'failed', self.partial, 'Claude Code turn failed'
        reply = result.get('result') or self.partial
        if model and self.expected != model:
            return 'failed', reply, 'Claude Code 返回的实际模型与指定模型不符'
        if level and level != (self.job.get('effort') or 'medium'):
            return 'failed', reply, 'Claude Code 返回的实际推理档位与指定档位不符'
        return 'completed', reply, 'CLI turn completed'


def run(job, store):
    return ClaudeRunner(job, store).run()

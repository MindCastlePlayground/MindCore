import json
import os
import queue
import shutil
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from opencode_session import OpenCodeSession


class AgentError(RuntimeError):
    pass


class Runner:
    DEFAULTS = {
        'agy': {'transport': 'acp', 'command': 'agy', 'args': ['acp', '--sandbox']},
        'grok': {'transport': 'acp', 'command': 'grok', 'args': ['--no-auto-update', 'agent', '--no-leader', 'stdio'],
                 'inherit_env': ['GROK_HOME', 'XAI_API_KEY']},
        'gemini-cli': {'transport': 'acp', 'command': 'gemini', 'args': ['--acp'],
                       'inherit_env': ['GEMINI_CLI_HOME', 'GEMINI_API_KEY', 'GOOGLE_API_KEY',
                                       'GOOGLE_GENAI_USE_VERTEXAI', 'GOOGLE_GENAI_USE_GCA',
                                       'GOOGLE_APPLICATION_CREDENTIALS', 'GOOGLE_CLOUD_PROJECT',
                                       'GOOGLE_CLOUD_LOCATION']},
        'dsh': {'transport': 'acp', 'command': 'dsh', 'args': ['--profile', 'acp'],
                'inherit_env': ['DSH_HOME'], 'resume_method': 'session/resume'},
        'dsh-desktop': {'transport': 'acp', 'command': 'dsh', 'args': ['--profile', 'acp'],
                        'inherit_env': ['DSH_HOME'], 'resume_method': 'session/resume'},
        'kimi-code': {'transport': 'acp', 'command': 'kimi', 'args': ['acp'], 'inherit_env': ['KIMI_CODE_HOME']},
        'kimi-desktop': {'transport': 'acp', 'command': 'kimi', 'args': ['acp'], 'inherit_env': ['KIMI_CODE_HOME']},
        'opencode': {'transport': 'acp', 'command': 'opencode', 'args': ['acp'],
                     'inherit_env': ['OPENCODE_DB', 'OPENCODE_CONFIG', 'OPENCODE_CONFIG_DIR']},
        'opencode-desktop': {'transport': 'acp', 'command': 'opencode', 'args': ['acp'],
                             'inherit_env': ['OPENCODE_DB', 'OPENCODE_CONFIG', 'OPENCODE_CONFIG_DIR']},
        'codex': {'transport': 'codex', 'command': 'codex'},
        'codex-desktop': {'transport': 'codex', 'command': 'codex'},
        'claude-code': {'transport': 'claude', 'command': 'claude'},
        'claude-desktop': {'transport': 'claude', 'command': 'claude'},
    }
    EXECUTOR = '[EXECUTOR] Complete the assigned task within its stated scope. Do not delegate again. Report actual results and verification.\n\n'
    SYSTEM_ENV = {'PATH', 'PATHEXT', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'TEMP', 'TMP', 'PWD',
                  'USERPROFILE', 'USERNAME', 'APPDATA', 'LOCALAPPDATA', 'PROGRAMDATA',
                  'PROGRAMFILES', 'PROGRAMFILES(X86)', 'HOME', 'SHELL', 'LANG', 'LC_ALL',
                  'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME', 'XDG_STATE_HOME',
                  'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY', 'SSL_CERT_FILE',
                  'SSL_CERT_DIR', 'NODE_EXTRA_CA_CERTS', 'VIRTUAL_ENV'}
    CLI_ENV = {
        'claude': {'CLAUDE_CONFIG_DIR', 'CLAUDE_CODE_OAUTH_TOKEN', 'ANTHROPIC_API_KEY',
                   'ANTHROPIC_AUTH_TOKEN', 'ANTHROPIC_BASE_URL'},
        'codex': {'CODEX_HOME', 'OPENAI_API_KEY', 'OPENAI_BASE_URL'},
    }

    @classmethod
    def prompt(cls, job):
        return ('' if job.get('wake_notification') else cls.EXECUTOR) + job['prompt']

    @staticmethod
    def executable(name):
        direct = shutil.which(f'{name}.exe') if os.name == 'nt' and not Path(name).suffix else None
        path = direct or shutil.which(name)
        if not path:
            raise AgentError(f'找不到 Agent 启动程序 {name}')
        return path

    @classmethod
    def profile(cls, name, profile):
        command = profile['command']
        if name in ('opencode', 'opencode-desktop') and command == 'opencode':
            command = OpenCodeSession.executable(desktop=name == 'opencode-desktop')
        if name in ('dsh', 'dsh-desktop') and command == 'dsh' and os.name == 'nt':
            local = os.environ.get('LOCALAPPDATA')
            if local and (name == 'dsh-desktop' or not shutil.which('dsh.exe')):
                home = Path(local) / 'Programs' / 'DeepSeek Harness'
                desktop, archive = home / 'DeepSeek Harness.exe', home / 'resources' / 'app.asar'
                if desktop.is_file() and archive.is_file():
                    entry = archive / 'dsh' / 'node_modules' / '@deepseek-ai' / 'dsh-desktop-host' / 'lib' / 'cli.js'
                    profile = {**profile, 'args': ['--expose-internals', str(entry), *profile.get('args', [])],
                               'env': {**profile.get('env', {}), 'ELECTRON_RUN_AS_NODE': '1'}}
                    command = str(desktop)
        return {**profile, 'command': cls.executable(command)}

    @classmethod
    def launch(cls, profile, args, cwd):
        command = [cls.executable(profile['command']), *args]
        if os.name == 'nt' and Path(command[0]).suffix.lower() in {'.bat', '.cmd'}:
            # Only ACP launcher flags come from the trusted local config. Prompts use stdin.
            if profile['transport'] != 'acp' or any(
                any(char in arg for char in '%!"&|<>^\r\n') for arg in command
            ):
                raise AgentError('Windows 包装器仅支持 ACP 和普通启动参数，请指定实际可执行文件')
        allowed = cls.SYSTEM_ENV | cls.CLI_ENV.get(profile['transport'], set()) | set(profile.get('inherit_env', ()))
        env = {key: value for key, value in os.environ.items() if key.upper() in allowed}
        for key, value in profile.get('env', {}).items():
            env[key] = os.path.expandvars(value)
        for name in profile.get('omit_env', ()):
            env.pop(name, None)
        return subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                                encoding='utf-8', errors='strict', bufsize=1)

    @classmethod
    def run(cls, job, store):
        profile = job['profile']
        transport = profile['transport']
        if transport == 'acp':
            return Acp(job, store).run()
        if transport in {'claude', 'codex'}:
            return NativeCli(job, store).run()
        raise AgentError(f'未知的 Agent transport {transport}')


class Protocol:
    def __init__(self, process):
        self.process = process
        self.events = queue.Queue()
        self.sequence = 0
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.reader.start()

    def read(self):
        try:
            for line in self.process.stdout:
                event = json.loads(line)
                if not isinstance(event, dict):
                    raise ValueError
                self.events.put(event)
        except (ValueError, OSError):
            self.events.put(AgentError('Agent 返回了无效的 JSON-RPC 消息'))
        finally:
            self.events.put(EOFError('Agent 已断开连接'))

    def send(self, **message):
        self.process.stdin.write(json.dumps({'jsonrpc': '2.0', **message}) + '\n')
        self.process.stdin.flush()

    def request(self, method, params):
        self.sequence += 1
        self.send(id=self.sequence, method=method, params=params)
        return self.sequence

    def next(self, timeout):
        try:
            event = self.events.get(timeout=timeout)
        except queue.Empty:
            return None
        if isinstance(event, Exception):
            raise AgentError(str(event))
        return event

    def close(self):
        try:
            self.process.stdin.close()
        except OSError:
            pass
        try:
            self.process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.reader.join(timeout=1)
        self.process.stdout.close()


class Acp:
    def __init__(self, job, store=None):
        self.job, self.store = job, store
        self.identity = job.get('job_id')
        self.session = None
        self.fragments = []
        self.cancelled = False

    @classmethod
    def prepare(cls, profile, cwd, session, model, timeout):
        client = cls({'profile': profile, 'cwd': str(cwd), 'resume_session': session})
        with client.connected():
            session_data = client.open_session(timeout)
            if model:
                client.set_model(session_data, model, timeout)

    @contextmanager
    def connected(self):
        profile = self.job['profile']
        process = Runner.launch(profile, profile.get('args', []), self.job['cwd'])
        self.protocol = Protocol(process)
        try:
            yield
        finally:
            self.protocol.close()

    def open_session(self, timeout):
        init = self.call('initialize', {'protocolVersion': 1, 'clientCapabilities': {},
                                       'clientInfo': {'name': 'mindcore', 'version': '0.1.0'}}, timeout)
        if init['protocolVersion'] != 1:
            raise AgentError('Agent 未接受 ACP v1')
        profile = self.job['profile']
        params = {'cwd': self.job['cwd'], 'mcpServers': profile.get('mcp_servers', [])}
        previous = self.job.get('resume_session')
        if previous:
            resume_method = profile.get('resume_method', 'session/load')
            capabilities = init.get('agentCapabilities', {})
            if resume_method == 'session/resume':
                supported = 'resume' in capabilities.get('sessionCapabilities', {})
            else:
                supported = capabilities.get('loadSession')
            if not supported:
                raise AgentError(f'ACP Agent 未声明 {resume_method}')
            session_data = self.call(resume_method, {**params, 'sessionId': previous}, timeout)
            self.session = previous
        else:
            session_data = self.call('session/new', params, timeout)
            self.session = session_data['sessionId']
        return session_data

    def set_model(self, session_data, model, timeout):
        option = next((entry for entry in (session_data.get('configOptions') or [])
                       if entry.get('category') == 'model'), None)
        if option:
            self.call('session/set_config_option', {'sessionId': self.session, 'configId': option['id'],
                                                    'value': model}, timeout)
        else:
            self.call('session/set_model', {'sessionId': self.session, 'modelId': model}, timeout)

    def run(self):
        with self.connected():
            session_data = self.open_session(60)
            self.store.session(self.identity, self.session)
            self.fragments.clear()
            model = self.job.get('model')
            if model:
                self.set_model(session_data, model, 30)
            result = self.call('session/prompt', {'sessionId': self.session, 'prompt': [
                {'type': 'text', 'text': Runner.prompt(self.job)},
            ]})
            reason = result['stopReason']
            if reason == 'cancelled':
                return 'cancelled', ''.join(self.fragments), reason
            if reason != 'end_turn':
                return 'failed', ''.join(self.fragments), reason
            return 'completed', ''.join(self.fragments), reason

    def call(self, method, params, timeout=None):
        request = self.protocol.request(method, params)
        deadline = time.monotonic() + timeout if timeout else None
        while True:
            if self.store is not None and self.store.tick(self.identity) and not self.cancelled:
                if method != 'session/prompt':
                    return self.abort_start()
                self.protocol.send(method='session/cancel', params={'sessionId': self.session})
                self.cancelled = True
                deadline = time.monotonic() + 20
            if deadline is not None and time.monotonic() >= deadline:
                raise AgentError(f'{method} 超时' + ('，取消未得到确认' if self.cancelled else ''))
            event = self.protocol.next(0.5)
            if not event:
                continue
            if 'method' in event:
                self.update(event)
            elif event.get('id') == request:
                if 'error' in event:
                    code = event['error'].get('code')
                    # Do not persist arbitrary subprocess error payloads.
                    raise AgentError(f'{method} 被 Agent 拒绝（JSON-RPC {code}）')
                return event['result']

    def abort_start(self):
        self.store.finish(self.identity, 'cancelled', '', 'cancelled before prompt')
        raise AgentError('任务在发送提示词之前取消')

    def update(self, event):
        method = event['method']
        params = event.get('params', {})
        if method == 'session/update' and params.get('sessionId') == self.session:
            update = params['update']
            content = update.get('content', {})
            if update['sessionUpdate'] == 'agent_message_chunk' and content.get('type') == 'text':
                self.fragments.append(content['text'])
        if 'id' not in event:
            return
        if method != 'session/request_permission' or params.get('sessionId') != self.session:
            self.protocol.send(id=event['id'], error={'code': -32601, 'message': 'Unsupported client request'})
            return
        if self.store is None:
            self.protocol.send(id=event['id'], result={'outcome': {'outcome': 'cancelled'}})
            return
        request = str(event['id'])
        self.store.permission(self.identity, request, params)
        outcome = {'outcome': 'cancelled'}
        while not self.store.tick(self.identity):
            choice = self.store.decision(self.identity, request)
            if choice is not None:
                outcome = {'outcome': 'selected', 'optionId': choice}
                break
            time.sleep(0.3)
        self.protocol.send(id=event['id'], result={'outcome': outcome})
        self.store.permission(self.identity, None, None)


class NativeCli:
    def __init__(self, job, store):
        self.job, self.store = job, store
        self.identity = job['job_id']

    def args(self):
        session, model = self.job.get('resume_session'), self.job.get('model')
        if self.job['profile']['transport'] == 'claude':
            return ['--print', '--output-format', 'json', '--model', model or 'claude-opus-5-5',
                    '--effort', 'medium', *(['--resume', session] if session else [])]
        return ['exec', '--sandbox', 'workspace-write', *(['resume', session] if session else []),
                '--json', *(['--model', model] if model else []), '-']

    def run(self):
        profile = self.job['profile']
        process = Runner.launch(profile, [*profile.get('args', []), *self.args()], self.job['cwd'])
        results = queue.Queue(maxsize=1)

        def communicate():
            try:
                output, _ = process.communicate(Runner.prompt(self.job))
                results.put(output)
            except (OSError, UnicodeError) as error:
                results.put(error)

        threading.Thread(target=communicate, daemon=True).start()
        while True:
            try:
                output = results.get(timeout=0.5)
                break
            except queue.Empty:
                if self.store.tick(self.identity):
                    process.terminate()
                    process.wait(timeout=10)
                    return 'cancelled', '', 'CLI interrupted'
        if isinstance(output, Exception):
            raise AgentError('无法读取 CLI 回复')
        session, reply, complete = None, '', False
        if profile['transport'] == 'claude':
            event = json.loads(output) if output.strip() else {}
            session, reply = event.get('session_id'), event.get('result', '')
            complete = event.get('subtype') == 'success' and not event.get('is_error')
        else:
            for line in output.splitlines():
                event = json.loads(line)
                match event.get('type'):
                    case 'thread.started':
                        session = event.get('thread_id')
                    case 'item.completed' if event['item'].get('type') == 'agent_message':
                        reply = event['item']['text']
                    case 'turn.completed' | 'turn.failed':
                        complete = event['type'] == 'turn.completed'
        if session:
            self.store.session(self.identity, session)
        return ('completed' if process.returncode == 0 and complete and session else 'failed',
                reply, 'CLI turn completed' if complete else f'CLI exit {process.returncode}')

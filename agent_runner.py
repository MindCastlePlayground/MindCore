import json
import os
import queue
import shutil
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from bridge import LIVE_TARGETS
from opencode_session import OpenCodeSession


MINDSKIFF_VERSION = '0.4.0rc1'
MINDCORE_VERSION = MINDSKIFF_VERSION


class AgentError(RuntimeError):
    pass


class ProtocolClosed(AgentError):
    """The native peer closed the transport, not a rejected request."""


class Runner:
    GO_PREFIX = 'opencode-go/'
    MODEL_SUPPORT = {
        # Catalog source and method of controlling effort, subject to per-model options.
        'acp': ('acp', 'selector'), 'codex': ('codex-app-server', 'app-server'),
        'claude': ('claude-code', 'stream-json'), 'workbuddy': ('profile', None),
        'zcode': ('profile', 'bound'), 'aider': ('opencode-go', 'provider'),
    }
    GO_URL = 'https://opencode.ai/inference/go/v1'
    CODEX_GO = ['-c', 'model_provider="mindcore_go"',
                '-c', 'model_providers.mindcore_go.name="OpenCode Go"',
                '-c', f'model_providers.mindcore_go.base_url="{GO_URL}"',
                '-c', 'model_providers.mindcore_go.wire_api="responses"',
                '-c', 'model_providers.mindcore_go.env_key="OPENCODE_GO_API_KEY"']
    DEFAULTS = {
        'workbuddy': {'transport': 'workbuddy', 'command': 'codebuddy'},
        'zcode': {'transport': 'zcode', 'command': 'zcode.cjs'},
        'grok-app': {'transport': 'grok-app', 'command': 'session-api.json'},
        'aider': {'transport': 'aider', 'command': 'aider'},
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
    DELEGATION_RULES = ('Complete the assigned task within its stated scope. Do not delegate again. '
                        'Report actual results and verification.')
    EXECUTOR = '[EXECUTOR] ' + DELEGATION_RULES + '\n\n'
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
        if job.get('mode') == 'discuss':
            return ('Text discussion only. Reason independently from the supplied evidence. '
                    'Do not use tools, read files or delegate.\n\n' + job['prompt'])
        # A migrated conversation continues in the user's voice, even on later turns.
        if job.get('migration') or job.get('wake_notification') or job.get('text_only'):
            return job['prompt']
        # These clients derive sidebar titles from the start of the first user message.
        if job.get('agent') in ('zcode', 'dsh', 'dsh-desktop', 'kimi-code', 'kimi-desktop'):
            return job['prompt'] + '\n\n' + cls.DELEGATION_RULES
        if job.get('agent') == 'grok-app':
            # auto_wake displays one line. Grok Build folds an extra blank line.
            return job['prompt'] + '\n' + cls.DELEGATION_RULES
        return cls.EXECUTOR + job['prompt']

    @staticmethod
    def executable(name):
        direct = shutil.which(f'{name}.exe') if os.name == 'nt' and not Path(name).suffix else None
        path = direct or shutil.which(name)
        if not path:
            raise AgentError(f'找不到 Agent 启动程序 {name}')
        return path

    @staticmethod
    def store_paths(kind, home, database=None):
        if kind == 'opencode':
            if home is None:
                return {'OPENCODE_DB': str(database)}
            env = OpenCodeSession._environment(home)
            return {k: env[k] for k in ('XDG_DATA_HOME', 'XDG_CONFIG_HOME', 'XDG_STATE_HOME',
                    'XDG_CACHE_HOME', 'OPENCODE_CONFIG_DIR', 'OPENCODE_DB', 'OPENCODE_DATA_DIR')}
        variables = {'codex': 'CODEX_HOME', 'claude': 'CLAUDE_CONFIG_DIR', 'dsh': 'DSH_HOME',
                     'grok': 'GROK_HOME', 'kimi': 'KIMI_CODE_HOME', 'gemini': 'GEMINI_CLI_HOME',
                     'aider': 'MINDCORE_AIDER_HOME'}
        if kind == 'gemini' and home.name != '.gemini':
            raise AgentError('Gemini CLI 只读取用户目录下的 .gemini，请把会话目录指定为 <独立目录>/.gemini')
        directory = home.parent if kind == 'gemini' else home
        return {variables[kind]: str(directory.resolve())}

    @staticmethod
    def agy_directories(args):
        flags = []
        args = iter(args)
        for arg in args:
            key, sep, value = arg.partition('=')
            key = key.replace('_', '-')
            if key in ('--gemini-dir', '--app-data-dir'):
                flags.append((key, value if sep else next(args, None)))
        return flags

    @classmethod
    def agy_profile(cls, profile, home):
        """Bind ACP to the exact conversation store used by the migration."""
        path = Path(home).expanduser().resolve()
        if not path.name:
            raise AgentError('Antigravity 会话目录不能是磁盘根目录')
        args = list(profile.get('args', ()))
        if cls.agy_directories(args):
            raise AgentError('Antigravity 会话目录重复指定，请只使用 home 或 ACP 目录参数')
        # agy acp resolves app-data-dir relative to gemini-dir. AGY_HOME alone
        # does not change the native store, even when session/load succeeds.
        return {**profile, 'home': str(path), 'args': [
            *args, '--gemini-dir', str(path.parent), '--app-data-dir', path.name]}

    @classmethod
    def resume_agy_profile(cls, settings, previous):
        """Keep the job's store, but use today's launcher and permissions."""
        home = previous.get('home')
        if home:
            selected = settings.get('home')
            if settings['transport'] != 'acp' or (
                    selected and Path(selected).expanduser().resolve() != Path(home)):
                raise AgentError('Antigravity 会话目录与原任务不一致，请使用原任务的配置')
            settings = {**settings, 'home': home}
        profile = cls.profile('agy', settings)
        if not home and previous.get('transport') == 'acp':
            # Older jobs can have only the native defaults or raw directory flags.
            original = cls.agy_directories(previous.get('args', ()))
            if profile['transport'] != 'acp' or original != cls.agy_directories(profile.get('args', ())):
                raise AgentError('Antigravity 会话目录已变化，请恢复原任务的配置和 AGY_HOME')
        return profile

    @classmethod
    def profile(cls, name, profile):
        if profile['transport'] == 'codex-app':
            raise AgentError('Codex Desktop 宿主收件须用 live 和 codex_app_turn 登记，不能作为启动配置')
        if name == 'workbuddy' and profile['transport'] == 'workbuddy':
            from workbuddy_runner import profile as workbuddy_profile
            return workbuddy_profile(profile)
        if name == 'zcode' and profile['transport'] == 'zcode':
            from zcode_runner import profile as zcode_profile
            return zcode_profile(profile)
        if name == 'grok-app' and profile['transport'] == 'grok-app':
            return dict(profile)
        if name == 'agy' and profile['transport'] == 'acp':
            home = profile.get('home') or os.environ.get('AGY_HOME')
            if home:
                profile = cls.agy_profile(profile, home)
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
        env = cls.environment(profile)
        return subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                                encoding='utf-8', errors='strict', bufsize=1)

    @classmethod
    def environment(cls, profile):
        allowed = cls.SYSTEM_ENV | cls.CLI_ENV.get(profile['transport'], set()) | set(profile.get('inherit_env', ()))
        env = {key: value for key, value in os.environ.items() if key.upper() in allowed}
        for key, value in profile.get('env', {}).items():
            env[key] = os.path.expandvars(value)
        for name in profile.get('omit_env', ()):
            env.pop(name, None)
        # Paths captured in a receipt are literal, not profile templates.
        env.update(profile.get('store_paths', {}))
        if profile.get('go_model'):
            from go_provider import api_key
            try:
                key = api_key()
            except RuntimeError as error:
                raise AgentError(str(error)) from None
            env.pop('OPENAI_API_KEY', None)
            env.pop('OPENAI_BASE_URL', None)
            env['OPENCODE_GO_API_KEY'] = key
            if profile['transport'] == 'acp':
                env['OPENCODE_CONFIG_CONTENT'] = json.dumps({
                    'enabled_providers': ['opencode-go'],
                    'model': profile['go_model'],
                    'provider': {'opencode-go': {'options': {
                        'baseURL': cls.GO_URL, 'apiKey': '{env:OPENCODE_GO_API_KEY}',
                    }}},
                })
        return env

    @classmethod
    def capabilities(cls, transport):
        catalog, effort = cls.MODEL_SUPPORT.get(transport, (None, None))
        protocol = {'codex': 'app-server', 'claude': 'stream-json', 'acp': 'acp',
                    'grok-app': 'session-api', 'aider': 'history-file',
                    'workbuddy': 'stream-json', 'zcode': 'app-server'}.get(transport)
        return {'model_catalog': catalog, 'effort_mode': effort, 'protocol': protocol,
                'steer': transport == 'codex', 'fork': transport == 'codex',
                'review_permission': transport in ('acp', 'codex', 'claude')}

    @classmethod
    def validate_selection(cls, transport, model, effort):
        if effort is not None and (not cls.capabilities(transport)['effort_mode']
                                   or not isinstance(effort, str) or not effort.strip()):
            raise AgentError(f'{transport} 不支持该 effort，请用 models 查询可用档位')
        if model and transport == 'grok-app':
            from grok_app_runner import GrokAppRunError
            raise GrokAppRunError('Grok App 沿用应用内模型，不接受 model')

    @staticmethod
    def go_models(job):
        from go_provider import models
        try:
            return models(job)
        except (ValueError, RuntimeError) as error:
            raise AgentError(str(error)) from None

    @classmethod
    def models(cls, args, settings):
        name, transport = args['agent'], settings['transport']
        cls.validate_selection(transport, args.get('model'), args.get('effort'))
        if args.get('provider') not in (None, 'opencode-go'):
            raise AgentError('provider 只接受 opencode-go，省略时使用执行端原生目录')
        if (args.get('provider') or transport == 'aider'
                or (args.get('model') or '').startswith(cls.GO_PREFIX)):
            return cls.go_models(args)
        job = {**args, 'profile': cls.profile(name, settings)}
        if transport == 'acp':
            return Acp(job).models()
        if transport in ('codex', 'claude'):
            from native_models import models
        elif transport == 'workbuddy':
            from workbuddy_runner import models
        elif transport == 'zcode':
            from zcode_runner import models
        else:
            raise AgentError(f'{name} 由宿主选择模型，未提供模型目录')
        return models(job)

    @classmethod
    def run(cls, job, store):
        profile = job['profile']
        transport = profile['transport']
        cls.validate_selection(transport, job.get('model'), job.get('effort'))
        model = job.get('model') or ''
        if job.get('effort') and (transport == 'aider' or
                                  (transport == 'codex' and model.startswith(cls.GO_PREFIX))):
            cls.go_models(job)
        if transport == 'live':
            return cls.run_live(job, store)
        if transport == 'codex-app':
            from bridge.codex_app import run
            return run(job, store)
        if transport == 'workbuddy':
            from workbuddy_runner import run
            return run(job, store)
        if transport == 'zcode':
            from zcode_runner import run
            return run(job, store)
        if transport == 'grok-app':
            from grok_app_runner import run
            return run(job, store, home=profile.get('home'))
        if transport == 'aider':
            from aider_runner import AiderRunError, run
            try:
                return run(job, store)
            except AiderRunError as error:
                raise AgentError(str(error)) from None
        if model.startswith(cls.GO_PREFIX):
            bare = model[len(cls.GO_PREFIX):]
            if not bare or '/' in bare or any(c.isspace() for c in bare):
                raise AgentError('请提供 opencode-go/<模型 ID>')
            if job['agent'] in ('kimi-code', 'kimi-desktop') and transport == 'acp':
                from kimi_go import inject
                try:
                    with inject(profile, job, model=model) as (_, configured):
                        return Acp(configured, store).run()
                except (ValueError, RuntimeError) as error:
                    raise AgentError(str(error)) from None
            if job['agent'] in ('codex', 'codex-desktop') and transport == 'codex':
                profile = {**profile, 'args': [*profile.get('args', []), *cls.CODEX_GO]}
                job.setdefault('metrics', {})
                job = {**job, 'model': bare}
            elif job['agent'] not in ('opencode', 'opencode-desktop') or transport != 'acp':
                raise AgentError('此运行时未接入 OpenCode Go')
            job = {**job, 'profile': {**profile, 'go_model': model}}
        if transport == 'acp':
            return Acp(job, store).run()
        if transport == 'codex':
            from codex_runner import run
            return run(job, store)
        if transport == 'claude':
            from claude_runner import run
            return run(job, store)
        raise AgentError(f'未知的 Agent transport {transport}')

    @staticmethod
    def run_live(job, store):
        from bridge.control import Control
        from bridge.models import Stopped
        identity = job['job_id']
        session = job['resume_session']
        control = Control(job['profile']['home'], {})
        try:
            reply = control.ask_bound(LIVE_TARGETS[job['agent']], session, job['prompt'],
                                      timeout=job.get('timeout'), cancelled=lambda: store.tick(identity))
        except Stopped:
            return 'cancelled', '', '已停止本地等待，已投递的桌面任务可能继续执行'
        except (OSError, ValueError, RuntimeError) as error:
            raise AgentError(str(error)) from None
        store.session(identity, session)
        return 'completed', reply, '桌面原会话已显式回复'


class Protocol:
    def __init__(self, process, *, jsonrpc=True):
        self.process = process
        self.jsonrpc = jsonrpc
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
            self.events.put(ProtocolClosed('Agent 已断开连接'))

    def send(self, **message):
        if self.jsonrpc:
            message = {'jsonrpc': '2.0', **message}
        try:
            self.process.stdin.write(json.dumps(message) + '\n')
            self.process.stdin.flush()
        except OSError:
            raise ProtocolClosed('Agent 已断开连接') from None

    def request(self, method, params):
        self.sequence += 1
        self.send(id=self.sequence, method=method, params=params)
        return self.sequence

    def next(self, timeout):
        try:
            event = self.events.get(timeout=timeout)
        except queue.Empty:
            return None
        if isinstance(event, ProtocolClosed):
            raise event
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
        self.progress = None
        self.prompt_started = False
        self.last_update = 0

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
        self.started = time.monotonic()
        process = Runner.launch(profile, profile.get('args', []), self.job['cwd'])
        self.protocol = Protocol(process)
        try:
            yield
        finally:
            self.protocol.close()

    def open_session(self, timeout):
        init = self.call('initialize', {'protocolVersion': 1, 'clientCapabilities': {},
                                       'clientInfo': {'name': 'mindskiff', 'version': MINDSKIFF_VERSION}}, timeout)
        if init['protocolVersion'] != 1:
            raise AgentError('Agent 未接受 ACP v1')
        ready = time.monotonic()
        if self.store is not None:
            self.job['metrics'] = {'startup_ms': round((ready - self.started) * 1000), 'reused': False}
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
            if session_data and session_data.get('sessionId', previous) != previous:
                raise AgentError('ACP 返回的续接会话 ID 不符')
            if self.store is not None:
                self.job['metrics']['resume_ms'] = round((time.monotonic() - ready) * 1000)
            self.session = previous
        else:
            session_data = self.call('session/new', params, timeout)
            self.session = session_data['sessionId']
        return session_data

    @staticmethod
    def selector(data, category):
        return next((entry for entry in data.get('configOptions') or []
                     if entry.get('category', entry.get('id')) == category
                     and entry.get('type', 'select') == 'select'), None)

    @staticmethod
    def values(option):
        # ACP selectors can contain groups instead of a flat list of values.
        return {choice['value'] for item in option.get('options') or []
                for choice in item.get('options') or [item] if 'value' in choice}

    @classmethod
    def model_option(cls, data):
        option = cls.selector(data, 'model')
        if option:
            return option
        legacy = data.get('models') or {}
        if legacy.get('availableModels'):
            return {'category': 'model', 'type': 'select', 'currentValue': legacy.get('currentModelId'),
                    'options': [{'value': item['modelId'], 'name': item.get('name', item['modelId'])}
                                for item in legacy['availableModels']]}

    def set_option(self, option, value, timeout):
        return self.call('session/set_config_option', {
            'sessionId': self.session, 'configId': option['id'], 'value': value}, timeout) or {}

    def set_model(self, session_data, model, timeout):
        option = self.selector(session_data, 'model')
        if option:
            result = self.set_option(option, model, timeout)
            current = next((o.get('currentValue') for o in result.get('configOptions') or []
                            if o.get('id') == option['id']), None)
            if current and current != model:
                raise AgentError('ACP 返回的实际模型与指定模型不符')
            return result
        return self.call('session/set_model', {'sessionId': self.session, 'modelId': model}, timeout) or {}

    @staticmethod
    def resolve_agy_model(requested, effort, available):
        # Exact native IDs win even when they happen to end in a level name.
        if requested and requested not in available:
            native, _, suffix = requested.rpartition('-')
            if native in available and suffix in {'low', 'medium', 'high', 'xhigh', 'max'}:
                if effort is not None and suffix != effort:
                    raise AgentError(f'模型别名的档位 {suffix} 与 effort {effort} 冲突')
                return native, suffix
        return requested, effort

    def configure(self, data, *, catalog=False):
        data = data or {}
        requested, effort = self.job.get('model'), self.job.get('effort')
        agy = self.job.get('agent') == 'agy'
        if not (agy or catalog or effort is not None or (requested and self.selector(data, 'model'))):
            # Legacy session/set_model may succeed without returning a selector.
            if requested:
                data = self.set_model(data, requested, 30)
            return self.model_option(data), self.selector(data, 'thought_level')

        model = self.model_option(data)
        if not model:
            raise AgentError('ACP 会话未提供模型目录，无法核对模型')
        available = self.values(model)
        target = requested if requested is not None else model.get('currentValue')
        if agy and requested:
            target, effort = self.resolve_agy_model(target, effort, available)
        if not target or (target not in available and (agy or catalog or effort is not None)):
            raise AgentError(f'当前 ACP 会话没有可用的模型 {target}，请用 models 查询')
        if model.get('currentValue') != target:
            data = self.set_model(data, target, 30)

        # Changing model can replace the thought_level selector and its choices.
        thinking = self.selector(data, 'thought_level')
        if effort is not None:
            if not thinking or effort not in self.values(thinking):
                raise AgentError(f'模型 {target} 不支持 effort {effort}，请用 models 查询该模型的档位')
            if thinking.get('currentValue') != effort:
                data = self.set_option(thinking, effort, 30)
                thinking = self.selector(data, 'thought_level')

        model = self.model_option(data)
        if not model or model.get('currentValue') != target:
            raise AgentError(f'ACP 未确认实际模型 {target}')
        if effort is not None and (not thinking or thinking.get('currentValue') != effort):
            raise AgentError(f'ACP 未确认实际推理档位 {effort}')
        return model, thinking

    def models(self):
        with self.connected():
            model, thinking = self.configure(self.open_session(30), catalog=True)
            return {'agent': self.job['agent'], 'cwd': self.job['cwd'], 'source': 'acp',
                    'model': model, 'thought_level': thinking,
                    'model_id': model['currentValue'], 'effort': thinking.get('currentValue') if thinking else None}

    def run(self):
        with self.connected():
            return self.turn()

    def turn(self, previous_model=None):
        if previous_model is None:
            data = self.open_session(60)
        else:
            # Obtain fresh selectors even if the requested model has not changed.
            self.job['metrics'] = {'startup_ms': 0, 'resume_ms': 0, 'reused': True}
            data = self.set_option(previous_model, previous_model['currentValue'], 30)
        self.store.session(self.identity, self.session)
        model, thinking = self.configure(data)
        self.selected = model
        if model and hasattr(self.store, 'selection'):
            self.store.selection(self.identity, model.get('currentValue'),
                                 thinking.get('currentValue') if thinking else None)
        if self.store.tick(self.identity):
            return self.abort_start()
        self.progress = {}
        self.prompt_started = True
        result = self.call('session/prompt', {'sessionId': self.session, 'prompt': [
            {'type': 'text', 'text': Runner.prompt(self.job)},
        ]})
        if isinstance(result.get('usage'), dict):
            self.usage(result['usage'])
        if self.progress and hasattr(self.store, 'progress'):
            self.store.progress(self.identity, self.progress)
        reason = result['stopReason']
        status = {'cancelled': 'cancelled', 'end_turn': 'completed'}.get(reason, 'failed')
        return status, ''.join(self.fragments), reason

    def usage(self, update):
        fields = ('used', 'size', 'inputTokens', 'outputTokens', 'totalTokens', 'cachedReadTokens',
                  'cachedWriteTokens', 'cachedInputTokens', 'thoughtTokens')
        usage = {k: update[k] for k in fields if type(update.get(k)) is int}
        if usage:
            self.progress.setdefault('usage', {}).update(usage)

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
        if method == 'session/update' and params.get('sessionId') == self.session and self.progress is not None:
            update = params['update']
            content = update.get('content', {})
            kind = update['sessionUpdate']
            if kind == 'agent_message_chunk' and content.get('type') == 'text':
                self.fragments.append(content['text'])
                self.progress['text'] = (self.progress.get('text', '') + content['text'])[-16000:]
            elif kind in ('tool_call', 'tool_call_update'):
                item = self.progress.get('item', {})
                if item.get('toolCallId') != update.get('toolCallId'):
                    item = {}
                item.update({k: update[k] for k in ('toolCallId', 'kind', 'status') if k in update})
                self.progress['item'] = item
            elif kind == 'plan':
                self.progress['plan'] = [{k: row[k] for k in ('content', 'priority', 'status') if k in row}
                                         for row in update['entries']]
            elif kind == 'usage_update':
                self.usage(update)
            if self.progress and hasattr(self.store, 'progress') and time.monotonic() - self.last_update >= .2:
                self.store.progress(self.identity, self.progress)
                self.last_update = time.monotonic()
        if 'id' not in event:
            return
        if method != 'session/request_permission' or params.get('sessionId') != self.session:
            self.protocol.send(id=event['id'], error={'code': -32601, 'message': 'Unsupported client request'})
            return
        if self.store is None or self.job.get('mode') == 'discuss':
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


def failure(output, errors):
    # Provider and CLI errors can contain prompts and auth metadata. Retain only a category.
    text = (output + '\n' + (errors or '')).lower()
    for category, words in (
        ('context_limit', ('context_length_exceeded', 'context window exceeded', 'too many input tokens')),
        ('quota', ('rate_limit', 'usage limit', 'quota', 'credit balance', '429 too many')),
        ('authentication', ('unauthorized', 'not logged in', 'please log in', 'authentication_error', '401 ')),
        ('provider_locked', ('model provider from',)),
        ('model', ('unsupported model', 'model not found', 'model_not_found', 'unknown model', '400 {"type"')),
        ('connection', ('failed to connect', 'error sending request', 'connection refused')),
        ('permissions', ('permission denied', 'access is denied', 'os error 5')),
        ('session', ('session not found', 'no conversation found', 'no rollout found')),
        ('arguments', ('unexpected argument', 'invalid value', 'unrecognized subcommand')),
        ('configuration', ('error loading config', 'error parsing', 'invalid configuration')),
    ):
        if any(word in text for word in words):
            return category
    return 'unknown'

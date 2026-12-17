"""Project-independent text conversations and explicitly shared references."""

import json
from pathlib import Path
import tempfile
from uuid import UUID, uuid4

from agent_runner import AgentError, Runner
from discussion_evidence import snapshot


SUPPORTED = {'agy': 'acp', 'codex': 'codex', 'codex-desktop': 'codex'}
AGY_DENY = [f'{action}(*)' for action in (
    'read_file', 'write_file', 'command', 'mcp', 'read_url', 'execute_url', 'download_url')]


def validate_agent(name, profile):
    if name not in SUPPORTED or profile.get('transport') != SUPPORTED[name]:
        raise AgentError('discuss 当前支持 agy、codex 和 codex-desktop 的原生执行端')


def workspace(key):
    # The workspace never contains shared files. Recreate it after OS temp cleanup.
    root = Path(tempfile.gettempdir()).resolve()
    cwd = root / ('mindskiff-text-' + str(UUID(key)))
    cwd.mkdir(mode=0o700, exist_ok=True)
    if cwd.resolve() != cwd or any(cwd.iterdir()):
        raise AgentError('讨论工作目录必须是独立空目录')
    return cwd


def agy_profile(profile, home):
    """Use a separate native store so the deny list never changes a user's normal CLI settings."""
    flags = profile.get('args', ())
    forbidden = {'--agent', '--add-dir', '--ide-mcp-port', '--settings', '--cli-dir-name',
                 '--dangerously-skip-permissions', '--include-default-customizations'}
    if (Runner.agy_directories(flags) or any(
            arg.partition('=')[0].replace('_', '-') in forbidden or arg.startswith('--sandbox=')
            for arg in flags)):
        raise AgentError('讨论模式不能加载额外的 agy 工作区、插件或权限配置')
    home.mkdir(parents=True, mode=0o700, exist_ok=True)
    settings = home / 'settings.json'
    policy = {'permissions': {'deny': AGY_DENY}, 'allowNonWorkspaceAccess': False,
              'enableTerminalSandbox': True, 'toolPermission': 'request-review'}
    if settings.is_symlink() or home.resolve() != home:
        raise AgentError('讨论配置目录不允许使用链接')
    # Runtime may add non-policy preferences (e.g. selected model) between turns.
    if not settings.exists():
        settings.write_text(json.dumps(policy), encoding='utf-8')
    else:
        current = json.loads(settings.read_text(encoding='utf-8'))
        if any(current.get(k) != v for k, v in policy.items()):
            raise AgentError('讨论权限配置已变化，无法安全续接')
    args = [*flags, '--include-default-customizations=false', '--disable-telemetry']
    if '--sandbox' not in flags:
        args.append('--sandbox')
    return {**profile, 'home': str(home), 'args': args, 'mcp_servers': []}


def catalog(args, settings):
    with tempfile.TemporaryDirectory(prefix='mindskiff-models-') as tmp:
        cwd = Path(tmp) / 'workspace'
        cwd.mkdir()
        if args['agent'] == 'agy' and settings.get('transport') == 'acp':
            settings = agy_profile(settings, Path(tmp).resolve() / 'catalog')
        result = Runner.models({**args, 'cwd': str(cwd)}, settings)
        return {**result, 'scope': 'isolated', 'cwd': None}


def dispatch(server, args, previous_id):
    name = args['agent']
    settings = server.profiles[name]
    validate_agent(name, settings)
    if not args.get('caller', '').strip():
        raise AgentError('discuss 必须指定稳定的 caller，续接时使用同一标识')
    if any(key in args for key in ('handoff', 'codex_app_turn', 'timeout', 'parent_job_id')) or args.get('wake_caller'):
        raise AgentError('纯文本讨论不能绑定项目任务、交接文件或桌面投递')
    if args.get('mode') not in (None, 'resume', 'discuss'):
        raise AgentError('讨论任务只能在 discuss 模式内续接')
    if not args['prompt'].strip():
        raise AgentError('请提供讨论内容')
    model, effort = args.get('model'), args.get('effort')
    resume = None
    key = str(uuid4())
    ttl = 90 if name == 'agy' else 0
    if previous_id:
        old = server.store.snapshot(previous_id)
        prior = server.store.spec(previous_id)
        if (old['status'] not in server.store.TERMINAL or not old['session_id'] or
                prior.get('mode') != 'discuss' or prior['agent'] != name or prior.get('caller') != args['caller']):
            raise AgentError('只能续接同一调用方、同一执行端且已结束的讨论任务')
        key, resume = prior['discussion_id'], old['session_id']
        if model is None:
            model = prior.get('model')
            if old['status'] == 'completed' and not (model or '').startswith(Runner.GO_PREFIX):
                model = old['model_id'] or model
            if effort is None:
                effort = prior.get('effort') or old['effort']
        ttl = prior.get('keep_alive_seconds', ttl)
    elif args.get('resume_session') or args.get('mode') == 'resume':
        raise AgentError('找不到同一调用方的原始讨论任务，请提供 resume_job_id')
    ttl = args.get('keep_alive_seconds', ttl)
    if not 0 <= ttl <= 300 or (ttl and name != 'agy'):
        raise AgentError('keep_alive_seconds 仅供 agy 使用，范围为 0 到 300 秒')
    Runner.validate_selection(settings['transport'], model, effort)
    prompt = args['prompt']
    evidence = []
    if 'evidence' in args:
        text, evidence = snapshot(args['evidence'], server.roots, server.evidence_files)
        prompt += '\n\n' + text
    cwd = workspace(key)
    if name == 'agy':
        profile = Runner.profile(name, agy_profile(settings, server.store.path.parent / 'discussions' / key))
    else:
        profile = Runner.profile(name, settings)
    spec = {'agent': name, 'mode': 'discuss', 'caller': args['caller'], 'cwd': str(cwd),
            'discussion_id': key, 'profile': profile, 'resume_session': resume,
            'resume_job_id': previous_id, 'model': model, 'effort': effort,
            'prompt': prompt, 'evidence': evidence, 'keep_alive_seconds': ttl}
    return server.enqueue(server.store, spec)

"""Model discovery and turn evidence for native, non-ACP CLIs."""

import json
import subprocess

from agent_runner import AgentError, Runner


def _codex(job):
    from mindskiff import Codex, RpcError
    try:
        with Codex(None, 30, profile=job['profile'], cwd=job['cwd']) as rpc:
            rows, _ = rpc.pages('model/list', {}, lambda row: row['id'])
            config = rpc.call('config/read', {'cwd': job['cwd']})['config']
    except (RpcError, ValueError, KeyError, OSError):
        raise AgentError('无法读取 Codex app-server 模型目录或项目配置') from None
    return codex_options(rows, config)


def codex_options(rows, config):
    options = []
    default = config.get('model')
    for row in rows:
        value = row.get('model') or row['id']
        if not default and row.get('isDefault'):
            default = value
        levels = [item['reasoningEffort'] for item in row.get('supportedReasoningEfforts') or []]
        options.append({'value': value, 'name': row.get('displayName') or value,
                        'id': row['id'], 'efforts': levels, 'defaultEffort': row.get('defaultReasoningEffort')})
    return options, default, config.get('model_reasoning_effort')


def _claude(job):
    profile = job['profile']
    flags = ['--model', 'claude-opus-5-5', '--effort', 'medium', '--print', '--input-format', 'stream-json',
             '--output-format', 'stream-json', '--verbose', '--no-session-persistence', '--strict-mcp-config',
             '--tools', '']
    request = {'type': 'control_request', 'request_id': '1', 'request': {'subtype': 'initialize'}}
    process = Runner.launch(profile, [*profile.get('args', ()), *flags], job['cwd'])
    try:
        output, _ = process.communicate(json.dumps(request) + '\n', timeout=30)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        raise AgentError('等待 Claude Code 模型目录超时') from None
    for line in output.splitlines():
        event = json.loads(line)
        if event.get('type') != 'control_response':
            continue
        reply = event['response']
        if reply.get('request_id') != '1' or reply.get('subtype') != 'success':
            continue
        return claude_options(reply['response'])
    raise AgentError('Claude Code 未返回初始化模型目录')


def claude_options(init):
    options = []
    for row in init.get('models') or []:
        options.append({'value': row['value'], 'name': row.get('displayName') or row['value'],
                        'resolvedModel': row.get('resolvedModel'),
                        'efforts': row.get('supportedEffortLevels') or []})
    return options, 'claude-opus-5-5', 'medium'


def models(job):
    transport = job['profile']['transport']
    try:
        options, default, configured = (_codex if transport == 'codex' else _claude)(job)
    except (KeyError, TypeError, ValueError, AttributeError):
        raise AgentError('无法解析原生模型目录') from None
    return catalog(job, options, default, configured)


def catalog(job, options, default, configured):
    transport = job['profile']['transport']
    if not options:
        raise AgentError('执行端未返回可用模型')
    requested, effort = job.get('model'), job.get('effort')
    target = requested or default
    selected = next((item for item in options if item['value'] == target), None)
    if not selected and target:
        selected = next((item for item in options if item.get('id') == target), None)
    if requested and not selected:
        raise AgentError(f'当前原生目录没有模型 {requested}，请用 models 查询')
    levels = selected['efforts'] if selected else []
    if effort and effort not in levels:
        raise AgentError(f'当前原生目录无法确认模型 {target} 支持 effort {effort}')
    thinking = None
    if levels:
        level = effort or configured or selected.get('defaultEffort')
        thinking = {'category': 'thought_level', 'type': 'select',
                    'currentValue': level if level in levels else None,
                    'options': [{'value': value, 'name': value} for value in levels]}
    return {'agent': job['agent'], 'cwd': job['cwd'], 'source': Runner.capabilities(transport)['model_catalog'],
            'model': {'category': 'model', 'type': 'select', 'options': options,
                      'currentValue': selected['value'] if selected else target},
            'thought_level': thinking, 'model_id': None, 'effort': None}

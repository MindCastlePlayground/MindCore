"""独立描述 MindCore 已登记的 Agent 间能力路由。"""

import unicodedata

from bridge import LIVE_TARGETS
from agent_runner import Runner
from session_flow import SessionFlow
from local_agents import inventory


CLIENTS = (
    'claude-code', 'claude-desktop', 'codex', 'codex-desktop', 'opencode',
    'opencode-desktop', 'kimi-code', 'kimi-desktop', 'dsh', 'dsh-desktop',
    'agy', 'grok', 'gemini-cli', 'aider',
)


FILE_ONLY = {'trae-ide': 'vscode-chat-export.chat.json',
             'gemini-app': 'takeout-myactivity.json-and-chat-id'}
READ_ONLY = {'grok-ide': 'cursor-composer-id-in-state.vscdb',
             'grok-app': 'grok-app-sidebar-id', 'grok-agents': 'agent-host-session-id',
             **dict.fromkeys(FILE_ONLY)}
OFFLINE_TARGETS = ('void', 'zcode', 'workbuddy')
PROFILE_TARGETS = ('agy-desktop', *OFFLINE_TARGETS)
ID_CONDITIONS = {**READ_ONLY, 'void': 'void-thread-id-in-state.vscdb', 'workbuddy': 'project-jsonl-uuid',
                 'zcode': 'zcode-session-id-in-db.sqlite', 'aider': 'aider-file-path-handle'}
DESKTOP_RUNTIME = {'codex-desktop': 'codex', 'claude-desktop': 'claude-code',
                   'dsh-desktop': 'dsh', 'kimi-desktop': 'kimi-code',
                   'opencode-desktop': 'opencode'}


def matrix(source=None, target=None, *, local=False):
    """Return directed source-to-target capabilities for registered clients."""
    clients = inventory() if local else dict.fromkeys((*CLIENTS, *PROFILE_TARGETS, *READ_ONLY))
    runtimes = {name for name in clients if name in Runner.DEFAULTS
                and DESKTOP_RUNTIME.get(name, name) in clients}
    def compact_options(name):
        return ['native', 'opencode-go'] if name in runtimes and name not in ('aider', 'grok-app') else ['opencode-go']
    for label, value in (('source', source), ('target', target)):
        if value is not None and value not in clients:
            raise ValueError(f'未知{label} Agent：{value}')

    rows = []
    for src in clients:
        if source is not None and src != source:
            continue
        for dst in clients:
            if target is not None and dst != target:
                continue
            source_storage, target_storage = SessionFlow.FORMATS.get(src), SessionFlow.FORMATS.get(dst)
            if not source_storage or not target_storage or dst in READ_ONLY:
                relation = 'unverified'
            elif src == dst:
                relation = 'clone'
            elif src == 'agy-desktop' and dst == 'agy' or src == 'agy' and dst == 'agy-desktop':
                relation = 'separate-homes'
            elif source_storage == target_storage:
                relation = 'shared-storage'
            else:
                relation = 'cross-storage'
            paired_desktops = src in LIVE_TARGETS and dst in LIVE_TARGETS and src != dst
            runnable = dst in runtimes
            returning = relation != 'unverified' and src not in READ_ONLY
            aider_target = dst == 'aider'
            if aider_target:
                transport = 'aider'
            else:
                transport = Runner.DEFAULTS.get(dst, {}).get('transport', '—')
            rows.append({
                'source': src,
                'target': dst,
                'relation': relation,
                'source_storage': source_storage,
                'target_storage': target_storage,
                'return_mode': ('opencode:queue' if source_storage == 'opencode' else 'append') if returning else None,
                'new_branch': ('native' if source_storage in ('codex', 'claude') else 'projection') if returning else None,
                'new': runnable, 'resume': runnable,
                'live': dst in LIVE_TARGETS,
                'live_condition': 'requires-bound-session' if dst in LIVE_TARGETS else None,
                'dialogue': paired_desktops,
                'transport': transport,
                'inbox': runnable or dst in LIVE_TARGETS,
                'source_by_id': bool(source_storage) and src not in FILE_ONLY,
                'source_by_file': bool(source_storage),
                'source_file_condition': FILE_ONLY.get(src),
                'source_id_condition': ID_CONDITIONS.get(src),
                'return_condition': 'explicit-offline-source-home' if src in OFFLINE_TARGETS and returning else None,
                'target_condition': 'explicit-offline-target-home' if dst in OFFLINE_TARGETS else None,
                'source_read_only': src in READ_ONLY,
                'compact_before': compact_options(src) if relation != 'unverified' else [],
                'compact_after': compact_options(dst) if relation != 'unverified' else [],
                'documented_history_api': ('oauth:localassistant/message:message_id'
                                           if src == 'workbuddy' else None),
                'documented_send_api': ('oauth:localassistant/message:unaddressed'
                                        if dst == 'workbuddy' else None),
                'native_resume_by_id': bool(runnable and not aider_target),
                'resume_model_condition': ('opencode-go-only' if aider_target else
                                           'explicit-enabled-model-id' if dst == 'workbuddy' else
                                           'explicit-matching-provider-model' if dst == 'zcode' else None),
                'source_installation': clients[src], 'target_installation': clients[dst],
                'desktop_visible': 'unverified',
                'desktop_registration': ('workbuddy-index:same-project-owned-session'
                                         if dst == 'workbuddy' else None),
                'caller_integration': 'requires-plugin-or-mcp',
                'resume_condition': ('history-file-only' if dst == 'aider' else
                    'isolated-workbuddy-bundled-runtime-no-tools' if dst == 'workbuddy' else
                    'isolated-zcode-profile-plan-mode' if dst == 'zcode' else
                    'running-app-trusted-project-sidebar-id' if dst == 'grok-app' else
                    Runner.DEFAULTS.get(dst, {}).get('resume_method', 'session/load')
                    if runnable and Runner.DEFAULTS[dst]['transport'] == 'acp' else None),
            })
    return rows


def render(rows):
    """Render a compact static capability table with aligned Chinese columns."""
    rows = list(rows)
    lines = ['Agent 能力矩阵（静态代码能力。后台调用按目标运行时列出，桌面可见性与发起方授权另验）']
    headers = ('来源', '目标', '迁移', '回迁', '新建', '续接', '原位', '双端协作', '后台协议')
    relation_labels = {'clone': '克隆', 'shared-storage': '同格式', 'cross-storage': '跨存储',
                       'unverified': '待核', 'separate-homes': '分库存储'}
    data = [headers]
    for row in rows:
        relation = relation_labels[row['relation']]
        if row.get('source_file_condition') and row['relation'] != 'unverified':
            relation = '导出文件及聊天 ID' if row['source'] == 'gemini-app' else '仅导出文件'
        data.append((row['source'], row['target'], relation,
                     {'opencode:queue': '排队', 'append': '追加', None: '—'}[row['return_mode']],
                     '是' if row['new'] else '否',
                     '是' if row['native_resume_by_id'] else '按文件' if row['resume'] else '否',
                     '需绑定' if row['live'] else '否', '是' if row['dialogue'] else '否',
                     (row['transport'] + '（仅 OpenCode Go）'
                      if row.get('resume_model_condition') == 'opencode-go-only' else
                      'workbuddy（独立配置，无工具）' if row['target'] == 'workbuddy' else
                      'zcode（独立配置，指定模型）' if row['target'] == 'zcode' else row['transport'])))

    def width(value):
        return sum(2 if unicodedata.east_asian_width(char) in 'FWA' else 1 for char in str(value))

    def pad(value, size):
        value = str(value)
        return value + ' ' * (size - width(value))

    column_widths = [max(width(r[i]) for r in data) for i in range(len(headers))]
    lines.append(' | '.join(pad(v, column_widths[i]) for i, v in enumerate(data[0])))
    lines.append('-+-'.join('-' * size for size in column_widths))
    lines.extend(' | '.join(pad(v, column_widths[i]) for i, v in enumerate(row)) for row in data[1:])
    return '\n'.join(lines)

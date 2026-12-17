"""独立描述 MindCore 已登记的 Agent 间能力路由。"""

from contextlib import closing
from datetime import date
from pathlib import Path
import sqlite3
import unicodedata

from bridge import LIVE_TARGETS
from context_handoff import TARGETS as CONTEXT_TARGETS, overhead
from agent_runner import Runner
from discussion import SUPPORTED as DISCUSSION_AGENTS
from session_flow import SessionFlow
from local_agents import inventory


CLIENTS = (
    'claude-code', 'claude-desktop', 'codex', 'codex-desktop', 'opencode',
    'opencode-desktop', 'kimi-code', 'kimi-desktop', 'dsh', 'dsh-desktop',
    'agy', 'grok', 'gemini-cli', 'aider',
)

# Evidence belongs to a tested direction and version, not to every client that
# shares the same storage. It does not attest to a currently open window.
DESKTOP_REPLAYS = {
    ('dsh', 'void'): '1.99.30044',
    ('dsh', 'kimi-desktop'): '1.4.3',
    ('kimi-code', 'dsh-desktop'): '0.2.3-alpha.2',
    ('dsh', 'opencode-desktop'): '2.4.2',
    ('dsh', 'grok-app'): '0.2.50',
    ('dsh', 'zcode'): '4.2.0',
}

# Target-side evidence from MindCore dispatch. These checks open the desktop
# after both jobs have finished, independently of the caller's own integration.
DISPATCH_DESKTOP_REPLAYS = {
    'kimi-desktop': '1.4.3',
    'dsh-desktop': '0.2.3-alpha.2',
    'opencode-desktop': '2.4.2',
    'zcode': '4.2.0',
    'grok-app': '0.2.50',
}


FILE_ONLY = {'trae-ide': 'vscode-chat-export.chat.json',
             'gemini-app': 'takeout-myactivity.json-and-chat-id'}
READ_ONLY = dict.fromkeys((*FILE_ONLY, 'grok-bot'))
MANUAL_TARGETS = ('trae-ide',)
TEXT_PAIR_TARGETS = ('grok-ide', 'grok-agents')
OFFLINE_TARGETS = ('void', 'zcode', 'workbuddy', 'grok-app', *TEXT_PAIR_TARGETS)
PROFILE_TARGETS = ('agy-desktop', *OFFLINE_TARGETS)
ID_CONDITIONS = {**READ_ONLY, 'grok-app': 'grok-app-sidebar-id',
                 'grok-bot': 'explicit-cache-directory+unique-sidebar-id+cached-text-only',
                 'grok-agents': 'agent-host-session-id',
                 'grok-ide': 'cursor-composer-id-in-state.vscdb',
                 'void': 'void-thread-id-in-state.vscdb', 'workbuddy': 'project-jsonl-uuid',
                 'zcode': 'zcode-session-id-in-db.sqlite', 'aider': 'aider-file-path-handle'}
DESKTOP_RUNTIME = {'codex-desktop': 'codex', 'claude-desktop': 'claude-code',
                   'dsh-desktop': 'dsh', 'kimi-desktop': 'kimi-code',
                   'opencode-desktop': 'opencode'}


# Synthetic histories, real background jobs. Never infer GUI visibility from a reply.
GO_KIMI = 'opencode-go/kimi-k3'
RECEIPT_DB = Path(__file__).resolve().parent / '.mindcore' / 'receipt-matrix.sqlite'
EXACT_REPLAYS = {
    ('grok-ide', 'kimi-code'): ('none', None, GO_KIMI),
    ('grok-agents', 'agy'): ('none', None, 'native'),
    ('grok-agents', 'kimi-desktop'): ('before', GO_KIMI, GO_KIMI),
    ('grok-ide', 'codex-desktop'): ('none', None, 'opencode-go/gpt-6-luna'),
    ('claude-code', 'opencode-desktop'): ('after', GO_KIMI, GO_KIMI),
    ('grok-agents', 'claude-code'): ('none', None, GO_KIMI),
    ('grok-ide', 'claude-desktop'): ('none', None, GO_KIMI),
    ('grok-ide', 'dsh'): ('none', None, GO_KIMI),
    ('grok-agents', 'dsh-desktop'): ('none', None, GO_KIMI),
    ('claude-code', 'workbuddy'): ('none', None, GO_KIMI),
    ('grok-ide', 'zcode'): ('none', None, GO_KIMI),
    ('dsh', 'grok-app'): ('none', None, GO_KIMI),
    ('grok-agents', 'grok'): ('none', None, GO_KIMI),
}
LOOPBACK_REPLAY_TARGETS = {'claude-code', 'claude-desktop', 'dsh', 'dsh-desktop',
                           'workbuddy', 'zcode', 'grok-app', 'grok'}
# The verification code was introduced only after transfer to DSH.
RETURN_REPLAYS_VIA_DSH = {
    'claude-code', 'claude-desktop', 'dsh', 'dsh-desktop', 'workbuddy', 'zcode', 'grok-app', 'grok',
    'agy', 'agy-desktop', 'codex', 'codex-desktop', 'kimi-code', 'kimi-desktop',
    'opencode', 'opencode-desktop', 'aider',
}
RECEIPT_REPLAYS = {
    # (source, destination): (compression, summary model, continuation model)
    ('claude-code', 'agy'): ('after', 'native', 'native'),
    ('claude-code', 'agy-desktop'): ('after', 'opencode-go/kimi-k3', 'native'),
    ('claude-code', 'kimi-code'): ('before', 'opencode-go/kimi-k3', 'opencode-go/kimi-k3'),
    ('claude-code', 'codex'): ('none', None, 'opencode-go/gpt-6-luna'),
    ('claude-code', 'opencode'): ('none', None, 'opencode-go/kimi-k3'),
    ('agy', 'aider'): ('before', 'native', 'opencode-go/kimi-k3'),
    ('gemini-app', 'aider'): ('before', 'opencode-go/kimi-k3', 'opencode-go/kimi-k3'),
    ('trae-ide', 'aider'): ('none', None, 'opencode-go/kimi-k3'),
    ('grok-ide', 'agy'): ('after', 'native', 'native'),
    ('grok-agents', 'agy-desktop'): ('before', 'opencode-go/kimi-k3', 'native'),
    **EXACT_REPLAYS,
}


PROFILE_MODELS = {'codex': 'gpt-6-luna', 'codex-desktop': 'gpt-6-luna',
                  'claude-code': 'claude-opus-5-5', 'claude-desktop': 'claude-opus-5-5'}


def continuation_model(target, *, native_profile=False):
    if target in ('agy', 'agy-desktop'):
        return 'native'
    if native_profile and target in PROFILE_MODELS:
        return PROFILE_MODELS[target]
    return 'opencode-go/gpt-6-luna' if target in ('codex', 'codex-desktop') else GO_KIMI


def local_receipts():
    """Read only completed two-turn checks. Never create a database during discovery."""
    if not RECEIPT_DB.is_file():
        return {}
    with closing(sqlite3.connect(RECEIPT_DB.as_uri() + '?mode=ro', uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='checks'").fetchone():
            return {}
        rows = db.execute("""SELECT src,dst,started,model FROM checks
                             WHERE status='passed' AND turns=2 AND error='' AND started>0""")
        return {(src, dst): (date.fromtimestamp(start).isoformat(), model) for src, dst, start, model in rows
                if model in (continuation_model(dst), continuation_model(dst, native_profile=True))}


def receipt_replay(source, target, checked=None):
    tested = RECEIPT_REPLAYS.get((source, target))
    if not tested and not checked:
        return None
    phase, summary, continuation = tested or ('none', None, checked[1])
    native_profile = target in PROFILE_MODELS and continuation == PROFILE_MODELS[target]
    back = ('read-only' if source in READ_ONLY else 'queued' if source in ('opencode', 'opencode-desktop')
            else 'appended')
    return {
        'date': '2026-12-13' if tested else checked[0],
        'scope': 'native-profile-background' if native_profile else 'isolated-background',
        'evidence': 'recorded' if tested else 'local-checkpoint',
        'executor': 'agy' if target == 'agy-desktop' else target,
        'compact': phase, 'summary_model': summary, 'continuation_model': continuation,
        'turns': 2, 'same_session': True, 'inbox_ack': True,
        'exact_prompt_verified': not tested or (source, target) in EXACT_REPLAYS,
        'inference_via': 'native' if native_profile or continuation == 'native' else
                         ('test-loopback' if target in LOOPBACK_REPLAY_TARGETS else 'opencode-go'),
        'return_original': source not in READ_ONLY,
        'return_delivery': back,
        'return_batches': 0 if source in READ_ONLY else 1 if target == 'grok-app' else 2,
        'return_branch': 'projection' if tested and source in TEXT_PAIR_TARGETS else None,
    }


def receipt_runners(target):
    """Explicit executors for a migrated store, independent of live delivery."""
    if target == 'agy-desktop':
        return ('agy',)
    if not isinstance(target, str) or target not in Runner.DEFAULTS:
        return ()
    return (target, DESKTOP_RUNTIME[target]) if target in DESKTOP_RUNTIME else (target,)


def return_replay(source, target):
    if target != 'dsh' or source not in RETURN_REPLAYS_VIA_DSH:
        return None
    model = continuation_model(source)
    return {
        'date': '2026-12-13', 'scope': 'isolated-background', 'via': target,
        'executor': 'agy' if source == 'agy-desktop' else source,
        'destinations': ['original', 'new'], 'turns_per_destination': 1,
        'continuation_model': model, 'delta_recalled': True,
        'inference_via': 'test-loopback' if source in LOOPBACK_REPLAY_TARGETS else
                         ('native' if model == 'native' else 'opencode-go'),
    }


def matrix(source=None, target=None, *, local=False):
    """Return directed source-to-target capabilities for registered clients."""
    clients = inventory() if local else dict.fromkeys((*CLIENTS, *PROFILE_TARGETS, *READ_ONLY, *CONTEXT_TARGETS))
    checks = local_receipts() if local else {}
    runtimes = {name for name in clients if name in Runner.DEFAULTS
                and DESKTOP_RUNTIME.get(name, name) in clients}

    def compact_options(name):
        if name == 'agy-desktop' and 'agy' in runtimes:
            return ['agy-acp', 'opencode-go']
        return ['native', 'opencode-go'] if name in runtimes and name not in ('aider', 'grok-app') else ['opencode-go']

    def compact_conditions(name, options, side):
        conditions = {}
        home_arg = '--source-home' if side == 'before' else '--target-home'
        for option in options:
            required = []
            if option == 'opencode-go':
                required = ['--compact-model <模型 ID>']
            elif option == 'native' and name == 'zcode':
                required = [f'{home_arg} <独立配置目录>', '--compact-model provider/model']
            elif option == 'native' and name == 'workbuddy':
                required = [f'{home_arg} <独立配置目录>', '--compact-model <模型 ID>']
            conditions[option] = required
        return conditions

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
            blockers = []
            if not source_storage:
                blockers.append('source-read-unverified')
            if not target_storage:
                blockers.append('target-write-unverified')
            elif dst in READ_ONLY and dst not in MANUAL_TARGETS:
                blockers.append('target-read-only')
            if blockers:
                relation = 'unverified'
            elif dst in MANUAL_TARGETS:
                relation = 'manual-file'
            elif src == dst:
                relation = 'clone'
            elif src == 'agy-desktop' and dst == 'agy' or src == 'agy' and dst == 'agy-desktop':
                relation = 'separate-homes'
            elif source_storage == target_storage:
                relation = 'shared-storage'
            else:
                relation = 'cross-storage'
            paired_desktops = src in LIVE_TARGETS and dst in LIVE_TARGETS and src != dst
            tested_version = DESKTOP_REPLAYS.get((src, dst))
            runnable = dst in runtimes
            returning = relation != 'unverified' and src not in READ_ONLY
            condition = ('explicit-offline-source-home+intact-state+complete-text-turns'
                         if src in TEXT_PAIR_TARGETS else
                         'explicit-offline-source-home' if src in OFFLINE_TARGETS else None)
            can_import = relation not in ('unverified', 'manual-file')
            aider_target = dst == 'aider'
            if aider_target:
                transport = 'aider'
            else:
                transport = Runner.DEFAULTS.get(dst, {}).get('transport', '—')
            compact_before = compact_options(src) if relation != 'unverified' else []
            compact_after = compact_options(dst) if relation != 'unverified' else []
            context = None
            if source_storage and dst in CONTEXT_TARGETS:
                # This fallback is explicit and never removes a native read/write blocker.
                recover = dst == 'gemini-app' and src not in READ_ONLY
                context = {
                    'delivery': 'manual-context', 'flag': '--manual-context', 'file': 'context.txt',
                    'overhead': overhead(dst),
                    'compact_before': compact_options(src), 'compact_after': ['opencode-go'],
                    'compact_before_conditions': compact_conditions(src, compact_options(src), 'before'),
                    'compact_after_conditions': compact_conditions(dst, ['opencode-go'], 'after'),
                    'return_input': 'takeout-myactivity.json-and-chat-id' if recover else None,
                    'return_condition': condition if recover else None,
                    'requires_linked_cli': recover and src == 'grok-app',
                    'return_mode': ('opencode:queue' if source_storage == 'opencode' else 'append') if recover else None,
                    'new_branch': ('native' if source_storage in ('codex', 'claude') else 'projection') if recover else None,
                    'codex_visible_copy': '--codex-visible-copy' if recover and source_storage == 'codex' else None,
                    'codex_visible_turns': '--codex-visible-turns' if recover and source_storage == 'codex' else None,
                }
            rows.append({
                'source': src,
                'target': dst,
                'relation': relation,
                'transfer_blockers': blockers,
                'manual_context': context,
                'migration_resume_via': [name for name in receipt_runners(dst)
                                         if name in runtimes] if can_import else [],
                'migration_resume_replay': receipt_replay(src, dst, checks.get((src, dst)) if can_import else None),
                'return_resume_via': [name for name in receipt_runners(src)
                                      if name in runtimes] if returning else [],
                'return_resume_replay': return_replay(src, dst),
                'source_storage': source_storage,
                'target_storage': target_storage,
                'return_mode': ('opencode:queue' if source_storage == 'opencode' else 'append') if returning else None,
                'new_branch': ('native' if source_storage in ('codex', 'claude') else 'projection') if returning else None,
                'codex_visible_copy': '--codex-visible-copy' if returning and source_storage == 'codex' else None,
                'codex_visible_turns': '--codex-visible-turns' if returning and source_storage == 'codex' else None,
                'host_turn_replay': {
                    'date': '2026-12-13', 'scope': 'codex-app-tools', 'restart': False,
                    'destination': 'original' if dst == 'agy' else 'new',
                    'displayed_turns': 2 if dst == 'agy' else 1,
                    'new_marker_recalled': True if dst == 'dsh' else None,
                } if src == 'codex-desktop' and dst in ('agy', 'dsh') else None,
                'host_copy_replay': {
                    'date': '2026-12-13', 'scope': 'codex-app-tools', 'restart': False,
                    'imported_turns': 2, 'return_model': 'gpt-6-luna', 'delta_in_turn_list': True,
                } if (src, dst) == ('codex-desktop', 'dsh') else None,
                'new': runnable, 'resume': runnable,
                'live': dst in LIVE_TARGETS,
                'live_condition': 'requires-bound-session' if dst in LIVE_TARGETS else None,
                'host_live': {
                    'transport': 'codex-app', 'sender': 'send_message_to_thread',
                    'requires': ['explicit-user-permission', 'local-idle-thread', 'same-project',
                                 'codex_app_turn', 'CODEX_THREAD_ID'],
                    'collector': 'mindcore', 'sends_automatically': False,
                } if src == dst == 'codex-desktop' else None,
                'dialogue': paired_desktops,
                'discuss': runnable and dst in DISCUSSION_AGENTS,
                'transport': transport,
                **Runner.capabilities(transport),
                'inbox': runnable or dst in LIVE_TARGETS,
                'source_by_id': bool(source_storage) and src not in FILE_ONLY,
                'source_by_file': bool(source_storage) and src != 'grok-bot',
                'source_file_condition': FILE_ONLY.get(src),
                'source_id_condition': ID_CONDITIONS.get(src),
                'requires_linked_cli': src == 'grok-app' and returning,
                'return_input': 'chat-export-with-request-ids' if relation == 'manual-file' and returning else None,
                'return_condition': condition if returning else None,
                'target_condition': ('manual-chat-file+enabled-vscode-chat+optional-leading-summary+complete-text-turns'
                                     if dst == 'trae-ide' else
                                     'explicit-offline-target-home+registered-project+optional-leading-summary+complete-text-turns'
                                     if dst == 'grok-ide' else
                                     'explicit-offline-target-home+optional-leading-summary+complete-text-turns'
                                     if dst == 'grok-agents' else
                                     'explicit-offline-target-home' if dst in OFFLINE_TARGETS else None),
                'source_read_only': src in READ_ONLY,
                'compact_before': compact_before,
                'compact_after': compact_after,
                'compact_before_conditions': compact_conditions(src, compact_before, 'before'),
                'compact_after_conditions': compact_conditions(dst, compact_after, 'after'),
                'documented_history_api': ('oauth:localassistant/message:message_id'
                                           if src == 'workbuddy' else None),
                'documented_send_api': ('oauth:localassistant/message:unaddressed'
                                        if dst == 'workbuddy' else None),
                'native_resume_by_id': bool(runnable and not aider_target),
                'resume_model_condition': ('opencode-go-only' if aider_target else
                                           'explicit-enabled-model-id' if dst == 'workbuddy' else
                                           'explicit-matching-provider-model' if dst == 'zcode' else None),
                'source_installation': clients[src], 'target_installation': clients[dst],
                'desktop_visible': 'tested-isolated' if tested_version else 'unverified',
                'dispatch_desktop_replay': {
                    'tested_version': DISPATCH_DESKTOP_REPLAYS[dst], 'date': '2026-12-13',
                    'scope': 'target-only', 'sender': 'mindcore-dispatch',
                    'modes': ['new', 'resume_job_id'], 'same_session': True,
                    'visible_after_open': True, 'inbox_ack': True,
                    'model': 'opencode-go/kimi-k3', 'channel': 'synthetic-local-gateway',
                } if dst in DISPATCH_DESKTOP_REPLAYS else None,
                'acp_store_replay': {
                    'runtime': 'agy acp', 'tested_version': '1.5.10', 'date': '2026-12-13',
                    'history': 'after-summary-and-tail' if src == 'dsh' else 'after-summary-only',
                    'same_session': True, 'return_original': True, 'scope': 'isolated-desktop-store',
                    'summary_model': 'opencode-go/kimi-k3', 'continuation': 'native',
                } if dst == 'agy-desktop' and src in ('dsh', 'claude-code') else None,
                'host_replay': {
                    'tested_version': '26.1209.2770.0', 'date': '2026-12-13',
                    'history': ['full', 'after-summary-only'], 'restart': False,
                    'return_original': True, 'return_branch': 'projection',
                    'model': 'gpt-6-luna', 'scope': 'codex-app-tools',
                } if (src, dst) == ('dsh', 'codex-desktop') else None,
                'host_return_replay': {
                    'tested_version': '26.1209.2770.0', 'date': '2026-12-13',
                    'history': 'before-summary-only', 'summary_model': 'gpt-6-luna',
                    'target_model': 'opencode-go/kimi-k3', 'return_model': 'gpt-6-luna',
                    'return_original': True, 'return_branch': 'native',
                    'scope': 'codex-app-model-context', 'delta_in_turn_list': False,
                } if (src, dst) == ('codex-desktop', 'aider') else None,
                'desktop_replay': {
                    'tested_version': tested_version, 'date': '2026-12-13',
                    'history': ['full', 'after-summary-only'], 'restart': True,
                    'return_original': True, 'model': 'opencode-go/kimi-k3',
                    'scope': 'synthetic-local-gateway',
                } if tested_version else None,
                'desktop_registration': ('independent-sidebar-linked-cli-untrusted-new-project'
                                         if dst == 'grok-app' else 'workbuddy-index:same-project-owned-session'
                                         if dst == 'workbuddy' else 'zcode:register-project-and-reopen'
                                         if dst == 'zcode' else None),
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
    lines = ['Agent 能力矩阵（静态代码能力。桌面复验按迁移方向记录。委派后可见仅验证目标端。版本均为历史实测）']
    if any(r.get('codex_visible_copy') or (r.get('manual_context') or {}).get('codex_visible_copy') for r in rows):
        lines.append('回到 Codex 原线程或原生分支时，新增问答默认进入模型上下文。关闭线程后，加 --codex-visible-turns 可在分页日志中显示完整问答。用 --destination new --codex-visible-copy 可另建公开历史副本，私有状态留在原件。')
    if any(r.get('host_copy_replay') for r in rows):
        lines.append('Codex Desktop → DSH → 独立副本已在宿主读到两轮问答并续聊，未重启。')
    if any('grok-ide' in (r['source'], r['target']) and r['relation'] != 'unverified' for r in rows):
        lines.append('Grok Build IDE 需在独立配置中登记同一项目后退出。可写入一条开头摘要和完整问答。接收后压缩须指定 Go。回原 ID 需原生状态完整。')
    if any('grok-agents' in (r['source'], r['target']) and r['relation'] != 'unverified' for r in rows):
        lines.append('Agents Window 独立配置须先关闭。可写入一条开头摘要和完整问答。接收后压缩须指定 Go。回原 ID 需完整的 Agent Host v2 状态。')
    if any(r['relation'] == 'manual-file' for r in rows):
        lines.append('TRAE IDE 仅生成交接文件。3.5.28 未登录测试窗口没有 VS Code Chat 导入或导出命令。回迁需要续聊后另存的导出文件。')
    if any(r.get('acp_store_replay') for r in rows):
        tested = '、'.join(r['source'] for r in rows if r.get('acp_store_replay'))
        lines.append(f'{tested} → agy-desktop 已用 agy acp 在独立桌面库续聊和回迁。桌面窗口显示待验。')
    if any(r.get('manual_context') for r in rows):
        lines.append('“手动材料”用 --manual-context 生成 context.txt，须在新聊天中引用。未创建原生会话。')
        lines.append('材料迁后压缩仅支持显式选择 OpenCode Go。回迁需用 Gemini Takeout 的聊天 ID 和交接码核对。')
    if any(r.get('migration_resume_via') for r in rows):
        lines.append('“回执续聊”显示 call --mode resume --migration 可选的 --to。后台续聊不向已打开的窗口投递。')
        eligible = [r for r in rows if r.get('migration_resume_via')]
        verified = sum(bool(r.get('migration_resume_replay')) for r in eligible)
        lines.append(f'回执续聊已实测 {verified}/{len(eligible)} 个方向，每个方向两轮。')
    if any(r.get('return_resume_via') for r in rows):
        lines.append('“回迁后续聊”列出回到来源端后可选的 --to。请用 --migration 指定回迁目录。')
        tested = sum(bool(r.get('return_resume_replay')) for r in rows)
        if tested:
            lines.append(f'经 DSH 中转的 {tested} 个来源已分别在原会话和新分支答对新增口令。')
    headers = ('来源', '目标', '迁移', '回迁', '新建', '续接', '原位', '双端协作', '后台协议',
               '迁前压缩', '迁后压缩', '桌面复验', '委派后可见', '回执续聊', '双轮实测', '手动材料',
               '回迁后续聊', '回迁实测')
    relation_labels = {'clone': '克隆', 'shared-storage': '同格式', 'cross-storage': '跨存储',
                       'unverified': '待核', 'separate-homes': '分库存储', 'manual-file': '手动文件'}
    blocker_labels = {'source-read-unverified': '来源读取待验', 'target-write-unverified': '目标写入待验',
                      'target-read-only': '目标只读'}

    def compact_label(options):
        labels = {'native': '原生', 'opencode-go': 'Go', 'agy-acp': 'agy ACP'}
        return '/'.join(labels[key] for key in options) or '—'

    notes = {}
    if any('agy-acp' in r['compact_before'] or 'agy-acp' in r['compact_after'] for r in rows):
        notes['Antigravity Desktop 使用本机 agy 账号压缩'] = '--compact-provider agy-acp'
    for row in rows:
        for phase, endpoint in (('before', 'source'), ('after', 'target')):
            for provider, flags in (row.get('manual_context') or row)['compact_' + phase + '_conditions'].items():
                if flags:
                    title = ('OpenCode Go 压缩' if provider == 'opencode-go' else
                             row[endpoint] + (' 迁前原生压缩' if phase == 'before' else ' 迁后原生压缩'))
                    notes[title] = ' '.join(flags)
    lines.extend(f'{title}需要 {flags}' for title, flags in notes.items())
    data = [headers]
    for row in rows:
        relation = ('、'.join(blocker_labels[key] for key in row.get('transfer_blockers', []))
                    or relation_labels[row['relation']])
        if row.get('source_file_condition') and row['relation'] not in ('unverified', 'manual-file'):
            relation = '导出文件及聊天 ID' if row['source'] == 'gemini-app' else '仅导出文件'
        if row['source'] == 'grok-bot' and row['relation'] != 'unverified':
            relation += '·只读缓存文字'
        if row['target'] in TEXT_PAIR_TARGETS and row['relation'] != 'unverified':
            relation += '·可带首条摘要'
        context = row.get('manual_context')
        replay = row.get('migration_resume_replay')
        result = '待验' if row.get('migration_resume_via') else '—'
        if replay:
            via = {'test-loopback': '测试网关', 'opencode-go': 'Go', 'native': '原生'}[replay['inference_via']]
            back = {'read-only': '来源只读', 'queued': '原队列', 'appended': '回原会话'}[replay['return_delivery']]
            result = f'{via}·{back}'
        context_label = '—'
        if context:
            back = '可用 Takeout 回迁' if context['return_mode'] else '仅迁出'
            context_label = f"{back}·迁前{compact_label(context['compact_before'])}·迁后Go"
        data.append((row['source'], row['target'], relation,
                     '独立库问答' if row['source'] in TEXT_PAIR_TARGETS and row['return_mode'] else
                     {'opencode:queue': '排队', 'append': '追加', None: '—'}[row['return_mode']],
                     '是' if row['new'] else '否',
                     '是' if row['native_resume_by_id'] else '按文件' if row['resume'] else '否',
                     '需绑定或宿主投递' if row.get('host_live') else '需绑定' if row['live'] else '否',
                     '是' if row['dialogue'] else '否',
                     (row['transport'] + '（仅 OpenCode Go）'
                      if row.get('resume_model_condition') == 'opencode-go-only' else
                      'workbuddy（独立配置、启用模型、无工具）' if row['target'] == 'workbuddy' else
                      'zcode（独立配置、指定匹配模型）' if row['target'] == 'zcode' else
                      'grok-app（API 配置、可信项目、宿主在线）' if row['target'] == 'grok-app' else
                      row['transport']),
                     compact_label(row['compact_before']),
                     compact_label(row['compact_after']),
                     '宿主续聊（未重启）' if row.get('host_replay') else
                     '回原线程及分支续聊' if row.get('host_return_replay') else
                     (row.get('desktop_replay') or {}).get('tested_version', '—'),
                     (row.get('dispatch_desktop_replay') or {}).get('tested_version', '—'),
                     '/'.join(row.get('migration_resume_via', ())) or '—', result, context_label,
                     '/'.join(row.get('return_resume_via', ())) or '—',
                     '原会话及分支' if row.get('return_resume_replay') else '—'))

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

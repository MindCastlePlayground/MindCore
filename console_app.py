"""Local, same-origin UI for one project and an existing MindSkiff job store."""

import base64
import errno
import hashlib
import json
import math
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import chain
from pathlib import Path

from agent_matrix import TEXT_PAIR_TARGETS, matrix, receipt_runners
from compaction import summary_usage
from context_handoff import OPENING, TARGETS as CONTEXT_TARGETS
from mindskiff_mcp import DEFAULT_STATE, Jobs, Server
from migration_resume import MigrationResume

HERE = Path(__file__).resolve().parent


def summary_stats(plan):
    """Expose only receipt counters and routing labels. Cache hits cost no new request."""
    if not isinstance(plan, dict) or plan.get('mode') not in ('before', 'after'):
        return None
    stats = {k: plan.get(k) for k in ('agent', 'provider', 'model', 'sourceBudget', 'projectedBudget',
                                      'targetHistoryBudget', 'compactInputBudget', 'retainedRows',
                                      'requiredTextCount')}
    calls = plan.get('calls')
    if isinstance(calls, list):
        stats.update(summary_usage(calls))
    return stats


def forecast(row, now):
    total, used, days, reset = (float(row[k]) for k in ('total', 'used', 'days', 'reset'))
    if not all(math.isfinite(n) for n in (total, used, days, reset)) or not (
            0 < total <= 1e15 and 0 <= used <= total and 0 < days <= 366 and 0 < reset < 1e11):
        raise ValueError('请检查用量、总量、周期及重置时间')
    left = (reset - now) / 86400
    spent = days - left
    expired = left <= 0 or spent < 0 or row['updated'] < reset - days * 86400
    expected = max(0, min(1, spent / days)) * 100
    actual = used / total * 100
    sample = (row['updated'] - reset) / 86400 + days
    return {**row, 'expired': expired, 'actual': actual, 'expected': expected, 'difference': actual - expected,
            'daily': (total - used) / left if not expired else None,
            'exhausted': row['updated'] + (total - used) / used * sample * 86400
                         if not expired and used and sample > 0 else None}


class Console:
    def __init__(self, store, project, backups, void_home=None, zcode_home=None, gemini_takeout=None,
                 workbuddy_home=None, grok_app_home=None, grok_ide_home=None, grok_agents_home=None,
                 claude_desktop_home=None, grok_bot_cache=None):
        self.store = store
        self.claude_desktop_home = claude_desktop_home.resolve() if claude_desktop_home else None
        if self.claude_desktop_home and not (self.claude_desktop_home / 'claude-code-sessions').is_dir():
            raise ValueError('--claude-desktop-home 需要包含 claude-code-sessions 的桌面数据目录')
        from void_history import VoidHistory
        self.void_home = VoidHistory.writable_home(void_home) if void_home else None
        from zcode_history import ZCodeHistory
        self.zcode_home = ZCodeHistory.writable_home(zcode_home) if zcode_home else None
        from workbuddy_history import WorkBuddyHistory
        self.workbuddy_home = WorkBuddyHistory.writable_home(workbuddy_home) if workbuddy_home else None
        from grok_app import GrokAppHistory
        self.grok_app_home = GrokAppHistory.writable_home(grok_app_home) if grok_app_home else None
        self.grok_ide_home = None
        if grok_ide_home:
            from cursor_return import independent
            if not independent(grok_ide_home):
                raise ValueError('请用 --grok-ide-home 指定已关闭的独立 Grok Build IDE 配置')
            self.grok_ide_home = Path(grok_ide_home).expanduser().resolve()
        self.grok_agents_home = None
        if grok_agents_home:
            from grok_agents_return import independent
            if not independent(grok_agents_home):
                raise ValueError('请用 --grok-agents-home 指定已关闭的独立 Grok Build Agents Window 配置')
            self.grok_agents_home = Path(grok_agents_home).expanduser().resolve()
        self.offline = {'void': self.void_home, 'zcode': self.zcode_home, 'workbuddy': self.workbuddy_home,
                        'grok-app': self.grok_app_home, 'grok-ide': self.grok_ide_home,
                        'grok-agents': self.grok_agents_home}
        self.gemini_takeout = gemini_takeout.resolve(strict=True) if gemini_takeout else None
        self.grok_bot_cache = grok_bot_cache.resolve(strict=True) if grok_bot_cache else None
        if self.grok_bot_cache and not self.grok_bot_cache.is_dir():
            raise ValueError('--grok-bot-cache 需要指定 sand-client-persistence 目录')
        if self.gemini_takeout and (not self.gemini_takeout.is_file() or self.gemini_takeout.suffix.lower() != '.json'):
            raise ValueError('请用 --gemini-takeout 指定解压后的 MyActivity.json 文件')
        self.project = project.resolve(strict=True)
        self.backups = backups.resolve()
        self.lock = threading.Lock()
        if not self.project.is_dir():
            raise ValueError('项目路径须为目录')
        self.routes = matrix(local=True)
        for route in self.routes:
            if ((route['source'] == 'gemini-app' and not self.gemini_takeout)
                    or (route['source'] == 'grok-bot' and not self.grok_bot_cache)):
                route.update(relation='unverified', manual_context=None)
            if self.offline.get(route['source'], True) is None:
                route.update(return_mode=None, new_branch=None)
                if route.get('manual_context'):
                    route['manual_context'].update(return_mode=None, new_branch=None, return_input=None,
                                                   return_condition=None, requires_linked_cli=False)
            if self.offline.get(route['target'], True) is None:
                route.update(relation='unverified', return_mode=None, new_branch=None, codex_visible_copy=None,
                             codex_visible_turns=None)
        self.clients = {r['source']: r['source_installation'] for r in self.routes}
        with store.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS pools(name TEXT PRIMARY KEY, data TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS operations(created REAL, project TEXT, kind TEXT, '
                       'source TEXT, target TEXT, outcome TEXT, receipt TEXT)')

    def transfers(self, *, name=None):
        result = []
        if name is None:
            paths = chain(self.backups.glob('transfer-*/target.json'), self.backups.glob('return-*/target.json'))
        elif isinstance(name, str) and re.fullmatch(r'(transfer|return)-[A-Za-z0-9_.-]+', name):
            paths = (self.backups / name / 'target.json',)
        else:
            return []
        for p in paths:
            try:
                if p.resolve() != p:
                    continue
                raw = p.read_bytes()
                data = json.loads(raw)
                point = data.get('returnPoint') or {}
                binding = point or data.get('resumePoint') or {}
                if Path(binding.get('project') or data.get('projectMapping', {}).get('primary') or '/') != self.project:
                    continue
                destination = data.get('destination')
                returned = p.parent.name.startswith('return-')
                if returned != (destination in ('original', 'new')):
                    continue
                can_return = bool(point) and not returned
                if data.get('provider') in ('grok-ide', 'grok-agents'):
                    configured = self.offline[data['provider']]
                    try:
                        target_home = point.get('targetHome')
                        can_return = bool(can_return and configured and target_home
                            and Path(target_home).expanduser().resolve() == configured
                            and Path(data.get('targetHome', target_home)).expanduser().resolve() == configured)
                    except (KeyError, OSError, TypeError, ValueError):
                        can_return = False
                if data.get('sourceProvider') == 'grok-ide':
                    from cursor_return import DB
                    expected_file = self.grok_ide_home / DB if self.grok_ide_home else None
                    state = data.get('grokIdeState')
                    try:
                        can_return = bool(can_return and expected_file and isinstance(state, dict)
                            and isinstance(state.get('issues'), dict) and not state['issues']
                            and Path(point['originalCursorHome']).expanduser().resolve() == self.grok_ide_home
                            and Path(point['originalFile']).expanduser().resolve() == expected_file.resolve())
                    except (KeyError, OSError, TypeError, ValueError):
                        can_return = False
                if data.get('sourceProvider') == 'grok-agents':
                    state = data.get('grokAgentsState')
                    try:
                        original_file = Path(point['originalFile']).expanduser().resolve()
                        from grok_agents_history import GrokAgentsHistory
                        session = GrokAgentsHistory._safe_session_id(data['sourceSessionId'])
                        expected = self.grok_agents_home / 'agent-host-daemon' / 'sessions' / session / 'session.sqlite'
                        can_return = bool(can_return and original_file == expected
                            and Path(point['originalGrokAgentsHome']).resolve() == self.grok_agents_home
                            and isinstance(state, dict)
                            and isinstance(state.get('issues'), dict) and not state['issues'])
                    except (KeyError, OSError, TypeError, ValueError):
                        can_return = False
                manual = data.get('provider') == 'trae-ide' and data.get('delivery') == 'manual-chat-file'
                context = data.get('provider') in CONTEXT_TARGETS and data.get('delivery') == 'manual-context'
                needs_takeout = False
                if context:
                    can_return = can_return and data['provider'] == 'gemini-app'
                    needs_takeout = can_return and not self.gemini_takeout
                    can_return = can_return and not needs_takeout
                stats = summary_stats(data.get('compaction'))
                runners = receipt_runners(data['provider'])
                if (manual or context or data.get('modelBindingFailed') or not binding.get('prefixSha256')
                        or not binding.get('project')
                        or Path(data.get('projectMapping', {}).get('primary') or '/') != self.project):
                    runners = ()
                if data['provider'] in self.offline and runners:
                    home = self.offline[data['provider']]
                    if not home or Path(binding.get('targetHome') or '/') != home:
                        runners = ()
                if returned and (not runners or point or data['provider'] != data.get('sourceProvider')):
                    continue
                result.append({'name': p.parent.name, 'when': p.stat().st_mtime,
                               'sha256': hashlib.sha256(raw).hexdigest(), 'via': runners,
                               'destination': destination if returned else None, 'model': data.get('requestedModel'),
                               'returnMethod': data.get('returnMethod') if returned else None,
                               'goBound': binding.get('codexProvider') == 'mindcore_go',
                               'source': data.get('sourceProvider'), 'target': data['provider'],
                               'id': data.get('threadId') or data.get('sessionId'), 'canReturn': can_return,
                               'chatFile': str(p.parent / 'chat.json') if manual else None,
                               'contextFile': str(p.parent / 'context.txt') if context else None,
                               'openingPrompt': OPENING if context else None, 'needsTakeout': needs_takeout,
                               'mode': data['compaction']['mode'] if stats else 'none', 'summary': stats})
            except (OSError, KeyError, ValueError, TypeError, AttributeError):
                continue
        return sorted(result, key=lambda row: row['when'], reverse=True)

    def continuation(self, data, *, send):
        item = next((r for r in self.transfers(name=data.get('name', '')) if r['name'] == data.get('name')
                     and r['sha256'] == data.get('sha256') and r['via']), None)
        if not item:
            raise ValueError('续聊记录不可用或已改变，请刷新后重新选择')
        folder = self.backups / item['name']
        reference = {'directory': str(folder), 'sha256': item['sha256']}
        caller = 'console-' + hashlib.sha256(str(folder).encode()).hexdigest()[:20]
        with self.store.connect() as db:
            row = db.execute("""SELECT job_id FROM jobs WHERE caller=? AND cwd=?
                AND json_extract(spec,'$.migration.directory')=?
                AND json_extract(spec,'$.migration.sha256')=?
                ORDER BY created DESC, rowid DESC LIMIT 1""",
                (caller, str(self.project), str(folder), item['sha256'])).fetchone()
        latest = row['job_id'] if row else None
        previous = self.store.snapshot(latest) if latest else None
        if not send:
            if not previous:
                return {}
            if previous['status'] in Jobs.TERMINAL:
                self.store.ack(caller, latest)
            result = {k: previous.get(k) for k in ('job_id', 'status', 'agent', 'model', 'reply', 'worker_stale')}
            if previous['status'] == 'failed':
                result['message'] = '执行失败，请用任务号查询详情，重发前请核对原会话。'
            return result
        if data.get('job_id') != latest or previous and previous['status'] in Jobs.ACTIVE:
            raise ValueError('此会话有新任务，请重新打开续聊查看进度')
        prompt = data.get('prompt')
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError('请填写要发送的内容')
        agent = data.get('agent')
        if agent not in item['via']:
            raise ValueError('请选择该会话可用的执行端')
        args = {'caller': caller, 'agent': agent, 'cwd': str(self.project), 'mode': 'resume', 'prompt': prompt}
        model = data.get('model') or None
        binding = None
        if previous and previous['status'] == 'completed':
            if previous['agent'] != agent or previous['model'] != model:
                raise ValueError('继续此任务时须沿用原执行端和模型')
            args['resume_job_id'] = latest
        else:
            binding = MigrationResume(folder, agent, expected=reference)
            args['resume_session'] = binding.session
            if model is not None:
                args['model'] = model
        result = Server(self.store, None, [self.project]).invoke('dispatch', args, migration=binding)
        return {'job_id': result['job_id'], 'status': result['status']}

    def state(self):
        from compaction import chat_summary_overhead
        with self.store.connect() as db:
            tasks = db.execute("""SELECT job_id,caller,cwd,created,updated,status,session_id,ack,cancel,
                json_extract(spec,'$.agent') AS agent, json_extract(spec,'$.mode') AS mode,
                json_extract(spec,'$.profile.transport') AS transport,
                json_extract(spec,'$.parent_job_id') AS parent, json_extract(spec,'$.root_caller') AS root,
                json_extract(spec,'$.wake_notification') AS wake, json_extract(spec,'$.model') AS model
                FROM jobs ORDER BY created DESC""")
            jobs = [dict(t) for t in tasks]
            ops = [dict(t) for t in db.execute('SELECT * FROM operations ORDER BY created DESC')]
            pools = [forecast(json.loads(p[0]), time.time()) for p in db.execute('SELECT data FROM pools ORDER BY name')]
        return {'project': str(self.project), 'clients': self.clients, 'jobs': jobs, 'ops': ops, 'pools': pools,
                'chatSummaryOverhead': chat_summary_overhead(),
                'voidProfile': bool(self.void_home), 'zcodeProfile': bool(self.zcode_home),
                'workbuddyProfile': bool(self.workbuddy_home),
                'grokAppProfile': bool(self.grok_app_home),
                'grokIdeProfile': bool(self.grok_ide_home),
                'grokAgentsProfile': bool(self.grok_agents_home),
                'geminiTakeout': bool(self.gemini_takeout),
                'grokBotCache': bool(self.grok_bot_cache),
                'records': self.transfers(), 'routes': [
                    {k: r.get(k) for k in ('source','target','relation','return_mode','new','resume','live',
                                        'new_branch','transport','native_resume_by_id','resume_model_condition','manual_context',
                                        'compact_before','compact_after','source_file_condition','return_condition',
                                        'source_read_only','source_id_condition','target_condition','desktop_replay',
                                        'host_live','host_replay','host_return_replay','dispatch_desktop_replay',
                                        'codex_visible_copy','host_copy_replay','codex_visible_turns','host_turn_replay')}
                    for r in self.routes]}

    def quota(self, data):
        name = str(data['name']).strip()
        agents = data['agents']
        if not name or len(name) > 80 or not isinstance(agents, list) or not agents or not set(agents) <= self.clients.keys():
            raise ValueError('请填写额度池名称并选择本机入口')
        now = time.time()
        row = dict(name=name, agents=list(dict.fromkeys(agents)), updated=now,
                   **{k: float(data[k]) for k in ('total', 'used', 'days', 'reset')})
        forecast(row, now)
        with self.store.connect() as db:
            db.execute('INSERT OR REPLACE INTO pools VALUES(?,?)', (name, json.dumps(row)))
        return {'message': '额度已更新'}

    def chat_path(self, name):
        path = Path(name)
        if path.anchor or '..' in path.parts or path.suffix.lower() != '.json':
            raise ValueError('请填写项目内 VS Code Chat 导出 JSON 的相对路径')
        full = self.project / path
        if full.resolve() != full or not full.is_file():
            raise ValueError('项目中未找到指定的聊天导出文件')
        return full

    def command(self, op, data):
        common = ['--backup-dir', str(self.backups)]
        if op == 'transfer':
            source, target = data['source'], data['target']
            route = next((r for r in self.routes if r['source'] == source and r['target'] == target), None)
            context = route and route.get('manual_context')
            if not route or (route['relation'] == 'unverified' and not context):
                raise ValueError('这条路径暂无可用的迁移接口')
            if data['compact'] in ('before', 'after'):
                channels = (context or route)['compact_' + data['compact']]
                selected = data.get('compact-provider', 'native')
                if selected == 'agy-acp' and selected not in channels:
                    raise ValueError('当前压缩端无法使用 agy ACP，请重新选择推理渠道')
                if selected not in channels and 'agy-acp' in channels:
                    raise ValueError('Antigravity Desktop 请明确选择 agy ACP 或 OpenCode Go')
            args = ['transfer', '--from', source, '--to', target, '--project', str(self.project),
                    '--compact=' + data['compact']]
            if context:
                if data.get('delivery') != 'manual-context' or data.get('model'):
                    raise ValueError('请明确选择生成交接材料，无需指定接收方模型')
                if data['compact'] in ('before', 'after') and data.get('compact-provider', 'native') not in context['compact_' + data['compact']]:
                    raise ValueError('该端暂无原生压缩接口，请明确选择 OpenCode Go')
                args.append('--manual-context')
            elif data.get('delivery') == 'manual-context':
                raise ValueError('该接收方不使用手动交接材料')
            if source == 'gemini-app':
                if not re.fullmatch(r'[A-Za-z0-9_-]+', data['session']):
                    raise ValueError('请填写 Gemini 聊天链接末段的 ID')
                args.extend(['--source-file', str(self.gemini_takeout), '--takeout-chat=' + data['session']])
            elif route.get('source_file_condition'):
                args.extend(['--source-file', str(self.chat_path(data['session']))])
            else:
                args.append('--session=' + data['session'])
            if self.offline.get(source):
                args.extend(['--source-home', str(self.offline[source])])
            elif source == 'grok-bot':
                if not self.grok_bot_cache:
                    raise ValueError('请先用 --grok-bot-cache 绑定缓存目录')
                args.extend(['--source-home', str(self.grok_bot_cache)])
            elif source == 'claude-desktop' and data['session'].startswith('local_') and self.claude_desktop_home:
                args.extend(['--source-home', str(self.claude_desktop_home)])
            if not context and self.offline.get(target):
                args.extend(['--target-home', str(self.offline[target])])
            if route['relation'] == 'manual-file':
                if data.get('delivery') != 'manual-chat-file' or data.get('model'):
                    raise ValueError('TRAE IDE 需要选择手动生成文件，无需指定续聊模型')
                if data['compact'] in ('before', 'after') and data.get('compact-provider', 'native') not in route['compact_' + data['compact']]:
                    raise ValueError('该端暂无原生压缩接口，请明确选择 OpenCode Go')
                args.append('--manual-chat-file')
            if target in TEXT_PAIR_TARGETS:
                label = 'Grok Build IDE' if target == 'grok-ide' else 'Grok Build Agents Window'
                if data['compact'] == 'after' and data.get('compact-provider') != 'opencode-go':
                    raise ValueError(f'{label} 暂无原生摘要接口，接收后压缩请选择 OpenCode Go')
                if data.get('model'):
                    raise ValueError(f'{label} 不支持选择模型')
            if target == 'zcode':
                from zcode_history import ZCodeHistory
                ZCodeHistory.selection(data.get('model'))
            options = ('model', 'context-window', 'reserve-tokens')
            if target in TEXT_PAIR_TARGETS:
                options = ('context-window', 'reserve-tokens')
            if data['compact'] in ('before', 'after'):
                options += ('compact-provider', 'compact-model', 'compact-window', 'compact-reserve-tokens',
                            'compact-output', 'keep-recent')
                terms = data.get('compact-require', '')
                if not isinstance(terms, str):
                    raise ValueError('请逐行填写要核对的文字')
                args.extend('--compact-require=' + term for term in terms.splitlines() if term.strip())
        elif op == 'return':
            item = next((r for r in self.transfers() if r['name'] == data['name'] and r['canReturn']), None)
            if not item:
                raise ValueError('当前项目未找到可回迁的记录')
            if 'sha256' in data and data['sha256'] != item['sha256']:
                raise ValueError('迁移回执已变化，请重新打开回迁选项')
            source, target = item['target'], item['source']
            destination = data['destination']
            if destination not in ('original', 'new', 'codex-visible-copy'):
                raise ValueError('未知的回迁位置')
            copy = destination == 'codex-visible-copy'
            args = ['return', '--migration', str(self.backups / item['name']),
                    '--destination=' + ('new' if copy else destination)]
            if data.get('visibleTurns', False) is not False:
                if (data['visibleTurns'] is not True or copy or target not in ('codex', 'codex-desktop')
                        or data.get('branch-model') or data.get('projection')):
                    raise ValueError('显示回迁轮次仅适用于 Codex 原会话或原生分支')
                args.append('--codex-visible-turns')
            if copy:
                if target not in ('codex', 'codex-desktop') or data.get('branch-model') or data.get('projection'):
                    raise ValueError('公开历史副本只适用于从 Codex 迁出的会话，沿用原提供方')
                args.append('--codex-visible-copy')
            if item.get('chatFile'):
                args.extend(['--chat-export', str(self.chat_path(data.get('chat-export', '')))])
            if item.get('contextFile'):
                chat = data.get('takeout-chat', '')
                if not isinstance(chat, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,256}', chat):
                    raise ValueError('请填写接收材料的 Gemini 聊天链接末段 ID')
                args.extend(['--chat-export', str(self.gemini_takeout), '--takeout-chat=' + chat])
            options = ('branch-model',)
            if data.get('projection') is True:
                args.append('--allow-projection')
        else:
            raise ValueError('未知操作')
        for option in options:
            if data.get(option) not in (None, ''):
                args.append(f'--{option}={data[option]}')
        return [sys.executable, '-B', str(HERE / 'mindskiff.py'), *args, *common], source, target

    def post(self, op, data):
        if op == 'quota':
            return self.quota(data)
        if op == 'result':
            return self.continuation(data, send=False)
        if not self.lock.acquire(blocking=False):
            raise ValueError('本项目正在流转，请等本次操作结束')
        try:
            if op == 'resume':
                try:
                    return self.continuation(data, send=True)
                except RuntimeError as error:
                    raise ValueError(str(error)) from error
            cmd, source, target = self.command(op, data)
            started, outcome, receipt = time.time(), '失败', ''
            try:
                result = subprocess.run(cmd, cwd=HERE, stdin=subprocess.DEVNULL, capture_output=True,
                                        env={**os.environ, 'PYTHONIOENCODING': 'utf-8'},
                                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                text = result.stdout.decode('utf-8', 'replace')
                match = re.search(r'本次操作记录 (.+)', text)
                receipt = Path(match[1].strip()).name if match else ''
                if result.returncode:
                    err = result.stderr.decode('utf-8', 'replace')
                    if op == 'return' and data.get('visibleTurns') is True:
                        if '显示轮次需要' in err or '显示轮次仅支持' in err:
                            outcome = '新增内容须从提问开始且每个问题都有回答，不能有压缩事件。要仅带回上下文，请取消勾选显示选项。'
                        elif '分页日志' in err:
                            outcome = '此线程缺少带序号的 Codex 分页日志，无法补写显示轮次。'
                        elif '其他活动' in err or '已有其他新增内容' in err:
                            outcome = '原会话已有其他活动，无法继续追加。请核对两边的历史，或另建公开历史副本。'
                        else:
                            outcome = '回迁轮次未核对通过。模型历史可能已写入，请保留备份，关闭目标线程后用同一记录重试。'
                        raise ValueError(outcome)
                    if source == 'grok-bot' and op == 'transfer' and 'Grok Bot session index' in err:
                        outcome = '找不到唯一聊天。请核对 Grok Bot 侧栏 ID，并确认绑定的缓存目录中只有一份对应索引。'
                        raise ValueError(outcome)
                    if source == 'claude-desktop' and op == 'transfer' and '多个 Claude 桌面索引' in err:
                        outcome = '同一个桌面 ID 对应多份记录。请用 --claude-desktop-home 指定包含 claude-code-sessions 的目录并重启中控台。'
                        raise ValueError(outcome)
                    if source == 'gemini-app' and op == 'return' and ('Gemini' in err or '交接' in err):
                        outcome = '请核对 Takeout 文件与聊天 ID，确保首问、交接码和后续问答完整。每份材料仅绑定一个聊天。'
                        raise ValueError(outcome)
                    if source == 'trae-ide' and op == 'return' and ('TRAE' in err or '起始历史' in err):
                        outcome = '请核对续聊导出的文件。需保留原请求 ID、原文和完整问答。'
                        raise ValueError(outcome)
                    if target == 'trae-ide' and op == 'transfer' and 'TRAE export' in err:
                        outcome = 'TRAE IDE 交接文件只接收成对的完整问答，请核对半轮对话或压缩记录。'
                        raise ValueError(outcome)
                    missing = re.search(r'(迁出正文|压缩后的迁入内容)缺少 --compact-require 第 (\d+) 项', err)
                    if missing:
                        outcome = f'{missing[1]}缺少第 {missing[2]} 项关键文字，未写入目标会话'
                        if missing[1] == '迁出正文':
                            outcome += '，未调用摘要模型'
                        raise ValueError(outcome)
                    if '历史超过目标预算，未写入目标' in err:
                        outcome = '历史超过目标预算，未写入目标。请选择压缩或核对接收方窗口。'
                        raise ValueError(outcome)
                    if {'grok-ide', 'grok-agents'} & {source, target}:
                        for reason in ('Grok Build IDE 配置仍在使用或有未合并的日志，请关闭后重试',
                                       'Grok Build IDE 需要唯一匹配当前项目的本地工作区，请先在独立配置中打开项目再退出',
                                       'Grok Build IDE 数据库结构不受支持',
                                       'Grok Build IDE 需要非空的纯文本摘要',
                                       'Grok Build IDE 仅允许开头一条摘要，其余内容须为完整公开问答',
                                       '原 IDE 会话或关联记录已改变，停止追加',
                                       'Agents Window 正在运行或有未合并的日志，请先退出',
                                       'Agents Window 仅允许开头一条摘要，其余内容须为完整公开问答',
                                       'Agents Window 原会话或私有记录已变化，停止追加'):
                            if reason in err:
                                outcome = reason
                                raise ValueError(outcome)
                    for key in ('模型','未识别','上下文','超过','摘要','预留','未找到','找不到','压缩','allow-projection',
                                '历史','project','session','原会话','预算','不存在','登录','仍在写入','OpenCode Go'):
                        if key in err:
                            raise ValueError('操作未完成，请检查' + key + '相关配置与操作记录')
                    raise ValueError('操作未完成，请核对 ID、项目与客户端状态')
                outcome = '完成' if receipt else '无增量'
                can_return = op == 'transfer' and any(r['name'] == receipt and r['canReturn'] for r in self.transfers())
                if op == 'transfer' and not can_return:
                    outcome = '已迁出，自动回迁不可用'
                if op == 'transfer' and target in CONTEXT_TARGETS and receipt:
                    outcome = '已在本机生成 context.txt。请先检查明文内容，再附到新聊天并发送记录中的首问。'
                if op == 'transfer' and target == 'trae-ide' and receipt:
                    outcome = '已生成 chat.json。请在启用 VS Code Chat 的工作台手动导入。'
                    outcome += '回迁时请提供续聊后另存的导出文件' if can_return else '本次无法写回来源'
                if op == 'transfer' and target == 'void' and receipt:
                    note = json.loads((self.backups / receipt / 'target.json').read_bytes())
                    if note.get('voidUntitled'):
                        outcome += '。在 Void 历史中打开 ""，首次提问后会显示问题标题'
                    outcome += '。自定义模型请核实 Void 的上下文窗口和输出预留，以免历史被截断'
                if op == 'transfer' and target == 'zcode':
                    outcome += ('。请在 ZCode 客户端选择模型后继续' if not data.get('model')
                                else '。请确认默认 reasoningLevel=high')
                if op == 'transfer' and target == 'workbuddy':
                    outcome += '。已写入 WorkBuddy 独立配置，可用随包运行时按 ID 续聊。桌面列表显示待验证'
                if op == 'transfer' and target == 'grok-app':
                    outcome += '。已写入 Grok App 独立配置。新项目须在应用里确认信任后才能执行任务'
                if op == 'transfer' and source == 'grok-ide' and receipt:
                    migration = json.loads((self.backups / receipt / 'target.json').read_bytes())
                    state = migration.get('grokIdeState')
                    issues = state.get('issues') if isinstance(state, dict) else None
                    if not isinstance(issues, dict):
                        outcome += '。Grok Build IDE 原生状态未完整记录，无法核实回迁条件'
                    elif issues:
                        outcome += '。Grok Build IDE 原生状态不完整，仅迁出可读内容'
                    elif can_return and target == 'grok-ide':
                        outcome += '。可将新增的完整问答回迁至原 ID'
                    elif can_return:
                        outcome += '。Grok Build IDE 原生状态已核对，可回迁至指定独立配置'
                        outcome += '。回迁仅接受完整公开问答。新会话可保留开头摘要和完整公开问答，不含 IDE 私有状态或附件'
                    else:
                        outcome += '。本次未建立自动回迁点，或回执与指定的 Grok Build IDE 配置不符'
                if op == 'transfer' and source == 'grok-agents' and receipt:
                    migration = json.loads((self.backups / receipt / 'target.json').read_bytes())
                    state = migration.get('grokAgentsState')
                    issues = state.get('issues') if isinstance(state, dict) else None
                    if not isinstance(issues, dict):
                        outcome += '。Grok Build Agents Window 原生状态未完整记录，无法核实回迁条件'
                    elif issues:
                        outcome += '。Agents Window 缺少可写的独立配置或完整原生状态，仅迁出可读内容'
                    elif can_return:
                        outcome += '。Agents Window 原生状态已核对。新会话可保留开头摘要和完整公开问答'
                    else:
                        outcome += '。本次未建立自动回迁点，或回执与指定配置不符'
                if op == 'transfer' and target in TEXT_PAIR_TARGETS and receipt:
                    migration = json.loads((self.backups / receipt / 'target.json').read_bytes())
                    ide = target == 'grok-ide'
                    label = 'Grok Build IDE' if ide else 'Grok Build Agents Window'
                    profile = self.grok_ide_home if ide else self.grok_agents_home
                    target_home = migration.get('targetHome') or (migration.get('returnPoint') or {}).get('targetHome')
                    projection = migration.get('grokIdeProjection' if ide else 'grokAgentsProjection')
                    row_count = migration.get('textAndCompactRows')
                    try:
                        path_matches = bool(profile and target_home and Path(target_home).expanduser().resolve() == profile)
                    except (OSError, TypeError, ValueError):
                        path_matches = False
                    confirmed = (migration.get('provider') == target and path_matches
                                 and type(row_count) is int and row_count > 0)
                    if confirmed and projection == 'summary-and-complete-text-turns' and row_count % 2 == 1:
                        outcome += f'。{label} 独立配置已写入 1 条上下文摘要和 {row_count // 2} 轮完整问答。窗口显示待验证'
                    elif (confirmed and projection == 'complete-text-turns-only' and row_count % 2 == 0
                          and not migration.get('compaction')):
                        outcome += (f'。{label} 已写入启动时指定的独立配置，共 {row_count // 2} 轮完整公开问答。'
                                    '窗口显示待验证。原生私有状态和附件未迁入')
                    else:
                        outcome += f'。{label} 迁入回执未能确认目标独立目录与完整问答投影，窗口显示待验证'
                if op == 'return' and receipt and data['destination'] in ('new', 'codex-visible-copy'):
                    branch = json.loads((self.backups / receipt / 'target.json').read_bytes())
                    if branch.get('returnMethod') == 'codex-visible-copy':
                        outcome = f"已创建 Codex 公开历史副本 {branch['threadId']}，核对通过 {branch['verifiedPublicRows']} 条记录"
                    else:
                        outcome = '已回迁至新会话 ' + (branch.get('threadId') or branch['sessionId'])
                if op == 'return' and receipt and data.get('visibleTurns') is True:
                    verified = json.loads((self.backups / receipt / 'target.json').read_bytes())
                    label = '原会话' if data['destination'] == 'original' else '原生分支'
                    outcome = f"已在 Codex {label}核对 {len(verified['verifiedTurnIds'])} 轮回迁问答 · {verified['threadId']}"
                if op == 'return' and receipt and target in ('opencode', 'opencode-desktop') and data['destination'] == 'original':
                    delivery = json.loads((self.backups / receipt / 'target.json').read_bytes())['delivery']
                    outcome = {'queued': '已入队，原会话下次发言时载入',
                               'consumed': '已载入原会话历史'}[delivery['state']]
                return {'message': outcome, 'receipt': receipt}
            finally:
                with self.store.connect() as db:
                    db.execute('INSERT INTO operations VALUES(?,?,?,?,?,?,?)',
                               (started, str(self.project), op, source, target, outcome, receipt))
        finally:
            self.lock.release()


def handler(console):
    key = secrets.token_urlsafe()
    template = (HERE / 'console.html').read_text(encoding='utf-8')
    script = (HERE / 'console.js').read_text(encoding='utf-8')
    styles = (HERE / 'console.css').read_text(encoding='utf-8')

    def asset(path, mime):
        encoded = base64.b64encode((HERE / 'assets' / path).read_bytes()).decode('ascii')
        return f'data:{mime};base64,{encoded}'

    styles = (styles.replace('__MANROPE__', asset('fonts/manrope-latin.woff2', 'font/woff2'))
              .replace('__NOTO_SC__', asset('fonts/noto-sans-sc.woff2', 'font/woff2')))
    page = (template.replace('__MARK__', asset('mark.svg', 'image/svg+xml'))
            .replace('__STYLES__', styles).replace(' src="console.js">', '>' + script)
            .replace('__NONCE__', key))

    class Request(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, value, status=200, html=False):
            body = (value if html else json.dumps(value, ensure_ascii=False)).encode()
            self.send_response(status)
            self.send_header('Content-Type', ('text/html' if html else 'application/json') + '; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', f"default-src 'self'; script-src 'nonce-{key}'; "
                             "style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src data:; "
                             "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.end_headers()
            self.wfile.write(body)

        def authorized(self, write=False):
            host = f'127.0.0.1:{self.server.server_port}'
            if self.headers.get('Host') != host:
                return False
            if write and self.headers.get('Origin') != 'http://' + host:
                return False
            return self.headers.get('X-MindSkiff') == key or (not write and self.path == '/')

        def do_GET(self):
            if not self.authorized():
                return self.respond({}, 403)
            if self.path == '/':
                return self.respond(page, html=True)
            if self.path == '/state':
                try:
                    return self.respond(console.state())
                except (OSError, ValueError, sqlite3.Error):
                    return self.respond({'message': '无法读取本机记录，请检查数据库与备份目录后刷新。'}, 500)
            self.respond({}, 404)

        def do_POST(self):
            if not self.authorized(True):
                return self.respond({}, 403)
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size <= 32768:
                    raise ValueError('请求大小无效')
                data = json.loads(self.rfile.read(size))
                if not isinstance(data, dict):
                    raise ValueError('请输入有效参数')
                result = console.post(self.path[1:], data)
            except (TypeError, KeyError, ValueError, OverflowError) as error:
                return self.respond({'message': str(error) if type(error) is ValueError else '参数无效'}, 400)
            except (OSError, sqlite3.Error, subprocess.SubprocessError):
                return self.respond({'message': '本机存储或客户端不可用'}, 500)
            self.respond(result)
    return Request


def serve(args):
    view = Console(Jobs(args.state or DEFAULT_STATE), args.project, args.backup_dir,
                   args.void_home, args.zcode_home, args.gemini_takeout, args.workbuddy_home, args.grok_app_home,
                   args.grok_ide_home, args.grok_agents_home, args.claude_desktop_home, args.grok_bot_cache)
    request_handler = handler(view)
    try:
        server = ThreadingHTTPServer(('127.0.0.1', args.port), request_handler)
    except OSError as error:
        if error.errno in (errno.EADDRINUSE, errno.EACCES) or getattr(error, 'winerror', None) in (10013, 10048):
            raise ValueError(f'端口 {args.port} 已占用或无权监听，可用 --port 0 自动选择空闲端口') from None
        raise
    with server:
        address = f'http://127.0.0.1:{server.server_port}/'
        print(address, flush=True)
        if args.open:
            import webbrowser
            if not webbrowser.open(address):
                print('请在浏览器中打开上方地址。', file=sys.stderr)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0

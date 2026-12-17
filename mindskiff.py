import argparse
import hashlib
import json
import os
import queue
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from uuid import UUID

from agent_matrix import CLIENTS, MANUAL_TARGETS, PROFILE_TARGETS, READ_ONLY, TEXT_PAIR_TARGETS, matrix, render
from agent_runner import AgentError, MINDSKIFF_VERSION, Runner
from agy_session import AgySession
from aider_session import AiderSession
from claude_session import ClaudeSession
from compaction import Compaction
import context_handoff
from dsh_session import DshSession
from grok_session import GrokSession
from gemini_session import GeminiSession
from kimi_session import KimiSession
from opencode_session import OpenCodeSession
from session_flow import SessionFlow
from void_history import VoidHistory
from workbuddy_history import WorkBuddyHistory
from grok_app import GrokAppHistory
from zcode_history import ZCodeHistory


class RpcError(RuntimeError):
    pass


class Codex:
    DETECT = 'externalAgentConfig/detect'
    IMPORT = 'externalAgentConfig/import'
    COMPLETED = 'externalAgentConfig/import/completed'
    IMPORT_HISTORY = 'externalAgentConfig/import/readHistories'
    READ = 'thread/read'
    LIST = 'thread/list'
    TURNS = 'thread/turns/list'
    ITEMS = 'thread/items/list'
    SOURCE = 'claude'
    SESSIONS = 'SESSIONS'

    def __init__(self, home, timeout, profile=None, cwd=None):
        self.cwd = cwd
        self.cli = profile['command'] if profile else shutil.which('codex.exe') or shutil.which('codex')
        if not self.cli:
            raise ValueError('找不到 Codex CLI')
        self.env = Runner.environment(profile) if profile else {**os.environ, 'CODEX_HOME': str(home)}
        self.options = list(profile.get('args', ())) if profile else []
        self.timeout = timeout
        self.events = queue.Queue()
        self.pending = []
        self.sequence = 0

    def __enter__(self):
        self.process = subprocess.Popen(
            [self.cli, *self.options, 'app-server', '--listen', 'stdio://'], env=self.env, cwd=self.cwd,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            text=True, encoding='utf-8', errors='strict', bufsize=1,
        )
        self.reader = threading.Thread(target=self.read_stdout, daemon=True)
        self.reader.start()
        try:
            self.call('initialize', {
                'clientInfo': {'name': 'mindskiff', 'version': MINDSKIFF_VERSION},
                'capabilities': {'experimentalApi': True, 'requestAttestation': False},
            })
            self.send({'method': 'initialized'})
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *_):
        try:
            self.process.stdin.close()
        except OSError:
            pass
        try:
            self.process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.reader.join(timeout=3)
        self.process.stdout.close()

    def read_stdout(self):
        try:
            for line in self.process.stdout:
                self.events.put(json.loads(line))
        except (OSError, ValueError):
            pass
        finally:
            self.events.put(None)

    def send(self, payload):
        self.process.stdin.write(json.dumps(payload) + '\n')
        self.process.stdin.flush()

    def wait(self, matches, label):
        for index, message in enumerate(self.pending):
            if matches(message):
                return self.pending.pop(index)
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                message = self.events.get(timeout=max(0, deadline - time.monotonic()))
            except queue.Empty:
                raise RpcError(f'{label} 等待超时，请核对 Codex 状态后再试') from None
            if message is None:
                raise RpcError(f'{label} 未完成，Codex app-server 已关闭或返回了无效数据')
            if matches(message):
                return message
            if message.get('method') == self.COMPLETED:
                self.pending.append(message)

    def call(self, method, params):
        self.sequence += 1
        self.send({'id': self.sequence, 'method': method, 'params': params})
        reply = self.wait(lambda event: event.get('id') == self.sequence and 'method' not in event, method)
        if 'error' in reply:
            error = reply['error']
            raise RpcError(f"{method} 失败（{error['code']}）：{error['message']}")
        return reply['result']

    def pages(self, method, params, identifier):
        records, cursors, seen = [], set(), set()
        count = 0
        while True:
            page = self.call(method, params)
            count += 1
            for record in page['data']:
                identity = identifier(record)
                if identity in seen:
                    raise ValueError(f'{method} 返回重复记录')
                seen.add(identity)
                records.append(record)
            cursor = page.get('nextCursor')
            if cursor is None:
                return records, count
            if cursor in cursors:
                raise ValueError(f'{method} 返回重复游标')
            cursors.add(cursor)
            params = {**params, 'cursor': cursor}

    @staticmethod
    def rollout_path(home, path):
        # A copied app-server index can still point at the original profile.
        home = Migration.path(home)
        rollout = Migration.path(path)
        if not rollout.is_relative_to(home) and not any(
            rollout.is_relative_to(Migration.path(home / folder)) for folder in ('sessions', 'archived_sessions')
        ):
            raise ValueError('Codex 索引指向其他配置的历史文件，请核对 CODEX_HOME 和会话 ID')
        return rollout

    def read(self, thread, turns=False):
        query = {'threadId': thread, 'includeTurns': turns}
        try:
            return self.call(self.READ, query)['thread']
        except RpcError as error:
            if 'thread not loaded' not in str(error).lower():
                raise
            # Some app-server versions index imports on their first list request.
            for archived in (False, True):
                cursor, seen = None, set()
                while True:
                    page = self.call(self.LIST, {'limit': 100, 'archived': archived, 'cursor': cursor})
                    if any(item['id'] == thread for item in page['data']):
                        return self.call(self.READ, query)['thread']
                    cursor = page.get('nextCursor')
                    if cursor is None:
                        break
                    if cursor in seen:
                        raise ValueError('Codex 会话列表返回重复游标')
                    seen.add(cursor)
            raise

    def history(self, thread, limit):
        query = {'threadId': thread, 'sortDirection': 'asc', 'limit': limit}
        turns, turn_pages = self.pages(self.TURNS, {**query, 'itemsView': 'notLoaded'}, lambda row: row['id'])
        items, item_pages = self.pages(self.ITEMS, query, lambda row: (row['turnId'], row['item']['id']))
        order = {turn['id']: position for position, turn in enumerate(turns)}
        positions = [order.get(item['turnId'], -1) for item in items]
        if -1 in positions or positions != sorted(positions):
            raise ValueError('历史项目的顺序与轮次分页不一致')
        return turns, items, turn_pages, item_pages


class Archive:
    @staticmethod
    def json(path, data):
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    @staticmethod
    def clone(source, dest):
        if source.is_symlink():
            raise ValueError(f'请使用源文件的实际路径：{source}')
        dest.parent.mkdir(parents=True, exist_ok=True)
        before = source.stat()
        shutil.copy2(source, dest)
        after = source.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError(f'备份过程中源仍在写入：{source}')
        with dest.open('rb') as file:
            digest = hashlib.file_digest(file, 'sha256').hexdigest()
        return {'source': str(source), 'copy': str(dest), 'bytes': after.st_size, 'sha256': digest}

    @staticmethod
    def source_records(path):
        messages, errors = [], []
        with path.open('rb') as file:
            for line_no, line in enumerate(file, 1):
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                    if not isinstance(event, dict):
                        raise ValueError
                    message = event.get('message')
                    if not isinstance(message, dict) or event.get('isMeta') or event.get('isSidechain'):
                        continue
                    role = message.get('role')
                    content = message.get('content')
                    if role not in {'user', 'assistant'}:
                        continue
                    blocks = [content] if isinstance(content, str) else [
                        item['text'] for item in (content or []) if item.get('type') == 'text'
                    ]
                    messages.extend((role, block) for block in blocks if block.strip())
                except (ValueError, KeyError, TypeError, AttributeError):
                    errors.append(line_no)
        return messages, errors

    @staticmethod
    def target_records(items):
        messages = []
        for entry in items:
            item = entry['item']
            if item['type'] == 'userMessage':
                messages.extend(('user', block['text']) for block in item['content'] if block['type'] == 'text')
            elif item['type'] == 'agentMessage':
                messages.append(('assistant', item['text']))
        return messages

    @classmethod
    def compare(cls, source, items):
        expected, errors = cls.source_records(source)
        actual = cls.target_records(items)
        index = offset = 0
        matched = 0
        for role, text in expected:
            for current in range(index, len(actual)):
                target_role, target = actual[current]
                position = target.find(text, offset if current == index else 0)
                if role == target_role and position >= 0:
                    index, offset = current, position + len(text)
                    matched += 1
                    break
        return {'sourceTextBlocks': len(expected), 'matchedInOrder': matched, 'invalidJsonlLines': errors}


class Migration:
    @staticmethod
    def path(value):
        path = str(value)
        if os.name == 'nt':
            if path.startswith('\\\\?\\UNC\\'):
                path = '\\\\' + path[8:]
            elif path.startswith('\\\\?\\'):
                path = path[4:]
        return Path(path).resolve()

    @staticmethod
    def same(left, right):
        return Migration.path(left) == Migration.path(right)

    @staticmethod
    def run_dir(args):
        args.backup_dir.mkdir(parents=True, exist_ok=True)
        folder = Path(tempfile.mkdtemp(prefix=f'{args.action}-', dir=args.backup_dir.resolve()))
        print(f'本次操作记录 {folder}', flush=True)
        return folder

    @staticmethod
    def source_files(args):
        project = args.project.resolve(strict=True)
        if not project.is_dir():
            raise ValueError('项目路径必须是目录')
        claude_home = getattr(args, 'claude_home', None) or Path(os.environ.get('CLAUDE_CONFIG_DIR', Path.home() / '.claude'))
        folder = args.source_dir or ClaudeSession.project_dir(claude_home, project, args.session)
        if not args.source_dir and not args.session:
            legacy = claude_home / 'projects' / ClaudeSession.project_key(project)
            if legacy != folder and len(legacy.name) <= 255 and legacy.is_dir():
                folder = legacy
        folder = folder.resolve(strict=True)
        files = sorted(folder.glob('*.jsonl'))
        if args.session:
            files = [file for file in files if file.stem.casefold() == args.session]
        if not files:
            raise ValueError(f'在指定来源目录未找到所选会话：{folder}')
        return project, folder, files, claude_home

    @classmethod
    def detect(cls, codex, project, wanted):
        detected = codex.call(Codex.DETECT, {
            'includeHome': True, 'cwds': [str(project)], 'migrationSource': Codex.SOURCE,
            'maxSessionAgeDays': 36500, 'maxSessions': max(10000, len(wanted) * 2),
        })
        matched = set()
        selections = []
        for item in detected['items']:
            if item['itemType'] != Codex.SESSIONS:
                continue
            sessions = []
            for row in (item['details'] or {}).get('sessions', []):
                path = cls.path(row['path'])
                if path in wanted and path not in matched and cls.same(row['cwd'], project):
                    matched.add(path)
                    sessions.append(row)
            if sessions:
                selections.append({**item, 'details': {'sessions': sessions, 'plugins': [], 'skills': [],
                                                      'mcpServers': [], 'hooks': [], 'subagents': [], 'commands': []}})
        return selections, matched

    @classmethod
    def migrate(cls, args):
        project, folder, sources, claude_home = cls.source_files(args)
        run = cls.run_dir(args)
        records, unique = [], {}
        for source in sources:
            record = Archive.clone(source, run / 'sources' / source.name)
            _, record['invalidJsonlLines'] = Archive.source_records(Path(record['copy']))
            records.append(record)
            unique.setdefault(record['sha256'], source)
            for child in sorted((folder / source.stem).rglob('*')):
                if child.is_file():
                    records.append(Archive.clone(child, run / 'sidecars' / child.relative_to(folder)))
            history = claude_home / 'file-history' / source.stem
            for child in sorted(history.rglob('*')):
                if child.is_file():
                    records.append(Archive.clone(child, run / 'file-history' / source.stem / child.relative_to(history)))
        for name in ('sessions-index.json',):
            metadata = folder / name
            if metadata.is_file() and not args.session:
                records.append(Archive.clone(metadata, run / 'metadata' / name))
        report = {'project': str(project), 'archive': records, 'sessions': []}
        report_path = run / 'migration.json'
        Archive.json(report_path, report)
        mapped = {}
        codex = Codex(args.codex_home, args.timeout)
        if getattr(args, 'go_provider', False):
            codex.options = Runner.CODEX_GO
        detection_home = getattr(args, 'detection_home', None)
        if detection_home is not None:
            codex.env.update(HOME=str(detection_home), USERPROFILE=str(detection_home), CLAUDE_CONFIG_DIR=str(claude_home))
        with codex:
            wanted = {path.resolve() for path in unique.values()}
            selections, selected = cls.detect(codex, project, wanted)
            missing = wanted - selected
            if missing:
                histories = codex.call(Codex.IMPORT_HISTORY, {})['data']
                for history in sorted(histories, key=lambda row: row['completedAtMs']):
                    for row in history['successes']:
                        if row['itemType'] == Codex.SESSIONS and row['source'] and row['target'] and row['cwd']:
                            source = cls.path(row['source'])
                            if source in missing and cls.same(row['cwd'], project):
                                mapped[source] = row
            report['notDetected'] = sorted(str(path) for path in missing - mapped.keys())
            if report['notDetected']:
                Archive.json(report_path, report)
                raise ValueError('原生检测未覆盖所选源文件。详见 migration.json，尚未执行导入')
            for digest, source in unique.items():
                with source.open('rb') as file:
                    if hashlib.file_digest(file, 'sha256').hexdigest() != digest:
                        raise ValueError(f'源会话在备份后发生变化，请关闭会话后再试：{source}')
            report['nativeResult'] = []
            if selections:
                native = codex.call(Codex.IMPORT, {'migrationItems': selections, 'migrationSource': Codex.SOURCE,
                                                   'source': 'mindcore'})
                import_id = native['importId']
                report['importId'] = import_id
                Archive.json(report_path, report)
                result = codex.wait(lambda msg: msg.get('method') == Codex.COMPLETED
                                    and msg['params']['importId'] == import_id, Codex.COMPLETED)['params']
                report['nativeResult'] = result['itemTypeResults']
            Archive.json(report_path, report)
        failed = False
        for result in report['nativeResult']:
            failed |= bool(result['failures'])
            for row in result['successes']:
                if row['source'] and row['target']:
                    mapped[cls.path(row['source'])] = row
        failure = failed or mapped.keys() != wanted
        for source in sorted(mapped.keys() & wanted):
            row = mapped[source]
            thread = str(UUID(row['target']))
            source_record = next(record for record in records if Path(record['source']).resolve() == source)
            details = {'source': str(source), 'sha256': source_record['sha256'], 'threadId': thread,
                       'title': row['title'], 'project': row['cwd'], 'alreadyImported': source in missing}
            report['sessions'].append(details)
            Archive.json(report_path, report)
            try:
                details.update(cls.verify(args, thread, project, run / 'codex' / thread, convert=True,
                                          source=Path(source_record['copy'])))
                failure |= details['matchedInOrder'] != details['sourceTextBlocks'] or bool(details['invalidJsonlLines'])
                print(f"{thread} 轮次 {details['turns']}，项目 {details['items']}，正文 {details['matchedInOrder']}/{details['sourceTextBlocks']}")
            except (OSError, ValueError, KeyError, RpcError, subprocess.SubprocessError) as error:
                details['error'] = str(error)
                failure = True
            Archive.json(report_path, report)
        return int(failure)

    @staticmethod
    def normalize(items):
        return [(entry['turnId'], {key: value for key, value in entry['item'].items()
                                  if key not in {'id', 'startedAtMs', 'completedAtMs'}}) for entry in items]

    @classmethod
    def verify(cls, args, thread, project, backup, convert=False, source=None):
        legacy = None
        with Codex(args.codex_home, args.timeout) as codex:
            metadata = codex.read(thread)
            if project and not cls.same(metadata['cwd'], project):
                raise ValueError('Codex 会话的工作目录与来源项目不同')
            if metadata['historyMode'] == 'legacy' and convert:
                if metadata['status']['type'] == 'active' or not metadata['path']:
                    raise ValueError('会话正在运行或缺少 rollout 路径，待空闲后重试')
                legacy = codex.read(thread, turns=True)['turns']
                rollout = Codex.rollout_path(args.codex_home, metadata['path'])
                Archive.clone(rollout, backup / rollout.name)
                Archive.json(backup / 'thread.json', metadata)
        if legacy is not None:
            command = [codex.cli, 'migrate-rollouts', '--thread', thread, '--json']
            for name, flags, expected in (('inspect', [], 'eligible'), ('apply', ['--apply'], 'migrated')):
                process = subprocess.run(command + flags, env=codex.env, capture_output=True,
                                         timeout=args.timeout, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                report = json.loads(process.stdout.decode('utf-8'))
                Archive.json(backup / f'{name}.json', report)
                outcomes = {row['thread_id']: row['status'] for row in report['outcomes']}
                if process.returncode or outcomes != {thread: expected}:
                    raise ValueError(f'Codex 分页转换未完成，状态 {outcomes.get(thread)}，详见备份目录')
        with Codex(args.codex_home, args.timeout) as codex:
            current = codex.read(thread)
            if current['historyMode'] != 'paginated':
                raise ValueError(f'会话仍为 {current["historyMode"]}。请检查转换结果与写入锁')
            turns, items, turn_pages, item_pages = codex.history(thread, args.page_size)
        if (current['id'], current['name'], current['cwd'], current['projectId']) != (
                metadata['id'], metadata['name'], metadata['cwd'], metadata['projectId']):
            raise ValueError('会话 ID、标题或项目关联发生变化')
        if legacy is not None:
            reference = [{'turnId': turn['id'], 'item': item} for turn in legacy for item in turn['items']]
            if ([turn['id'] for turn in legacy] != [turn['id'] for turn in turns]
                    or cls.normalize(reference) != cls.normalize(items)):
                raise ValueError('转换前后正文或项目顺序存在差异，原 rollout 已保存')
        data = {'threadId': thread, 'turns': len(turns), 'items': len(items),
                'turnPages': turn_pages, 'itemPages': item_pages,
                'firstTurn': turns[0]['id'] if turns else None, 'lastTurn': turns[-1]['id'] if turns else None}
        if source:
            data.update(Archive.compare(source, items))
        return data

    @classmethod
    def repair(cls, args):
        backup = cls.run_dir(args)
        result = cls.verify(args, args.thread, None, backup, convert=True)
        Archive.json(backup / 'verification.json', result)
        print(f"{args.thread} 分页读取通过，{result['turns']} 轮，{result['items']} 项")
        return 0


class PortableMigration:
    TARGETS = (*CLIENTS, *PROFILE_TARGETS, *MANUAL_TARGETS)
    SOURCES = (*CLIENTS, *PROFILE_TARGETS, *READ_ONLY)
    RETURN_ADAPTERS = {'dsh': DshSession, 'kimi': KimiSession, 'agy': AgySession, 'grok': GrokSession,
                       'gemini': GeminiSession, 'aider': AiderSession, 'void': VoidHistory, 'zcode': ZCodeHistory,
                       'workbuddy': WorkBuddyHistory, 'grok-app': GrokAppHistory}
    FILE_ADAPTERS = RETURN_ADAPTERS
    SESSION_HOMES = {'aider': ('MINDSKIFF_AIDER_HOME', '.mindskiff/aider'),
                     'dsh': ('DSH_HOME', '.dsh'), 'kimi': ('KIMI_CODE_HOME', '.kimi-code'),
                     'agy': ('AGY_HOME', '.gemini/antigravity-cli'), 'grok': ('GROK_HOME', '.grok')}

    @classmethod
    def session_home(cls, kind, override):
        if kind == 'grok-app':
            return GrokAppHistory.writable_home(override)
        if kind == 'workbuddy':
            return WorkBuddyHistory.writable_home(override)
        if kind == 'zcode':
            return ZCodeHistory.writable_home(override)
        if kind == 'void':
            if not override:
                raise ValueError('写入 Void 需要用 --target-home 指定已关闭的独立配置目录')
            return VoidHistory.writable_home(override)
        if kind == 'agy-desktop':
            return AgySession.desktop_home(override)
        if kind == 'gemini':
            return (override or Path(os.environ.get('GEMINI_CLI_HOME') or Path.home()) / '.gemini').resolve()
        variable, folder = cls.SESSION_HOMES[kind]
        return (override or Path(os.environ.get(variable, Path.home() / folder))).resolve()

    @staticmethod
    def codex_source(home, session, timeout, *, profile=None):
        with Codex(home.resolve(strict=True), timeout, profile=profile) as codex:
            thread = codex.read(str(UUID(session)))
        if thread['status']['type'] == 'active' or not thread['path']:
            raise ValueError('Codex 会话正在运行或缺少本地历史文件')
        return Codex.rollout_path(home, thread['path']), Path(thread['cwd']), thread.get('name')

    @classmethod
    def source(cls, args):
        provider = SessionFlow.FORMATS[args.provider]
        if provider == 'gemini-takeout':
            if not args.source_file or args.source_file.suffix.lower() != '.json' or not args.takeout_chat:
                raise ValueError('Gemini App 需要 --source-file MyActivity.json 和 --takeout-chat 聊天ID')
            if args.native_session:
                raise ValueError('Gemini App 仅用 --takeout-chat 指定聊天 ID')
        elif getattr(args, 'takeout_chat', None) is not None:
            raise ValueError('--takeout-chat 仅用于 Gemini App')
        if provider == 'grok-bot-cache':
            if not args.source_home or not args.session or args.native_session or args.source_file:
                raise ValueError('Grok Bot 需要 --source-home 指定 sand-client-persistence 目录和 --session 指定侧栏 ID')
            return args.source_home, None, None
        if provider == 'trae-export' and (not args.source_file or args.source_file.suffix.lower() != '.json'):
            raise ValueError('TRAE IDE 需要 --source-file 指定的 VS Code Chat 导出文件（如 chat.json）')
        if args.source_file:
            if args.provider == 'claude-desktop' and args.source_file.suffix.lower() == '.json':
                return ClaudeSession.desktop_source(args.source_file, args.claude_home)
            return args.source_file, None, None
        if args.native_session:
            raise ValueError('--native-session 用于指定源文件内的 ID；直接按会话 ID 读取请使用 --session')
        if args.thread and provider != 'codex':
            raise ValueError('--thread 用于 Codex；其他本地 Agent 请用 --session')
        session = args.session or args.thread
        home = args.source_home
        if provider == 'cursor':
            from cursor_history import CursorHistory
            args.cursor_assets = {}
            return CursorHistory.source(home or Path(os.environ['APPDATA']) / 'Cursor', session,
                                        assets=args.cursor_assets)
        if provider == 'void':
            return VoidHistory.source(home or Path(os.environ['APPDATA']) / 'Void', session)
        if provider == 'zcode':
            return ZCodeHistory.source(home or Path.home() / '.zcode', session)
        if provider == 'workbuddy':
            return WorkBuddyHistory.source(home or Path.home() / '.workbuddy', session)
        if provider == 'grok-app':
            return GrokAppHistory.source(home or GrokAppHistory.default_home(), session, paired=bool(home))
        if provider == 'grok-agents':
            from grok_agents_history import GrokAgentsHistory
            return GrokAgentsHistory.source(cls.session_home('grok', home), session)
        if args.provider == 'agy-desktop':
            return AgySession.source(cls.session_home('agy-desktop', home), session)
        if provider == 'codex':
            return cls.codex_source(home or args.codex_home, session, args.timeout)
        if provider == 'claude':
            claude_home = args.claude_home or ClaudeSession.home()
            if args.provider == 'claude-desktop':
                return ClaudeSession.desktop_by_id(claude_home, session, home)
            return ClaudeSession.source(home or claude_home, session)
        if provider in cls.FILE_ADAPTERS:
            return cls.FILE_ADAPTERS[provider].source(cls.session_home(provider, home), session)
        if provider == 'opencode':
            project = args.project or Path.cwd()
            args.original_opencode_db = None if home else OpenCodeSession.database(project, args.opencode_cli)
            raw = OpenCodeSession.export_session(home, project, session, args.opencode_cli,
                                                 args.original_opencode_db)
            export = json.loads(raw)
            info = export['info']
            location = info.get('location') or export.get('location') or {}
            directory = location.get('directory') or info.get('directory')
            return raw.encode('utf-8'), Path(directory) if directory else None, info.get('title')
        raise ValueError('Claude Chat 需要通过 --source-file 指定隐私导出文件')

    @staticmethod
    def project_mapping(args, source_project, data, run):
        roots = []
        if SessionFlow.FORMATS[args.provider] == 'codex':
            with (run / 'source' / data['raw_file']).open('rb') as stream:
                for line in stream:
                    if not line.strip():
                        continue
                    event = json.loads(line)
                    if event.get('type') == 'session_meta':
                        meta = event.get('payload', {})
                        if not source_project and meta.get('cwd'):
                            source_project = Path(meta['cwd'])
                        for key in ('runtime_workspace_roots', 'workspace_roots'):
                            if isinstance(meta.get(key), list):
                                roots.extend(Path(p) for p in meta[key] if isinstance(p, str) and p)
                        break
        elif args.provider == 'grok-agents':
            from grok_agents_history import GrokAgentsHistory
            roots.extend(GrokAgentsHistory.workspace_paths(run / 'source' / data['raw_file']))
        roots.extend(getattr(args, 'root', None) or [])
        if source_project:
            roots.insert(0, source_project)
        roots = list(dict.fromkeys(root.resolve() for root in roots))
        project = args.project or source_project
        if not project and len(roots) == 1:
            project = roots[0]
        if not project or not project.is_dir():
            raise ValueError('缺少唯一可用的工作目录，请用 --project 明确指定主目录')
        project = project.resolve()
        extra = [str(root) for root in roots if project != root]
        if extra:
            print(f'本次仅登记 {project}，另有 {len(extra)} 个目录仅保留在回执中，未扩大访问权限')
        return project, {'primary': str(project), 'sourceCwd': str(source_project.resolve()) if source_project else None,
                         'sourceRoots': list(map(str, roots)), 'unmounted': extra}

    @classmethod
    def send(cls, args):
        context = args.target in context_handoff.TARGETS
        if context != bool(getattr(args, 'manual_context', False)):
            raise ValueError('Gemini App、Grok Bot 和 TRAE SOLO 只准备本地交接材料，请明确指定 --manual-context。其他目标请省略该选项')
        if context:
            if args.target_home or args.model:
                raise ValueError('手动交接材料不指定目标目录或续聊模型')
            if args.compact == 'after' and args.compact_provider != 'opencode-go':
                raise ValueError('手动交接目标暂无原生压缩接口，请明确选择 --compact-provider opencode-go 和 --compact-model')
            if args.context_window is None:
                args.context_window = 32768
        if args.target == 'trae-ide':
            if not getattr(args, 'manual_chat_file', False):
                raise ValueError('TRAE IDE 仅能准备手动导入的 VS Code Chat 文件，请明确指定 --manual-chat-file')
            if args.target_home or args.model:
                raise ValueError('TRAE IDE 手动文件无需目标目录和续聊模型')
            if args.compact == 'after' and args.compact_provider != 'opencode-go':
                raise ValueError('TRAE IDE 暂无原生摘要接口，请明确选择 --compact-provider opencode-go 和 --compact-model')
        elif getattr(args, 'manual_chat_file', False):
            raise ValueError('--manual-chat-file 仅用于 --to trae-ide')
        if args.target in TEXT_PAIR_TARGETS:
            label = 'Grok Build IDE' if args.target == 'grok-ide' else 'Agents Window'
            if args.model:
                raise ValueError(f'{label} 迁入不能指定模型')
            if args.target == 'grok-agents' and getattr(args, 'compact', 'none') != 'none':
                from grok_agents_return import prepare_import
                prepare_import(getattr(args, 'target_home', None))
            if getattr(args, 'compact', 'none') == 'after' and getattr(args, 'compact_provider', 'native') != 'opencode-go':
                raise ValueError(f'{label} 暂无原生摘要接口，请显式选择 --compact-provider opencode-go 和 --compact-model')
        if args.target == 'zcode':
            cls.session_home('zcode', args.target_home)
            ZCodeHistory.selection(args.model)
        if args.target in ('void', 'workbuddy', 'grok-app'):
            cls.session_home(args.target, args.target_home)
        opencode_modes = ('opencode', 'opencode-desktop')
        if args.target in opencode_modes:
            # Reject an unusable continuation model before paying for a summary.
            OpenCodeSession.selection(args.model)
        if args.target in opencode_modes or (args.provider in opencode_modes and not args.source_file):
            desktop = 'opencode-desktop' in (args.provider, args.target)
            args.opencode_cli = Path(OpenCodeSession.executable(args.opencode_cli, desktop))
        source, source_project, source_title = cls.source(args)
        run = Migration.run_dir(args)
        if isinstance(source, Path):
            parent = None
            if SessionFlow.FORMATS[args.provider] == 'codex' and not args.source_file:
                def parent(sid):
                    path, _, _ = cls.codex_source(args.source_home or args.codex_home, sid, args.timeout)
                    return SessionFlow.read(path, args.provider)[0]
            hint = args.takeout_chat if args.provider == 'gemini-app' else args.native_session
            if args.provider == 'grok-bot':
                hint = args.session
                print('Grok Bot 只迁出本机缓存的文字，可能缺少早期消息。附件、组件及事件只随源记录归档。', file=sys.stderr)
            data = SessionFlow.capture(source.resolve(strict=True), args.provider, run / 'source',
                                       hint, codex_parent=parent)
        else:
            data = SessionFlow.capture_raw(source, args.provider, run / 'source',
                                           owned_assets=getattr(args, 'cursor_assets', None))
        ide_state = None
        if args.provider == 'grok-ide':
            from cursor_archive import state_report
            ide_state = (state_report(args.cursor_assets) if getattr(args, 'cursor_assets', None)
                         else {'blobCount': 0, 'issues': {'snapshot-only': 1}})
            if ide_state['issues']:
                print('Grok Build IDE 原生状态不完整，仅迁出可读内容。原因 ' +
                      ', '.join(ide_state['issues']), file=sys.stderr)
        if data['invalid_lines']:
            raise ValueError('源文件有无法解析的记录，原文件已保存在本次操作目录')
        project, mapping = cls.project_mapping(args, source_project, data, run)
        if args.target == 'grok-ide' and getattr(args, 'compact', 'none') != 'none':
            from cursor_return import prepare_import
            prepare_import(args.target_home, project)
        title = args.title or source_title or f"{data['provider']} · {data['native_session_id']}"
        identity_provider = 'kimi-code' if data['provider'] == 'kimi-desktop' else data['provider']
        rows = data['records']
        identity_parts = [identity_provider, data['native_session_id'], data['raw_sha256'], str(project)]
        source_format = SessionFlow.FORMATS[identity_provider]
        if data.get('lineage'):
            identity_parts.append(cls.history_digest(data['lineage']))
            identity_parts.append(cls.history_digest(rows))
        elif source_format in {'codex', 'kimi', 'claude', 'dsh', 'trae-export'}:
            wire = run / 'source' / data['raw_file']
            _, earlier_rows, _, _ = SessionFlow.parse(source_format, wire.read_bytes(), data['native_session_id'],
                                                      legacy=source_format != 'codex',
                                                      codex_version=SessionFlow.CODEX_BEFORE_SUMMARY_MERGE)
            earlier_rows = SessionFlow.portable_rows(source_format, earlier_rows)
            if rows != earlier_rows:
                # Earlier imports keep their original history when the projection changes.
                identity_parts.append(cls.history_digest(rows))
        if args.target == 'zcode' and getattr(args, 'compact', 'none') != 'none':
            # Check the native schema before starting a billable summary.
            ZCodeHistory.prepare(args.target_home, args.model)
        if args.target == 'grok-app' and getattr(args, 'compact', 'none') != 'none':
            GrokAppHistory.target_project(GrokAppHistory.writable_home(args.target_home), project)
        rows, compaction = Compaction.project(args, data, run)
        if compaction:
            identity_parts.extend([compaction['mode'], cls.history_digest(rows)])
        identity = json.dumps(identity_parts, ensure_ascii=False)
        if context:
            home = None
            result = context_handoff.prepare(run, args.target, rows, args.context_window - args.reserve_tokens)
            print(f"已生成 {result['path']}。共 {len(rows)} 条明文记录，{result['contextBytes']} 字节。未上传或创建远端会话。")
            print("请核对问答和摘要中有无敏感内容，仅将检查过的 context.txt 作为新聊天的参考材料。")
            print(f"首问请发送「{result['openingPrompt']}」")
        elif args.target == 'trae-ide':
            from trae_history import TraeHistory
            home = None
            raw = TraeHistory.encode(rows, identity + ':' + run.name)
            handle, checked, _, invalid = TraeHistory.parse(raw)
            def content(items):
                return [(r['kind'], r['role'], r['text']) for r in items]
            if invalid or content(checked) != content(rows):
                raise ValueError('TRAE IDE 交接文件的问答顺序或内容不符')
            path = run / 'chat.json'
            path.write_bytes(raw)
            result = {'sessionId': handle, 'path': str(path), 'textAndCompactRows': len(rows),
                      'delivery': 'manual-chat-file', 'requestIds': TraeHistory.request_ids(raw)}
            print(f'已生成 {path}，需在启用 VS Code Chat 的工作台手动导入。尚未创建桌面会话。')
        elif args.target == 'grok-agents':
            from grok_agents_return import import_rows
            session, folder = import_rows(args.target_home, project, rows, identity, title)
            home = args.target_home.resolve()
            summarized = rows[0]['kind'] == 'compact'
            result = {'sessionId': session, 'path': str(folder / 'session.sqlite'), 'targetHome': str(home),
                      'textAndCompactRows': len(rows), 'grokAgentsProjection':
                      'summary-and-complete-text-turns' if summarized else 'complete-text-turns-only'}
            prefix = '1 条上下文摘要，' if summarized else ''
            print(f'Agents Window 独立库会话 {session}，{prefix}{len(rows) // 2} 轮公开问答，窗口显示待验证')
        elif args.target == 'grok-ide':
            from cursor_return import import_rows
            session, path = import_rows(args.target_home, project, rows, identity, title)
            home = args.target_home.resolve()
            summarized = rows[0]['kind'] == 'compact'
            result = {'sessionId': session, 'path': str(path), 'targetHome': str(home), 'textAndCompactRows': len(rows),
                      'grokIdeProjection': 'summary-and-complete-text-turns' if summarized else 'complete-text-turns-only'}
            prefix = '1 条上下文摘要，' if summarized else ''
            print(f'Grok Build IDE 独立库会话 {session}，{prefix}{len(rows) // 2} 轮公开问答，窗口显示待验证')
        elif args.target in ('codex', 'codex-desktop'):
            home = (args.target_home or args.codex_home).resolve()
            if (args.model or '').startswith(Runner.GO_PREFIX):
                identity += ':mindcore_go'
            result = cls.import_codex(args, run, home, project, rows, identity, title)
        elif args.target in opencode_modes:
            home = args.target_home.resolve() if args.target_home else None
            database = None if home else OpenCodeSession.database(project, args.opencode_cli)
            session, path = OpenCodeSession.import_rows(home, project, rows, identity, title, args.model, run,
                                                        args.opencode_cli, database)
            result = {'sessionId': session, 'export': str(path), 'textAndCompactRows': len(rows)}
            if database:
                result['database'] = str(database)
            print(f'OpenCode 会话 {session}，{len(rows)} 项正文及压缩记录')
        elif args.target in ('kimi-code', 'kimi-desktop'):
            home = cls.session_home('kimi', args.target_home)
            session, path = KimiSession.import_rows(home, project, rows, identity, title)
            result = {'sessionId': session, 'path': str(path), 'textAndCompactRows': len(rows)}
            print(f'Kimi Code 会话 {session}，{len(rows)} 项正文及压缩记录')
        elif SessionFlow.FORMATS[args.target] in cls.FILE_ADAPTERS:
            kind = SessionFlow.FORMATS[args.target]
            desktop = args.target == 'agy-desktop'
            home = cls.session_home('agy-desktop' if desktop else kind, args.target_home)
            options = {'desktop': True} if desktop else {}
            if kind == 'zcode':
                options['model'] = args.model
            session, path = cls.FILE_ADAPTERS[kind].import_rows(home, project, rows, identity, title, **options)
            result = {'sessionId': session, 'path': str(path), 'textAndCompactRows': len(rows)}
            if kind == 'grok-app':
                result['agentSessionId'] = GrokAppHistory.entry(home, session)['agentSessionId']
            print(f'{args.target} 会话 {session}，{len(rows)} 项正文及压缩记录')
        else:
            home = args.target_home or ClaudeSession.home()
            session, path = ClaudeSession.import_rows(home.resolve(), project, rows, identity, title)
            result = {'sessionId': session, 'path': str(path), 'textAndCompactRows': len(rows)}
            if args.target == 'claude-desktop':
                result['resumeUrl'] = f'claude://resume?session={session}'
                print(f'Desktop Code 会话已准备，打开 {result["resumeUrl"]} 完成客户端接入')
            else:
                print(f'Claude Code 会话 {session}，{len(rows)} 项正文及压缩记录')
        receipt = {**result, 'provider': args.target, 'projectMapping': mapping,
                   'sourceProvider': args.provider, 'sourceSessionId': data['native_session_id']}
        if ide_state is not None:
            receipt['grokIdeState'] = ide_state
        if args.provider == 'grok-agents':
            from grok_agents_return import state_report
            receipt['grokAgentsState'] = state_report(
                None if args.source_file else args.source_home, data['native_session_id'])
            if receipt['grokAgentsState']['issues']:
                print('Agents Window 未提供可写的独立原生状态，本次仅迁出。', file=sys.stderr)
        if args.target == 'zcode':
            receipt['zcodeModelSelection'] = ZCodeHistory.selection(args.model)
            print('ZCode 模型已登记，推理级别 high' if args.model else '在 ZCode 中选择模型后才能续聊')
        if args.target == 'void':
            print('自定义模型请在 Void 高级设置中核实上下文窗口和输出预留，以免历史被截断')
            if not any(row['kind'] == 'message' and row.get('role') == 'user' for row in rows):
                receipt['voidUntitled'] = True
                print('在 Void 历史中打开 ""，首次提问后会显示问题标题')
        if args.model:
            receipt['requestedModel'] = args.model
        if compaction:
            receipt['compaction'] = compaction
            print(f"压缩 {compaction['mode']} · {compaction['agent']} / {compaction['provider']}，"
                  f"{len(data['records'])} 项原件保留，目标载入 {len(rows)} 项")
        cls.save_return_point(args, receipt, data, source, home, project, rows)
        if 'returnPoint' in receipt and mapping['sourceCwd']:
            receipt['returnPoint']['originalProject'] = mapping['sourceCwd']
        if args.target in ('kimi-code', 'kimi-desktop'):
            try:
                model = KimiSession.bind(home, project, session, path, args.model, args.timeout)
            except (AgentError, OSError, ValueError) as error:
                receipt['modelBindingFailed'] = True
                Archive.json(run / 'target.json', receipt)
                raise ValueError(f'Kimi 会话 {session} 已写入，原生模型绑定失败：{error}') from None
            if model:
                print(f'Kimi 已绑定模型 {model}')
        Archive.json(run / 'target.json', receipt)
        return 0

    @staticmethod
    def import_codex(args, run, target, project, rows, identity, title, *, staging=None, go_provider=None):
        # Codex's native detector looks at ~/.claude. Point it at an isolated staging home.
        root = staging or args.backup_dir.resolve() / 'staging'
        if go_provider is None:
            go_provider = (args.model or '').startswith(Runner.GO_PREFIX)
        home = root / '.claude'
        # The native importer discards assistant messages preceding its first
        # user turn. Keep the opening visible and distinct from the first question.
        opening = rows and rows[0]['role'] == 'assistant'
        if opening:
            note = SessionFlow.codex_opening(rows[0]['text'])
            rows = [SessionFlow.row('mindcore-opening', 'user', note), *rows]
            identity += ':codex-opening-v1'
        session, _ = ClaudeSession.import_rows(home, project, rows, identity, title)
        target.mkdir(parents=True, exist_ok=True)
        options = argparse.Namespace(action='import-codex', project=project, source_dir=None, session=session,
                                     go_provider=go_provider,
                                     backup_dir=run, codex_home=target, claude_home=home, detection_home=root,
                                     page_size=args.page_size, timeout=args.timeout)
        if Migration.migrate(options):
            raise ValueError('Codex 导入后的历史核对未通过，详见本次操作目录')
        report = next(run.glob('import-codex-*/migration.json'))
        result = json.loads(report.read_bytes())['sessions'][0]
        if opening:
            result['openingNote'] = note
            print('Codex 首轮包含 MindCore 导入说明，随后保留原助手开场白。')
        return result

    @staticmethod
    def history_digest(rows):
        return hashlib.sha256(json.dumps(rows, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()

    @classmethod
    def target_history(cls, receipt, locator, timeout, initial=False, opencode_cli=None, *, resume_profile=None,
                       continuation=None):
        resume = resume_profile is not None
        provider = receipt['provider']
        if receipt.get('delivery') == 'manual-context':
            return context_handoff.read_context(Path(receipt['path']).parent, receipt)[0]
        kind = SessionFlow.FORMATS[provider]
        session = receipt.get('sessionId') or receipt['threadId']
        home = Path(locator['targetHome']) if locator.get('targetHome') else None
        actual_project = None
        assets = {}
        if kind == 'grok-agents':
            from grok_agents_return import target_history
            raw = target_history(home, session, Path(locator['project']))
            hint = session
        elif kind == 'cursor':
            from cursor_archive import state_report
            from cursor_history import CursorHistory
            from cursor_return import independent
            if not independent(home):
                raise ValueError('请核对 Grok Build IDE 目标配置')
            raw, project, _ = CursorHistory.source(home, session, assets=assets)
            if (not project or project.resolve() != Path(locator['project'])
                    or state_report(assets)['issues']):
                raise ValueError('Grok Build IDE 目标项目已改变、仍在生成或会话状态不完整')
            hint = session
        elif kind in ('void', 'zcode', 'workbuddy', 'grok-app'):
            kwargs = {'active': True} if kind == 'grok-app' and resume else {}
            raw, actual_project, _ = cls.RETURN_ADAPTERS[kind].source(home, session, **kwargs)
            if kind == 'grok-app':
                snap = json.loads(raw)
                if not snap.get('cliSnapshot') or snap.get('agentSessionId') != receipt.get('agentSessionId'):
                    raise ValueError('Grok App 目标会话已失去原 CLI 关联')
            hint = session
        elif kind == 'opencode' and not initial:
            executable = opencode_cli or (Path(locator['opencodeCli']) if locator.get('opencodeCli') else None)
            raw = OpenCodeSession.export_session(
                home, Path(locator['project']), session, executable, locator.get('targetOpenCodeDb'),
                environment=Runner.environment(resume_profile) if resume else None,
            ).encode('utf-8')
            if resume:
                exported = json.loads(raw)
                info = exported['info']
                location = info.get('location') or exported.get('location') or {}
                actual_project = location.get('directory') or info.get('directory')
            hint = None
        else:
            if kind == 'codex':
                path, actual_project, _ = cls.codex_source(home, session, timeout, profile=resume_profile)
            elif resume:
                reader = ClaudeSession if kind == 'claude' else cls.FILE_ADAPTERS[kind]
                path, actual_project, _ = reader.source(home, session)
                if kind == 'aider':
                    AiderSession.verify_import_prefix(path)
                if kind != 'gemini' and path.resolve(strict=True) != Path(receipt['path']).resolve(strict=True):
                    raise ValueError('目标会话路径与迁移回执不一致')
            elif kind == 'gemini' and not initial:
                path, _, _ = GeminiSession.source(home, session)
            else:
                path = Path(receipt['export' if kind == 'opencode' else 'path'])
            raw, hint = SessionFlow.read(path, provider)
            if kind == 'codex' and resume:
                import codex_lineage
                def read_parent(parent_id):
                    parent, _, _ = cls.codex_source(home, parent_id, timeout, profile=resume_profile)
                    return SessionFlow.read(parent, provider)[0]
                raw, hint, _ = codex_lineage.resolve(raw, read_parent)
        if resume and (not actual_project or Path(actual_project).resolve(strict=True) != Path(locator['project'])):
            raise ValueError('目标会话的原生项目与迁移回执不一致')
        version = locator.get('claudeProjection', SessionFlow.CLAUDE_BEFORE_PLACEHOLDER_FILTER)
        codex_version = locator.get('codexProjection', SessionFlow.CODEX_BEFORE_ABORT_FILTER)
        native = SessionFlow.projection(raw, provider, hint, claude_version=version, codex_version=codex_version)
        if native['invalid_lines'] or native['native_session_id'] != session:
            raise ValueError('目标历史有无法解析的记录或会话 ID 不一致')
        if continuation is not None:
            # Keep the exact read used for the delta, even if the receiving client appends again.
            if kind == 'claude':
                assets = SessionFlow.claude_assets(path, provider, raw)
            continuation.update(raw=raw, provider=provider, owned_assets=assets, claude_version=version,
                                codex_version=codex_version,
                                native_hint=hint if kind in ('dsh', 'kimi', 'grok') else None)
        return native['records']

    @classmethod
    def can_return(cls, args, receipt, data, source):
        kind = SessionFlow.FORMATS[data['provider']]
        if kind not in ('codex', 'claude', 'opencode', 'cursor', 'grok-agents') and kind not in cls.RETURN_ADAPTERS:
            return False
        if kind == 'grok-agents' and receipt['grokAgentsState']['issues']:
            return False
        if kind == 'cursor':
            from cursor_return import independent
            if args.source_file or not independent(args.source_home) or receipt['grokIdeState']['issues']:
                return False
        if kind == 'void' and (args.source_file or not args.source_home or VoidHistory.is_default(args.source_home)):
            return False
        if kind == 'zcode' and (args.source_file or not ZCodeHistory.supports_return(args.source_home)):
            return False
        if kind == 'grok-app' and (args.source_file or not args.source_home or not json.loads(source).get('cliSnapshot')):
            return False
        if kind == 'workbuddy' and (args.source_file or not args.source_home or
                args.source_home.resolve().is_relative_to((Path.home() / '.workbuddy').resolve())):
            return False
        return True

    @classmethod
    def save_return_point(cls, args, receipt, data, source, home, project, projected=None):
        kind = SessionFlow.FORMATS[data['provider']]
        if receipt.get('delivery') == 'manual-context' and receipt['provider'] != 'gemini-app':
            return
        returning = cls.can_return(args, receipt, data, source)
        if not returning and receipt['provider'] not in (*Runner.DEFAULTS, 'agy-desktop'):
            return
        projected = data['records'] if projected is None else projected
        locator = {'project': str(project), 'rowCount': len(projected),
                   'originalSha256': data['raw_sha256']}
        if SessionFlow.FORMATS.get(receipt['provider']) == 'claude':
            locator['claudeProjection'] = SessionFlow.CLAUDE_PROJECTION
        if SessionFlow.FORMATS.get(receipt['provider']) == 'codex':
            locator['codexProjection'] = SessionFlow.CODEX_PROJECTION
        if 'compaction' in receipt:
            locator['originalRowCount'] = len(data['records'])
        if home:
            locator['targetHome'] = str(home.resolve())
        if receipt['provider'] in ('opencode', 'opencode-desktop') and receipt.get('database'):
            locator['targetOpenCodeDb'] = receipt['database']
        if args.opencode_cli:
            locator['opencodeCli'] = str(args.opencode_cli.resolve())
        if not returning:
            cls.seal_prefix(args, receipt, locator, projected, 'resumePoint')
            return
        if kind == 'codex' and not args.source_file:
            locator['originalCodexHome'] = str((args.source_home or args.codex_home).resolve())
        if kind == 'opencode':
            if args.source_home:
                locator['originalOpenCodeHome'] = str(args.source_home.resolve())
            elif getattr(args, 'original_opencode_db', None):
                locator['originalOpenCodeDb'] = str(args.original_opencode_db)
        if kind == 'claude':
            claude_home = (args.source_home or args.claude_home or ClaudeSession.home()).resolve()
            desktop_index = (args.provider == 'claude-desktop' and args.source_file
                             and args.source_file.suffix.lower() == '.json')
            if (not args.source_file or desktop_index
                    or source.resolve().parent.parent == claude_home / 'projects'):
                locator['originalFile'] = str(source.resolve())
        if kind == 'grok-agents':
            from grok_agents_return import SESSIONS, DATABASE
            root = args.source_home.resolve()
            locator['originalGrokAgentsHome'] = str(root)
            locator['originalFile'] = str(root / SESSIONS / data['native_session_id'] / DATABASE)
            locator['deltaCondition'] = 'complete-text-turns-only'
        elif kind == 'cursor':
            from cursor_return import DB
            locator['originalCursorHome'] = str(args.source_home.resolve())
            locator['originalFile'] = str(args.source_home.resolve() / DB)
            locator['deltaCondition'] = 'complete-text-turns-only'
        elif kind == 'zcode':
            source_home = args.source_home.resolve()
            locator['originalZcodeHome'] = str(source_home)
            locator['originalFile'] = str(source_home / 'cli' / 'db' / 'db.sqlite')
        elif kind == 'void':
            source_home = args.source_home.resolve()
            locator['originalVoidHome'] = str(source_home)
            locator['originalFile'] = str(source_home / 'User' / 'globalStorage' / 'state.vscdb')
        elif kind == 'grok-app':
            source_home = GrokAppHistory.writable_home(args.source_home)
            locator['originalGrokAppHome'] = str(source_home)
            locator['originalFile'] = str(source_home / 'sessions' / data['native_session_id'] / 'messages.json')
        elif kind == 'workbuddy':
            source_home = WorkBuddyHistory.writable_home(args.source_home)
            locator['originalWorkBuddyHome'] = str(source_home)
            locator['originalFile'] = str(WorkBuddyHistory.path(source_home, data['native_session_id']))
        elif kind in cls.RETURN_ADAPTERS:
            folder = {'agy': 'conversations', 'gemini': 'tmp', 'aider': 'projects'}.get(kind, 'sessions')
            source_home = cls.session_home('agy-desktop' if args.provider == 'agy-desktop' else kind, args.source_home)
            root = source_home / folder
            if not args.source_file or source.resolve().is_relative_to(root) or kind == 'aider':
                locator['originalFile'] = str(source.resolve())
            if kind == 'aider':
                locator['originalAiderHome'] = str(source_home)
            if kind == 'gemini' and not args.source_file:
                locator['originalGeminiHome'] = str(source_home)
        cls.seal_prefix(args, receipt, locator, projected, 'returnPoint')

    @classmethod
    def seal_prefix(cls, args, receipt, locator, projected, field):
        try:
            prefix = cls.target_history(receipt, locator, args.timeout, initial=True)[:locator['rowCount']]
            keys = ('kind', 'role', 'text')
            if ([tuple(row[key] for key in keys) for row in prefix]
                    != [tuple(row[key] for key in keys) for row in projected]):
                raise ValueError('目标会话的起始正文和压缩段与迁出的内容不一致')
        except (OSError, ValueError, KeyError, RpcError, subprocess.SubprocessError) as error:
            if field == 'resumePoint':
                print(f'无法按回执续聊，{error}', file=sys.stderr)
            else:
                print(f'自动回迁不可用：{error}。可用续聊前后的快照执行回迁。', file=sys.stderr)
            return
        locator['prefixSha256'] = cls.history_digest(prefix)
        receipt[field] = locator

    @classmethod
    def verify_prefix(cls, records, locator):
        length = locator['rowCount']
        if type(length) is not int or length < 1 or len(records) < length or (
                cls.history_digest(records[:length]) != locator['prefixSha256']):
            raise ValueError('目标会话的起始历史与迁出时不一致，操作已停止')
        return length

    @classmethod
    def automatic_delta(cls, args, source):
        receipt = json.loads((args.migration / 'target.json').read_bytes())
        locator = receipt.get('returnPoint')
        if not locator:
            raise ValueError('本次迁移缺少自动回迁起点，请用 --original、--foreign-start 和 --returned')
        if (locator['originalSha256'] != source['raw_sha256']
                or locator.get('originalRowCount', locator['rowCount']) != len(source['records'])):
            raise ValueError('迁移记录与原会话快照不一致')
        if getattr(args, 'takeout_chat', None) and receipt['provider'] != 'gemini-app':
            raise ValueError('--takeout-chat 只能用于从 Gemini App 回迁')
        args.continuation = {'provider': receipt['provider']}
        if receipt['provider'] == 'gemini-app':
            records, args.continuation['raw'] = context_handoff.takeout_history(
                args.migration, receipt, args.chat_export, args.takeout_chat)
            args.continuation['native_hint'] = args.takeout_chat
        elif receipt['provider'] == 'trae-ide':
            records, args.continuation['raw'] = cls.chat_delta_source(args, receipt)
        else:
            if getattr(args, 'chat_export', None):
                raise ValueError('--chat-export 仅用于 TRAE IDE 或 Gemini App 手动交接后的回迁')
            records = cls.target_history(receipt, locator, args.timeout, opencode_cli=args.opencode_cli,
                                         continuation=args.continuation)
        length = cls.verify_prefix(records, locator)
        if receipt['provider'] == 'gemini-app' and len(records) > length:
            context_handoff.bind_chat(args.migration, args.takeout_chat)
        original_file = locator.get('originalFile') or locator.get('originalClaudeFile')
        if not args.original_file and locator.get('originalGeminiHome'):
            original_file, _, _ = GeminiSession.source(Path(locator['originalGeminiHome']), source['native_session_id'])
        if not args.original_file and original_file:
            args.original_file = Path(original_file)
        if not args.codex_home and locator.get('originalCodexHome'):
            args.codex_home = Path(locator['originalCodexHome'])
        if not args.opencode_cli and locator.get('opencodeCli'):
            args.opencode_cli = Path(locator['opencodeCli'])
        if not args.opencode_home and locator.get('originalOpenCodeHome'):
            args.opencode_home = Path(locator['originalOpenCodeHome'])
        args.original_opencode_db = locator.get('originalOpenCodeDb')
        return {'format': SessionFlow.HANDOFF, 'records': records[length:],
                'resume': {'agent': source['provider'], 'session_id': source['native_session_id']}}

    @staticmethod
    def chat_delta_source(args, receipt):
        from trae_history import TraeHistory
        path = getattr(args, 'chat_export', None)
        if not path or path.suffix.lower() != '.json':
            raise ValueError('请用 --chat-export 指定从 TRAE IDE 续聊后重新导出的 JSON 文件')
        initial = args.migration / 'chat.json'
        if receipt.get('delivery') != 'manual-chat-file' or initial.resolve() == path.resolve():
            raise ValueError('请保留交接原件，另存并选择续聊后的导出文件')
        original, _ = SessionFlow.read(initial, 'trae-ide')
        TraeHistory.parse(original, receipt['sessionId'])
        sent = TraeHistory.request_ids(original)
        raw, _ = SessionFlow.read(path, 'trae-ide')
        received = TraeHistory.request_ids(raw, require_complete=True)
        if not sent or sent != receipt.get('requestIds') or received[:len(sent)] != sent:
            raise ValueError('TRAE IDE 导出的请求 ID 与交接文件不一致，回迁已停止')
        _, rows, _, invalid = TraeHistory.parse(raw)
        summary_count = int(bool(rows) and rows[0]['kind'] == 'compact')
        turns = rows[summary_count:]
        if invalid or len(turns) != 2 * (len(received) - summary_count) or any(
                row['role'] != ('user', 'assistant')[i % 2] for i, row in enumerate(turns)):
            raise ValueError('TRAE IDE 续聊导出中有缺失或不完整的问答，回迁已停止')
        return rows, raw

    @staticmethod
    def return_directory(args):
        run = Migration.run_dir(args)
        material = getattr(args, 'continuation', None)
        if material is None:
            return run, {}
        folder = run / 'continuation'
        snapshot = SessionFlow.capture_raw(output=folder, **material)
        checked = SessionFlow.verify(folder / 'session.json')
        if checked['invalid_lines'] or checked['raw_sha256'] != snapshot['raw_sha256']:
            raise ValueError('接手端快照无法核对，未写回来源')
        return run, {'continuation': {'snapshot': 'continuation/session.json',
                                     'provider': checked['provider'], 'sessionId': checked['native_session_id'],
                                     'rawSha256': checked['raw_sha256']}}

    @classmethod
    def return_history(cls, args):
        if args.migration:
            args.original = args.migration / 'source' / 'session.json'
        source = SessionFlow.verify(args.original)
        provider = SessionFlow.FORMATS[source['provider']]
        if getattr(args, 'codex_visible_copy', False) and provider != 'codex':
            raise ValueError('--codex-visible-copy 只适用于从 Codex 迁出的会话')
        visible = getattr(args, 'codex_visible_turns', False)
        if visible and provider != 'codex':
            raise ValueError('--codex-visible-turns 只适用于从 Codex 迁出的会话')
        if provider not in ('codex', 'claude', 'opencode', 'cursor', 'grok-agents') and provider not in cls.RETURN_ADAPTERS:
            raise ValueError('此来源尚未支持写回原会话，支持情况见 matrix')
        if source['invalid_lines']:
            raise ValueError('来源存在无法解析的记录，请检查快照')
        if args.migration:
            delta = cls.automatic_delta(args, source)
        else:
            delta = SessionFlow.transfer(args.original, args.foreign_start, args.returned)
        if not delta['records']:
            print('外部会话没有新增正文或压缩记录')
            return 0
        if visible:
            import codex_turns
            if any(row['kind'] != 'message' for row in delta['records']):
                raise ValueError('Codex 显示轮次仅支持完整问答，增量含压缩事件')
            codex_turns.groups(cls.codex_messages(delta))
        if getattr(args, 'destination', 'original') == 'new':
            return cls.return_branch(args, source, provider, delta)
        if provider not in ('codex', 'opencode') and not args.original_file:
            raise ValueError('请通过 --original-file 指定原会话的本地日志')
        if provider == 'dsh' and source['raw_file'] != 'native.jsonl.zstd':
            raise ValueError('回迁 DSH 需要原生 v4 Zstandard 日志的迁出快照')
        run, archive = cls.return_directory(args)
        original = args.original.with_name(source['raw_file']).read_bytes()
        session = delta['resume']['session_id']
        from migration_resume import return_binding
        binding = {**archive, **return_binding(args, source, delta)}
        if provider == 'opencode':
            rows = delta['records']
            delivery = OpenCodeSession.return_rows(args.opencode_home, original, session, rows, run, args.timeout,
                                                   args.opencode_cli, getattr(args, 'original_opencode_db', None))
            Archive.json(run / 'target.json', {**binding, 'sessionId': session, 'modelContextRows': len(rows),
                                               'delivery': delivery,
                                               'previousHistorySha256': source['raw_sha256']})
            state = '已入队，原会话下次发言时载入' if delivery['state'] == 'queued' else '已载入原会话历史'
            print(f'原 OpenCode 会话 {session} 的 {len(rows)} 项续聊记录{state}')
            return 0
        if provider in ('cursor', 'grok-agents'):
            if provider == 'cursor':
                from cursor_return import return_original
                path = return_original(args.original_file, args.original, session, delta['records'], run)
                label = 'Grok Build IDE'
            else:
                from grok_agents_return import return_original
                path = return_original(args.original_file, original, session, delta['records'], run)
                label = 'Agents Window'
            Archive.json(run / 'target.json', {**archive, 'sessionId': session, 'path': str(path),
                                               'textAndCompactRows': len(delta['records']),
                                               'previousHistorySha256': source['raw_sha256']})
            print(f'{label} 原会话 {session} 已核对 {len(delta["records"]) // 2} 轮续聊')
            return 0
        if provider in cls.RETURN_ADAPTERS:
            rows = delta['records']
            path = cls.RETURN_ADAPTERS[provider].return_rows(args.original_file, original, session, rows, run)
            Archive.json(run / 'target.json', {**binding, 'sessionId': session, 'path': str(path), 'textAndCompactRows': len(rows),
                                               'previousHistorySha256': source['raw_sha256']})
            print(f'原会话 {session} 已收到 {len(rows)} 项续聊记录')
            return 0
        session = str(UUID(session))
        if provider == 'claude':
            return cls.return_to_claude(args.original_file, run, original, session, delta['records'], binding)
        home = args.codex_home or Path(os.environ.get('CODEX_HOME', Path.home() / '.codex'))
        args.codex_home = home.resolve(strict=True)
        return cls.return_to_codex(args, run, original, session, delta, source['raw_sha256'], binding)

    @classmethod
    def return_branch(cls, args, source, provider, delta):
        from session_branch import branch
        locator = (json.loads((args.migration / 'target.json').read_bytes())['returnPoint']
                   if args.migration else {})
        project = args.project or locator.get('originalProject') or locator.get('project')
        if not project or not Path(project).is_dir():
            raise ValueError('回新会话需要可用的原项目目录或 --project')
        project = Path(project).resolve()
        run, archive = cls.return_directory(args)
        rows = delta['records']
        origin = source['native_session_id']
        if provider == 'codex':
            if getattr(args, 'codex_visible_copy', False):
                result = cls.codex_visible_copy(args, source, delta, run, project)
            else:
                result = cls.fork_codex(args, source, delta, run, project)
        elif provider == 'opencode':
            if not args.branch_model or not args.allow_projection:
                raise ValueError('OpenCode 新分支需要 --branch-model provider/model 和 --allow-projection')
            home = args.branch_home or args.opencode_home
            identity = cls.history_digest([source['raw_sha256'], rows, str(project), args.branch_model])
            database = None if home else getattr(args, 'original_opencode_db', None)
            session, export = OpenCodeSession.import_rows(home, project, source['records'] + rows, identity,
                f'MindSkiff branch {origin}', args.branch_model, run, args.opencode_cli, database)
            result = {'sessionId': session, 'export': str(export), 'retention': 'portable-row projection'}
        else:
            result = branch(args, source, rows, run, project)
        result.update(provider=source['provider'], sourceSessionId=origin, destination='new',
                      originalSha256=source['raw_sha256'], deltaRows=len(rows), project=str(project))
        from migration_resume import return_binding
        result.update(return_binding(args, source, delta, branch=result))
        result.update(archive)
        Archive.json(run / 'target.json', result)
        if result.get('returnMethod') == 'codex-visible-copy':
            print(f"Codex 公开历史副本 {result['threadId']}，已核对 {result['verifiedPublicRows']} 条记录。签名、密文与工具状态留在原件。")
        else:
            print(f"新分支 {result.get('sessionId') or result['threadId']}，{result['retention']}")
        return 0

    @classmethod
    def codex_visible_copy(cls, args, source, delta, run, project):
        """Use the native history importer for a separate, browsable transcript."""
        import codex_lineage
        from migration_resume import _content_digest
        target = (args.branch_home or args.codex_home or
                  Path(os.environ.get('CODEX_HOME', Path.home() / '.codex'))).resolve()
        args.codex_home = target
        origin = source['native_session_id']
        rows = source['records'] + delta['records']
        identity = cls.history_digest(['codex-visible-copy-v1', origin, source['raw_sha256'],
                                       rows, str(target), str(project)])
        # Codex tracks imports by the staging path. Keep it stable when --backup-dir changes.
        folder = args.original.resolve().parent / 'copies' / identity
        checkpoint = folder / 'thread.json'
        with args.original.with_name(source['raw_file']).open('rb') as stream:
            go = codex_lineage.uses_go(next((line for line in stream if line.strip()), b'{}'))
        if not checkpoint.exists():
            imported = cls.import_codex(args, run, target, project, rows, identity,
                                        f'MindSkiff · Codex 回迁副本 · {origin[:8]}',
                                        staging=folder / 'staging', go_provider=go)
            Archive.json(checkpoint, {'threadId': imported['threadId']})
        session = str(UUID(json.loads(checkpoint.read_bytes())['threadId']))
        if session == origin:
            raise ValueError('Codex 公开历史副本不能指向原线程')
        with Codex(target, args.timeout) as codex:
            current = codex.read(session)
            path = Codex.rollout_path(target, current['path'])
            if not Migration.same(current['cwd'], project):
                raise ValueError('Codex 公开历史副本的项目不匹配')
            turns, items, _, _ = codex.history(session, args.page_size)
        expected = cls.codex_messages({'records': rows})
        if expected and expected[0][0] == 'assistant':
            expected.insert(0, ('user', SessionFlow.codex_opening(expected[0][1])))
        if Archive.target_records(items)[:len(expected)] != expected:
            raise ValueError('Codex 分页记录与公开问答顺序或内容不一致，已保留原会话')
        projection = SessionFlow.projection(path.read_bytes(), source['provider'])
        if (projection['native_session_id'] != session or projection['invalid_lines']
                or _content_digest(projection['records'][:len(rows)]) != _content_digest(rows)):
            raise ValueError('Codex 副本与接手续聊所需的模型历史不一致')
        return {'threadId': session, 'path': str(path), 'turns': len(turns),
                'returnMethod': 'codex-visible-copy', 'verifiedPublicRows': len(rows),
                'retention': 'portable-row projection; original native state stays in the source'}

    @classmethod
    def codex_inherited_count(cls, baseline, inherited, origin, delta):
        if not inherited.startswith(baseline):
            raise ValueError('Codex 原线程的迁出前历史已改变，无法原生分支')
        previous = cls.codex_return_suffix(inherited[len(baseline):], origin)
        if previous != cls.codex_messages(delta)[:len(previous)]:
            raise ValueError('Codex 迁出点没有完整轮次 ID，原线程另有新增内容，无法原生分支')
        return len(previous)

    @classmethod
    def fork_codex(cls, args, source, delta, run, project):
        import codex_lineage
        args.codex_home = (args.branch_home or args.codex_home or
                           Path(os.environ.get('CODEX_HOME', Path.home() / '.codex'))).resolve()
        args.codex_home.mkdir(parents=True, exist_ok=True)
        identity = cls.history_digest(['native-fork-v2', source['raw_sha256'], delta, str(args.codex_home), str(project)])
        folder = args.original.parent / 'forks' / identity
        folder.parent.mkdir(parents=True, exist_ok=True)
        checkpoint = folder / 'thread.json'
        origin = source['native_session_id']
        if not checkpoint.exists():
            path, _, _ = cls.codex_source(args.codex_home, origin, args.timeout)
            parent_raw = path.read_bytes()
            options, boundary = {}, {}
            if hashlib.sha256(parent_raw).hexdigest() != source['raw_sha256']:
                original = args.original.with_name(source['raw_file']).read_bytes()
                if hashlib.sha256(original).hexdigest() != source['raw_sha256'] or not parent_raw.startswith(original):
                    raise ValueError('Codex 原线程的迁出前历史已改变，无法原生分支')
                turn = codex_lineage.completed_tip(original)
                if turn:
                    options['lastTurnId'] = turn
                    boundary = {'lastTurnId': turn, 'parentSha256': source['raw_sha256']}
                else:
                    # An earlier return may itself be the tip of the source snapshot.
                    # Such injected context has no native turn ID.
                    cls.codex_inherited_count(original, parent_raw, origin, delta)
                    boundary = {'parentSha256': hashlib.sha256(parent_raw).hexdigest()}
            try:
                folder.mkdir()
            except FileExistsError:
                raise ValueError('上次分支结果尚未确认，请先核对 Codex 线程，未重复创建') from None
            server = Codex(args.codex_home, args.timeout)
            if codex_lineage.uses_go(parent_raw):
                server.options = Runner.CODEX_GO
            with server as codex:
                thread = codex.call('thread/fork', {'threadId': origin, 'cwd': str(project),
                                                    'excludeTurns': True, **options})['thread']
            if thread['id'] == source['native_session_id']:
                raise ValueError('Codex 未返回独立分支 ID')
            Archive.json(checkpoint, {'threadId': thread['id'], **boundary})
        saved = json.loads(checkpoint.read_bytes())
        session = str(UUID(saved['threadId']))
        if session == source['native_session_id']:
            raise ValueError('分支不能指向原会话')
        path, _, _ = cls.codex_source(args.codex_home, session, args.timeout)
        prefix = folder / 'prefix.jsonl'
        included = 0
        if 'parentSha256' in saved:
            def read_parent(sid):
                parent_path, _, _ = cls.codex_source(args.codex_home, sid, args.timeout)
                return parent_path.read_bytes()
            inherited_raw = codex_lineage.verify_fork(path.read_bytes(), session, read_parent, origin,
                                                      [saved['parentSha256'], *source.get('lineage', [])])
            if saved['parentSha256'] != source['raw_sha256']:
                baseline = args.original.with_name(source['raw_file']).read_bytes()
                if hashlib.sha256(baseline).hexdigest() != source['raw_sha256']:
                    raise ValueError('Codex 迁出快照已变化，未追加内容')
                included = cls.codex_inherited_count(baseline, inherited_raw, origin, delta)
        if not prefix.exists():
            raw = path.read_bytes()
            # A paginated fork can contain only a parent pointer in its own rollout.
            # Compare the entire inherited history through the server's two paging APIs.
            with Codex(args.codex_home, args.timeout) as codex:
                parent = source['native_session_id']
                parent_turns, parent_items, _, _ = codex.history(parent, args.page_size)
                child_turns, child_items, _, _ = codex.history(session, args.page_size)
                parent_path = Codex.rollout_path(args.codex_home, codex.read(parent)['path'])
            if 'lastTurnId' in saved:
                cutoff = saved['lastTurnId']
                if not child_turns or child_turns[-1]['id'] != cutoff:
                    raise ValueError('Codex 分支末轮与迁出点不符，未追加内容')
                parent_turns = parent_turns[:len(child_turns)]
                inherited = {turn['id'] for turn in parent_turns}
                parent_items = [item for item in parent_items if item['turnId'] in inherited]
            if (('parentSha256' not in saved and hashlib.sha256(parent_path.read_bytes()).hexdigest() != source['raw_sha256'])
                    or [t['id'] for t in parent_turns] != [t['id'] for t in child_turns]
                    or Migration.normalize(child_items) != Migration.normalize(parent_items)):
                raise ValueError('Codex 新分支与出发时的历史不一致，未追加内容')
            prefix.write_bytes(raw)
        original = prefix.read_bytes()
        pending = {**delta, 'records': delta['records'][included:]}
        display = {}
        if included and getattr(args, 'codex_visible_turns', False):
            raise ValueError('分支已继承模型增量，无法单独核对显示轮次，保留原分支')
        if pending['records']:
            cls.return_to_codex(args, run, original, session, pending, hashlib.sha256(original).hexdigest())
            if getattr(args, 'codex_visible_turns', False):
                display['verifiedTurnIds'] = json.loads((run / 'target.json').read_bytes())['verifiedTurnIds']
        elif not path.read_bytes().startswith(original):
            raise ValueError('Codex 新分支与首次回迁时的记录不符')
        return {'threadId': session, 'path': str(path), **display, 'retention': 'native-fork (sealed fields unverified)'}

    @staticmethod
    def return_to_claude(path, run, original, session, rows, binding=None):
        if path.name != f'{session}.jsonl' or path.is_symlink():
            raise ValueError('请指定由原会话 ID 命名的 Claude JSONL 文件')
        path = path.resolve(strict=True)
        tip = ClaudeSession.tip(original, session)
        if not tip.get('cwd'):
            raise ValueError('Claude 原会话缺少工作目录')
        entries = list(ClaudeSession.entries(rows, session, tip['cwd'], tip))
        before = path.read_bytes()
        if not before.startswith(original):
            raise ValueError('Claude 原会话与迁出时的历史快照不匹配')
        suffix = before[len(original):]
        previous = min(len(entries), sum(bool(line.strip()) for line in suffix.split(b'\n')))
        if not ClaudeSession.has_suffix(suffix, entries[:previous]):
            raise ValueError('Claude 原会话在迁出后已有其他新增内容')
        if previous < len(entries):
            if not previous and before != original:
                raise ValueError('Claude 原会话在迁出后已有其他新增内容')
            Archive.clone(path, run / path.name)
            separator = b'' if before.endswith(b'\n') else b'\n'
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
                stage = Path(file.name)
            try:
                stage.write_bytes(before + separator + ClaudeSession.encode(entries[previous:]))
                shutil.copymode(path, stage)
                if path.read_bytes() != before:
                    raise ValueError('Claude 原会话正在写入，请结束会话后重试')
                stage.replace(path)
            finally:
                stage.unlink(missing_ok=True)
        after = path.read_bytes()
        if not after.startswith(before) or not ClaudeSession.has_suffix(after[len(original):], entries):
            raise ValueError('Claude 回迁后的历史核对失败，详见迁回前的备份')
        Archive.json(run / 'target.json', {**(binding or {}), 'sessionId': session, 'path': str(path), 'textAndCompactRows': len(rows),
                                          'appendedRows': len(entries) - previous,
                                          'previousHistorySha256': hashlib.sha256(original).hexdigest()})
        print(f'原 Claude 会话 {session} 本次追加 {len(entries) - previous} 项，累计回迁 {len(rows)} 项续聊记录')
        return 0

    @staticmethod
    def codex_messages(delta):
        expected = []
        for row in delta['records']:
            role, text = row['role'], row['text']
            if row['kind'] == 'compact':
                role, text = 'user', ClaudeSession.compact_text(text)
            expected.append((role, text))
        return expected

    @classmethod
    def return_to_codex(cls, args, run, original, session, delta, original_digest, binding=None):
        expected = cls.codex_messages(delta)
        visible = getattr(args, 'codex_visible_turns', False)
        if visible:
            import codex_turns
            codex_turns.validate_source(original, session)
        items = [{'type': 'message', 'role': role, 'content': [{
            'type': 'output_text' if role == 'assistant' else 'input_text', 'text': text,
        }]} for role, text in expected]
        digest = hashlib.sha256(json.dumps(delta, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()
        legacy = [('user', f'以下是从另一 Agent 迁回的会话增量（{digest[:16]}）\n\n' + SessionFlow.context(delta))]
        appended = 0
        import codex_lineage
        server = Codex(args.codex_home, args.timeout)
        if codex_lineage.uses_go(original):
            server.options = Runner.CODEX_GO
        with server as codex:
            thread = codex.read(session)
            if thread['status']['type'] == 'active' or not thread['path']:
                raise ValueError('Codex 原会话正在运行或缺少本地历史文件')
            path = Codex.rollout_path(args.codex_home, thread['path'])
            before = path.read_bytes()
            if not before.startswith(original):
                raise ValueError('本地原会话与迁出时的历史快照不匹配')
            if visible:
                codex_turns.validate_source(before, session)
            previous = cls.codex_return_suffix(before[len(original):], session, len(expected))
            if previous != expected and previous[:1] != legacy:
                if previous != expected[:len(previous)]:
                    raise ValueError('原会话在迁出后已有其他新增内容')
                Archive.clone(path, run / path.name)
                codex.call('thread/resume', {'threadId': session, 'excludeTurns': True})
                resumed = path.read_bytes()
                if not resumed.startswith(before) or cls.codex_return_suffix(resumed[len(before):], session) != []:
                    raise ValueError('打开原会话时历史发生变化，未写入迁回内容')
                pending = items[len(previous):]
                codex.call('thread/inject_items', {'threadId': session, 'items': pending})
                appended = len(pending)
        after = path.read_bytes()
        saved = cls.codex_return_suffix(after[len(original):], session, len(expected)) if after.startswith(original) else []
        if saved != expected and saved[:1] != legacy:
            raise ValueError('磁盘历史核对失败，详见迁回前的备份')
        display = {}
        if visible:
            ids = cls.codex_display(args, path, session, original, after, expected, run, server.options)
            display['verifiedTurnIds'] = ids
            print(f'Codex 原生分页已核对 {len(ids)} 轮回迁问答')
        Archive.json(run / 'target.json', {**(binding or {}), **display, 'threadId': session, 'modelContextRows': len(delta['records']),
                                          'previousHistorySha256': original_digest})
        print(f'原 Codex 会话 {session} 本次追加 {appended} 项，累计回迁 {len(expected)} 项续聊上下文')
        return 0

    @classmethod
    def codex_display(cls, args, path, session, original, after, expected, run, options):
        import codex_turns
        def inspect(raw):
            shown = []
            rows = cls.codex_return_suffix(raw[len(original):], session, len(expected), shown)
            if not raw.startswith(original) or rows != expected:
                raise ValueError('Codex 增量之后已有其他活动或旧格式交接，未补写显示轮次')
            return shown

        shown = inspect(after)
        count = sum(size for _, size in shown)
        if count < len(expected):
            if not (run / path.name).exists():
                Archive.clone(path, run / path.name)
            after = codex_turns.append(path, after, session, expected[count:])
            shown = inspect(after)
        ids = [turn for turn, _ in shown]
        wanted = set(ids)
        def visible_in_history():
            with Codex(args.codex_home, args.timeout) as codex:
                if Codex.rollout_path(args.codex_home, codex.read(session)['path']) != path:
                    raise ValueError('Codex 会话路径发生变化')
                turns, items, _, _ = codex.history(session, args.page_size)
            return (path.read_bytes().startswith(after)
                    and [t['id'] for t in turns if t['id'] in wanted] == ids
                    and Archive.target_records([i for i in items if i['turnId'] in wanted]) == expected)

        if count == len(expected) and visible_in_history():
            return ids
        # A fresh resume refreshes the native index. Do not edit the client's SQLite tables.
        server = Codex(args.codex_home, args.timeout)
        server.options = options
        with server as codex:
            if Codex.rollout_path(args.codex_home, codex.read(session)['path']) != path:
                raise ValueError('Codex 会话路径发生变化')
            codex.call('thread/resume', {'threadId': session, 'excludeTurns': True})
        if not visible_in_history():
            raise ValueError('模型记录已保存，但 Codex 分页未核对通过。保留备份，关闭该线程后重试')
        return ids

    @staticmethod
    def codex_injection_context(event, payload):
        kind = event.get('type')
        if kind == 'world_state':
            return isinstance(payload.get('state'), dict)
        if kind == 'turn_context':
            return str(payload.get('turn_id', '')).startswith('auto-compact-')
        metadata = event.get('metadata') or {}
        if kind != 'response_item' or metadata.get('client_authored') is True or 'retained_source' in metadata:
            return False
        if payload.get('type') == 'additional_tools':
            return payload.get('role') == 'developer'
        if payload.get('type') != 'message':
            return False
        internal = payload.get('internal_chat_message_metadata_passthrough') or {}
        if not str(internal.get('turn_id', '')).startswith('auto-compact-'):
            return False
        content, kinds = payload.get('content'), internal.get('content_item_kinds')
        if not isinstance(content, list) or not isinstance(kinds, list) or not kinds or len(content) != len(kinds):
            return False
        if payload.get('role') == 'developer':
            return all(item in ('model.base_instructions', 'host_skills.instructions',
                                'permissions.instructions', 'collaboration_mode.instructions',
                                'tools.deferred_namespaces', 'memories.instructions',
                                'plugins.recommendations') for item in kinds)
        return payload.get('role') == 'user' and all(
            item in ('agents_md.instructions', 'environments.environment_context') for item in kinds)

    @classmethod
    def codex_return_suffix(cls, raw, session, limit=None, shown=None):
        import codex_turns
        rows = []
        displayed = 0
        lines = iter(raw.split(b'\n'))
        for line in lines:
            if not line.strip():
                continue
            event = json.loads(line)
            payload = event.get('payload', {})
            if (event.get('type') == 'event_msg' and payload.get('type') == 'task_started'
                    and str(payload.get('turn_id')).startswith(codex_turns.PREFIX)):
                size = codex_turns.verify_group(event, lines, session, rows[displayed:])
                displayed += size
                if shown is not None:
                    shown.append((payload['turn_id'], size))
                    if displayed == limit:
                        break
                continue
            if (event.get('type'), payload.get('type'), payload.get('thread_id')) == (
                    'event_msg', 'thread_settings_applied', session):
                continue
            # Newer app servers may initialize the model context on injection
            # before persisting the supplied user/assistant messages.
            if cls.codex_injection_context(event, payload):
                continue
            content = payload.get('content')
            role = payload.get('role')
            if ((event.get('type'), payload.get('type')) != ('response_item', 'message')
                    or role not in ('user', 'assistant') or not isinstance(content, list) or len(content) != 1):
                rows.append(None)
                break
            block = content[0]
            if block.get('type') != ('output_text' if role == 'assistant' else 'input_text'):
                rows.append(None)
                break
            rows.append((role, block.get('text')))
            if len(rows) == limit and shown is None:
                break
        return rows


class Cli:
    @staticmethod
    def provider_alias(value):
        if value in (*PortableMigration.SOURCES, 'claude-chat'):
            return value
        raise argparse.ArgumentTypeError(f'不支持的来源别名：{value}')

    @staticmethod
    def main():
        from bridge.cli import CLI as BridgeCLI
        from mindskiff_mcp import TaskCLI
        import client_bundle

        parser = argparse.ArgumentParser(description='MindSkiff · 迁移和回迁本地会话，调用 Agent，连接已打开的桌面会话')
        parser.add_argument('--version', action='version', version=f'MindSkiff {MINDSKIFF_VERSION}')
        commands = parser.add_subparsers(dest='action', required=True)
        capabilities = commands.add_parser('matrix', help='按来源和目标列出迁移与调用能力')
        capabilities.add_argument('--from', dest='source')
        capabilities.add_argument('--to', dest='target')
        capabilities.add_argument('--local', action='store_true', help='仅列本机发现的入口，含待核应用')
        commands.add_parser('inventory', help='查看本机 CLI 和桌面入口及登记版本')
        for endpoint, label in (('grok-ide', 'Grok Build IDE'), ('grok-agents', 'Agents Window')):
            restore = commands.add_parser('restore-' + endpoint, help=f'从迁出快照恢复到全新的独立 {label} 目录')
            restore.add_argument('--snapshot', type=Path, required=True, help='迁出时的 source/session.json')
            restore.add_argument('--target-home', type=Path, required=True, help='尚不存在的独立用户数据目录')
        wb_index = commands.add_parser('workbuddy-index', help='在已关闭的独立配置中登记一条 WorkBuddy 会话')
        wb_index.add_argument('--home', type=Path, required=True, help='WorkBuddy 独立配置根目录')
        wb_index.add_argument('--session', required=True, help='已迁入或委派完成的会话 UUID')
        wb_index.add_argument('--same-project-session', required=True, help='同账号同项目已有的桌面会话 UUID')
        wb_index.add_argument('--title')
        console = commands.add_parser('console', help='本机中控台')
        console.add_argument('--state', type=Path)
        console.add_argument('--project', type=Path, default=Path.cwd())
        console.add_argument('--backup-dir', type=Path, default=Path('.mindskiff/migrations'))
        console.add_argument('--port', type=int, default=8767)
        console.add_argument('--open', action='store_true', help='启动后在默认浏览器打开本机中控台')
        console.add_argument('--claude-desktop-home', type=Path, help='为 local_ 会话 ID 指定包含 claude-code-sessions 的 Claude Desktop 数据目录')
        console.add_argument('--void-home', type=Path, help='启用 Void 写入，指定关闭窗口后的独立用户数据目录')
        console.add_argument('--zcode-home', type=Path, help='启用 ZCode 写入，指定关闭窗口后的独立 .zcode 目录')
        console.add_argument('--workbuddy-home', type=Path, help='启用 WorkBuddy 写入，指定关闭窗口后的独立 .workbuddy 目录')
        console.add_argument('--grok-app-home', type=Path, help='启用 Grok App 写入，指定已关闭的 independent 配置目录')
        console.add_argument('--grok-ide-home', type=Path, help='指定已登记项目并关闭的 Grok Build IDE 独立配置，可迁入开头摘要并回迁完整问答')
        console.add_argument('--grok-agents-home', type=Path, help='指定已关闭的 Agents Window 独立配置，可迁入开头摘要并回迁完整问答')
        console.add_argument('--gemini-takeout', type=Path, help='启用 Gemini App 只读迁出，绑定本地 MyActivity.json')
        console.add_argument('--grok-bot-cache', type=Path, help='从 Grok Bot 的 sand-client-persistence 目录只读迁出缓存文字')
        capabilities.add_argument('--json', action='store_true')
        bridge = BridgeCLI(commands.add_parser('bridge', help='绑定桌面会话、诊断、问答和双端协作'))
        TaskCLI.register(commands)
        client_bundle.register(commands)
        migrate = commands.add_parser('migrate', help='备份、原生导入并核对历史')
        migrate.add_argument('--project', type=Path, required=True)
        migrate.add_argument('--source-dir', type=Path, help='项目的 Claude JSONL 目录，覆盖默认路径')
        migrate.add_argument('--session', type=lambda value: str(UUID(value)), help='仅导入指定源会话')
        repair = commands.add_parser('repair', help='转换指定 Codex 线程的旧历史并核对分页')
        repair.add_argument('--thread', type=lambda value: str(UUID(value)), required=True)
        transfer = commands.add_parser('transfer', help='迁入目标会话或显式生成手动交接文件')
        Compaction.arguments(transfer)
        transfer.add_argument('--from', dest='provider', type=Cli.provider_alias,
                              metavar='{' + ','.join(PortableMigration.SOURCES) + '}', required=True)
        transfer.add_argument('--to', dest='target', choices=(*PortableMigration.TARGETS, *context_handoff.TARGETS), required=True)
        transfer.add_argument('--manual-context', action='store_true', help='只生成新聊天可引用的 context.txt，不创建目标会话')
        transfer.add_argument('--manual-chat-file', action='store_true', help='只生成供 TRAE IDE 手动导入的 VS Code Chat 文件')
        source = transfer.add_mutually_exclusive_group(required=True)
        source.add_argument('--source-file', type=Path, help='来源 Agent 的本地会话文件或原生导出')
        source.add_argument('--thread', type=lambda value: str(UUID(value)), help='本机 Codex 会话 UUID')
        source.add_argument('--session', help='直接读取源 Agent 的本机会话 ID')
        transfer.add_argument('--native-session', help='独立 DSH／Kimi／Grok 日志中的会话 ID')
        transfer.add_argument('--takeout-chat', help='Gemini App 导出中聊天链接末段的 ID，仅提取这条会话')
        transfer.add_argument('--source-home', type=Path, help='用会话 ID 读取时指定源 Agent 的数据目录')
        transfer.add_argument('--claude-home', type=Path, help='为 Desktop Code 指定保存实际 JSONL 的 Claude Code 数据目录')
        transfer.add_argument('--project', type=Path, help='目标项目目录，按会话 ID 读取时默认沿用来源项目')
        transfer.add_argument('--root', type=Path, action='append', help='附加源项目目录，可重复。仅记录，不授予访问权限')
        transfer.add_argument('--title', help='目标会话标题')
        transfer.add_argument('--target-home', type=Path, help='目标 Agent 的本地数据目录，可用于隔离试迁移')
        transfer.add_argument('--model', help='OpenCode 或 ZCode 的 provider/model（ZCode 推理级别 high），或 Kimi 模型别名')
        transfer.add_argument('--opencode-cli', type=Path, help='OpenCode 原生可执行文件路径')
        merge = commands.add_parser('return', help='把目标会话的增量写回原会话')
        merge.add_argument('--destination', choices=('original', 'new'), default='original')
        merge.add_argument('--branch-home', type=Path, help='新分支的数据目录，默认沿用原端')
        merge.add_argument('--project', type=Path, help='新分支的项目目录')
        merge.add_argument('--branch-model', help='OpenCode 或 ZCode 新分支的 provider/model（ZCode 推理级别 high）')
        merge.add_argument('--allow-projection', action='store_true', help='允许新分支只继承正文和压缩段')
        views = merge.add_mutually_exclusive_group()
        views.add_argument('--codex-visible-turns', action='store_true',
                           help='向已关闭的 Codex 原线程或原生分支补写完整问答的显示轮次，并核对原生分页')
        views.add_argument('--codex-visible-copy', action='store_true',
                           help='与 --destination new 一起使用，将公开历史导入独立 Codex 会话，私有状态留在原件')
        return_source = merge.add_mutually_exclusive_group(required=True)
        return_source.add_argument('--migration', type=Path, help='transfer 输出的本次操作记录目录')
        return_source.add_argument('--original', type=Path, help='手动回迁时的 source/session.json')
        merge.add_argument('--original-file', type=Path, help='指定原会话的本地日志')
        merge.add_argument('--chat-export', type=Path, help='TRAE IDE 续聊后的导出 JSON 或 Gemini 的 MyActivity.json')
        merge.add_argument('--takeout-chat', help='Gemini 接手后新聊天的链接末段 ID，需同时提供 --chat-export')
        merge.add_argument('--foreign-start', type=Path, help='手动回迁时目标会话续聊前的 session.json')
        merge.add_argument('--returned', type=Path, help='手动回迁时目标会话续聊后的 session.json')
        merge.add_argument('--opencode-cli', type=Path, help='覆盖迁出时保存的 OpenCode 可执行文件路径')
        merge.add_argument('--opencode-home', type=Path, help='覆盖原 OpenCode 会话的数据目录')
        for command in (migrate, repair, transfer, merge):
            command.add_argument('--backup-dir', type=Path, required=True)
            default_home = None if command is merge else Path(os.environ.get('CODEX_HOME', Path.home() / '.codex'))
            command.add_argument('--codex-home', type=Path, default=default_home)
            command.add_argument('--timeout', type=int, default=120, help='单次本地请求超时秒数')
            command.add_argument('--page-size', type=int, default=5)
        args = parser.parse_args()
        if args.action == 'plugin':
            return client_bundle.execute(args)
        if args.action == 'console':
            from console_app import serve
            if not 0 <= args.port <= 65535:
                console.error('--port 须在 0 到 65535 之间，填 0 可自动选择空闲端口')
            if not args.project.is_dir():
                console.error('--project 必须指向已存在的项目目录')
            try:
                return serve(args)
            except (OSError, ValueError, sqlite3.Error) as error:
                console.error(str(error))
        if args.action == 'inventory':
            from local_agents import inventory
            for key, info in inventory().items():
                print(key, info['kind'], info.get('version') or info.get('runtime') or info.get('evidence'))
            return 0
        if args.action in ('restore-grok-ide', 'restore-grok-agents'):
            if args.action == 'restore-grok-ide':
                from cursor_archive import restore
                label = 'IDE'
            else:
                from grok_agents_return import restore
                label = 'Agents Window'
            try:
                session = restore(args.snapshot, args.target_home)
            except (OSError, ValueError, KeyError, sqlite3.Error) as error:
                print(f'MindSkiff：{error}', file=sys.stderr)
                return 1
            print(f'已在独立目录恢复 {label} 会话 {session} 的迁出快照，未合并对端新增内容')
            return 0
        if args.action == 'workbuddy-index':
            from workbuddy_index import register
            try:
                added = register(args.home, args.session, args.same_project_session, args.title)
            except (OSError, ValueError, sqlite3.Error) as error:
                print(f'MindSkiff：{error}', file=sys.stderr)
                return 1
            print('已登记 WorkBuddy 会话索引' if added else '索引已存在，未改动')
            print('请在对应账号的桌面列表中核对会话，尚未验证窗口显示')
            return 0
        if args.action == 'matrix':
            try:
                rows = matrix(args.source, args.target, local=args.local)
            except ValueError as error:
                capabilities.error(str(error))
            print(json.dumps(rows, ensure_ascii=False) if args.json else render(rows))
            return 0
        if args.action == 'bridge':
            return bridge.execute(args)
        if args.action in ('models', 'threads', 'call', 'job'):
            return TaskCLI.execute(args)
        if args.action == 'return':
            if args.codex_visible_copy and (args.destination != 'new' or args.branch_model):
                merge.error('--codex-visible-copy 需要 --destination new，沿用原 Codex 提供方，不接受 --branch-model')
            if (args.chat_export or args.takeout_chat) and not args.migration:
                merge.error('交接后的聊天导出须与 --migration 一同使用')
            if args.destination != 'new' and (args.branch_home or args.project or args.branch_model or args.allow_projection):
                merge.error('分支参数须配合 --destination new 使用')
            if args.migration and (args.foreign_start or args.returned):
                merge.error('--migration 直接读取目标会话，请省略 --foreign-start 和 --returned')
            if args.original and not (args.foreign_start and args.returned):
                merge.error('--original 须与 --foreign-start 和 --returned 一同使用')
        try:
            if args.timeout < 1 or not 1 <= args.page_size <= 10:
                raise ValueError('超时须为正数，页大小须在 1 到 10 之间')
            if args.action == 'transfer':
                return PortableMigration.send(args)
            if args.action == 'return':
                return PortableMigration.return_history(args)
            args.codex_home = args.codex_home.resolve(strict=True)
            return Migration.migrate(args) if args.action == 'migrate' else Migration.repair(args)
        except (OSError, ValueError, KeyError, RuntimeError, sqlite3.Error, subprocess.SubprocessError) as error:
            print(f'MindSkiff：{error}', file=sys.stderr)
            return 1


if __name__ == '__main__':
    raise SystemExit(Cli.main())

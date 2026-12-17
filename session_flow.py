import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path, PurePosixPath
from uuid import UUID

import codex_lineage
from agy_session import AgySession
from aider_session import AiderSession
from claude_chat_export import ClaudeChatExport
from claude_session import ClaudeSession
from gemini_session import GeminiSession
from grok_session import GrokSession


class _KimiLoop:
    """Fold 1.4.3 Desktop text blocks, preferring CLI's duplicate committed message."""

    def __init__(self):
        self.open_steps = {}
        self.last = None

    def project(self, event, line, row, records):
        kind = event.get('type')
        if kind == 'context.append_loop_event':
            loop = event['event']
            if loop['type'] == 'step.begin':
                self.last = None
                self.open_steps[loop['uuid']] = None
            elif loop['type'] == 'content.part':
                part = loop['part']
                if part.get('type') != 'text' or SessionFlow.sealed(part):
                    return None
                text = part['text']
                key = loop['stepUuid']
                if not isinstance(text, str) or key not in self.open_steps:
                    raise ValueError('Kimi 文本片段缺少有效的原生步骤')
                # Text received before an interruption is also visible on replay.
                existing = self.open_steps[key]
                if existing is None:
                    if text.strip():
                        row = SessionFlow.row(f'line:{line}', 'assistant', text)
                        self.open_steps[key] = row
                else:
                    existing['text'] += '\n' + text
            elif loop['type'] == 'step.end':
                self.last = self.open_steps.pop(loop['uuid'], None)
        elif kind in {'turn.prompt', 'turn.ended', 'context.clear', 'context.apply_compaction'}:
            self.open_steps.clear()
            self.last = None
        elif row is not None:
            if (self.last and records[-1] is self.last and row['role'] == 'assistant'
                    and self.last['text'] == row['text']):
                records.pop()
            self.last = None
        return row


class SessionFlow:
    FORMATS = {'claude-code': 'claude', 'claude-desktop': 'claude', 'claude-chat': 'claude-chat',
               'codex': 'codex', 'codex-desktop': 'codex',
               'opencode': 'opencode', 'opencode-desktop': 'opencode', 'dsh': 'dsh', 'dsh-desktop': 'dsh',
               'kimi-code': 'kimi', 'kimi-desktop': 'kimi', 'agy': 'agy', 'grok': 'grok', 'gemini-cli': 'gemini',
               'agy-desktop': 'agy', 'grok-ide': 'cursor', 'void': 'void', 'aider': 'aider',
               'zcode': 'zcode', 'grok-app': 'grok-app', 'trae-ide': 'trae-export', 'workbuddy': 'workbuddy',
               'grok-agents': 'grok-agents', 'gemini-app': 'gemini-takeout', 'grok-bot': 'grok-bot-cache'}
    FORMAT = 'mindcore-session-v1'
    HANDOFF = 'mindcore-handoff-v1'
    OPENCODE_RETURN = 'mindcore.return.v1'
    PRIVATE_FIELDS = {'encrypted_content', 'signature', 'thinking_signature', 'reasoningKey', 'reasoning_content'}
    PRIVATE_TYPES = {'thinking', 'redacted_thinking', 'reasoning', 'think'}
    CODEX_LOCAL_SUMMARY_PREFIX = 'Another language model started to solve this problem'
    CODEX_BEFORE_SUMMARY_MERGE = 1
    CODEX_BEFORE_DELEGATIONS = 2
    CODEX_BEFORE_ABORT_FILTER = 3
    CODEX_BEFORE_OPENING = 4
    CODEX_PROJECTION = 5
    CLAUDE_BEFORE_PLACEHOLDER_FILTER = 1
    CLAUDE_PROJECTION = 2
    ZCODE_PROJECTION = 2
    TRAE_PROJECTION = 3
    CODEX_DELEGATION_TOOLS = {'create_thread', 'send_message_to_thread'}
    CODEX_DELEGATION = re.compile(
        r'<codex_delegation>\n  <source_thread_id>[\da-f-]{36}</source_thread_id>'
        r'\n  <input>(.*)</input>\n</codex_delegation>', re.DOTALL,
    )
    ZSTD = b'\x28\xb5\x2f\xfd'

    @classmethod
    def sealed(cls, value):
        if isinstance(value, dict):
            item_type = value.get('type')
            return ((isinstance(item_type, str) and item_type in cls.PRIVATE_TYPES)
                    or bool(cls.PRIVATE_FIELDS & value.keys())
                    or any(cls.sealed(item) for item in value.values()))
        return isinstance(value, list) and any(cls.sealed(item) for item in value)

    @staticmethod
    def texts(value, types):
        if isinstance(value, str):
            return value
        if not isinstance(value, list):
            return ''
        return '\n'.join(item['text'] for item in value if isinstance(item, dict)
                         and item.get('type') in types and isinstance(item.get('text'), str)
                         and not SessionFlow.sealed(item))

    @staticmethod
    def codex_opening(text):
        digest = hashlib.sha256(text.encode('utf-8')).hexdigest()[:16]
        return f'【MindCore 导入说明 · {digest}】原会话由助手先发言。'

    @staticmethod
    def row(native_id, role, text='', kind='message'):
        if not isinstance(text, str):
            text = ''
        return {'id': str(native_id), 'kind': kind, 'role': role, 'text': text}

    @classmethod
    def portable_rows(cls, source_format, records):
        if source_format != 'codex':
            return records
        # Codex's native Claude importer keeps the marker text in a user message.
        rows = []
        for row in records:
            label, _, summary = row['text'].partition('\n')
            if row['role'] == 'user' and label == ClaudeSession.COMPACT_MARKER:
                row = cls.row(row['id'], None, summary, 'compact')
            rows.append(row)
        return rows

    @classmethod
    def claude(cls, event, line):
        event_type = event.get('type')
        message = event.get('message') or {}
        identity = event.get('uuid') or f'line:{line}'
        if event_type == 'summary':
            return cls.row(identity, None, event.get('summary'), 'compact')
        if event_type == 'system' and event.get('subtype') == 'compact_boundary':
            return cls.row(identity, None, kind='compact')
        if event.get('isCompactSummary'):
            return cls.row(identity, None, cls.texts(message.get('content'), {'text'}), 'compact')
        if event.get('subtype') == 'mindcore_compact':
            return cls.row(identity, None, event.get('compactSummary'), 'compact')
        if (event_type in {'user', 'assistant'} and not event.get('isSidechain')
                and not event.get('isMeta') and message.get('role') in {'user', 'assistant'}):
            text = cls.texts(message.get('content'), {'text'})
            if text.strip():
                return cls.row(identity, message['role'], text)
        return None

    @classmethod
    def codex(cls, event, line, legacy=False, version=CODEX_PROJECTION):
        payload = event.get('payload') or {}
        identity = f"line:{event.get('ordinal', line)}"
        match event.get('type'), payload.get('type'):
            case 'compacted', _:
                return cls.row(identity, None, payload.get('message'), 'compact')
            case 'event_msg', 'context_compacted':
                return cls.row(identity, None, kind='compact')
            case 'response_item', 'compaction':
                return cls.row(identity, None, kind='compact')
            case 'response_item', 'context_compaction' if not legacy:
                return cls.row(identity, None, kind='compact')
            case 'response_item', 'function_call_output' if not legacy and version > cls.CODEX_BEFORE_DELEGATIONS:
                output = payload.get('output')
                if (payload.get('namespace') == 'codex_app' and payload.get('name') in cls.CODEX_DELEGATION_TOOLS
                        and isinstance(output, str) and (match := cls.CODEX_DELEGATION.fullmatch(output))
                        and match[1].strip()):
                    return cls.row(identity, 'user', match[1])
            case 'response_item', 'message':
                if payload.get('role') in {'user', 'assistant'}:
                    content = payload.get('content')
                    meta = payload.get('internal_chat_message_metadata_passthrough') or {}
                    kinds = meta.get('content_item_kinds')
                    if (not legacy and version > cls.CODEX_BEFORE_ABORT_FILTER
                            and payload['role'] == 'user' and kinds == ['generic.turn_aborted']
                            and isinstance(content, list) and len(content) == 1
                            and (event.get('metadata') or {}).get('client_authored') is not True):
                        details = meta.get('content_item_metadata')
                        if (isinstance(details, list) and len(details) == 1 and isinstance(details[0], dict)
                                and (details[0].get('provenance') or {}).get('type') == 'harness'):
                            return None
                    if isinstance(content, list) and isinstance(kinds, list) and len(content) == len(kinds):
                        content = [block for block, kind in zip(content, kinds)
                                   if kind not in ('agents_md.instructions', 'environments.environment_context')]
                    text = cls.texts(content, {'input_text', 'output_text', 'text'})
                    if text.strip():
                        return cls.row(identity, payload['role'], text)
        return None

    @classmethod
    def opencode(cls, raw):
        export = json.loads(raw)
        session = export['info']['id']
        rows, opaque = [], 0
        for index, message in enumerate(export['messages']):
            if 'type' in message:
                opaque += cls.sealed(message)
                kind = message['type']
                identity = message.get('id', f'msg:{index}')
                if kind == 'compaction':
                    rows.append(cls.row(identity, None, message.get('summary'), 'compact'))
                elif kind == 'synthetic':
                    metadata = message.get('metadata') or {}
                    if metadata.get('source') == cls.OPENCODE_RETURN:
                        restored = [cls.row(f'{identity}:{offset}', role, text, kind)
                                    for offset, (kind, role, text) in enumerate(metadata['rows'])
                                    if isinstance(text, str) and ((kind == 'compact' and role is None)
                                                                  or (kind == 'message' and role in ('user', 'assistant')))]
                        if (len(restored) != len(metadata['rows'])
                                or message.get('text') != cls.context({'format': cls.HANDOFF, 'records': restored})):
                            raise ValueError('OpenCode 回迁记录的正文和结构不一致')
                        rows.extend(restored)
                elif kind in ('user', 'assistant'):
                    text = message.get('text') if kind == 'user' else cls.texts(message.get('content'), {'text'})
                    if isinstance(text, str) and text.strip():
                        rows.append(cls.row(identity, kind, text))
                continue
            info, parts = message['info'], message['parts']
            for part in parts:
                opaque += cls.sealed(part)
                if part.get('type') == 'compaction':
                    rows.append(cls.row(part['id'], None, kind='compact'))
                elif part.get('type') == 'text' and not part.get('synthetic') and not cls.sealed(part):
                    if info['role'] in {'user', 'assistant'} and part.get('text', '').strip():
                        compact = info.get('summary') is True
                        rows.append(cls.row(part['id'], None if compact else info['role'], part['text'],
                                            'compact' if compact else 'message'))
        return session, rows, opaque, []

    @classmethod
    def dsh(cls, event, line, *, filter_context=True):
        data = event.get('data') or {}
        identity = f"seq:{event.get('seq', line)}"
        match event.get('type'):
            case 'compaction/summary':
                return cls.row(identity, None, cls.texts(data.get('summary'), {'text'}), 'compact')
            case 'compaction/prune':
                return cls.row(identity, None, kind='compact')
            case 'user/message' | 'assistant/message':
                message = data.get('message', data)
                if 'mindcoreCompact' in message:
                    return cls.row(identity, None, message['mindcoreCompact'], 'compact')
                if (filter_context and message.get('role') == 'user' and
                        (message.get('source') or {}).get('kind') in {
                            'runtime-context', 'skill-catalog', 'time-context', 'agent-instructions'}):
                    return None
                text = cls.texts(message.get('content'), {'text'})
                if text.strip() and message.get('role') in {'user', 'assistant'}:
                    return cls.row(identity, message['role'], text)
        return None

    @classmethod
    def kimi(cls, event, line, seen_users=None):
        identity = f'line:{line}'
        match event.get('type'):
            case 'context.apply_compaction':
                if seen_users is None:
                    summary = cls.texts(event.get('contextSummary') or event.get('summary'), {'text'})
                else:
                    summary = cls.texts(event.get('summary'), {'text'}) or cls.texts(event.get('contextSummary'), {'text'})
                return cls.row(identity, None, summary, 'compact')
            case 'agent.message.appended' | 'context.append_message':
                message = event.get('message', {})
                meta = {}
                if event['type'] == 'agent.message.appended':
                    meta = message.get('meta') or {}
                    message = message.get('message', {})
                if 'mindcoreCompact' in event:
                    return cls.row(identity, None, event['mindcoreCompact'], 'compact')
                role = message.get('role')
                text = cls.texts(message.get('content'), {'text'})
                if role in {'user', 'assistant'} and text.strip():
                    if seen_users is not None and role == 'user':
                        origin = meta.get('origin') or message.get('origin') or {}
                        if origin.get('kind') == 'injection':
                            return None
                        user_id = meta.get('userMessageId') or message.get('id')
                        # The engine log and the history view can record the same prompt.
                        if isinstance(user_id, str) and user_id:
                            if user_id in seen_users:
                                return None
                            seen_users.add(user_id)
                    return cls.row(identity, role, text)
        return None

    @classmethod
    def parse(cls, source_format, raw, native_hint=None, *, legacy=False, codex_version=CODEX_PROJECTION,
              desktop_events=True, claude_version=CLAUDE_PROJECTION):
        if source_format == 'claude' and claude_version not in (cls.CLAUDE_BEFORE_PLACEHOLDER_FILTER,
                                                                 cls.CLAUDE_PROJECTION):
            raise ValueError('无法识别 Claude 会话投影版本')
        if source_format == 'aider':
            return AiderSession.parse(raw, native_hint)
        if source_format == 'cursor':
            from cursor_history import CursorHistory
            return CursorHistory.parse(raw, native_hint)
        if source_format == 'void':
            from void_history import VoidHistory
            return VoidHistory.parse(raw, native_hint)
        if source_format == 'workbuddy':
            from workbuddy_history import WorkBuddyHistory
            return WorkBuddyHistory.parse(raw, native_hint)
        if source_format == 'zcode':
            from zcode_history import ZCodeHistory
            return ZCodeHistory.parse(raw, native_hint, legacy=legacy)
        if source_format == 'grok-app':
            from grok_app import GrokAppHistory
            return GrokAppHistory.parse(raw, native_hint)
        if source_format == 'grok-agents':
            from grok_agents_history import GrokAgentsHistory
            return GrokAgentsHistory.parse(raw, native_hint)
        if source_format == 'grok-bot-cache':
            from grok_bot_history import GrokBotHistory
            return GrokBotHistory.parse(raw, native_hint)
        if source_format == 'trae-export':
            from trae_history import TraeHistory
            return TraeHistory.parse(raw, native_hint, legacy=legacy)
        if source_format == 'gemini-takeout':
            from gemini_takeout import GeminiTakeout
            return GeminiTakeout.parse(raw, native_hint)
        if source_format == 'gemini':
            return GeminiSession.parse(raw)
        if source_format == 'agy':
            return AgySession.parse(raw, native_hint)
        if source_format == 'grok':
            return GrokSession.parse(raw, native_hint)
        if source_format == 'opencode':
            return cls.opencode(raw)
        if source_format == 'claude-chat':
            chat = json.loads(raw)
            identity, records = ClaudeChatExport.project(chat)
            return identity, records, sum(cls.sealed(message) for message in chat['chat_messages']), []
        if source_format == 'dsh' and raw.startswith(cls.ZSTD):
            executable = shutil.which('zstd')
            if not executable:
                raise ValueError('读取 DSH 压缩日志需要 PATH 上的 zstd')
            result = subprocess.run([executable, '-d', '-c'], input=raw, capture_output=True, timeout=120,
                                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            if result.returncode:
                raise ValueError('DSH Zstandard 日志解压失败')
            raw = result.stdout
        seen_users = None if legacy else set()
        current_desktop = desktop_events and not legacy
        projectors = {'claude': cls.claude, 'dsh': lambda event, line: cls.dsh(
                          event, line, filter_context=current_desktop),
                      'kimi': lambda event, line: cls.kimi(event, line, seen_users)}
        records, bad, native, opaque = [], [], native_hint, 0
        kimi_loop = _KimiLoop() if source_format == 'kimi' and current_desktop else None
        last_compact = None
        codex_assistant = None
        imported_opening = False
        claude_boundary = None
        claude_compact_prompt = None
        for line_no, line in enumerate(raw.split(b'\n'), 1):
            if not line.strip():
                continue
            try:
                event = json.loads(line.decode('utf-8-sig' if line_no == 1 else 'utf-8'))
                if not isinstance(event, dict):
                    raise ValueError
                if source_format == 'claude':
                    native = native or event.get('sessionId')
                elif source_format == 'codex' and event.get('type') == 'session_meta':
                    native = native or event['payload']['id']
                elif source_format == 'dsh' and event.get('type') == 'session':
                    native = event['id']
                    if native_hint is not None and native_hint != native:
                        raise ValueError('指定的 DSH 会话 ID 与文件头不一致')
                opaque += cls.sealed(event)
                row = (cls.codex(event, line_no, legacy, codex_version) if source_format == 'codex'
                       else projectors[source_format](event, line_no))
                if kimi_loop:
                    row = kimi_loop.project(event, line_no, row, records)
                if source_format == 'claude' and not legacy and row is not None:
                    # Claude Code 2.1.284 closes a trailing summary with a synthetic assistant turn.
                    if (claude_version == cls.CLAUDE_PROJECTION and event.get('type') == 'assistant'
                            and row['role'] == 'assistant' and event['message'].get('model') == '<synthetic>'
                            and event['message'].get('content') == [{'type': 'text', 'text': 'No response requested.'}]):
                        continue
                    if event.get('type') == 'system' and event.get('subtype') == 'compact_boundary':
                        claude_boundary = event.get('uuid')
                    elif event.get('isCompactSummary'):
                        if (claude_boundary and event.get('parentUuid') == claude_boundary
                                and records[-1]['id'] == claude_boundary):
                            records.pop()
                        claude_boundary = None
                        claude_compact_prompt = event.get('promptId')
                    elif (row['role'] == 'user' and claude_compact_prompt
                          and event.get('promptId') == claude_compact_prompt
                          and row['text'].startswith(('<command-name>/compact</command-name>',
                                                     '<local-command-stdout>', '<local-command-stderr>'))):
                        continue
                if source_format == 'codex' and not legacy:
                    event_type = event.get('type')
                    payload = event.get('payload') or {}
                    message_type = payload.get('type') if event_type == 'event_msg' else None
                    if message_type == 'task_started':
                        imported_opening = not records and payload.get('turn_id') == 'external-import-turn-1'
                    if (imported_opening and codex_version > cls.CODEX_BEFORE_OPENING
                            and len(records) == 1 and records[0]['role'] == 'user'
                            and row and row['role'] == 'assistant'
                            and records[0]['text'] == cls.codex_opening(row['text'])):
                        records.pop()
                        imported_opening = False
                    # A compatibility notification can accompany the persisted checkpoint.
                    if event_type == 'compacted':
                        if last_compact == 'notification':
                            records.pop()
                        if (codex_version >= cls.CODEX_BEFORE_DELEGATIONS and codex_assistant
                                and records and records[-1] is codex_assistant[0]):
                            assistant, turn = codex_assistant
                            checkpoint_turn = (payload.get('resume_metadata') or {}).get('last_started_turn_id')
                            header, _, summary = row['text'].partition('\n')
                            # The local compactor stores its model reply before the checkpoint.
                            if (turn and turn == checkpoint_turn and summary == assistant['text']
                                    and header.startswith(cls.CODEX_LOCAL_SUMMARY_PREFIX)):
                                records.pop()
                                row = cls.row(row['id'], None, summary, 'compact')
                        last_compact = 'checkpoint'
                    elif message_type == 'context_compacted':
                        if last_compact == 'checkpoint':
                            last_compact = None
                            continue
                        last_compact = 'notification'
                    elif row is not None or message_type in ('task_started', 'task_complete', 'turn_aborted'):
                        last_compact = None
                        if row is not None and row['role'] == 'assistant':
                            meta = payload.get('internal_chat_message_metadata_passthrough') or {}
                            codex_assistant = (row, meta.get('turn_id'))
                        else:
                            codex_assistant = None
                if row is not None:
                    records.append(row)
            except (ValueError, KeyError, TypeError, AttributeError):
                bad.append(line_no)
        if not native or not isinstance(native, str):
            raise ValueError('未识别出原生会话 ID')
        if not records:
            raise ValueError('未解析出可流转的会话正文或 compact 段')
        return native, records, opaque, bad

    @staticmethod
    def write(path, data):
        with path.open('x', encoding='utf-8') as file:
            json.dump(data, file, ensure_ascii=False, indent=2)
            file.write('\n')

    @classmethod
    def capture(cls, source, provider, output, native_hint=None, claude_home=None, *, codex_parent=None):
        if provider == 'grok-bot':
            from grok_bot_history import GrokBotHistory
            return cls.capture_raw(GrokBotHistory.select(source, native_hint), provider, output, native_hint)
        if provider == 'claude-desktop' and source.suffix.lower() == '.json':
            source, _, _ = ClaudeSession.desktop_source(source, claude_home)
        if cls.FORMATS[provider] == 'gemini-takeout':
            from gemini_takeout import GeminiTakeout
            selected = GeminiTakeout.select_file(source, native_hint)
            return cls.capture_raw(selected, provider, output, native_hint)
        raw, native_hint = cls.read(source, provider, native_hint)
        assets = cls.claude_assets(source, provider, raw) if cls.FORMATS[provider] == 'claude' else {}
        return cls.capture_raw(raw, provider, output, native_hint, assets, codex_parent=codex_parent)

    @classmethod
    def claude_assets(cls, source, provider, raw):
        source = source.absolute()
        workspace = source.parent
        if workspace.parent.name != 'projects' or source.resolve() != source:
            return {}
        native = cls.projection(raw, provider)['native_session_id']
        try:
            sid = str(UUID(native))
        except ValueError:
            return {}
        if source.name != f'{sid}.jsonl':
            return {}
        home = workspace.parent.parent
        result = {}
        for root in (workspace / sid, home / 'file-history' / sid):
            if root.resolve() != root or not root.is_dir():
                continue
            for item in sorted(root.rglob('*')):
                if not item.is_file() or item.resolve() != item:
                    continue
                data, _ = cls.read(item, provider)
                result[item.relative_to(home).as_posix()] = data
        return result

    @classmethod
    def read(cls, source, provider, native_hint=None):
        if cls.FORMATS[provider] == 'agy':
            return AgySession.snapshot(source), native_hint
        before = source.stat()
        raw = source.read_bytes()
        after = source.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError('源会话仍在写入，等待空闲后重试')
        if cls.FORMATS[provider] == 'kimi' and native_hint is None and source.name == 'wire.jsonl' and source.parents[1].name == 'agents':
            state = source.parents[2] / 'state.json'
            if state.is_file():
                native_hint = json.loads(state.read_bytes())['id']
        if cls.FORMATS[provider] == 'grok' and source.name in {'updates.jsonl', 'events.jsonl'}:
            raw = GrokSession.snapshot(source, raw)
        return raw, native_hint

    @classmethod
    def projection(cls, raw, provider, native_hint=None, *, claude_version=CLAUDE_PROJECTION,
                   codex_version=CODEX_PROJECTION):
        source_format = cls.FORMATS[provider]
        identity, records, opaque, invalid = cls.parse(source_format, raw, native_hint,
                                                      claude_version=claude_version, codex_version=codex_version)
        return {'provider': provider, 'native_session_id': identity, 'opaque_record_count': opaque,
                'invalid_lines': invalid, 'records': cls.portable_rows(source_format, records)}

    @classmethod
    def capture_raw(cls, raw, provider, output, native_hint=None, owned_assets=None, *, codex_parent=None,
                    claude_version=CLAUDE_PROJECTION, codex_version=CODEX_PROJECTION):
        source_format = cls.FORMATS[provider]
        if source_format == 'claude-chat':
            selected = ClaudeChatExport.select(raw, native_hint)
            raw = json.dumps(selected, ensure_ascii=False, sort_keys=True).encode('utf-8')
        elif source_format == 'gemini-takeout':
            from gemini_takeout import GeminiTakeout
            if not native_hint:
                raise ValueError('Gemini Takeout 需要指定单条聊天 ID')
            raw = GeminiTakeout.select(raw, native_hint)
            native_hint = 'gemini-takeout:' + native_hint
        elif source_format not in {'dsh', 'kimi', 'grok', 'grok-bot-cache'} and native_hint is not None:
            raise ValueError('--native-session 仅用于 Claude Chat、Gemini Takeout、DSH、Kimi 和 Grok')
        effective, prefixes = raw, []
        if source_format == 'codex':
            effective, native_hint, prefixes = codex_lineage.resolve(raw, codex_parent)
        manifest = cls.projection(effective, provider, native_hint, claude_version=claude_version,
                                  codex_version=codex_version)
        if source_format == 'codex' and codex_version in (cls.CODEX_BEFORE_OPENING, cls.CODEX_PROJECTION):
            manifest['codex_projection'] = codex_version
        if source_format == 'claude' and claude_version == cls.CLAUDE_PROJECTION:
            manifest['claude_projection'] = cls.CLAUDE_PROJECTION
        if source_format == 'zcode':
            manifest['zcode_projection'] = cls.ZCODE_PROJECTION
        if source_format == 'trae-export':
            manifest['trae_projection'] = cls.TRAE_PROJECTION
        output.mkdir(parents=True, exist_ok=False)
        if prefixes:
            manifest['lineage'] = codex_lineage.archive(output, prefixes)
        filename = {'agy': 'native.sqlite3', 'opencode': 'native.json', 'claude-chat': 'native.json',
                    'aider': 'native.md', 'void': 'native.json', 'zcode': 'native.json', 'gemini-takeout': 'native.json',
                    'grok-app': 'native.json', 'trae-export': 'native.json', 'grok-agents': 'native.zip',
                    'grok-bot-cache': 'native.json'}
        raw_path = output / filename.get(source_format, 'native.jsonl')
        if source_format == 'dsh' and raw.startswith(cls.ZSTD):
            raw_path = raw_path.with_suffix('.jsonl.zstd')
        if source_format in ('grok', 'cursor') and raw.startswith(b'PK\x03\x04'):
            raw_path = raw_path.with_suffix('.zip')
        raw_path.write_bytes(raw)
        manifest.update(format=cls.FORMAT, raw_file=raw_path.name, raw_sha256=hashlib.sha256(raw).hexdigest())
        if owned_assets:
            manifest['owned_assets'] = []
            for name, data in owned_assets.items():
                target = output / 'assets' / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                manifest['owned_assets'].append({'path': name, 'sha256': hashlib.sha256(data).hexdigest(),
                                                 'bytes': len(data)})
        cls.write(output / 'session.json', manifest)
        return manifest

    @classmethod
    def verify(cls, path, *, current=False):
        snapshot = json.loads(path.read_text(encoding='utf-8'))
        if snapshot['format'] != cls.FORMAT or snapshot['raw_file'] not in {
            'native.jsonl', 'native.json', 'native.jsonl.zstd', 'native.sqlite3', 'native.zip', 'native.md'
        }:
            raise ValueError('快照格式无效')
        raw = path.with_name(snapshot['raw_file']).read_bytes()
        if hashlib.sha256(raw).hexdigest() != snapshot['raw_sha256']:
            raise ValueError('原生历史 SHA-256 与快照不符')
        source_format = cls.FORMATS[snapshot['provider']]
        assets = path.absolute().parent / 'assets'
        for asset in snapshot.get('owned_assets', []):
            relative = PurePosixPath(asset['path'])
            asset_path = assets / relative
            if (relative.is_absolute() or '..' in relative.parts or ':' in asset['path'] or '\\' in asset['path']
                    or asset_path.resolve() != asset_path or not asset_path.is_file()):
                raise ValueError(f"会话关联资产路径无效或缺失：{asset['path']}")
            data = asset_path.read_bytes()
            if len(data) != asset['bytes'] or hashlib.sha256(data).hexdigest() != asset['sha256']:
                raise ValueError(f"会话关联资产校验失败：{asset['path']}")
        hint = snapshot['native_session_id'] if source_format in {'dsh', 'kimi', 'grok', 'grok-bot-cache'} else None
        if 'lineage' in snapshot:
            if source_format != 'codex':
                raise ValueError('只有 Codex 分支可带父线程快照')
            raw, hint = codex_lineage.verify(path.parent, raw, snapshot['lineage'])
        versioned_claude = source_format == 'claude' and 'claude_projection' in snapshot
        versioned_codex = source_format == 'codex' and 'codex_projection' in snapshot
        if versioned_codex and snapshot['codex_projection'] not in (cls.CODEX_BEFORE_OPENING, cls.CODEX_PROJECTION):
            raise ValueError('无法识别 Codex 快照投影版本')
        if versioned_claude and snapshot['claude_projection'] != cls.CLAUDE_PROJECTION:
            raise ValueError('无法识别 Claude 快照投影版本')
        if source_format == 'zcode' and snapshot.get('zcode_projection', cls.ZCODE_PROJECTION) != cls.ZCODE_PROJECTION:
            raise ValueError('无法识别 ZCode 快照投影版本')
        if source_format == 'trae-export' and snapshot.get('trae_projection', cls.TRAE_PROJECTION) not in (2, cls.TRAE_PROJECTION):
            raise ValueError('无法识别 TRAE 快照投影版本')
        identity, records, opaque, bad = cls.parse(source_format, raw, hint)
        portable = cls.portable_rows(source_format, records)
        accepted = (records, portable)
        previous = portable
        if versioned_codex and snapshot['codex_projection'] == cls.CODEX_BEFORE_OPENING:
            identity, records, opaque, bad = cls.parse(source_format, raw, hint, codex_version=cls.CODEX_BEFORE_OPENING)
            previous = cls.portable_rows(source_format, records)
            accepted = (records, previous)
        if source_format == 'trae-export' and snapshot.get('trae_projection') == 2:
            from trae_history import TraeHistory
            identity, previous, opaque, bad = TraeHistory.parse(raw, hint, summaries=False)
            accepted = (previous,)
        if source_format == 'trae-export' and 'trae_projection' not in snapshot:
            identity, previous, opaque, bad = cls.parse(source_format, raw, hint, legacy=True)
            accepted = (previous,) if previous else ()
        if source_format == 'codex' and not versioned_codex:
            for version in (cls.CODEX_BEFORE_ABORT_FILTER, cls.CODEX_BEFORE_DELEGATIONS, cls.CODEX_BEFORE_SUMMARY_MERGE):
                if snapshot['records'] in accepted:
                    break
                identity, records, opaque, bad = cls.parse(source_format, raw, hint, codex_version=version)
                previous = cls.portable_rows(source_format, records)
                accepted = (records, previous)
        if source_format == 'zcode' and 'zcode_projection' not in snapshot and snapshot['records'] not in accepted:
            identity, records, opaque, bad = cls.parse(source_format, raw, hint, legacy=True)
            previous = cls.portable_rows(source_format, records)
            accepted = (records, previous)
        if source_format in {'kimi', 'dsh'} and snapshot['records'] not in accepted:
            identity, records, opaque, bad = cls.parse(source_format, raw, hint, desktop_events=False)
            previous = cls.portable_rows(source_format, records)
            accepted = (records, previous)
        if source_format == 'claude' and not versioned_claude and snapshot['records'] not in accepted:
            identity, records, opaque, bad = cls.parse(source_format, raw, hint,
                                                       claude_version=cls.CLAUDE_BEFORE_PLACEHOLDER_FILTER)
            previous = records
            accepted = (records,)
        if (not versioned_claude and not versioned_codex
                and source_format in {'codex', 'claude', 'kimi'} and snapshot['records'] not in accepted):
            # An existing transfer still needs the row count from its verified receipt.
            identity, records, opaque, bad = cls.parse(source_format, raw, hint, legacy=True)
            previous = cls.portable_rows(source_format, records)
            accepted = (records, previous)
        if ((identity, opaque, bad) != (snapshot['native_session_id'], snapshot['opaque_record_count'],
                                       snapshot['invalid_lines'])
                or snapshot['records'] not in accepted):
            raise ValueError('公开投影与原生记录不符')
        snapshot['records'] = portable if current else previous
        return snapshot

    @classmethod
    def transfer(cls, original, foreign_start=None, foreign_end=None):
        source = cls.verify(original)
        if ((source['provider'] == 'zcode' and 'zcode_projection' not in source)
                or (source['provider'] == 'trae-ide' and 'trae_projection' not in source)):
            source = cls.verify(original, current=True)
        if source['invalid_lines']:
            raise ValueError('来源存在无法解析的记录，请检查快照')
        records = source['records']
        resume = None
        if foreign_end is not None:
            end = cls.verify(foreign_end)
            if ((end['provider'] == 'zcode' and 'zcode_projection' not in end)
                    or (end['provider'] == 'trae-ide' and 'trae_projection' not in end)):
                end = cls.verify(foreign_end, current=True)
            if end['invalid_lines']:
                raise ValueError('接手历史存在无法解析的记录，请检查快照')
            records = end['records']
            if foreign_start is not None:
                start = cls.verify(foreign_start)
                if start['invalid_lines']:
                    raise ValueError('接手起点存在无法解析的记录，请检查快照')
                keys = ('provider', 'native_session_id')
                if any(start[key] != end[key] for key in keys):
                    raise ValueError('接手前后的快照不属于同一个原生会话')
                receipt = original.parent.parent / 'target.json'
                if original.parent.name == 'source' and receipt.is_file():
                    target = json.loads(receipt.read_bytes())
                    target_id = target.get('sessionId') or target.get('threadId')
                    if not target_id or target_id != start['native_session_id']:
                        raise ValueError('接手快照与本次迁移的目标会话 ID 不符')
                    target_provider = target.get('provider')
                    if target_provider and cls.FORMATS[target_provider] != cls.FORMATS[start['provider']]:
                        raise ValueError('接手快照与本次迁移的目标 Agent 不符')
                prefix = start['records']
                if records[:len(prefix)] != prefix and cls.FORMATS[start['provider']] in {'kimi', 'claude', 'codex', 'zcode', 'trae-export'}:
                    # The two snapshots may have been taken on different versions.
                    prefix = cls.verify(foreign_start, current=True)['records']
                    records = cls.verify(foreign_end, current=True)['records']
                if records[:len(prefix)] != prefix:
                    raise ValueError('接手历史的可读前缀发生变化，无法安全生成回传增量')
                records = records[len(prefix):]
            resume = {'agent': source['provider'], 'session_id': source['native_session_id']}
        return {'format': cls.HANDOFF, 'records': records, 'resume': resume}

    @classmethod
    def context(cls, handoff):
        if handoff['format'] != cls.HANDOFF:
            raise ValueError('交接文件格式无效')
        sections = []
        for record in handoff['records']:
            if record['kind'] == 'compact':
                sections.append('Context compaction checkpoint' + (':\n' + record['text'] if record['text'] else ''))
            elif record['kind'] == 'message' and record['role'] in {'user', 'assistant'}:
                sections.append(record['role'] + ':\n' + record['text'])
        return '\n\n'.join(sections)


class Cli:
    @staticmethod
    def main():
        parser = argparse.ArgumentParser(description='保全原生历史并生成跨 Agent 的会话交接')
        commands = parser.add_subparsers(dest='action', required=True)
        capture = commands.add_parser('capture')
        capture.add_argument('--provider', choices=SessionFlow.FORMATS, required=True)
        capture.add_argument('--source', type=Path, required=True)
        capture.add_argument('--output', type=Path, required=True)
        capture.add_argument('--native-session', help='Gemini Takeout 的聊天 ID，Claude Chat 或独立日志中的会话 ID')
        capture.add_argument('--claude-home', type=Path, help='解析 Desktop Code 会话索引时使用的 Claude Code 数据目录')
        verify = commands.add_parser('verify')
        verify.add_argument('--snapshot', type=Path, required=True)
        handoff = commands.add_parser('handoff')
        handoff.add_argument('--snapshot', type=Path, required=True)
        handoff.add_argument('--output', type=Path, required=True)
        merge = commands.add_parser('merge-back')
        merge.add_argument('--original', type=Path, required=True)
        merge.add_argument('--foreign-start', type=Path)
        merge.add_argument('--returned', type=Path, required=True)
        merge.add_argument('--output', type=Path, required=True)
        args = parser.parse_args()
        try:
            match args.action:
                case 'capture':
                    data = SessionFlow.capture(args.source, args.provider, args.output, args.native_session,
                                               args.claude_home)
                    print(f"已保存 {len(data['records'])} 项可读记录、{data['opaque_record_count']} 项受保护记录")
                case 'verify':
                    data = SessionFlow.verify(args.snapshot)
                    print(f"原生文件和 {len(data['records'])} 项可读记录核对通过")
                case 'handoff':
                    SessionFlow.write(args.output, SessionFlow.transfer(args.snapshot))
                case 'merge-back':
                    SessionFlow.write(args.output, SessionFlow.transfer(args.original, args.foreign_start, args.returned))
            return 0
        except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as error:
            print(f'MindSkiff：{error}', file=sys.stderr)
            return 1


if __name__ == '__main__':
    raise SystemExit(Cli.main())

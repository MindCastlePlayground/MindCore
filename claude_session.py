import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID, uuid5


class ClaudeSession:
    NAMESPACE = UUID('e662b2b3-59eb-5d18-aea7-9dbfe84f66cc')
    COMPACT_MARKER = '[迁移前的上下文压缩点]'

    @staticmethod
    def home():
        return Path(os.environ.get('CLAUDE_CONFIG_DIR', Path.home() / '.claude'))

    @classmethod
    def source(cls, home, session_id):
        session = str(UUID(session_id))
        path = cls.single_source(home.glob(f'projects/*/{session}.jsonl'), session)
        raw = path.read_bytes()
        tip = cls.tip(raw, session)
        project = Path(tip['cwd'])
        title = next((event['customTitle'] for line in reversed(raw.decode('utf-8-sig').split('\n'))
                      if line.strip() and (event := json.loads(line)).get('type') == 'custom-title'
                      and event.get('sessionId') == session and event.get('customTitle')), None)
        return path, project, title

    @classmethod
    def desktop_by_id(cls, home, session_id, desktop_home=None):
        if not session_id.startswith('local_'):
            return cls.source(desktop_home or home, session_id)
        native_id = 'local_' + str(UUID(session_id[len('local_'):]))
        if desktop_home:
            roots = [desktop_home]
        elif os.name == 'nt':
            local = Path(os.environ['LOCALAPPDATA'])
            roots = [Path(os.environ['APPDATA']) / 'Claude', local / 'Claude-3p', local / 'Claude-Data']
            packages = local / 'Packages'
            roots.extend(folder / 'LocalCache' / 'Roaming' / 'Claude' for folder in packages.glob('Claude_*'))
        else:
            roots = [Path.home() / 'Library' / 'Application Support' / 'Claude',
                     Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config')) / 'Claude']
        pattern = f'claude-code-sessions/*/*/{native_id}.json'
        indexes = {match.resolve() for root in roots for match in root.glob(pattern) if match.is_file()}
        if len(indexes) <= 1:
            return cls.desktop_source(cls.single_source(indexes, native_id), home)
        # Desktop can retain the same local ID across personal and third-party profiles.
        try:
            resolved = [cls.desktop_source(index, home) for index in sorted(indexes)]
        except (KeyError, ValueError, OSError, TypeError) as error:
            raise ValueError('多个 Claude 桌面索引无法核对，请用 --source-home 或 --source-file 指定') from error
        path, project, title = resolved[0]
        if any(p.resolve() != path.resolve() or cwd.resolve() != project.resolve()
               for p, cwd, _ in resolved[1:]):
            raise ValueError('多个 Claude 桌面索引指向不同会话或项目，请用 --source-home 或 --source-file 指定')
        return path, project, title if all(t == title for _, _, t in resolved) else None

    @staticmethod
    def single_source(paths, identity):
        matches = {path.resolve() for path in paths if path.is_file()}
        if len(matches) != 1:
            raise ValueError(f'找到 {len(matches)} 份 Claude 会话 {identity}，请核对数据目录或用 --source-file 指定')
        return matches.pop()

    @classmethod
    def project_dir(cls, home, project, session=None):
        project = project.resolve()
        key = cls.project_key(project)
        base = home / 'projects'
        if len(key) <= 200:
            return base / key
        # Older imports used the full directory name. Reuse an existing
        # transcript on retry, but put new sessions in the native directory.
        legacy = base / key
        if (session and re.fullmatch(r'[a-fA-F0-9-]+', session) and len(key) <= 255
                and (legacy / f'{session}.jsonl').is_file()):
            return legacy
        return base / (key[:200] + '-' + cls.project_suffix(project))

    @staticmethod
    def project_key(project):
        return re.sub(r'[^A-Za-z0-9-]', '-', str(project))

    @staticmethod
    def project_suffix(project):
        # Claude Code hashes the original UTF-16 path as a signed 32-bit
        # integer, then appends its absolute value in base 36.
        raw = str(project).encode('utf-16-le', 'surrogatepass')
        value = 0
        for i in range(0, len(raw), 2):
            value = (31 * value + raw[i] + (raw[i + 1] << 8)) & 0xffffffff
        value = min(value, 2**32 - value)
        suffix = ''
        while value:
            value, digit = divmod(value, 36)
            suffix = '0123456789abcdefghijklmnopqrstuvwxyz'[digit] + suffix
        return suffix or '0'

    @classmethod
    def desktop_source(cls, metadata, home=None):
        record = json.loads(metadata.read_bytes())
        session = str(UUID(record['cliSessionId']))
        if record['sessionId'] != metadata.stem or not metadata.stem.startswith('local_'):
            raise ValueError('请指定原生 Claude Desktop Code 的 local_*.json 会话索引')
        home = home or cls.home()
        candidates = []
        for field in ('cwd', 'originCwd', 'worktreePath'):
            value = record.get(field)
            if not isinstance(value, str) or not value or not Path(value).is_absolute():
                continue
            project = Path(value)
            transcript = cls.project_dir(home, project, session) / f'{session}.jsonl'
            if transcript.is_file():
                return transcript, project, record.get('title')
            candidates.append(project)
        matches = {}
        projects = home / 'projects'
        for project in candidates:
            # A Desktop worktree may be indexed by the original junction path.
            for key in dict.fromkeys((cls.project_key(project), cls.project_key(project.resolve()))):
                directories = [projects / key]
                if len(key) > 200:
                    directories.extend(projects.glob(key[:200] + '-?*'))
                for folder in directories:
                    transcript = folder / f'{session}.jsonl'
                    if transcript.is_file():
                        matches.setdefault(transcript.resolve(), project)
        if not matches:
            raise ValueError('找不到 Desktop Code 会话对应的 Claude JSONL，请核对 --claude-home')
        path = cls.single_source(matches, session)
        return path, matches[path], record.get('title')

    @classmethod
    def compact_text(cls, text):
        return cls.COMPACT_MARKER + ('\n' + text if text else '')

    @classmethod
    def entries(cls, rows, session, project, tip=None):
        tip = tip or {}
        parent = tip.get('uuid')
        timestamp = datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
        for row in rows:
            compact = row['kind'] == 'compact'
            role = 'user' if compact else row['role']
            text = cls.compact_text(row['text']) if compact else row['text']
            name = json.dumps([parent, row['id'], role, text], ensure_ascii=False)
            uid = str(uuid5(UUID(session), name))
            message = {'role': role, 'content': text}
            if role == 'assistant':
                message.update({
                    'id': 'msg_' + uid.replace('-', ''), 'type': 'message', 'model': '<synthetic>',
                    'content': [{'type': 'text', 'text': text}], 'stop_reason': 'end_turn',
                    'stop_sequence': None, 'usage': {'input_tokens': 0, 'output_tokens': 0},
                })
            entry = {
                'type': role, 'uuid': uid, 'parentUuid': parent, 'sessionId': session,
                'timestamp': timestamp, 'cwd': str(project), 'version': tip.get('version', '2.1.284'),
                'entrypoint': tip.get('entrypoint', 'cli'), 'userType': 'external', 'isSidechain': False,
                'message': message,
            }
            if compact:
                entry.update(subtype='mindcore_compact', compactSummary=row['text'])
            yield entry
            parent = uid

    @staticmethod
    def encode(entries):
        return ''.join(json.dumps(entry, ensure_ascii=False) + '\n' for entry in entries).encode('utf-8')

    @staticmethod
    def tip(raw, session):
        for line in reversed(raw.decode('utf-8-sig').split('\n')):
            if not line.strip():
                continue
            event = json.loads(line)
            if (event.get('sessionId') == session and not event.get('isSidechain') and event.get('uuid')
                    and 'parentUuid' in event and (event.get('type') in ('user', 'assistant')
                                                  or event.get('subtype') == 'compact_boundary')):
                return event
        raise ValueError('找不到 Claude 原会话的主历史链')

    @staticmethod
    def has_suffix(raw, expected):
        lines = (line for line in raw.split(b'\n') if line.strip())
        for entry in expected:
            line = next(lines, None)
            if line is None:
                return False
            actual = json.loads(line)
            if any(actual.get(key) != value for key, value in entry.items() if key != 'timestamp'):
                return False
        return True

    @classmethod
    def import_rows(cls, home: Path, project: Path, rows: list, identity: str, title: str):
        # The stable ID links repeated imports of the same source bytes to one session.
        session = str(uuid5(cls.NAMESPACE, identity))
        directory = cls.project_dir(home, project, session)
        path = directory / f'{session}.jsonl'
        entries = list(cls.entries(rows, session, project))
        directory.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            cls.install(path, cls.encode([*entries, {'type': 'custom-title', 'sessionId': session, 'customTitle': title}]))
        with path.open('rb') as file:
            for entry in entries:
                actual = json.loads(file.readline())
                if any(actual.get(key) != value for key, value in entry.items() if key != 'timestamp'):
                    raise ValueError(f'已有 Claude 会话的迁移前缀不匹配：{path}')
        return session, path

    @staticmethod
    def install(path, raw):
        with NamedTemporaryFile(dir=path.parent, delete=False) as file:
            stage = Path(file.name)
        try:
            stage.write_bytes(raw)
            # Both operations publish an entire file without replacing an existing destination.
            if os.name == 'nt':
                stage.rename(path)
            else:
                os.link(stage, path)
        except FileExistsError:
            pass
        finally:
            stage.unlink(missing_ok=True)

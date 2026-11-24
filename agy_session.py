import json
import os
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid5


class AgySession:
    """Antigravity CLI 1.5 SQLite conversation storage."""

    NAMESPACE = UUID('be51b26f-ae70-4104-af1a-e60b55a98dd3')
    USER, ASSISTANT, CHECKPOINT = 14, 15, 23
    DONE, CLI_SOURCE, CASCADE = 3, 17, 4
    SUMMARY = 'conversation_summaries.db'
    TRAJECTORY_SCHEMA = """
        PRAGMA user_version = 1;
        CREATE TABLE trajectory_meta (trajectory_id text PRIMARY KEY, cascade_id text,
                                      trajectory_type integer, source integer);
        CREATE TABLE steps (idx integer PRIMARY KEY, step_type integer NOT NULL DEFAULT 0,
                            status integer NOT NULL DEFAULT 0, has_subtrajectory numeric NOT NULL DEFAULT false,
                            metadata blob, error_details blob, permissions blob, task_details blob,
                            render_info blob, step_payload blob, step_format integer NOT NULL DEFAULT 0);
        CREATE INDEX idx_steps_status ON steps(status);
        CREATE INDEX idx_steps_step_type ON steps(step_type);
        CREATE TABLE gen_metadata (idx integer PRIMARY KEY, data blob, size integer NOT NULL DEFAULT 0);
        CREATE TABLE executor_metadata (idx integer PRIMARY KEY, data blob);
        CREATE TABLE parent_references (idx integer PRIMARY KEY, data blob);
        CREATE TABLE trajectory_metadata_blob (id text PRIMARY KEY DEFAULT 'main', data blob);
        CREATE TABLE battle_mode_infos (idx integer PRIMARY KEY, data blob);
    """
    SUMMARY_SCHEMA = """
        CREATE TABLE IF NOT EXISTS conversation_summaries (
            conversation_id text PRIMARY KEY, title text NOT NULL DEFAULT '', preview text NOT NULL DEFAULT '',
            step_count integer NOT NULL DEFAULT 0, last_modified_time datetime NOT NULL, workspace_uris text NOT NULL,
            status text NOT NULL DEFAULT '', source text NOT NULL DEFAULT '', project_id text NOT NULL DEFAULT '',
            agent_name text NOT NULL DEFAULT '', parent_conversation_id text NOT NULL DEFAULT '',
            nesting_depth integer NOT NULL DEFAULT 0, battle_id text NOT NULL DEFAULT '',
            winning_conversation_id text NOT NULL DEFAULT '', not_fully_idle numeric NOT NULL DEFAULT false,
            killed numeric NOT NULL DEFAULT false, last_user_input_time datetime NOT NULL,
            last_user_input_step_index integer NOT NULL DEFAULT -1, app_data_dir text NOT NULL DEFAULT '',
            raw_summary blob, group_id text NOT NULL DEFAULT ''
        )
    """

    @staticmethod
    def varint(number):
        data = bytearray()
        while number > 127:
            data.append((number & 127) | 128)
            number >>= 7
        data.append(number)
        return bytes(data)

    @classmethod
    def field(cls, number, value):
        if isinstance(value, int):
            return cls.varint(number << 3) + cls.varint(value)
        if isinstance(value, str):
            value = value.encode('utf-8')
        return cls.varint((number << 3) | 2) + cls.varint(len(value)) + value

    @staticmethod
    def read_varint(data, index):
        number = 0
        for shift in range(0, 70, 7):
            if index >= len(data):
                break
            byte = data[index]
            index += 1
            number |= (byte & 127) << shift
            if byte < 128:
                return number, index
        raise ValueError('Antigravity protobuf varint 无效')

    @classmethod
    def fields(cls, data):
        index = 0
        while index < len(data):
            tag, index = cls.read_varint(data, index)
            number, wire = tag >> 3, tag & 7
            if not number or wire not in (0, 1, 2, 5):
                raise ValueError('Antigravity protobuf 字段无效')
            if wire == 0:
                value, index = cls.read_varint(data, index)
            else:
                if wire == 2:
                    size, index = cls.read_varint(data, index)
                else:
                    size = 8 if wire == 1 else 4
                value = data[index:index + size]
                if len(value) != size:
                    raise ValueError('Antigravity protobuf 字段不完整')
                index += size
            yield number, value

    @staticmethod
    def connect_read(path):
        return sqlite3.connect(path.resolve(strict=True).as_uri() + '?mode=ro', uri=True)

    @classmethod
    def source(cls, home, session):
        from urllib.parse import unquote, urlsplit
        session = str(UUID(session))
        path = home / 'conversations' / f'{session}.db'
        project = title = None
        index = home / cls.SUMMARY
        if index.is_file():
            with closing(cls.connect_read(index)) as db:
                row = db.execute('SELECT title, workspace_uris FROM conversation_summaries WHERE conversation_id=?',
                                 (session,)).fetchone()
            if row:
                title, uris = row
                local = next((urlsplit(uri) for uri in json.loads(uris) if urlsplit(uri).scheme == 'file'), None)
                if local:
                    name = unquote(local.path)
                    if local.netloc:
                        name = '//' + local.netloc + name
                    elif len(name) >= 3 and name[0] == '/' and name[2] == ':':
                        name = name[1:]
                    project = Path(name)
        return path.resolve(strict=True), project, title

    @classmethod
    def snapshot(cls, path):
        with closing(cls.connect_read(path)) as src, closing(sqlite3.connect(':memory:')) as dst:
            src.backup(dst)
            dst.execute('PRAGMA journal_mode=DELETE')
            data = dst.serialize()
        # A SQLite backup copied from a WAL database retains the header flags.
        # A detached snapshot contains every committed page and has no WAL file.
        return data[:18] + b'\x01\x01' + data[20:]

    @classmethod
    def parse(cls, raw, native_hint=None):
        records, invalid = [], []
        try:
            with closing(sqlite3.connect(':memory:')) as db:
                db.deserialize(raw)
                native, = db.execute('SELECT cascade_id FROM trajectory_meta').fetchone()
                steps = db.execute('SELECT idx, step_type, step_format, step_payload FROM steps ORDER BY idx')
                for index, kind, encoding, data in steps:
                    if kind not in (cls.USER, cls.ASSISTANT, cls.CHECKPOINT):
                        continue
                    try:
                        if encoding != 0:
                            raise ValueError('未知 Antigravity step 格式')
                        if kind == cls.USER:
                            text = cls.text(data, 19, 2)
                            role = 'user'
                        elif kind == cls.ASSISTANT:
                            text = cls.text(data, 20, 1)
                            role = 'assistant'
                        else:
                            text = cls.text(data, 30, 5)
                            role = None
                        if text or kind == cls.CHECKPOINT:
                            records.append({'id': str(index), 'kind': 'message' if role else 'compact',
                                            'role': role, 'text': text})
                    except (TypeError, ValueError):
                        invalid.append(index + 1)
        except (sqlite3.Error, TypeError) as error:
            raise ValueError('无法识别 Antigravity CLI 会话数据库') from error
        if native_hint and native != native_hint:
            raise ValueError('Antigravity 会话 ID 与数据库不一致')
        if not (native and records):
            raise ValueError('未解析出 Antigravity 会话正文')
        # Step payloads and generation metadata may carry provider-private data.
        return native, records, 0, invalid

    @classmethod
    def text(cls, payload, outer, inner):
        value = dict(cls.fields(payload)).get(outer, b'')
        return dict(cls.fields(value)).get(inner, b'').decode('utf-8')

    @classmethod
    def import_rows(cls, home, project, rows, identity, title):
        session = str(uuid5(cls.NAMESPACE, identity))
        trajectory = str(uuid5(UUID(session), 'trajectory'))
        workspace = project.as_uri()
        project_id = 'default-cli-project'
        directory = home / 'conversations'
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f'{session}.db'
        now = datetime.now(timezone.utc)
        stamp = cls.timestamp(now)
        f = cls.field
        workspace_info = f(1, workspace) + f(3, '')
        trajectory_meta = (f(1, workspace_info) + f(2, stamp) + f(3, str(uuid5(UUID(session), 'executor')))
                           + f(6, session) + f(7, workspace) + f(18, project_id))
        if not path.exists():
            with tempfile.TemporaryDirectory(dir=directory) as temp:
                staging = Path(temp) / path.name
                with closing(sqlite3.connect(staging)) as db, db:
                    db.executescript(cls.TRAJECTORY_SCHEMA)
                    db.execute('INSERT INTO trajectory_meta VALUES (?, ?, ?, ?)',
                               (trajectory, session, cls.CASCADE, cls.CLI_SOURCE))
                    db.execute('INSERT INTO trajectory_metadata_blob (data) VALUES (?)', (trajectory_meta,))
                    db.executemany('INSERT INTO steps(idx, step_type, status, metadata, step_payload) '
                                   'VALUES (?, ?, ?, ?, ?)',
                                   (cls.step(i, row, session, trajectory, stamp) for i, row in enumerate(rows)))
                try:
                    os.link(staging, path)
                except FileExistsError:
                    pass
        index = home / cls.SUMMARY
        preview = next((row['text'] for row in rows if row['role'] == 'user'), '')[:175]
        last_user = max((i for i, row in enumerate(rows) if row['role'] == 'user'), default=-1)
        raw_summary = (f(1, preview) + f(2, len(rows)) + f(3, stamp) + f(4, trajectory) + f(5, 1)
                       + f(7, stamp) + f(9, workspace_info) + f(10, stamp) + f(15, f(1, title))
                       + f(17, trajectory_meta) + f(22, cls.CASCADE))
        timestamp = now.isoformat(sep=' ')
        with closing(sqlite3.connect(index)) as db, db:
            db.execute(cls.SUMMARY_SCHEMA)
            db.execute('INSERT OR IGNORE INTO conversation_summaries '
                       '(conversation_id, title, preview, step_count, last_modified_time, workspace_uris, '
                       'status, last_user_input_time, app_data_dir, project_id, last_user_input_step_index, raw_summary) '
                       'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                       (session, title, preview, len(rows), timestamp, json.dumps([workspace]),
                        'CASCADE_RUN_STATUS_IDLE', timestamp, home.name, project_id, last_user, raw_summary))
        return session, path

    @classmethod
    def timestamp(cls, now):
        return cls.field(1, int(now.timestamp())) + cls.field(2, now.microsecond * 1000)

    @classmethod
    def step(cls, index, row, session, trajectory, stamp):
        f = cls.field
        text = row['text']
        if row['kind'] == 'compact':
            kind, outer, source = cls.CHECKPOINT, 30, 5
            # Without a readable summary, keep the boundary without truncating
            # the model context at an empty checkpoint.
            payload = f(5, text) + f(12, index) if text else b''
        elif row['role'] == 'user':
            kind, outer, source = cls.USER, 19, 4
            payload = f(2, text) + f(3, f(1, text))
        else:
            kind, outer, source = cls.ASSISTANT, 20, 2
            payload = f(1, text) + f(8, text)
        reference = f(1, trajectory) + (f(2, index) if index else b'') + f(4, session)
        metadata = (f(1, stamp) + f(3, source) + f(12, str(uuid5(UUID(session), str(index))))
                    + f(20, reference))
        return (index, kind, cls.DONE, metadata,
                f(1, kind) + f(4, cls.DONE) + f(5, metadata) + f(outer, payload))

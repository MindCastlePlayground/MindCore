import json
import os
import sqlite3
import tempfile
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid5


class AgySession:
    """Antigravity CLI 1.5 SQLite conversation storage."""

    @staticmethod
    def desktop_home(override=None):
        return (override or Path.home() / '.gemini' / 'antigravity').resolve()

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

    @staticmethod
    def same_snapshot(original: bytes, current: bytes) -> bool:
        """Opening the store in agy can update SQLite's writer version and change counters."""
        if current == original:
            return True
        if len(current) != len(original) or len(original) < 100:
            return False
        # File change counter (24..27), version-valid-for and SQLite version (92..99).
        # Compare every other byte, including schema, user_version and private records.
        return (original[:24] == current[:24] and original[28:92] == current[28:92]
                and memoryview(original)[100:] == memoryview(current)[100:])

    @classmethod
    def return_rows(cls, path: Path, original: bytes, session: str, rows: list, backup: Path) -> Path:
        """Append portable steps to an existing Antigravity trajectory transactionally."""
        path, backup = Path(path), Path(backup)
        session = str(UUID(session))
        if path.name != f"{session}.db" or path.parent.name != "conversations" or path.is_symlink():
            raise ValueError("Antigravity conversation path and ID do not match")
        path = path.resolve(strict=True)
        if not backup.is_dir():
            raise ValueError("backup must be an existing operation directory")
        if not isinstance(original, bytes) or not isinstance(rows, list) or not rows:
            raise TypeError("original must be bytes and rows must be a non-empty list")
        native, prior, _, invalid = cls.parse(original, session)
        if native != session or invalid:
            raise ValueError("Antigravity original snapshot is invalid or has a different conversation ID")
        normalized = []
        for index, row in enumerate(rows):
            if not isinstance(row, dict) or row.get("kind") not in {"message", "compact"}:
                raise ValueError(f"invalid portable row at index {index}")
            role, text = row.get("role"), row.get("text")
            if not isinstance(text, str):
                raise ValueError(f"portable row text at index {index} must be a string")
            if row["kind"] == "message" and role not in {"user", "assistant"}:
                raise ValueError(f"invalid portable role at index {index}")
            if row["kind"] == "compact" and role is not None:
                raise ValueError(f"compact row at index {index} must have null role")
            normalized.append({"id": str(row.get("id", index)), "kind": row["kind"], "role": role, "text": text})

        current_snapshot = cls.snapshot(path)
        append_rows = normalized
        if not cls.same_snapshot(original, current_snapshot):
            if not cls._same_database_prefix(original, current_snapshot):
                raise ValueError("Antigravity original history or metadata changed since snapshot")
            current_native, current_rows, _, current_invalid = cls.parse(current_snapshot, session)
            suffix = current_rows[len(prior):] if current_native == session else []
            simplify = lambda sequence: [(r["kind"], r["role"], r["text"]) for r in sequence]
            with closing(sqlite3.connect(":memory:")) as original_db:
                original_db.deserialize(original)
                max_old = original_db.execute("SELECT COALESCE(MAX(idx), -1) FROM steps").fetchone()[0]
            with closing(sqlite3.connect(":memory:")) as current_db:
                current_db.deserialize(current_snapshot)
                trajectory, = current_db.execute("SELECT trajectory_id FROM trajectory_meta").fetchone()
                added_steps = current_db.execute(
                    "SELECT idx, step_type, status, has_subtrajectory, metadata, error_details, permissions, "
                    "task_details, render_info, step_payload, step_format FROM steps WHERE idx > ? ORDER BY idx",
                    (max_old,),
                ).fetchall()
            prefix_count = 0
            count = len(added_steps)
            if (not current_invalid and 0 < count <= len(normalized)
                    and simplify(suffix) == simplify(normalized[:count])
                    and cls._returned_steps_match(added_steps, normalized[:count], session, trajectory,
                                                  max_old + 1)):
                prefix_count = count
            if prefix_count == len(normalized):
                return path
            if not prefix_count:
                raise ValueError("Antigravity conversation changed since snapshot; refusing to append")
            append_rows = normalized[prefix_count:]

        backup_path = backup / "original-antigravity.db"
        if backup_path.exists():
            if backup_path.read_bytes() != current_snapshot:
                raise ValueError("backup contains different Antigravity database bytes")
        else:
            with backup_path.open("xb") as stream:
                stream.write(current_snapshot)
                stream.flush()
                os.fsync(stream.fileno())

        now = datetime.now(timezone.utc)
        stamp = cls.timestamp(now)
        with closing(sqlite3.connect(path, timeout=10)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            # Recheck after taking SQLite's writer lock to avoid appending to a concurrent edit.
            if cls.snapshot(path) != current_snapshot:
                raise ValueError("Antigravity conversation changed before append")
            trajectory, current_session = db.execute(
                "SELECT trajectory_id, cascade_id FROM trajectory_meta"
            ).fetchone()
            if current_session != session:
                raise ValueError("Antigravity trajectory ID changed after snapshot")
            start = db.execute("SELECT COALESCE(MAX(idx), -1) + 1 FROM steps").fetchone()[0]
            db.executemany(
                "INSERT INTO steps(idx, step_type, status, metadata, step_payload) VALUES (?, ?, ?, ?, ?)",
                (cls.step(start + i, row, session, trajectory, stamp) for i, row in enumerate(append_rows)),
            )
        returned = cls.parse(cls.snapshot(path), session)
        simplify = lambda sequence: [(r["kind"], r["role"], r["text"]) for r in sequence]
        if simplify(returned[1][-len(append_rows):]) != simplify(append_rows):
            raise ValueError("Antigravity returned history did not match requested rows")
        return path

    @classmethod
    def _returned_steps_match(cls, actual, rows, session, trajectory, start):
        """Validate the full native step encoding, including MindSkiff's step ID."""
        if len(actual) != len(rows):
            return False
        for offset, (record, row) in enumerate(zip(actual, rows)):
            index = start + offset
            try:
                metadata = record[4]
                stamp = dict(cls.fields(metadata))[1]
                expected = cls.step(index, row, session, trajectory, stamp)
            except (IndexError, KeyError, TypeError, ValueError):
                return False
            idx, kind, status, expected_metadata, expected_payload = expected
            if (record[0] != idx or record[1] != kind or record[2] != status or record[3] != 0
                    or record[4] != expected_metadata or record[5:9] != (None, None, None, None)
                    or record[9] != expected_payload or record[10] != 0):
                return False
        return True

    @classmethod
    def _same_database_prefix(cls, original, current):
        """Allow only appended steps; reject edits to prior steps, metadata, or schema."""
        try:
            with closing(sqlite3.connect(":memory:")) as old_db, closing(sqlite3.connect(":memory:")) as new_db:
                old_db.deserialize(original)
                new_db.deserialize(current)
                old_schema = old_db.execute(
                    "SELECT type, name, tbl_name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' "
                    "ORDER BY type, name"
                ).fetchall()
                new_schema = new_db.execute(
                    "SELECT type, name, tbl_name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' "
                    "ORDER BY type, name"
                ).fetchall()
                if old_schema != new_schema:
                    return False
                old_tables = [row[0] for row in old_db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                )]
                new_tables = [row[0] for row in new_db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                )]
                if set(old_tables) != set(new_tables) or "steps" not in old_tables:
                    return False
                for table in old_tables:
                    escaped = table.replace('"', '""')
                    old_columns = [row[1] for row in old_db.execute(f'PRAGMA table_info("{escaped}")')]
                    new_columns = [row[1] for row in new_db.execute(f'PRAGMA table_info("{escaped}")')]
                    if old_columns != new_columns:
                        return False
                    if table == "steps":
                        old_rows = old_db.execute('SELECT * FROM "steps" ORDER BY idx').fetchall()
                        new_rows = new_db.execute('SELECT * FROM "steps" ORDER BY idx').fetchall()
                        if new_rows[:len(old_rows)] != old_rows:
                            return False
                    else:
                        old_rows = old_db.execute(f'SELECT * FROM "{escaped}"').fetchall()
                        new_rows = new_db.execute(f'SELECT * FROM "{escaped}"').fetchall()
                        if Counter(old_rows) != Counter(new_rows):
                            return False
                return True
        except sqlite3.Error:
            return False

    @classmethod
    def text(cls, payload, outer, inner):
        value = dict(cls.fields(payload)).get(outer, b'')
        return dict(cls.fields(value)).get(inner, b'').decode('utf-8')

    @classmethod
    def import_rows(cls, home, project, rows, identity, title, *, desktop=False):
        session = str(uuid5(cls.NAMESPACE, identity))
        trajectory = str(uuid5(UUID(session), 'trajectory'))
        workspace = project.as_uri()
        project_id = '' if desktop else 'default-cli-project'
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
                               (trajectory, session, cls.CASCADE, 1 if desktop else cls.CLI_SOURCE))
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

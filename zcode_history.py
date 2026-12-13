"""Native snapshots of ZCode CLI/Desktop conversations.

The snapshot keeps the native session, message, and part JSON payloads intact;
``parse`` provides a deliberately small user/assistant text projection.
"""

from __future__ import annotations

import base64
import json
import sqlite3
import urllib.parse
from pathlib import Path

from zcode_store import ZCodeStore


class ZCodeHistory(ZCodeStore):
    """Read one ZCode session from ``~/.zcode/cli/db/db.sqlite``."""

    _FORMAT = "mindcore-zcode-snapshot"
    _VERSION = 1
    _SESSION_COLUMNS = (
        "id", "project_id", "workspace_id", "parent_id", "slug", "directory",
        "path", "title", "version", "time_created", "time_updated", "time_archived",
        "owner_project_path", "time_deleted",
    )

    @classmethod
    def source(cls, home: Path, session: str) -> tuple[bytes, Path | None, str | None]:
        """Return a lossless read-only snapshot for the exact native session ID."""
        if not isinstance(session, str) or not session or len(session) > 256 or "\x00" in session:
            raise ValueError("invalid ZCode session ID")
        database = Path(home).expanduser() / "cli" / "db" / "db.sqlite"
        if not database.is_file():
            raise FileNotFoundError("ZCode CLI database not found")
        uri = "file:" + urllib.parse.quote(database.resolve().as_posix(), safe="/:") + "?mode=ro"
        journals = [Path(str(database) + ext) for ext in ("-wal", "-shm", "-journal")]
        closed = not any(j.exists() for j in journals)
        previous = database.stat()
        if closed:
            uri += "&immutable=1"
        connection = None
        try:
            connection = sqlite3.connect(uri, uri=True, timeout=5)
            connection.execute("PRAGMA query_only = ON")
            connection.execute("BEGIN")
            result = cls._snapshot(connection, session)
            after = database.stat()
            if closed and (any(getattr(after, key) != getattr(previous, key)
                               for key in ("st_ino", "st_mtime_ns", "st_size")) or any(j.exists() for j in journals)):
                raise ValueError("读取期间 ZCode 会话库发生变化，请重试")
            return result
        except sqlite3.Error as exc:
            raise ValueError("could not read ZCode session database") from exc
        finally:
            if connection is not None:
                connection.close()

    @classmethod
    def _snapshot(cls, connection, session):
        session_columns = cls._columns(connection, "session")
        message_columns = cls._columns(connection, "message")
        part_columns = cls._columns(connection, "part")
        cls._require_columns(session_columns, ("id", "directory", "path", "title"), "session")
        cls._require_columns(message_columns, ("id", "session_id", "data", "sequence"), "message")
        cls._require_columns(part_columns, ("id", "message_id", "session_id", "data", "sequence"), "part")

        select_columns = [name for name in cls._SESSION_COLUMNS if name in session_columns]
        row = connection.execute(
            "SELECT " + ", ".join('"' + name + '"' for name in select_columns)
            + " FROM session WHERE id = ?", (session,),
        ).fetchone()
        native_session = dict(zip(select_columns, row or ()))
        if row is None or native_session.pop("time_deleted", None) is not None:
            raise FileNotFoundError("ZCode session not found")
        # Upgrading an existing profile adds nullable columns. Keep its snapshot
        # stable until the application actually records a project owner.
        if native_session.get("owner_project_path") is None:
            native_session.pop("owner_project_path", None)
        if native_session.get("id") != session:
            raise ValueError("ZCode session ID does not match its database key")

        messages = cls._read_records(connection, "message", session)
        parts = cls._read_records(connection, "part", session)
        entry_columns = cls._columns(connection, "session_entry") if cls._table_exists(connection, "session_entry") else set()
        entries = cls._read_session_entries(connection, entry_columns, session)
        snapshot = {
            "format": cls._FORMAT,
            "version": cls._VERSION,
            "session": native_session,
            "messages": messages,
            "parts": parts,
            "session_entries": entries,
        }
        raw = json.dumps(snapshot, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
        directory = native_session.get("directory") or native_session.get("path") or native_session.get("owner_project_path")
        project = Path(directory) if isinstance(directory, str) and directory else None
        title = native_session.get("title")
        return raw, project, title if isinstance(title, str) else None

    @staticmethod
    def _columns(connection, table):
        if table not in {"session", "message", "part", "session_entry"}:
            raise ValueError("unsupported ZCode table")
        return {row[1] for row in connection.execute(f'PRAGMA table_info("{table}")')}

    @staticmethod
    def _table_exists(connection, table):
        return connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None

    @staticmethod
    def _require_columns(actual, required, table):
        if not set(required).issubset(actual):
            raise ValueError(f"unsupported ZCode {table} schema")

    @staticmethod
    def _read_records(connection, table, session):
        rows = connection.execute(
            'SELECT "id", "message_id", "data", "sequence" FROM part '
            'WHERE session_id = ? ORDER BY sequence, id', (session,),
        ).fetchall() if table == "part" else connection.execute(
            'SELECT "id", "data", "sequence" FROM message WHERE session_id = ? ORDER BY sequence, id',
            (session,),
        ).fetchall()
        records = []
        for row in rows:
            if table == "part":
                record_id, message_id, data, sequence = row
            else:
                record_id, data, sequence = row
                message_id = None
            if not isinstance(record_id, str) or not isinstance(data, (str, bytes)):
                raise ValueError(f"invalid ZCode {table} record")
            payload = data.encode("utf-8") if isinstance(data, str) else data
            records.append({"id": record_id, "message_id": message_id,
                            "sequence": sequence, "data_b64": base64.b64encode(payload).decode("ascii")})
        return records

    @classmethod
    def _read_session_entries(cls, connection, columns, session):
        if not columns:
            return []
        cls._require_columns(columns, ("id", "session_id", "type", "data"), "session_entry")
        selected = [name for name in ("id", "type", "data", "time_created", "time_updated") if name in columns]
        rows = connection.execute(
            "SELECT " + ", ".join('"' + name + '"' for name in selected)
            + ' FROM session_entry WHERE session_id = ? ORDER BY '
            + ('"time_created", ' if "time_created" in columns else "") + '"id"', (session,),
        ).fetchall()
        entries = []
        for row in rows:
            record = dict(zip(selected, row))
            data = record.pop("data")
            if not isinstance(data, (str, bytes)):
                raise ValueError("invalid ZCode session_entry record")
            payload = data.encode("utf-8") if isinstance(data, str) else data
            record["data_b64"] = base64.b64encode(payload).decode("ascii")
            entries.append(record)
        return entries

    @classmethod
    def parse(cls, raw: bytes, native_hint=None, *, legacy=False):
        """Return (session ID, portable text rows, opaque count, invalid indexes).

        All native payloads remain available in ``raw``. Non-text parts (tools,
        reasoning, files, and other structured content) count as opaque instead
        of being represented as portable user-facing messages.
        """
        try:
            snapshot = json.loads(raw.decode("utf-8"))
        except (AttributeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("invalid ZCode snapshot JSON") from exc
        if not isinstance(snapshot, dict) or snapshot.get("format") != cls._FORMAT or snapshot.get("version") != cls._VERSION:
            raise ValueError("unsupported ZCode snapshot format")
        session = snapshot.get("session")
        session_id = session.get("id") if isinstance(session, dict) else None
        if not isinstance(session_id, str) or not session_id:
            raise ValueError("ZCode snapshot has no session ID")
        if native_hint is not None and native_hint != session_id:
            raise ValueError("ZCode session ID does not match the requested session")
        messages, parts = snapshot.get("messages"), snapshot.get("parts")
        if not isinstance(messages, list) or not isinstance(parts, list):
            raise ValueError("ZCode snapshot is missing native message/part lists")

        parts_by_message = {}
        opaque = 0
        invalid = []
        for index, entry in enumerate(parts, 1):
            try:
                if not isinstance(entry, dict) or not isinstance(entry.get("message_id"), str):
                    raise ValueError
                payload = cls._decode_record(entry)
                parts_by_message.setdefault(entry["message_id"], []).append(payload)
            except (ValueError, TypeError):
                invalid.append(f"part:{index}")
        records = []
        seen_messages = set()
        for index, entry in enumerate(messages, 1):
            try:
                if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                    raise ValueError
                message_id = entry["id"]
                if message_id in seen_messages:
                    raise ValueError
                seen_messages.add(message_id)
                data = cls._decode_record(entry)
                role = data.get("role")
                if role not in {"user", "assistant"} or (not legacy and cls._hidden(data)):
                    opaque += 1
                    continue
                text_fragments = []
                for part in parts_by_message.get(message_id, []):
                    if part.get("type") == "text" and isinstance(part.get("text"), str):
                        if part["text"].strip():
                            text_fragments.append(part["text"])
                    elif part.get("type") not in {"step-start", "step-finish"}:
                        opaque += 1
                message_content = data.get("content")
                if not text_fragments and isinstance(message_content, str) and message_content.strip():
                    text_fragments.append(message_content)
                text = "\n".join(text_fragments)
                if text.strip():
                    if role == "assistant" and data.get("mindcoreCompact") is True and text.startswith(cls.SUMMARY):
                        records.append({"id": message_id, "kind": "compact", "role": None,
                                        "text": text[len(cls.SUMMARY):].removeprefix("\n")})
                    else:
                        records.append({"id": message_id, "kind": "message", "role": role, "text": text})
                else:
                    opaque += 1
            except (ValueError, TypeError, AttributeError):
                invalid.append(f"message:{index}")
        if not records:
            raise ValueError("ZCode snapshot contains no portable messages")
        return session_id, records, opaque, invalid

    @staticmethod
    def _hidden(data):
        # 0.18.4 stores model-only environment and tool reminders as user messages.
        semantics = data.get("semantics")
        return data.get("visibility") == "model-only" or (
            isinstance(semantics, dict) and semantics.get("transcriptVisibility") == "hidden")

    @staticmethod
    def _decode_record(record):
        encoded = record.get("data_b64")
        if not isinstance(encoded, str):
            raise ValueError("missing ZCode native record payload")
        data = json.loads(base64.b64decode(encoded, validate=True).decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("ZCode native record payload is not an object")
        return data

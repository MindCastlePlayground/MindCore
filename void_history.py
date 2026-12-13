"""Read one Void chat thread from the application-scoped state database."""

from __future__ import annotations

import json
import hashlib
import os
import sqlite3
import urllib.parse
import uuid
from datetime import datetime, timezone
from pathlib import Path

from claude_session import ClaudeSession


class VoidHistory:
    """Read, import, and append portable messages in Void's global thread store."""

    _KEY = "void.chatThreadStorageII"
    _NAMESPACE = uuid.UUID("f76f3428-e1c1-5e39-a4d4-755aad2f7678")

    @classmethod
    def source(cls, home: Path, session: str) -> tuple[bytes, None, None]:
        home = Path(home).expanduser()
        if not isinstance(session, str) or not session or len(session) > 256:
            raise ValueError("invalid Void thread ID")
        database = home / "User" / "globalStorage" / "state.vscdb"
        if not database.is_file():
            raise FileNotFoundError("Void state.vscdb not found")
        uri = "file:" + urllib.parse.quote(database.resolve().as_posix(), safe="/:") + "?mode=ro"
        connection = None
        try:
            connection = sqlite3.connect(uri, uri=True, timeout=5)
            connection.execute("PRAGMA query_only = ON")
            connection.execute("BEGIN")
            rows = connection.execute(
                "SELECT CAST(value AS BLOB), json_valid(value) FROM ItemTable WHERE key = ?", (cls._KEY,)
            ).fetchall()
            if not rows:
                raise FileNotFoundError("Void chat thread storage key not found")
            if len(rows) != 1:
                raise ValueError("duplicate Void chat thread storage records")
            raw, valid = rows[0]
            if not isinstance(raw, bytes):
                raise ValueError("invalid Void chat thread storage value")
            if valid != 1:
                raise ValueError("invalid Void chat thread storage JSON")
            thread_raw = cls._extract_thread(raw, session)
            thread = cls._json_object(thread_raw, "thread")
            if thread.get("id") != session:
                raise ValueError("Void thread ID does not match its storage key")
            return thread_raw, None, None
        except sqlite3.Error as exc:
            raise ValueError("could not read Void state database") from exc
        finally:
            if connection is not None:
                connection.close()

    @classmethod
    def import_rows(cls, home, project, rows, identity, title):
        """Import portable messages into the explicitly selected Void profile.

        Void stores chats application-wide and has no native title/project fields
        on ThreadType, so those arguments are used only to derive a stable ID.
        """
        home = Path(home).expanduser().resolve()
        identity = str(identity)
        if not identity:
            raise ValueError("Void import requires a source identity")
        project_key = str(Path(project).expanduser().resolve()) if project is not None else ""
        normalized = cls._normalize_rows(rows)
        payload = json.dumps(normalized, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":")).encode("utf-8")
        digest = hashlib.sha256(payload).hexdigest()
        session = str(uuid.uuid5(cls._NAMESPACE, f"import:{identity}:{project_key}"))
        messages = cls._messages(normalized)
        now = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        thread = {"id": session, "createdAt": now, "lastModified": now, "messages": messages,
                  "filesWithUserChanges": {},
                  "state": {"currCheckpointIdx": None, "stagingSelections": [],
                            "focusedMessageIdx": None, "linksOfMessageIdx": {}}}
        database = cls._database(home)
        try:
            connection = cls._open_write(database)
            with connection:
                raw_map = cls._read_map_value(connection, create=True)
                existing = cls._try_thread(raw_map, session)
                if existing is not None:
                    if cls._is_import_prefix(existing, messages):
                        return session, database
                    # Keep an occupied native ID intact. A content-derived ID
                    # makes a retry stable while retaining the original thread.
                    session = str(uuid.uuid5(cls._NAMESPACE, f"branch:{session}:{digest}"))
                    existing = cls._try_thread(raw_map, session)
                    if existing is not None:
                        if cls._is_import_prefix(existing, messages):
                            return session, database
                        raise FileExistsError("Void import branch ID is occupied by different content")
                thread["id"] = session
                value = cls._upsert_member(raw_map, session, cls._dump(thread))
                cls._write_map_value(connection, value)
            return session, database
        except sqlite3.Error as exc:
            raise ValueError("could not write Void state database; ensure Void is closed") from exc
        finally:
            if "connection" in locals():
                connection.close()

    @classmethod
    def return_rows(cls, path, original, session, rows, run):
        """Append returned messages to the exact original Void thread snapshot."""
        path = Path(path).expanduser()
        if path.is_symlink():
            raise ValueError("Void state database must not be a symlink")
        path = path.resolve(strict=True)
        if path.name != "state.vscdb" or path.parent.name != "globalStorage" or path.parent.parent.name != "User":
            raise ValueError("Void return path must be User/globalStorage/state.vscdb")
        if path.is_symlink() or not path.is_file():
            raise ValueError("Void state database must be an existing regular file")
        if not isinstance(original, bytes):
            raise TypeError("original Void thread must be bytes")
        prior = cls._json_object(original, "original thread")
        if prior.get("id") != session:
            raise ValueError("Void original thread ID does not match the requested session")
        normalized = cls._normalize_rows(rows)
        backup_dir = Path(run)
        if not backup_dir.is_dir():
            raise ValueError("Void return run directory must already exist")
        backup_path = backup_dir / "original-void-thread.json"
        try:
            connection = cls._open_write(path)
            with connection:
                raw_map = cls._read_map_value(connection, create=False)
                current_raw = cls._try_thread(raw_map, session)
                if current_raw is None:
                    raise FileNotFoundError("Void original thread no longer exists")
                current = cls._json_object(current_raw, "current thread")
                original_messages = prior.get("messages")
                current_messages = current.get("messages")
                if not isinstance(original_messages, list) or not isinstance(current_messages, list):
                    raise ValueError("Void original/current thread messages are invalid")
                offset = len(original_messages)
                if current_messages[:offset] != original_messages:
                    raise ValueError("Void original thread changed since snapshot; refusing to overwrite")
                actual_suffix = current_messages[offset:]
                # Compare the native payload, including selections and reasoning. Older
                # versions may have lost tags on reopen, but can still confirm a full replay.
                additions = cls._messages(normalized)
                previous = min(len(actual_suffix), len(additions))
                if [cls._without_return_tag(m) for m in actual_suffix[:previous]] != additions[:previous]:
                    raise ValueError("Void thread has conflicting additions since snapshot")
                if previous == len(additions):
                    return path
                if any(not m.get("mindcoreReturn") for m in actual_suffix):
                    raise ValueError("Void thread has conflicting additions since snapshot")
                additions = additions[previous:]
                return_tag = hashlib.sha256(original + json.dumps(
                    normalized[previous:], ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
                for message in additions:
                    message["mindcoreReturn"] = return_tag
                if backup_path.exists():
                    if backup_path.read_bytes() != current_raw:
                        raise ValueError("run directory contains a different original Void thread")
                else:
                    with backup_path.open("xb") as stream:
                        stream.write(current_raw)
                message_span = cls._object_span(current_raw, "messages")
                appended_messages = cls._append_array(message_span, additions)
                stamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
                updated_thread = cls._patch_object(current_raw, {
                    "messages": appended_messages,
                    "lastModified": cls._dump(stamp),
                })
                updated = cls._upsert_member(raw_map, session, updated_thread)
                cls._write_map_value(connection, updated)
            return path
        except sqlite3.Error as exc:
            raise ValueError("could not write Void state database; ensure Void is closed") from exc
        finally:
            if "connection" in locals():
                connection.close()

    @classmethod
    def _normalize_rows(cls, rows):
        if not isinstance(rows, list) or not rows:
            raise ValueError("Void import/return requires non-empty portable rows")
        normalized = []
        for index, row in enumerate(rows):
            if not isinstance(row, dict) or row.get("kind") not in {"message", "compact"}:
                raise ValueError(f"Void has no native representation for row at index {index}")
            role, text = row.get("role"), row.get("text")
            if row["kind"] == "compact":
                if role is not None or not isinstance(text, str):
                    raise ValueError(f"invalid Void compact boundary at index {index}")
                normalized.append({"kind": "compact", "role": None, "text": text})
                continue
            if role not in {"user", "assistant"} or not isinstance(text, str):
                raise ValueError(f"invalid Void portable message at index {index}")
            normalized.append({"kind": "message", "role": role, "text": text})
        return normalized

    @staticmethod
    def _messages(rows):
        messages = []
        for row in rows:
            if row["kind"] == "compact":
                text = ClaudeSession.compact_text(row["text"])
                messages.append({"role": "assistant", "displayContent": text, "reasoning": "",
                                 "anthropicReasoning": None, "mindcoreCompact": True})
                continue
            if row["role"] == "user":
                messages.append({"role": "user", "content": row["text"],
                                 "displayContent": row["text"], "selections": None,
                                 "state": {"stagingSelections": [], "isBeingEdited": False}})
            else:
                messages.append({"role": "assistant", "displayContent": row["text"],
                                 "reasoning": "", "anthropicReasoning": None})
        return messages

    @classmethod
    def _is_import_prefix(cls, thread_raw, messages):
        try:
            thread = cls._json_object(thread_raw, "existing thread")
            existing = thread.get("messages")
            return isinstance(existing, list) and existing[:len(messages)] == messages
        except ValueError:
            return False

    @staticmethod
    def _without_return_tag(message):
        if not isinstance(message, dict):
            return message
        return {key: value for key, value in message.items() if key != "mindcoreReturn"}

    @classmethod
    def _object_span(cls, raw, key):
        text = raw.decode("utf-8")
        members, _, _ = cls._scan_members(text)
        if key not in members:
            raise ValueError(f"Void thread is missing {key}")
        start, end = members[key]
        return text[start:end].encode("utf-8")

    @classmethod
    def _append_array(cls, raw, additions):
        text = raw.decode("utf-8")
        parsed = json.loads(text)
        if not isinstance(parsed, list):
            raise ValueError("Void thread messages must be an array")
        opening = text.find("[")
        if opening < 0:
            raise ValueError("Void thread messages must be an array")
        spans = cls._scan_array(text)
        insertion = spans[-1][1] if spans else opening + 1
        encoded = ",".join(json.dumps(item, ensure_ascii=False, separators=(",", ":"))
                            for item in additions)
        addition = (("," if spans else "") + encoded)
        return (text[:insertion] + addition + text[insertion:]).encode("utf-8")

    @classmethod
    def _scan_array(cls, text):
        length = len(text)

        def ws(pos):
            while pos < length and text[pos] in " \t\r\n":
                pos += 1
            return pos

        def string_end(pos):
            pos += 1
            while pos < length:
                if text[pos] == '"':
                    return pos + 1
                if text[pos] == "\\":
                    pos += 2
                else:
                    pos += 1
            raise ValueError("invalid Void messages JSON")

        def value_end(pos):
            pos = ws(pos)
            if text[pos] == '"':
                return string_end(pos)
            if text[pos] in "[{":
                stack = ["]" if text[pos] == "[" else "}"]
                pos += 1
                while stack:
                    pos = ws(pos)
                    if pos >= length:
                        raise ValueError("invalid Void messages JSON")
                    char = text[pos]
                    if char == '"':
                        pos = string_end(pos)
                    elif char == "[":
                        stack.append("]")
                        pos += 1
                    elif char == "{":
                        stack.append("}")
                        pos += 1
                    elif char in "]}":
                        if char != stack[-1]:
                            raise ValueError("invalid Void messages JSON")
                        stack.pop()
                        pos += 1
                    else:
                        pos += 1
                return pos
            start = pos
            while pos < length and text[pos] not in ",}] \t\r\n":
                pos += 1
            if pos == start:
                raise ValueError("invalid Void messages JSON")
            return pos

        pos = ws(0)
        if pos >= length or text[pos] != "[":
            raise ValueError("Void thread messages must be an array")
        pos += 1
        spans = []
        while True:
            pos = ws(pos)
            if pos >= length:
                raise ValueError("invalid Void messages JSON")
            if text[pos] == "]":
                return spans
            start, end = pos, value_end(pos)
            spans.append((start, end))
            pos = ws(end)
            if pos < length and text[pos] == ",":
                pos += 1
                continue
            if pos < length and text[pos] == "]":
                return spans
            raise ValueError("invalid Void messages JSON")

    @classmethod
    def _patch_object(cls, raw, updates):
        text = raw.decode("utf-8")
        members, opening, _ = cls._scan_members(text)
        edits = []
        new_values = []
        for key, value in updates.items():
            encoded = value.decode("utf-8")
            if key in members:
                start, end = members[key]
                edits.append((start, end, encoded))
            else:
                new_values.append((key, encoded))
        for start, end, replacement in sorted(edits, reverse=True):
            text = text[:start] + replacement + text[end:]
        if new_values:
            members, opening, _ = cls._scan_members(text)
            insert_at = max((end for _, end in members.values()), default=opening + 1)
            addition = ("," if members else "") + ",".join(
                json.dumps(key, ensure_ascii=False) + ":" + value for key, value in new_values)
            text = text[:insert_at] + addition + text[insert_at:]
        return text.encode("utf-8")

    @staticmethod
    def _dump(value):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    @staticmethod
    def _database(home):
        return Path(home) / "User" / "globalStorage" / "state.vscdb"

    @staticmethod
    def is_default(home):
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
        return Path(home).resolve().is_relative_to((base / "Void").resolve())

    @classmethod
    def validate_write(cls, database):
        database = Path(database)
        if cls.is_default(database):
            raise PermissionError("refusing to write the default Void user profile")
        if database.is_symlink():
            raise ValueError("Void state database must not be a symlink")
        sidecars = [Path(str(database) + suffix) for suffix in (".lock", "-wal", "-shm", "-journal")]
        code_lock = database.parent.parent.parent / "code.lock"
        sidecars.append(code_lock)
        if any(item.exists() for item in sidecars):
            raise PermissionError("Void state database appears active or has pending journal files")

    @classmethod
    def writable_home(cls, home):
        home = Path(home).resolve()
        cls.validate_write(cls._database(home))
        return home

    @classmethod
    def _open_write(cls, database):
        database = Path(database)
        cls.validate_write(database)
        database.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(database, timeout=5, isolation_level=None)
        try:
            connection.execute("BEGIN EXCLUSIVE")
            if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone():
                connection.execute("PRAGMA user_version = 1")
            connection.execute("CREATE TABLE IF NOT EXISTS ItemTable (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
            return connection
        except Exception:
            connection.close()
            raise

    @classmethod
    def _read_map_value(cls, connection, *, create):
        rows = connection.execute("SELECT CAST(value AS BLOB), json_valid(value) FROM ItemTable WHERE key = ?",
                                  (cls._KEY,)).fetchall()
        if not rows:
            if create:
                return b"{}"
            raise FileNotFoundError("Void chat thread storage key not found")
        if len(rows) != 1 or rows[0][1] != 1 or not isinstance(rows[0][0], bytes):
            raise ValueError("invalid or duplicate Void chat thread storage value")
        return rows[0][0]

    @classmethod
    def _write_map_value(cls, connection, value):
        text = value.decode("utf-8")
        connection.execute("INSERT INTO ItemTable (key, value) VALUES (?, ?) "
                           "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (cls._KEY, text))

    @classmethod
    def _try_thread(cls, raw_map, session):
        try:
            return cls._extract_thread(raw_map, session)
        except FileNotFoundError:
            return None

    @classmethod
    def _upsert_member(cls, raw_map, key, value):
        text = raw_map.decode("utf-8")
        members, opening, closing = cls._scan_members(text)
        encoded_value = value.decode("utf-8")
        if key in members:
            start, end = members[key]
            return (text[:start] + encoded_value + text[end:]).encode("utf-8")
        encoded_key = json.dumps(key, ensure_ascii=False)
        if members:
            insert_at = max(end for _, end in members.values())
            addition = "," + encoded_key + ":" + encoded_value
        else:
            insert_at = opening + 1
            addition = encoded_key + ":" + encoded_value
        return (text[:insert_at] + addition + text[insert_at:]).encode("utf-8")

    @classmethod
    def parse(cls, raw: bytes, native_hint=None):
        thread = cls._json_object(raw, "thread")
        session = thread.get("id")
        if not isinstance(session, str) or not session:
            raise ValueError("Void thread is missing its ID")
        if native_hint is not None and native_hint != session:
            raise ValueError("Void thread ID does not match the requested session")
        messages = thread.get("messages")
        if not isinstance(messages, list):
            raise ValueError("Void thread is missing its messages list")
        records, opaque, invalid = [], 0, []
        for index, message in enumerate(messages, 1):
            try:
                if not isinstance(message, dict):
                    raise ValueError
                role = message.get("role")
                if role not in ("user", "assistant"):
                    opaque += 1
                    continue
                if message.get("mindcoreCompact") is True:
                    display = message.get("displayContent")
                    # Older projections used a tagged user row with identical text.
                    content = message.get("content") if role == "user" else display
                    marker = ClaudeSession.COMPACT_MARKER
                    if not isinstance(display, str) or display != content or not display.startswith(marker):
                        raise ValueError
                    suffix = display[len(marker):]
                    if suffix and not suffix.startswith("\n"):
                        raise ValueError
                    records.append({"id": f"void-message-{index:06d}", "kind": "compact",
                                    "role": None, "text": suffix[1:] if suffix else ""})
                    continue
                field = "content" if role == "user" else "displayContent"
                text = message.get(field)
                if not isinstance(text, str):
                    raise ValueError
                # Void's ChatMessage has no per-message ID; use a stable ordinal
                # within this exact native thread without inventing a source ID.
                if text.strip():
                    records.append({"id": f"void-message-{index:06d}", "kind": "message",
                                    "role": role, "text": text})
                if role == "assistant" and (message.get("reasoning") or message.get("anthropicReasoning")):
                    opaque += 1
            except (TypeError, ValueError):
                invalid.append(index)
        if not records:
            raise ValueError("Void thread contains no portable user/assistant messages")
        return session, records, opaque, invalid

    @classmethod
    def _extract_thread(cls, raw: bytes, session: str) -> bytes:
        """Extract a single top-level JSON member while preserving its source bytes."""
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("invalid Void thread storage JSON encoding") from exc
        members, _, _ = cls._scan_members(text)
        if session not in members:
            raise FileNotFoundError("Void thread not found")
        start, end = members[session]
        return text[start:end].encode("utf-8")

    @classmethod
    def _scan_members(cls, text):
        """Return top-level object member spans and brace positions."""
        length = len(text)

        def ws(pos):
            while pos < length and text[pos] in " \t\r\n":
                pos += 1
            return pos

        def string_end(pos):
            if pos >= length or text[pos] != '"':
                raise ValueError("invalid Void thread storage JSON")
            pos += 1
            while pos < length:
                char = text[pos]
                if char == '"':
                    return pos + 1
                if char == "\\":
                    pos += 2
                else:
                    pos += 1
            raise ValueError("invalid Void thread storage JSON")

        def value_end(pos):
            pos = ws(pos)
            if pos >= length:
                raise ValueError("invalid Void thread storage JSON")
            if text[pos] == '"':
                return string_end(pos)
            if text[pos] in "[{":
                stack = ["]" if text[pos] == "[" else "}"]
                pos += 1
                while stack:
                    pos = ws(pos)
                    if pos >= length:
                        raise ValueError("invalid Void thread storage JSON")
                    char = text[pos]
                    if char == '"':
                        pos = string_end(pos)
                    elif char == "[":
                        stack.append("]")
                        pos += 1
                    elif char == "{":
                        stack.append("}")
                        pos += 1
                    elif char in "]}":
                        if char != stack[-1]:
                            raise ValueError("invalid Void thread storage JSON")
                        stack.pop()
                        pos += 1
                    else:
                        pos += 1
                return pos
            start = pos
            while pos < length and text[pos] not in ",}] \t\r\n":
                pos += 1
            if pos == start:
                raise ValueError("invalid Void thread storage JSON")
            return pos

        pos = ws(0)
        if pos >= length or text[pos] != "{":
            raise ValueError("invalid Void thread storage root object")
        opening = pos
        pos += 1
        members = {}
        seen = set()
        while True:
            pos = ws(pos)
            if pos >= length:
                raise ValueError("invalid Void thread storage JSON")
            if text[pos] == "}":
                pos += 1
                break
            key_start = pos
            key_end = string_end(pos)
            try:
                key = json.loads(text[key_start:key_end])
            except json.JSONDecodeError as exc:
                raise ValueError("invalid Void thread storage JSON key") from exc
            if key in seen:
                raise ValueError("duplicate Void thread ID in storage map")
            seen.add(key)
            pos = ws(key_end)
            if pos >= length or text[pos] != ":":
                raise ValueError("invalid Void thread storage JSON")
            start = ws(pos + 1)
            end = value_end(start)
            members[key] = (start, end)
            pos = ws(end)
            if pos < length and text[pos] == ",":
                pos += 1
                continue
            if pos < length and text[pos] == "}":
                pos += 1
                break
            raise ValueError("invalid Void thread storage JSON")
        if ws(pos) != length:
            raise ValueError("invalid trailing data in Void thread storage")
        return members, opening, pos - 1

    @staticmethod
    def _json_object(raw, label):
        def unique(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("duplicate key in Void JSON object")
                result[key] = value
            return result

        try:
            value = json.loads(raw, object_pairs_hook=unique)
        except (UnicodeDecodeError, json.JSONDecodeError, TypeError) as exc:
            raise ValueError(f"invalid Void {label} JSON") from exc
        if not isinstance(value, dict):
            raise ValueError(f"invalid Void {label} object")
        return value

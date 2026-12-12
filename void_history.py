"""Read one Void chat thread from the application-scoped state database."""

from __future__ import annotations

import json
import sqlite3
import urllib.parse
from pathlib import Path


class VoidHistory:
    """Read-only exporter for Void's ``void.chatThreadStorageII`` value."""

    _KEY = "void.chatThreadStorageII"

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
        pos += 1
        found = None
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
            if key == session:
                found = (start, end)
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
        if found is None:
            raise FileNotFoundError("Void thread not found")
        return text[found[0]:found[1]].encode("utf-8")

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

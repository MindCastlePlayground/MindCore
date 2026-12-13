"""Read-only projection of Grok Bot 0.71.2's visible cached messages."""

import json
import os
import stat
from pathlib import Path

from session_flow import SessionFlow


class GrokBotHistory:
    @staticmethod
    def _object(raw, version=1):
        value = json.loads(raw.decode("utf-8"))
        if not isinstance(value, dict) or value.get("schemaVersion") != version or not isinstance(value.get("value"), dict):
            raise ValueError("unsupported Grok Bot cache document")
        return value["value"]

    @classmethod
    def select(cls, home: Path, sid: str) -> bytes:
        root = Path(home)
        def linked(path):
            return path.is_symlink() or bool(getattr(path.lstat(), "st_file_attributes", 0)
                                             & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        if not root.is_dir() or linked(root):
            raise FileNotFoundError("Grok Bot persistence directory not found")
        if not isinstance(sid, str) or not sid.strip():
            raise ValueError("Grok Bot sidebar ID is required")

        def inventory():
            files = {}
            for base, dirs, names in os.walk(root):
                folder = Path(base)
                dirs[:] = [d for d in dirs if not linked(folder / d)]
                for name in names:
                    path = folder / name
                    if path.suffix.lower() == ".blob" and not linked(path) and path.is_file():
                        info = path.stat()
                        files[path] = (info.st_size, info.st_mtime_ns, info.st_ino)
            return files

        files = inventory()
        matches, owners = [], {}
        for path in files:
            try:
                rows = cls._object(path.read_bytes(), version=4).get("rows")
            except ValueError:
                continue  # Unrelated preference blobs have other value types.
            if not isinstance(rows, list):
                continue
            for row in rows:
                if not isinstance(row, dict):
                    continue
                tail = row.get("newestEntryId")
                if isinstance(tail, str):
                    owners.setdefault(tail, []).append(row.get("lastActivityAt"))
                if row.get("id") == sid:
                    matches.append((path, row))
        if len(matches) != 1:
            raise ValueError("Grok Bot session index is missing or ambiguous")
        index, row = matches[0]
        if row.get("isGroup") is not False:
            raise ValueError("Grok Bot group sessions are unsupported")
        end_id = row.get("newestEntryId")
        stamp = row.get("lastActivityAt")
        if (not isinstance(end_id, str) or not end_id
                or type(stamp) is not int
                or sum(ts is None or ts == stamp for ts in owners[end_id]) != 1):
            raise ValueError("Grok Bot session ending entry is missing or ambiguous")

        selected = None
        for path in files:
            if path == index:
                continue
            raw = path.read_bytes()
            try:
                entries = cls._object(raw).get("entries")
            except ValueError:
                continue
            if not isinstance(entries, list):
                continue
            # Entry IDs can repeat across different bots. The sidebar's activity
            # time distinguishes a reused ID from the end of the selected chat.
            positions = [n for n, entry in enumerate(entries)
                         if isinstance(entry, dict) and entry.get("id") == end_id
                         and entry.get("timestampMs") == stamp]
            if positions:
                if selected is not None or positions != [len(entries) - 1]:
                    raise ValueError("Grok Bot ending entry mapping is stale or ambiguous")
                selected = raw
        if selected is None:
            raise ValueError("Grok Bot ending entry was not found")
        if files != inventory():
            raise ValueError("Grok Bot cache changed during selection")
        return selected

    @classmethod
    def parse(cls, raw: bytes, native_hint: str):
        if not isinstance(native_hint, str) or not native_hint:
            raise ValueError("Grok Bot native session ID is required")
        value = cls._object(raw)
        entries = value.get("entries")
        if not isinstance(entries, list):
            raise ValueError("invalid Grok Bot message blob")
        rows = []
        opaque, invalid = 0, []
        previous = None
        seen = set()
        for number, entry in enumerate(entries, 1):
            if not isinstance(entry, dict):
                invalid.append(number)
                continue
            seq, identity = entry.get("seq"), entry.get("id")
            if (not isinstance(identity, str) or not identity or identity in seen
                    or type(seq) is not int or (previous is not None and seq <= previous)
                    or entry.get("isStreaming", False) is not False):
                invalid.append(number)
                continue
            seen.add(identity)
            previous = seq
            message = entry.get("message")
            if entry.get("kind") == "message" and entry.get("role") == "user":
                role, text = "user", entry.get("content")
            elif (entry.get("kind") == "send-message" and isinstance(message, dict)
                  and message.get("type") == "text"):
                role, text = "assistant", message.get("content")
            else:
                opaque += 1
                continue
            if not isinstance(text, str) or not text.strip():
                invalid.append(number)
                continue
            rows.append(SessionFlow.row(identity, role, text))
        if not invalid and (not any(row["role"] == "user" for row in rows)
                            or rows[-1]["role"] != "assistant"):
            invalid.append(len(entries) or 1)
        return native_hint, rows, opaque, invalid

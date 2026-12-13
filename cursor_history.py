"""Read Cursor IDE composer history from its local state database."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import urllib.parse
import zipfile
from io import BytesIO
from pathlib import Path

from cursor_state import _children, decode_head, payload, workspace_key


class CursorHistory:
    """Export and parse composerHeaders/composerData/bubble records."""

    _HEADER = "composerHeaders/value.json"
    _COMPOSER = "composerData/value.json"
    _MANIFEST = "snapshot.json"
    _SUMMARY = "mindcore/summary.json"

    @classmethod
    def source(cls, home: Path, session: str, *, assets=None, transaction=None) -> tuple[bytes, Path | None, str | None]:
        home = Path(home).expanduser()
        if not isinstance(session, str) or not session or len(session) > 256:
            raise ValueError("invalid Cursor composer ID")
        database = home / "User" / "globalStorage" / "state.vscdb"
        if not database.is_file():
            raise FileNotFoundError("Cursor state.vscdb not found")
        uri = "file:" + urllib.parse.quote(database.resolve().as_posix(), safe="/:") + "?mode=ro"
        try:
            connection = transaction
            if connection is None:
                connection = sqlite3.connect(uri, uri=True, timeout=5)
                connection.execute("BEGIN")
            row = connection.execute(
                "SELECT workspaceId, CAST(value AS BLOB) FROM composerHeaders WHERE composerId = ?", (session,)
            ).fetchone()
            if row is None:
                raise FileNotFoundError("Cursor composer not found")
            workspace_id, header_raw = row
            header = cls._json_object(header_raw, "composerHeaders.value")
            if header.get("composerId") != session:
                raise ValueError("Cursor composer header ID does not match its key")
            composer_key = "composerData:" + session
            composer_row = connection.execute(
                "SELECT CAST(value AS BLOB) FROM cursorDiskKV WHERE key = ?", (composer_key,)
            ).fetchone()
            if composer_row is None:
                raise ValueError("Cursor composerData record is missing")
            composer_raw = composer_row[0]
            composer = cls._json_object(composer_raw, "composerData")
            if composer.get("composerId") != session:
                raise ValueError("Cursor composerData ID does not match the header")
            refs = composer.get("fullConversationHeadersOnly")
            if not isinstance(refs, list):
                raise ValueError("unsupported Cursor composer conversation index")
            bubble_ids = []
            for index, item in enumerate(refs, 1):
                if not isinstance(item, dict) or not isinstance(item.get("bubbleId"), str):
                    raise ValueError(f"invalid Cursor bubble reference at index {index}")
                bubble_ids.append(item["bubbleId"])
            summary = cls._read_mindcore_summary(connection, composer)
            bubbles = cls._read_bubbles(connection, bubble_ids, session, workspace_id)
            entries = []
            for index, bubble_id in enumerate(bubble_ids, 1):
                match = bubbles.get(bubble_id)
                if match is None:
                    raise ValueError(f"Cursor composer references a missing bubble at index {index}")
                key, raw = match
                entries.append({"bubble_id": bubble_id, "key": key,
                                "entry": f"bubbles/{index:06d}.json"})

            stream = BytesIO()
            manifest = {"version": 1, "composer_id": session, "workspace_id": workspace_id,
                        "composer_key": composer_key, "bubbles": entries}
            if summary is not None:
                manifest["mindcore_summary"] = {
                    "reference": summary[0], "entry": cls._SUMMARY,
                }
            with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_STORED) as archive:
                cls._write_member(archive, cls._MANIFEST,
                                  json.dumps(manifest, separators=(",", ":")).encode())
                cls._write_member(archive, cls._HEADER, header_raw)
                cls._write_member(archive, cls._COMPOSER, composer_raw)
                for entry in entries:
                    cls._write_member(archive, entry["entry"], bubbles[entry["bubble_id"]][1])
                if summary is not None:
                    cls._write_member(archive, cls._SUMMARY, summary[1])
            if assets is not None:
                from cursor_archive import capture_state
                capture_state(connection, manifest, composer, bubbles, assets)
            title = next((header.get(key) for key in ("name", "subtitle")
                          if isinstance(header.get(key), str) and header[key].strip()), None)
            project = cls._project_from_workspace(home, workspace_id, header, assets=assets)
            return stream.getvalue(), project, title
        except sqlite3.Error as exc:
            raise ValueError("could not read Cursor state database") from exc
        finally:
            if transaction is None and connection is not None:
                connection.close()

    @staticmethod
    def _write_member(archive, name, data):
        """Write a ZIP entry with stable metadata so repeat imports keep one ID."""
        info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
        info.create_system = 0
        info.compress_type = zipfile.ZIP_STORED
        info.extra = b""
        info.comment = b""
        archive.writestr(info, data)

    @classmethod
    def parse(cls, raw: bytes, native_hint=None):
        try:
            with zipfile.ZipFile(BytesIO(raw)) as archive:
                manifest = cls._json_object(archive.read(cls._MANIFEST), "snapshot manifest")
                header = cls._json_object(archive.read(cls._HEADER), "composer header")
                composer = cls._json_object(archive.read(cls._COMPOSER), "composerData")
                bubbles = manifest.get("bubbles")
                session = manifest.get("composer_id")
                if manifest.get("version") != 1 or not isinstance(session, str):
                    raise ValueError("unsupported Cursor snapshot format")
                if header.get("composerId") != session or composer.get("composerId") != session:
                    raise ValueError("Cursor snapshot composer IDs do not match")
                if native_hint is not None and native_hint != session:
                    raise ValueError("Cursor composer ID does not match the requested session")
                refs = composer.get("fullConversationHeadersOnly")
                if not isinstance(refs, list) or not isinstance(bubbles, list) or len(refs) != len(bubbles):
                    raise ValueError("Cursor snapshot conversation index is invalid")
                summary_record = cls._parse_mindcore_summary(archive, manifest, composer)
                records, opaque, invalid = [], 0, []
                if summary_record is not None:
                    records.append(summary_record)
                for index, (ref, descriptor) in enumerate(zip(refs, bubbles), 1):
                    try:
                        if not isinstance(ref, dict) or not isinstance(descriptor, dict):
                            raise ValueError
                        bubble_id, entry = ref.get("bubbleId"), descriptor.get("entry")
                        if bubble_id != descriptor.get("bubble_id") or not isinstance(entry, str):
                            raise ValueError
                        bubble = cls._json_object(archive.read(entry), "bubble")
                        if bubble.get("bubbleId") != bubble_id or descriptor.get("key", "").split(":")[-1] != bubble_id:
                            raise ValueError
                        bubble_type = bubble.get("type")
                        if bubble_type != ref.get("type"):
                            raise ValueError
                        role = {1: "user", 2: "assistant"}.get(bubble_type)
                        if role is None:
                            raise ValueError("unsupported Cursor bubble type")
                        text = bubble.get("text")
                        if not isinstance(text, str) or not text.strip():
                            rich_text = bubble.get("richText")
                            if isinstance(rich_text, str):
                                text = rich_text
                        if not isinstance(text, str) or not text.strip():
                            opaque += 1
                            continue
                        if cls._has_private_data(bubble):
                            opaque += 1
                        if text.strip():
                            records.append({"id": bubble_id, "kind": "message", "role": role, "text": text})
                    except KeyError:
                        raise ValueError("Cursor snapshot is missing a referenced bubble")
                    except (TypeError, AttributeError, json.JSONDecodeError, UnicodeDecodeError):
                        invalid.append(index)
                    except ValueError as exc:
                        if str(exc) == "unsupported Cursor bubble type":
                            raise
                        invalid.append(index)
                if not records:
                    raise ValueError("Cursor snapshot contains no portable messages")
                return session, records, opaque, invalid
        except (zipfile.BadZipFile, KeyError) as exc:
            raise ValueError("invalid or incomplete Cursor history snapshot") from exc

    @classmethod
    def _read_bubbles(cls, connection, bubble_ids, composer_id, workspace_id):
        found = {}
        unique = list(dict.fromkeys(bubble_ids))
        for bubble_id in unique:
            if (not bubble_id or len(bubble_id) > 256 or ":" in bubble_id
                    or any(ord(char) < 32 for char in bubble_id)):
                raise ValueError("invalid Cursor bubble ID")
        if not isinstance(composer_id, str) or not composer_id or ":" in composer_id:
            raise ValueError("invalid Cursor composer ID")
        for start in range(0, len(unique), 400):
            batch = unique[start:start + 400]
            keys = [f"bubbleId:{composer_id}:{bubble_id}" for bubble_id in batch]
            if workspace_key(workspace_id):
                keys += [f"bubbleId:{workspace_id}:{bubble_id}" for bubble_id in batch]
            placeholders = ",".join("?" for _ in keys)
            query = f"SELECT key, CAST(value AS BLOB) FROM cursorDiskKV WHERE key IN ({placeholders})"
            matches = dict(connection.execute(query, keys))
            for bubble_id in batch:
                key = f"bubbleId:{composer_id}:{bubble_id}"
                if key not in matches:
                    key = f"bubbleId:{workspace_id}:{bubble_id}"
                if key in matches:
                    raw = matches[key]
                    bubble = cls._json_object(raw, "bubble")
                    if (bubble.get("bubbleId") != bubble_id or
                            bubble.get("composerId", composer_id) != composer_id):
                        raise ValueError("Cursor bubble ID or owner does not match its key")
                    found[bubble_id] = (key, raw)
        return found

    @classmethod
    def _read_mindcore_summary(cls, connection, composer):
        """Capture only a hash-verified first raw message matching MindCore's marker."""
        head = composer.get("conversationState")
        if not isinstance(head, str):
            return None
        try:
            first_raw = next((data for kind, data in _children("state", decode_head(head))
                              if kind == "*raw"), None)
        except ValueError:
            return None
        if not isinstance(first_raw, bytes) or len(first_raw) != 32:
            return None
        reference = first_raw.hex()
        row = connection.execute(
            "SELECT value FROM cursorDiskKV WHERE key = ?", ("agentKv:blob:" + reference,)
        ).fetchone()
        if row is None:
            return None
        try:
            raw = payload(row[0])
            if hashlib.sha256(raw).hexdigest() != reference:
                return None
            message = cls._json_object(raw, "MindCore summary message")
            text = message.get("content")
            if not isinstance(text, str) or not text.strip():
                return None
            from grok_agents_history import GrokAgentsHistory
            if message != GrokAgentsHistory.summary_message(text):
                return None
            return reference, raw
        except (ValueError, TypeError):
            return None

    @classmethod
    def _parse_mindcore_summary(cls, archive, manifest, composer):
        descriptor = manifest.get("mindcore_summary")
        if descriptor is None:
            if cls._SUMMARY in archive.namelist():
                raise ValueError("Cursor snapshot has an unreferenced MindCore summary")
            return None
        if (not isinstance(descriptor, dict) or set(descriptor) != {"reference", "entry"}
                or descriptor.get("entry") != cls._SUMMARY
                or not isinstance(descriptor.get("reference"), str)
                or len(descriptor["reference"]) != 64
                or any(char not in "0123456789abcdef" for char in descriptor["reference"])):
            raise ValueError("Cursor snapshot MindCore summary descriptor is invalid")
        try:
            raw = archive.read(cls._SUMMARY)
        except KeyError as exc:
            raise ValueError("Cursor snapshot MindCore summary is missing") from exc
        reference = descriptor["reference"]
        if hashlib.sha256(raw).hexdigest() != reference:
            raise ValueError("Cursor snapshot MindCore summary hash does not match")
        head = composer.get("conversationState")
        try:
            first_raw = next((data for kind, data in _children("state", decode_head(head))
                              if kind == "*raw"), None)
        except (TypeError, ValueError) as exc:
            raise ValueError("Cursor snapshot MindCore summary head is invalid") from exc
        if not isinstance(first_raw, bytes) or first_raw.hex() != reference:
            raise ValueError("Cursor snapshot MindCore summary does not match the first prompt")
        message = cls._json_object(raw, "MindCore summary message")
        text = message.get("content")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Cursor snapshot MindCore summary content is invalid")
        from grok_agents_history import GrokAgentsHistory
        if message != GrokAgentsHistory.summary_message(text):
            raise ValueError("Cursor snapshot MindCore summary marker is invalid")
        return {"id": message["id"], "kind": "compact", "role": None, "text": text}

    @staticmethod
    def _json_object(raw, label):
        try:
            value = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError, TypeError) as exc:
            raise ValueError(f"invalid Cursor {label}") from exc
        if not isinstance(value, dict):
            raise ValueError(f"invalid Cursor {label}")
        return value

    @staticmethod
    def _project_from_workspace(home, workspace_id, header=None, *, assets=None):
        if not workspace_key(workspace_id):
            return None
        storage = Path(home) / "User" / "workspaceStorage"
        workspace = storage / workspace_id / "workspace.json"
        try:
            fallback = None
            identifier = (header or {}).get("workspaceIdentifier")
            if identifier is not None:
                if not isinstance(identifier, dict) or identifier.get("id") != workspace_id:
                    return None
                uri = identifier.get("uri")
                if uri:
                    if (not isinstance(uri, dict) or uri.get("scheme") != "file"
                            or uri.get("authority") or not isinstance(uri.get("path"), str)):
                        return None
                    path = uri["path"]
                    if not path.startswith("/") or path.startswith("//"):
                        return None
                    fallback = CursorHistory._file_uri_path("file://" + urllib.parse.quote(path, safe="/:"))
            if workspace.is_file():
                if not workspace.resolve().is_relative_to(storage.resolve()):
                    return None
                raw = workspace.read_bytes()
                record = CursorHistory._json_object(raw, "workspace metadata")
                folder = record.get("folder")
                if not isinstance(folder, str) or record.get("workspace"):
                    return None
                resolved = CursorHistory._file_uri_path(folder)
                if not resolved or fallback is not None and fallback != resolved:
                    return None
                if assets is not None:
                    assets["workspace.json"] = raw
                return resolved
            return fallback
        except (OSError, ValueError, TypeError):
            return None

    @staticmethod
    def _file_uri_path(uri):
        parsed = urllib.parse.urlsplit(uri)
        if parsed.scheme != "file" or parsed.query or parsed.fragment:
            return None
        path = urllib.parse.unquote(parsed.path)
        if parsed.netloc:
            return Path("\\\\" + parsed.netloc + path.replace("/", "\\"))
        if os.name == "nt" and len(path) >= 3 and path[0] == "/" and path[2] == ":":
            return Path(path[1:].replace("/", "\\"))
        result = Path(path)
        return result if result.is_absolute() else None

    @classmethod
    def _has_private_data(cls, value):
        private_keys = {"thinking", "allThinkingBlocks", "encrypted_content", "encryptedContent",
                        "signature", "thinking_signature", "reasoningKey", "reasoning_content"}
        private_types = {"thinking", "redacted_thinking", "reasoning", "think"}
        if isinstance(value, dict):
            return (any(key in value and bool(value[key]) for key in private_keys) or value.get("type") in private_types
                    or any(cls._has_private_data(item) for item in value.values()))
        if isinstance(value, list):
            return any(cls._has_private_data(item) for item in value)
        return False

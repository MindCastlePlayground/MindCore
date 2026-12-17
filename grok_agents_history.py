"""Read-only snapshots for Grok Build's local Agents Window sessions."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import struct
import tempfile
import urllib.parse
from io import BytesIO
from pathlib import Path
from zipfile import BadZipFile, ZIP_STORED, ZipFile, ZipInfo


class GrokAgentsHistory:
    """Export one local agent-host session and project visible messages."""

    _FORMAT = "grok-agents-session"
    _VERSION = 1
    _ROOT_VERSION = 1
    _MANIFEST_VERSIONS = {1, 2}
    _BLOB_ID = re.compile(r"^[0-9a-f]{64}$")
    _SESSION_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
    _SEQ_WIDTH = 12
    _MAX_SEQUENCE = 0xFFFFFFFF
    _PRIVATE_KEYS = {
        "thinking", "allThinkingBlocks", "encrypted_content", "encryptedContent",
        "signature", "thinking_signature", "reasoningKey", "reasoning_content",
    }
    _PRIVATE_TYPES = {"thinking", "redacted_thinking", "reasoning", "think"}

    @staticmethod
    def summary_message(text):
        # Native compaction summaries normally duplicate the archive. An
        # imported summary has no archived original in the destination.
        identity = "mindcore-summary-" + hashlib.sha256(text.encode()).hexdigest()
        return {"id": identity, "role": "user", "content": text,
                "providerOptions": {"cursor": {"isSummary": True}}}

    @classmethod
    def source(cls, home: Path, session: str) -> tuple[bytes, Path | None, str | None]:
        session_id = cls._safe_session_id(session)
        sessions = (Path(home).expanduser() / "agent-host-daemon" / "sessions").resolve()
        directory = sessions / session_id
        if directory.is_symlink() or not directory.is_dir():
            raise FileNotFoundError("Grok Agents Window session not found")
        resolved = directory.resolve()
        if not resolved.is_relative_to(sessions):
            raise ValueError("Grok Agents Window session path is outside its home")
        if any(item.is_symlink() for item in directory.iterdir()):
            raise ValueError("Grok Agents Window session contains a symbolic link")
        if any(item.is_dir() for item in directory.iterdir()):
            raise ValueError("unsupported nested Grok Agents Window session files")

        databases = [item for item in directory.iterdir()
                     if item.is_file() and item.suffix.lower() == ".sqlite"]
        metadata_files = [item for item in directory.iterdir()
                          if item.is_file() and item.suffix.lower() == ".json"]
        if len(databases) != 1 or len(metadata_files) != 1:
            raise ValueError("unsupported Grok Agents Window session layout")

        database = databases[0]
        metadata = metadata_files[0]
        sources = [("database", database), ("metadata", metadata)]
        for role, suffix in (("wal", "-wal"), ("shm", "-shm")):
            sidecar = database.with_name(database.name + suffix)
            if sidecar.is_file():
                sources.append((role, sidecar))
        known = {path for _, path in sources}
        extras = sorted((p for p in directory.iterdir() if p.is_file() and p not in known),
                        key=lambda p: p.name)
        sources.extend((f"extra-{index:06d}", path) for index, path in enumerate(extras))

        snapshots = {}
        for role, path in sources:
            before = path.stat()
            raw = path.read_bytes()
            after = path.stat()
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise ValueError("Grok Agents Window session changed during capture")
            snapshots[role] = (path.name, raw)

        try:
            metadata_obj = cls._json_object(snapshots["metadata"][1], "session metadata")
        except (KeyError, ValueError) as exc:
            raise ValueError("invalid Grok Agents Window session metadata") from exc
        if metadata_obj.get("sessionId") != session_id:
            raise ValueError("Grok Agents Window session ID does not match its directory")

        entries = {}
        hashes = {}
        for role, (name, raw) in snapshots.items():
            if role == "database":
                entry = "native/session.sqlite"
            elif role == "metadata":
                entry = "native/session.json"
            elif role in {"wal", "shm"}:
                entry = f"native/session.sqlite-{role}"
            else:
                entry = f"native/{role}.bin"
            entries[role] = entry
            hashes[entry] = hashlib.sha256(raw).hexdigest()
            snapshots[role] = (entry, raw)
        manifest = {"format": cls._FORMAT, "version": cls._VERSION,
                    "entries": entries, "sha256": hashes}
        stream = BytesIO()
        with ZipFile(stream, "w", compression=ZIP_STORED) as archive:
            cls._write_member(archive, "snapshot.json",
                              json.dumps(manifest, separators=(",", ":")).encode("utf-8"))
            for role in sorted(snapshots):
                entry, raw = snapshots[role]
                cls._write_member(archive, entry, raw)
        raw_snapshot = stream.getvalue()
        session_id_out, records, _, _ = cls.parse(raw_snapshot, session_id)
        if session_id_out != session_id or not records:
            raise ValueError("Grok Agents Window session snapshot has no portable messages")

        roots = cls._workspace_paths(metadata_obj)
        project = roots[0] if len(roots) == 1 else None
        title = metadata_obj.get("title")
        return raw_snapshot, project, title if isinstance(title, str) and title.strip() else None

    @staticmethod
    def _workspace_paths(metadata):
        roots = metadata.get("workspacePaths") or []
        if not isinstance(roots, list):
            raise ValueError("Grok Agents Window workspace list is invalid")
        return list(dict.fromkeys(Path(p) for p in roots if isinstance(p, str) and Path(p).is_absolute()))

    @classmethod
    def workspace_paths(cls, snapshot):
        with ZipFile(snapshot) as archive:
            metadata = cls._json_object(archive.read("native/session.json"), "session metadata")
        return cls._workspace_paths(metadata)

    @staticmethod
    def _write_member(archive: ZipFile, name: str, raw: bytes) -> None:
        info = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
        info.create_system = 0
        info.compress_type = ZIP_STORED
        info.extra = b""
        info.comment = b""
        archive.writestr(info, raw)

    @classmethod
    def parse(cls, raw: bytes, native_hint=None):
        try:
            with ZipFile(BytesIO(raw)) as archive:
                if len(archive.namelist()) != len(set(archive.namelist())):
                    raise ValueError("duplicate Grok Agents Window snapshot entries")
                manifest = cls._json_object(archive.read("snapshot.json"), "snapshot manifest")
                if manifest.get("format") != cls._FORMAT or manifest.get("version") != cls._VERSION:
                    raise ValueError("unsupported Grok Agents Window snapshot format")
                entries, hashes = manifest.get("entries"), manifest.get("sha256")
                if not isinstance(entries, dict) or not isinstance(hashes, dict):
                    raise ValueError("invalid Grok Agents Window snapshot manifest")
                if any(not isinstance(role, str) or not isinstance(entry, str)
                       for role, entry in entries.items()):
                    raise ValueError("invalid Grok Agents Window snapshot entries")
                if (set(entries) - {"database", "metadata", "wal", "shm"}
                        and any(not re.fullmatch(r"extra-\d{6}", role)
                                for role in set(entries) - {"database", "metadata", "wal", "shm"})):
                    raise ValueError("invalid Grok Agents Window snapshot roles")
                allowed_entries = {
                    "database": "native/session.sqlite", "metadata": "native/session.json",
                    "wal": "native/session.sqlite-wal", "shm": "native/session.sqlite-shm",
                }
                for role in entries:
                    if role.startswith("extra-"):
                        allowed_entries[role] = f"native/{role}.bin"
                if (any(entries.get(role) != entry for role, entry in allowed_entries.items()
                        if role in entries)
                        or len(set(entries.values())) != len(entries)
                        or set(hashes) != set(entries.values())):
                    raise ValueError("invalid Grok Agents Window snapshot entries")
                expected = {"snapshot.json", *entries.values()}
                if set(archive.namelist()) != expected:
                    raise ValueError("Grok Agents Window snapshot has unexpected entries")
                payloads = {}
                for role, entry in entries.items():
                    if (not isinstance(role, str) or not isinstance(entry, str)
                            or entry != allowed_entries[role]):
                        raise ValueError("invalid Grok Agents Window snapshot entry")
                    member = archive.read(entry)
                    if hashes.get(entry) != hashlib.sha256(member).hexdigest():
                        raise ValueError("Grok Agents Window snapshot checksum mismatch")
                    payloads[role] = member
            return cls._parse_payloads(payloads, native_hint)
        except (BadZipFile, KeyError, OSError) as exc:
            raise ValueError("invalid or incomplete Grok Agents Window snapshot") from exc

    @classmethod
    def _parse_payloads(cls, payloads, native_hint):
        metadata_raw = payloads.get("metadata")
        database_raw = payloads.get("database")
        if metadata_raw is None or database_raw is None:
            raise ValueError("Grok Agents Window snapshot is missing required files")
        metadata = cls._json_object(metadata_raw, "session metadata")
        session_id = metadata.get("sessionId")
        if not isinstance(session_id, str) or cls._safe_session_id(session_id) != session_id:
            raise ValueError("Grok Agents Window snapshot has no valid session ID")
        if native_hint is not None and native_hint != session_id:
            raise ValueError("Grok Agents Window session ID mismatch")

        with tempfile.TemporaryDirectory(prefix="mindskiff-grok-agents-") as temporary:
            database_path = Path(temporary) / "session.sqlite"
            database_path.write_bytes(database_raw)
            if "wal" in payloads:
                database_path.with_name(database_path.name + "-wal").write_bytes(payloads["wal"])
            if "shm" in payloads:
                database_path.with_name(database_path.name + "-shm").write_bytes(payloads["shm"])
            if "metadata" in payloads:
                (Path(temporary) / "session.json").write_bytes(metadata_raw)
            return cls._parse_database(database_path, session_id, metadata)

    @classmethod
    def _parse_database(cls, database: Path, session_id: str, metadata):
        uri = "file:" + urllib.parse.quote(database.resolve().as_posix(), safe="/:") + "?mode=ro"
        try:
            connection = sqlite3.connect(uri, uri=True, timeout=5)
            connection.execute("PRAGMA query_only=ON")
            connection.execute("BEGIN")
            tables = {row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"ItemTable", "cursorDiskKV"}.issubset(tables):
                raise ValueError("unsupported Grok Agents Window database schema")

            manifests = []
            for (value,) in connection.execute("SELECT value FROM ItemTable"):
                try:
                    item = cls._json_object(value, "session item")
                except ValueError:
                    continue
                if item.get("sessionId") == session_id:
                    manifests.append(item)
            if len(manifests) != 1:
                raise ValueError("Grok Agents Window session metadata is missing or ambiguous")
            manifest = manifests[0]
            version = manifest.get("manifestVersion")
            if type(version) is not int or version not in cls._MANIFEST_VERSIONS:
                raise ValueError("unsupported Grok Agents Window manifest version")
            root_id = manifest.get("latestRootBlobIdHex")
            if not isinstance(root_id, str) or not cls._BLOB_ID.fullmatch(root_id):
                raise ValueError("invalid Grok Agents Window root reference")
            if metadata.get("latestRootBlobIdHex") != root_id:
                raise ValueError("Grok Agents Window root reference does not match its session metadata")
            root_row = cls._blob_row(connection, root_id)
            if root_row is None:
                raise ValueError("Grok Agents Window root reference is missing")
            root = cls._decode_root(root_row)
            heads = manifest.get("listHeads")
            if not isinstance(heads, dict):
                raise ValueError("Grok Agents Window list heads are invalid")
            for list_name, range_name in (("prompt", "body"), ("turns", "turns"), ("archives", "archives")):
                interval = root[range_name]
                if type(heads.get(list_name)) is not int or heads.get(list_name) != interval[1]:
                    raise ValueError("Grok Agents Window list head does not match its root")
            archive_ids = cls._read_archive_ids(connection, root["archives"])

            opaque = cls._validate_turns(connection, root["turns"])
            if "lastTurn" in root and root["lastTurn"] is not None:
                if cls._blob_row(connection, root["lastTurn"]) is None:
                    raise ValueError("Grok Agents Window last-turn reference is missing")
                opaque += 1

            ordered_ids = []
            for archive_id in archive_ids:
                archive_payload = cls._blob_row(connection, archive_id)
                if archive_payload is None:
                    raise ValueError("Grok Agents Window archive reference is missing")
                ordered_ids.extend(cls._decode_summary_archive(archive_payload))
            ordered_ids.extend(root["promptPrefix"])
            ordered_ids.extend(root["summarySlot"])
            prompt_start, prompt_end = root["body"]
            expected_count = prompt_end - prompt_start
            if expected_count < 0:
                raise ValueError("invalid Grok Agents Window prompt range")
            cursor = connection.execute(
                "SELECT key, CAST(value AS BLOB) FROM cursorDiskKV "
                "WHERE key >= ? AND key < ? ORDER BY key",
                (f"agentHost:prompt:{prompt_start:012d}", f"agentHost:prompt:{prompt_end:012d}"),
            )
            rows = 0
            for offset, (key, blob_id_raw) in enumerate(cursor):
                expected_seq = prompt_start + offset
                if key != f"agentHost:prompt:{expected_seq:012d}":
                    raise ValueError("Grok Agents Window prompt sequence is ambiguous")
                blob_id = bytes(blob_id_raw)
                if len(blob_id) != 32:
                    raise ValueError("Grok Agents Window prompt reference has an invalid size")
                ordered_ids.append(blob_id.hex())
                rows += 1
            if rows != expected_count:
                raise ValueError("Grok Agents Window prompt sequence has missing references")

            if len(ordered_ids) != len(set(ordered_ids)):
                raise ValueError("Grok Agents Window message references are duplicated")
            records, invalid = [], []
            seen_record_ids = set()
            for index, blob_id in enumerate(ordered_ids, 1):
                if not cls._BLOB_ID.fullmatch(blob_id):
                    raise ValueError("Grok Agents Window message reference is invalid")
                payload = cls._blob_row(connection, blob_id)
                if payload is None:
                    raise ValueError("Grok Agents Window message reference is missing")
                try:
                    message = cls._json_object(payload, "message blob")
                except ValueError:
                    invalid.append(index)
                    continue
                provider_options = message.get("providerOptions")
                cursor_options = provider_options.get("cursor") if isinstance(provider_options, dict) else None
                identity = message.get("id")
                if isinstance(identity, str) and identity.startswith("mindcore-summary-"):
                    text = message.get("content")
                    if (records or not isinstance(text, str) or not text.strip()
                            or message != cls.summary_message(text)
                            or hashlib.sha256(payload).hexdigest() != blob_id):
                        invalid.append(index)
                        continue
                    seen_record_ids.add(identity)
                    records.append({"id": identity, "kind": "compact", "role": None, "text": text})
                    continue
                if isinstance(cursor_options, dict) and cursor_options.get("isSummary") is True:
                    # Native transcript traversal reads archived messages first,
                    # then skips summary carriers in the current prompt list.
                    opaque += 1
                    continue
                role = message.get("role")
                if role not in ("user", "assistant"):
                    opaque += 1
                    continue
                text, unsupported = cls._visible_text(message.get("content"))
                if cls._has_private_data(message):
                    unsupported = True
                if unsupported:
                    opaque += 1
                if not text.strip():
                    if not unsupported:
                        opaque += 1
                    continue
                native_message_id = message.get("id")
                if not isinstance(native_message_id, str) or not native_message_id:
                    native_message_id = f"prompt:{index:012d}"
                if native_message_id in seen_record_ids:
                    invalid.append(index)
                    continue
                seen_record_ids.add(native_message_id)
                records.append({"id": native_message_id, "kind": "message", "role": role, "text": text})
            if not records:
                raise ValueError("Grok Agents Window session contains no portable messages")
            return session_id, records, opaque, invalid
        except sqlite3.Error as exc:
            raise ValueError("could not read Grok Agents Window session database") from exc
        finally:
            if "connection" in locals():
                connection.close()

    @classmethod
    def _decode_root(cls, raw):
        if not isinstance(raw, bytes) or len(raw) < 4:
            raise ValueError("Grok Agents Window root is truncated")
        header_length = struct.unpack("<I", raw[:4])[0]
        if header_length > len(raw) - 4:
            raise ValueError("Grok Agents Window root header is truncated")
        header = cls._json_object(raw[4:4 + header_length], "conversation root")
        allowed = {"version", "promptPrefix", "summarySlot", "body", "lastTurn",
                   "turns", "archives", "structureId", "epoch"}
        if set(header) - allowed or not {"version", "promptPrefix", "summarySlot", "body", "turns", "archives"}.issubset(header):
            raise ValueError("unsupported Grok Agents Window root fields")
        if type(header.get("version")) is not int or header.get("version") != cls._ROOT_VERSION:
            raise ValueError("unsupported Grok Agents Window conversation root")
        if not isinstance(header.get("promptPrefix"), list) or not isinstance(header.get("summarySlot"), list):
            raise ValueError("Grok Agents Window root prefixes are invalid")
        for blob_id in (*header["promptPrefix"], *header["summarySlot"]):
            if not isinstance(blob_id, str) or not cls._BLOB_ID.fullmatch(blob_id):
                raise ValueError("Grok Agents Window root prefix reference is invalid")
        for name in ("lastTurn", "structureId"):
            if name in header and (not isinstance(header[name], str) or not cls._BLOB_ID.fullmatch(header[name])):
                raise ValueError("Grok Agents Window root reference is invalid")
        if "epoch" in header and (type(header["epoch"]) is not int or header["epoch"] < 0):
            raise ValueError("Grok Agents Window root epoch is invalid")
        ranges = {}
        for name in ("body", "turns", "archives"):
            interval = header.get(name)
            if (not isinstance(interval, list) or len(interval) != 2
                    or any(type(value) is not int or value < 0 or value > cls._MAX_SEQUENCE for value in interval)
                    or interval[0] > interval[1]):
                raise ValueError("Grok Agents Window root list range is invalid")
            ranges[name] = interval
        return {**ranges, "promptPrefix": header["promptPrefix"], "summarySlot": header["summarySlot"],
                "lastTurn": header.get("lastTurn")}

    @classmethod
    def _validate_turns(cls, connection, interval):
        start, end = interval
        cursor = connection.execute(
            "SELECT key, CAST(value AS BLOB) FROM cursorDiskKV "
            "WHERE key >= ? AND key < ? ORDER BY key",
            (f"agentHost:turns:{start:012d}", f"agentHost:turns:{end:012d}"),
        )
        rows = 0
        for offset, (key, value) in enumerate(cursor):
            if key != f"agentHost:turns:{start + offset:012d}":
                raise ValueError("Grok Agents Window turn sequence is ambiguous")
            blob_id = bytes(value)
            if len(blob_id) != 32 or cls._blob_row(connection, blob_id.hex()) is None:
                raise ValueError("Grok Agents Window turn reference is missing")
            rows += 1
        if rows != end - start:
            raise ValueError("Grok Agents Window turn sequence has missing references")
        return rows

    @classmethod
    def _read_archive_ids(cls, connection, interval):
        start, end = interval
        cursor = connection.execute(
            "SELECT key, CAST(value AS BLOB) FROM cursorDiskKV "
            "WHERE key >= ? AND key < ? ORDER BY key",
            (f"agentHost:archives:{start:012d}", f"agentHost:archives:{end:012d}"),
        )
        archive_ids = []
        for offset, (key, raw) in enumerate(cursor):
            sequence = start + offset
            if key != f"agentHost:archives:{sequence:012d}":
                raise ValueError("Grok Agents Window archive sequence is ambiguous")
            # Prior summary slots are not an additional sequence of visible turns.
            archive_id = cls._decode_archive_row(bytes(raw))
            archive_ids.append(archive_id)
        if len(archive_ids) != end - start:
            raise ValueError("Grok Agents Window archive sequence has missing references")
        return archive_ids

    @classmethod
    def _decode_archive_row(cls, raw):
        if len(raw) < 42:
            raise ValueError("Grok Agents Window archive row is truncated")
        count = struct.unpack_from("<H", raw, 32)[0]
        expected = 42 + count * 32
        if len(raw) != expected:
            raise ValueError("Grok Agents Window archive row has an invalid size")
        start, end = struct.unpack_from("<II", raw, 34 + count * 32)
        if end < start:
            raise ValueError("Grok Agents Window archive replacement range is invalid")
        return raw[:32].hex()

    @classmethod
    def _decode_summary_archive(cls, raw):
        # ConversationSummaryArchive's host schema stores fields 1 and 4 as
        # references to JSON message blobs. Field 1 is the ordered transcript
        # material; field 4 is the summary carrier, which stays in the live
        # prompt slot and is filtered there by the native transcript walker.
        pos, refs = 0, []
        while pos < len(raw):
            tag, pos = cls._read_varint(raw, pos)
            field, wire = tag >> 3, tag & 7
            if field == 0:
                raise ValueError("Grok Agents Window archive protobuf tag is invalid")
            if wire == 0:
                _, pos = cls._read_varint(raw, pos)
            elif wire == 2:
                size, pos = cls._read_varint(raw, pos)
                if size > len(raw) - pos:
                    raise ValueError("Grok Agents Window archive protobuf field is truncated")
                value = raw[pos:pos + size]
                pos += size
                if field in (1, 4):
                    if len(value) != 32:
                        raise ValueError("Grok Agents Window archive message reference is invalid")
                    if field == 1:
                        refs.append(value.hex())
            else:
                raise ValueError("unsupported Grok Agents Window archive protobuf wire type")
        if not refs:
            raise ValueError("Grok Agents Window archive contains no ordered messages")
        return refs

    @staticmethod
    def _read_varint(raw, pos):
        value = shift = 0
        while pos < len(raw) and shift < 70:
            byte = raw[pos]
            pos += 1
            value |= (byte & 0x7f) << shift
            if byte < 0x80:
                return value, pos
            shift += 7
        raise ValueError("Grok Agents Window archive protobuf varint is invalid")

    @staticmethod
    def _blob_row(connection, blob_id):
        row = connection.execute("SELECT CAST(value AS BLOB) FROM cursorDiskKV WHERE key = ?",
                                 ("agentKv:blob:" + blob_id,)).fetchone()
        return bytes(row[0]) if row is not None else None

    @classmethod
    def _visible_text(cls, content):
        if isinstance(content, str):
            return content, False
        if not isinstance(content, list):
            return "", True
        parts, unsupported = [], False
        for item in content:
            if not isinstance(item, dict):
                unsupported = True
                continue
            if item.get("type") == "text" and isinstance(item.get("text"), str):
                parts.append(item["text"])
            else:
                unsupported = True
        return "\n".join(parts), unsupported

    @classmethod
    def _has_private_data(cls, value):
        if isinstance(value, dict):
            return (any(key in value and bool(value[key]) for key in cls._PRIVATE_KEYS)
                    or value.get("type") in cls._PRIVATE_TYPES
                    or any(cls._has_private_data(item) for item in value.values()))
        if isinstance(value, list):
            return any(cls._has_private_data(item) for item in value)
        return False

    @staticmethod
    def _json_object(raw, label):
        try:
            value = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError, TypeError) as exc:
            raise ValueError(f"invalid Grok Agents Window {label}") from exc
        if not isinstance(value, dict):
            raise ValueError(f"invalid Grok Agents Window {label}")
        return value

    @classmethod
    def _safe_session_id(cls, session):
        if not isinstance(session, str) or not cls._SESSION_ID.fullmatch(session):
            raise ValueError("invalid Grok Agents Window session ID")
        return session

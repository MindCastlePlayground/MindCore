"""Read Grok Build sessions and create native, resumable session files."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import time
import urllib.parse
import uuid
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path, PurePosixPath
from zipfile import BadZipFile, ZipFile, ZipInfo


class GrokSession:
    """Work with Grok's ACP updates.jsonl session persistence format."""

    _NAMESPACE = uuid.UUID("3b7d0ef9-2eba-5c4a-a0a8-4ad0df8f6bc8")
    _UPDATES = 'updates.jsonl'
    _EVENTS = 'events.jsonl'
    _CHECKPOINT_DIR = 'compaction_checkpoints'
    _SUMMARY_PREAMBLE = ('This session is being continued from a previous conversation that ran out of context. '
                         'The summary below covers the earlier portion of the conversation.\n\n')

    @classmethod
    def source(cls, home: Path, session_id: str) -> tuple[Path, Path, str | None]:
        sid = cls._safe_id(session_id)
        sessions = Path(home).expanduser().resolve() / "sessions"
        if not sessions.is_dir():
            raise FileNotFoundError(f"Grok session not found: {sid}")
        matches = []
        for summary_path in sessions.glob(f"*/{sid}/summary.json"):
            directory = summary_path.parent.resolve()
            if not directory.is_relative_to(sessions.resolve()):
                continue
            try:
                summary = json.loads(summary_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            info = summary.get("info") or {}
            if info.get("id") != sid:
                continue
            cwd = info.get("cwd")
            updates = directory / cls._UPDATES
            events = directory / cls._EVENTS
            if isinstance(cwd, str) and cwd and (updates.is_file() or events.is_file()):
                title = summary.get("generated_title") or summary.get("session_summary")
                matches.append((updates if updates.is_file() else events, Path(cwd), title if isinstance(title, str) else None))
        if not matches:
            raise FileNotFoundError(f"Grok session not found or invalid: {sid}")
        if len(matches) != 1:
            raise ValueError(f"duplicate Grok session ID: {sid}")
        return matches[0]

    @classmethod
    def snapshot(cls, source, raw):
        if Path(source).name == cls._EVENTS:
            stream = BytesIO()
            with ZipFile(stream, 'w') as archive:
                archive.writestr(ZipInfo(cls._EVENTS), raw)
                for name in ("chat_history.jsonl", "summary.json"):
                    companion = Path(source).parent / name
                    if companion.is_file() and not companion.is_symlink():
                        archive.writestr(ZipInfo(name), companion.read_bytes())
            return stream.getvalue()
        checkpoints = {}
        companions = {}
        directory = (source.parent / cls._CHECKPOINT_DIR).resolve()
        for line in raw.splitlines():
            try:
                event = json.loads(line)
                update = event.get('params', {}).get('update', {})
                name = cls.checkpoint_name(update)
                if name:
                    path = (source.parent / name).resolve()
                    if path.parent == directory and path.is_file():
                        checkpoints[name] = path.read_bytes()
            except (ValueError, TypeError, AttributeError):
                continue  # Invalid update lines are reported by the parser.
        for name in ("chat_history.jsonl", "summary.json"):
            companion = source.parent / name
            if companion.is_file() and not companion.is_symlink():
                companions[name] = companion.read_bytes()
        if not checkpoints and not companions:
            return raw
        stream = BytesIO()
        with ZipFile(stream, 'w') as archive:
            archive.writestr(ZipInfo(cls._UPDATES), raw)
            for name, data in sorted(companions.items()):
                archive.writestr(ZipInfo(name), data)
            for name, data in sorted(checkpoints.items()):
                archive.writestr(ZipInfo(name), data)
        return stream.getvalue()

    @classmethod
    def checkpoint_name(cls, update):
        name = update.get('checkpoint_file')
        if update.get('sessionUpdate') == 'compaction_checkpoint' and isinstance(name, str):
            path = PurePosixPath(name)
            if len(path.parts) == 2 and path.parts[0] == cls._CHECKPOINT_DIR:
                if re.fullmatch(r'[A-Za-z0-9_-]+\.json', path.name):
                    return path.as_posix()
        return None

    @classmethod
    def checkpoint_summary(cls, raw):
        history = json.loads(raw).get('compacted_history', [])
        for item in reversed(history):
            content = item.get('content')
            if isinstance(content, list):
                content = '\n'.join(part['text'] for part in content
                                    if part.get('type') == 'text' and isinstance(part.get('text'), str))
            if not isinstance(content, str):
                continue
            if content.startswith(cls._SUMMARY_PREAMBLE):
                return content[len(cls._SUMMARY_PREAMBLE):]
            if item.get('synthetic_reason') == 'compaction_meta':
                return content
        return ''

    @classmethod
    def parse(cls, raw: bytes, native_hint=None):
        if not raw.startswith(b'PK\x03\x04'):
            return cls.parse_updates(raw, native_hint, {})
        try:
            with ZipFile(BytesIO(raw)) as archive:
                names = set(archive.namelist())
                if cls._UPDATES not in names and cls._EVENTS in names:
                    return cls.parse_chat_history(archive.read("chat_history.jsonl"), archive.read("summary.json"), native_hint)
                updates = archive.read(cls._UPDATES)
                checkpoints = {name: archive.read(name) for name in archive.namelist()
                               if name.startswith(cls._CHECKPOINT_DIR + '/')}
            return cls.parse_updates(updates, native_hint, checkpoints)
        except (BadZipFile, KeyError) as error:
            raise ValueError('Grok 会话快照缺少原生更新日志') from error

    @classmethod
    def parse_chat_history(cls, raw, summary_raw, native_hint=None):
        try:
            summary = json.loads(summary_raw)
            native = (summary.get("info") or {}).get("id")
            if not isinstance(native, str) or not native:
                raise ValueError
            if native_hint is not None and native != native_hint:
                raise ValueError("Grok session ID mismatch")
            items = [json.loads(line) for line in raw.splitlines() if line.strip()]
        except (UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError) as exc:
            raise ValueError("Grok chat history or summary is invalid") from exc
        records, opaque, bad = [], 0, []
        for index, item in enumerate(items, 1):
            if not isinstance(item, dict):
                bad.append(index)
                continue
            kind = item.get("type")
            if kind == "user" and item.get("synthetic_reason") == "compaction_meta":
                content = item.get("content")
                text = "\n".join(part.get("text", "") for part in content
                                  if isinstance(part, dict) and part.get("type") == "text") if isinstance(content, list) else ""
                records.append({"id": f"chat:{index}", "kind": "compact", "role": None, "text": text})
            elif kind in {"user", "assistant"}:
                content = item.get("content")
                if isinstance(content, list):
                    text = "\n".join(part.get("text", "") for part in content
                                      if isinstance(part, dict) and part.get("type") == "text")
                else:
                    text = content if isinstance(content, str) else ""
                if text.strip():
                    records.append({"id": str(item.get("prompt_index", f"chat:{index}")), "kind": "message",
                                    "role": kind, "text": text})
            elif kind in {"reasoning", "tool_result", "system"}:
                opaque += 1
        if not records:
            raise ValueError("Grok chat history contains no portable messages or compact points")
        return native, records, opaque, bad

    @classmethod
    def parse_updates(cls, raw, native_hint, checkpoints):
        records, bad, opaque = [], [], 0
        pending = None
        native = native_hint

        def flush():
            nonlocal pending
            if pending is not None:
                text = pending["text"]
                if text.strip():
                    records.append({"id": pending["id"], "kind": "message", "role": pending["role"], "text": text})
                pending = None

        for line_no, line in enumerate(raw.split(b"\n"), 1):
            if not line.strip():
                continue
            try:
                event = json.loads(line.decode("utf-8-sig" if line_no == 1 else "utf-8"))
                if not isinstance(event, dict):
                    raise ValueError
                params = event.get("params") or {}
                sid = params.get("sessionId")
                if isinstance(sid, str):
                    if native is not None and native != sid:
                        raise ValueError("Grok session ID mismatch")
                    native = sid
                update = params.get("update") or {}
                kind = update.get("sessionUpdate")
                opaque += kind == 'agent_thought_chunk' or cls._sealed(event)
                if kind == "user_message_chunk" or kind == "agent_message_chunk":
                    role = "user" if kind == "user_message_chunk" else "assistant"
                    content = update.get("content") or {}
                    text = content.get("text") if isinstance(content, dict) and content.get("type", "text") == "text" else ""
                    if not isinstance(text, str):
                        continue
                    metadata = params.get("_meta") or {}
                    message_id = (metadata.get('mindcore_row_id') or update.get('messageId') or metadata.get('promptId')
                                  or metadata.get('promptIndex') or f'line:{line_no}')
                    if pending and (pending["role"], pending["id"]) == (role, str(message_id)):
                        pending["text"] += text
                    else:
                        flush()
                        pending = {"role": role, "id": str(message_id), "text": text}
                elif kind in {"compaction", "context_compacted", "session_compacted"}:
                    flush()
                    text = update.get("summary") or ""
                    records.append({"id": str(update.get("checkpointId") or f"line:{line_no}"), "kind": "compact", "role": None, "text": text if isinstance(text, str) else ""})
                elif kind == "compaction_checkpoint":
                    flush()
                    checkpoint_id = update.get("checkpoint_id") or f"line:{line_no}"
                    metadata = params.get("_meta") or {}
                    compact = metadata.get('mindcore_compact_text')
                    checkpoint = checkpoints.get(cls.checkpoint_name(update))
                    if compact is None and checkpoint is not None:
                        compact = cls.checkpoint_summary(checkpoint)
                    records.append({"id": str(metadata.get("mindcore_row_id") or checkpoint_id), "kind": "compact", "role": None,
                                    "text": compact if isinstance(compact, str) else ""})
                else:
                    flush()
            except (ValueError, KeyError, TypeError, AttributeError, UnicodeDecodeError):
                bad.append(line_no)
        flush()
        if not isinstance(native, str) or not native:
            raise ValueError("Grok updates have no session ID")
        if not records:
            raise ValueError("Grok updates contain no portable messages or compact points")
        return native, records, opaque, bad

    @classmethod
    def return_rows(cls, path: Path, original: bytes, session: str, rows: list, backup: Path) -> Path:
        """Append portable messages to a native Grok session without rewriting its history."""
        path, backup = Path(path), Path(backup)
        sid = cls._safe_id(session)
        if path.name == cls._EVENTS:
            return cls._return_chat_rows(path, original, sid, rows, backup)
        if path.name != cls._UPDATES or path.parent.name != sid or path.is_symlink():
            raise ValueError("Grok updates path and session ID do not match")
        path = path.resolve(strict=True)
        if not backup.is_dir():
            raise ValueError("backup must be an existing operation directory")
        if not isinstance(original, bytes) or not isinstance(rows, list) or not rows:
            raise TypeError("original must be bytes and rows must be a non-empty list")
        try:
            with ZipFile(BytesIO(original)) as archive:
                original_updates = archive.read(cls._UPDATES)
                try:
                    original_chat = archive.read("chat_history.jsonl")
                except KeyError:
                    original_chat = None
                try:
                    original_summary = archive.read("summary.json")
                except KeyError:
                    original_summary = None
                checkpoint_bytes = {name: archive.read(name) for name in archive.namelist()
                                    if name.startswith(cls._CHECKPOINT_DIR + "/")}
        except BadZipFile:
            original_updates, original_chat, original_summary, checkpoint_bytes = original, None, None, {}
        if original_summary is None:
            raise ValueError("Grok snapshot is missing summary.json; recapture before returning rows")
        try:
            summary = json.loads(original_summary)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("Grok snapshot summary.json is invalid") from exc
        if (summary.get("info") or {}).get("id") != sid:
            raise ValueError("Grok snapshot summary has a different session ID")
        if path.read_bytes() == original_updates and cls.snapshot(path, path.read_bytes()) != original:
            raise ValueError("Grok session files changed after the supplied snapshot")
        session_root = path.parent.resolve()
        checkpoint_root = (session_root / cls._CHECKPOINT_DIR).resolve()
        if not checkpoint_root.is_relative_to(session_root):
            raise ValueError("Grok checkpoint directory resolves outside the session")
        for name, data in checkpoint_bytes.items():
            target = (path.parent / name).resolve()
            if target.parent != checkpoint_root or not target.is_file() or target.read_bytes() != data:
                raise ValueError("Grok checkpoint files changed after the supplied snapshot")
        native, prior, _, bad = cls.parse_updates(original_updates, sid, checkpoint_bytes)
        if native != sid or bad:
            raise ValueError("Grok original snapshot is invalid or has a different session ID")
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

        summary_path = path.parent / "summary.json"
        chat_path = path.parent / "chat_history.jsonl"
        if summary_path.is_symlink() or chat_path.is_symlink():
            raise ValueError("Grok companion files must be local to the session")
        current = path.read_bytes()
        if not current.startswith(original_updates):
            raise ValueError("Grok session changed since snapshot; refusing to append")
        existing = [json.loads(line) for line in current[len(original_updates):].splitlines() if line.strip()]
        offset = len(existing)
        if offset > len(normalized) or (not offset and current != original_updates):
            raise ValueError("Grok session has unrelated new updates")

        digest = hashlib.sha256(original_updates).hexdigest()
        stamp = int(time.time())
        desired, new_checkpoints = [], []
        users = sum(row["role"] == "user" for row in prior)
        for index, row in enumerate(normalized):
            event_id = str(uuid.uuid5(cls._NAMESPACE, f"{sid}:{digest}:{index}:{row['id']}"))
            if row["kind"] == "compact":
                checkpoint_id = str(uuid.uuid5(cls._NAMESPACE, f"{event_id}:checkpoint"))
                checkpoint_name = f"{cls._CHECKPOINT_DIR}/{checkpoint_id}.json"
                checkpoint = {"checkpoint_id": checkpoint_id,
                              "prompt_index_at_compaction": users,
                              "compacted_history": ([{"type": "user", "content": [{"type": "text", "text": row["text"]}],
                                                      "synthetic_reason": "compaction_meta"}] if row["text"] else []),
                              "schema_version": 1,
                              "created_at": datetime.fromtimestamp(stamp, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                              "original_user_info": None, "reread_file_paths": []}
                target = path.parent / checkpoint_name
                if target.is_symlink() or (index < offset and not target.is_file()):
                    raise ValueError("Grok checkpoint is missing or redirected")
                if target.exists():
                    try:
                        existing_checkpoint = json.loads(target.read_bytes())
                    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                        raise ValueError("existing Grok checkpoint is invalid") from exc
                    comparable = dict(checkpoint)
                    existing_comparable = dict(existing_checkpoint)
                    comparable.pop("created_at", None)
                    existing_comparable.pop("created_at", None)
                    if comparable != existing_comparable:
                        raise FileExistsError("Grok checkpoint ID already has different content")
                    checkpoint["created_at"] = existing_checkpoint["created_at"]
                new_checkpoints.append((checkpoint_name, json.dumps(checkpoint, ensure_ascii=False,
                                                                    separators=(",", ":")).encode("utf-8")))
                update = {"sessionUpdate": "compaction_checkpoint", "checkpoint_id": checkpoint_id,
                          "prompt_index_at_compaction": checkpoint["prompt_index_at_compaction"],
                          "checkpoint_file": checkpoint_name, "schema_version": 1,
                          "created_at": checkpoint["created_at"]}
                method = "_x.ai/session/update"
            else:
                kind = "user_message_chunk" if row["role"] == "user" else "agent_message_chunk"
                update = {"sessionUpdate": kind, "messageId": f"mindcore-{event_id}",
                          "content": {"type": "text", "text": row["text"]}}
                method = "session/update"
            users += row["role"] == "user"
            meta = {"mindcore_row_id": row["id"], "mindcore_return": True}
            if index == offset and offset:
                # Remember the exact prior boundary if a companion write is interrupted.
                meta["mindcore_batch_start"] = True
            desired.append({"method": method, "params": {"sessionId": sid, "update": update,
                            "_meta": meta}, "timestamp": stamp})

        # Regenerate the original deterministic IDs and all fields, not just visible text.
        last_start = 0
        for index, item in enumerate(existing):
            if not isinstance(item, dict) or not isinstance(item.get("timestamp"), int):
                raise ValueError("Grok session has invalid appended updates")
            if index and item.get("params", {}).get("_meta", {}).get("mindcore_batch_start") is True:
                last_start = index
                desired[index]["params"]["_meta"]["mindcore_batch_start"] = True
            if item != {**desired[index], "timestamp": item["timestamp"]}:
                raise ValueError("Grok session has unrelated new updates")

        def companions(count):
            if not count:
                return original_summary, original_chat
            raw = cls._return_summary(summary, count, existing[count - 1]["timestamp"])
            return raw, cls._return_history(original_chat, normalized[:count])

        previous_summary, previous_chat = companions(offset)
        current_summary = summary_path.read_bytes()
        current_chat = chat_path.read_bytes() if chat_path.exists() else None
        if (current_summary, current_chat) != (previous_summary, previous_chat):
            # Only a retry of an interrupted write may finish the preceding projection.
            old_summary, old_chat = companions(last_start)
            if (not offset or current_summary not in (old_summary, previous_summary)
                    or current_chat not in (old_chat, previous_chat)):
                raise ValueError("Grok companion files changed since snapshot")
        elif offset == len(normalized):
            return path

        snapshot = cls.snapshot(path, current)
        cls._backup_return(backup, snapshot)
        if offset < len(normalized):
            suffix = b"".join(json.dumps(item, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
                              for item in desired[offset:])
            combined = current + (b"" if current.endswith((b"\n", b"\r")) else b"\n") + suffix
            for name, data in new_checkpoints:
                target = (session_root / name).resolve()
                if target.parent != checkpoint_root or not target.is_relative_to(session_root):
                    raise ValueError("invalid Grok checkpoint path")
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists():
                    if target.read_bytes() != data:
                        raise FileExistsError("Grok checkpoint ID already has different content")
                else:
                    cls._atomic_write(target, data)
            if cls.snapshot(path, path.read_bytes()) != snapshot:
                raise ValueError("Grok session changed during return")
            cls._atomic_write(path, combined)
            previous_summary = cls._return_summary(summary, len(normalized), stamp)
            previous_chat = cls._return_history(original_chat, normalized)
        cls._update_companion(summary_path, current_summary, previous_summary)
        cls._update_companion(chat_path, current_chat, previous_chat)
        parsed = cls.parse(cls.snapshot(path, path.read_bytes()), sid)
        if parsed[0] != sid or parsed[1][-len(normalized):] != normalized:
            raise ValueError("Grok returned history did not match requested rows")
        return path

    @classmethod
    def _backup_return(cls, backup, snapshot):
        files = {"original-grok-snapshot.bin": snapshot}
        with ZipFile(BytesIO(snapshot)) as archive:
            files["original-summary.json"] = archive.read("summary.json")
            if "chat_history.jsonl" in archive.namelist():
                files["original-chat-history.jsonl"] = archive.read("chat_history.jsonl")
            for name in archive.namelist():
                if name.startswith(cls._CHECKPOINT_DIR + "/"):
                    files[Path(name).name] = archive.read(name)
        for name, data in files.items():
            target = backup / name
            if target.exists():
                if target.read_bytes() != data:
                    raise ValueError(f"backup contains different Grok bytes for {name}")
            else:
                cls._write_exclusive(target, data)

    @staticmethod
    def _return_history(original_chat, rows):
        # Only a nonempty checkpoint resets model history. Preserve all older bytes otherwise.
        prefix = original_chat or b""
        lines = []
        for row in rows:
            if row["kind"] == "compact":
                if not row["text"]:
                    continue
                prefix = b""
                lines.clear()
                item = {"type": "user", "content": [{"type": "text", "text": row["text"]}],
                        "synthetic_reason": "compaction_meta"}
            elif row["role"] == "user":
                item = {"type": "user", "content": [{"type": "text", "text": row["text"]}]}
            else:
                item = {"type": "assistant", "content": row["text"]}
            lines.append(json.dumps(item, ensure_ascii=False, separators=(",", ":")).encode() + b"\n")
        separator = b"\n" if prefix and lines and not prefix.endswith((b"\n", b"\r")) else b""
        return prefix + separator + b"".join(lines)

    @staticmethod
    def _return_summary(summary, count, stamp):
        updated = dict(summary)
        updated["updated_at"] = datetime.fromtimestamp(stamp, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        for field in ("num_messages", "num_chat_messages"):
            if field in updated:
                updated[field] = int(updated[field]) + count
        return (json.dumps(updated, ensure_ascii=False, indent=2) + "\n").encode()

    @classmethod
    def _update_companion(cls, path, before, after):
        if path.is_symlink() or (path.read_bytes() if path.exists() else None) != before:
            raise ValueError("Grok companion changed during return")
        if after != before:
            cls._atomic_write(path, after)

    @classmethod
    def _return_chat_rows(cls, path, original, sid, rows, backup):
        if path.parent.name != sid or path.is_symlink() or not backup.is_dir():
            raise ValueError("Grok events path and session ID do not match or backup is invalid")
        with ZipFile(BytesIO(original)) as archive:
            if archive.read(cls._EVENTS) != path.read_bytes():
                raise ValueError("Grok events changed after the supplied snapshot")
            original_chat = archive.read("chat_history.jsonl")
            original_summary = archive.read("summary.json")
        native, prior, _, bad = cls.parse_chat_history(original_chat, original_summary, sid)
        if native != sid or bad:
            raise ValueError("Grok original snapshot is invalid or has a different session ID")
        normalized = []
        for index, row in enumerate(rows):
            if not isinstance(row, dict) or row.get("kind") not in {"message", "compact"} or not isinstance(row.get("text"), str):
                raise ValueError(f"invalid portable row at index {index}")
            role = row.get("role")
            if row["kind"] == "message" and role not in {"user", "assistant"}:
                raise ValueError(f"invalid portable role at index {index}")
            if row["kind"] == "compact" and role is not None:
                raise ValueError(f"compact row at index {index} must have null role")
            normalized.append({"id": str(row.get("id", index)), "kind": row["kind"], "role": role, "text": row["text"]})
        chat_path, summary_path = path.with_name("chat_history.jsonl"), path.with_name("summary.json")
        if chat_path.is_symlink() or summary_path.is_symlink():
            raise ValueError("Grok companion files must be local to the session")
        current_chat = chat_path.read_bytes()
        current_summary = summary_path.read_bytes()
        summary, now = json.loads(original_summary), json.loads(current_summary)
        expected_chat = cls._return_history(original_chat, normalized)

        def marker(count):
            # events.jsonl is immutable. A checkpoint can discard the earlier
            # model history, so bind the receipt to the full cumulative prefix.
            digest = hashlib.sha256(original)
            digest.update(json.dumps(normalized[:count], sort_keys=True, ensure_ascii=False).encode())
            return {"count": count, "sha256": digest.hexdigest()}

        if (current_summary, current_chat) != (original_summary, original_chat):
            progress = now.get("mindcore_return")
            if progress and progress != summary.get("mindcore_return"):
                count = progress.get("count") if isinstance(progress, dict) else None
                if (type(count) is not int or not 0 < count <= len(normalized)
                        or progress != marker(count)):
                    raise ValueError("Grok chat history has unrelated additions")
            else:
                # Older versions wrote only the native summary and projected chat.
                count = next((int(now[field]) - int(summary[field]) for field in ("num_messages", "num_chat_messages")
                              if field in now and field in summary), None)
                if count is None:
                    if current_chat == expected_chat:
                        count = len(normalized)
                    elif current_chat.startswith(original_chat):
                        count = sum(bool(line.strip()) for line in current_chat[len(original_chat):].splitlines())
                if count is None or not 0 < count <= len(normalized):
                    raise ValueError("Grok chat history changed after snapshot")
            previous = json.loads(cls._return_summary(summary, count, 0))
            if progress:
                previous["mindcore_return"] = progress
            previous["updated_at"] = now.get("updated_at")
            if (not isinstance(now.get("updated_at"), str) or previous != now
                    or current_chat != cls._return_history(original_chat, normalized[:count])):
                raise ValueError("Grok chat history changed after snapshot")
            if count == len(normalized):
                return path

        summary["mindcore_return"] = marker(len(normalized))
        updated = cls._return_summary(summary, len(normalized), int(time.time()))
        current = path.read_bytes()
        snapshot = cls.snapshot(path, current)
        with ZipFile(BytesIO(original)) as archive:
            if current != archive.read(cls._EVENTS):
                raise ValueError("Grok events changed during return")
        cls._backup_return(backup, snapshot)
        if cls.snapshot(path, path.read_bytes()) != snapshot:
            raise ValueError("Grok session changed during return")
        cls._update_companion(chat_path, current_chat, expected_chat)
        cls._update_companion(summary_path, current_summary, updated)
        return path

    @staticmethod
    def _write_exclusive(path, data):
        with path.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())

    @staticmethod
    def _atomic_write(path, data):
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            stage = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            shutil.copymode(path, stage) if path.exists() else None
            stage.replace(path)
        finally:
            stage.unlink(missing_ok=True)

    @classmethod
    def import_id(cls, identity):
        return str(uuid.uuid5(cls._NAMESPACE, str(identity)))

    @classmethod
    def import_rows(cls, home: Path, project: Path, rows: list, identity: str, title: str):
        home, project = Path(home).resolve(), Path(project).resolve()
        if not project.is_dir():
            raise ValueError(f"project directory does not exist: {project}")
        if not isinstance(rows, list) or not rows:
            raise ValueError("Grok import requires at least one history row")
        normalized = []
        for index, row in enumerate(rows):
            if not isinstance(row, dict) or row.get("kind") not in {"message", "compact"} or not isinstance(row.get("text"), str):
                raise ValueError(f"invalid portable row at index {index}")
            if row["kind"] == "message" and row.get("role") not in {"user", "assistant"}:
                raise ValueError(f"invalid portable role at index {index}")
            if row["kind"] == "compact" and row.get("role") is not None:
                raise ValueError(f"invalid compact role at index {index}")
            normalized.append({'id': str(row.get('id', index)), 'kind': row['kind'],
                               'role': row.get('role'), 'text': row['text']})
        identity = str(identity)
        digest = hashlib.sha256(json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        sid = cls.import_id(identity)
        group = cls._cwd_group(str(project))
        directory = home / "sessions" / group / sid
        summary_path, updates_path = directory / "summary.json", directory / "updates.jsonl"
        stamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        stamp_s = int(datetime.now(timezone.utc).timestamp())
        records, chat_items, checkpoint_files = [], [], []
        prompt_count = 0
        for index, row in enumerate(normalized):
            kind, role, text = row["kind"], row.get("role"), row["text"]
            if kind == "compact":
                checkpoint_id = str(uuid.uuid5(cls._NAMESPACE, f"{identity}:{index}"))
                checkpoint_path = f"compaction_checkpoints/{checkpoint_id}.json"
                if text:
                    chat_items = [{"type": "user", "content": [{"type": "text", "text": text}],
                                   "synthetic_reason": "compaction_meta"}]
                checkpoint_files.append((checkpoint_path, {
                    "checkpoint_id": checkpoint_id, "prompt_index_at_compaction": prompt_count,
                    "compacted_history": list(chat_items), "schema_version": 1, "created_at": stamp,
                    "original_user_info": None, "reread_file_paths": [],
                }))
                records.append({"method": "_x.ai/session/update", "params": {
                    "sessionId": sid,
                    "update": {"sessionUpdate": "compaction_checkpoint", "checkpoint_id": checkpoint_id,
                               "prompt_index_at_compaction": prompt_count, "checkpoint_file": checkpoint_path,
                               "schema_version": 1, "created_at": stamp},
                    "_meta": {"mindcore_compact_text": text,
                              "mindcore_identity": identity, "mindcore_row_id": str(row.get("id", index))},
                }, "timestamp": stamp_s})
                continue
            update_kind = "user_message_chunk" if role == "user" else "agent_message_chunk"
            update = {"sessionUpdate": update_kind, "messageId": f"mindcore-{index}",
                      "content": {"type": "text", "text": text}}
            records.append({"method": "session/update", "params": {
                "sessionId": sid,
                "update": update,
                "_meta": {"eventId": f"{sid}-{index}", "mindcore_kind": kind,
                          "mindcore_identity": identity, "mindcore_row_id": str(row.get("id", index))},
            }, "timestamp": stamp_s})
            if role == "user":
                prompt_count += 1
                chat_items.append({"type": "user", "content": [{"type": "text", "text": text}]})
            else:
                chat_items.append({"type": "assistant", "content": text})
        summary = {"info": {"id": sid, "cwd": str(project)}, "session_summary": title,
                   "generated_title": title, "title_is_manual": False,
                   "created_at": stamp, "updated_at": stamp, "num_messages": len(records),
                   "num_chat_messages": len(records), "current_model_id": "grok-4.7", "chat_format_version": 1,
                   "mindcore_identity": identity, "mindcore_rows_sha256": digest}
        directory.parent.mkdir(parents=True, exist_ok=True)
        if not directory.exists():
            staged = directory.with_name(sid + ".tmp-" + uuid.uuid4().hex)
            try:
                staged.mkdir(parents=True)
                (staged / "updates.jsonl").write_text("".join(json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n" for item in records), encoding="utf-8")
                (staged / "chat_history.jsonl").write_text("".join(json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n" for item in chat_items), encoding="utf-8")
                for relative, checkpoint in checkpoint_files:
                    target = staged / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(json.dumps(checkpoint, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
                (staged / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                # A Windows file handle can briefly block the directory
                # rename. A concurrent commit goes through the digest check.
                for attempt in range(5):
                    try:
                        staged.rename(directory)
                        break
                    except (PermissionError, FileExistsError) as error:
                        if directory.exists():
                            break
                        if getattr(error, 'winerror', None) not in {5, 32} or attempt == 4:
                            raise
                        time.sleep(0.05 * (attempt + 1))
            finally:
                if staged.exists():
                    shutil.rmtree(staged)
        try:
            actual = json.loads(summary_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"existing Grok session is invalid: {directory}") from exc
        if actual.get("mindcore_identity") != identity or actual.get("mindcore_rows_sha256") != digest:
            raise FileExistsError(f"existing Grok session has different imported data: {directory}")
        parsed = cls.parse(updates_path.read_bytes(), sid)
        if parsed[0] != sid or parsed[1] != normalized:
            raise ValueError("Grok persisted history does not match imported rows")
        return sid, updates_path

    @staticmethod
    def _safe_id(session_id):
        if not isinstance(session_id, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", session_id) or session_id in {".", ".."}:
            raise ValueError("invalid Grok session ID")
        return session_id

    @staticmethod
    def _cwd_group(cwd):
        # Match Grok's URL path segment encoding (spaces become %20, not '+').
        return urllib.parse.quote(cwd, safe="")

    @classmethod
    def _sealed(cls, value):
        private = {"encrypted_content", "signature", "thinking_signature", "reasoningKey", "reasoning_content"}
        if isinstance(value, dict):
            return (value.get("type") in {"thinking", "redacted_thinking", "reasoning", "think"}
                    or bool(private & value.keys()) or any(cls._sealed(item) for item in value.values()))
        return isinstance(value, list) and any(cls._sealed(item) for item in value)

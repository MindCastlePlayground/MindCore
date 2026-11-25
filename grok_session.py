"""Read Grok Build sessions and create native, resumable session files."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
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
            updates = directory / "updates.jsonl"
            if isinstance(cwd, str) and cwd and updates.is_file():
                title = summary.get("generated_title") or summary.get("session_summary")
                matches.append((updates, Path(cwd), title if isinstance(title, str) else None))
        if not matches:
            raise FileNotFoundError(f"Grok session not found or invalid: {sid}")
        if len(matches) != 1:
            raise ValueError(f"duplicate Grok session ID: {sid}")
        return matches[0]

    @classmethod
    def snapshot(cls, source, raw):
        checkpoints = {}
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
        if not checkpoints:
            return raw
        stream = BytesIO()
        with ZipFile(stream, 'w') as archive:
            archive.writestr(ZipInfo(cls._UPDATES), raw)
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
                updates = archive.read(cls._UPDATES)
                checkpoints = {name: archive.read(name) for name in archive.namelist()
                               if name.startswith(cls._CHECKPOINT_DIR + '/')}
            return cls.parse_updates(updates, native_hint, checkpoints)
        except (BadZipFile, KeyError) as error:
            raise ValueError('Grok 会话快照缺少原生更新日志') from error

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
        sid = str(uuid.uuid5(cls._NAMESPACE, identity))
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
                   "num_chat_messages": len(records), "current_model_id": "grok-build", "chat_format_version": 1,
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

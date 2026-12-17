"""Create locally readable Kimi Code sessions from portable conversation rows."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tomllib
import uuid
from datetime import datetime, timezone
from pathlib import Path

from agent_runner import Acp, AgentError, Runner


class KimiSession:
    """Write a Kimi Code session using its imported-session wire format."""

    _NAMESPACE = uuid.UUID("14c67671-40f9-5cb3-9f4a-96e5c340e56b")

    @classmethod
    def return_rows(
        cls, path: Path, original: bytes, session: str, rows: list, backup: Path
    ) -> Path:
        """Append portable rows to one Kimi session and preserve an exact backup.

        The operation is idempotent for the same original bytes and rows,
        including retries with a fresh backup directory. A wire suffix that
        does not match the requested rows is refused. Returns the native wire
        path; the operation directory receives exact wire and state backups.
        """
        path, backup = Path(path).resolve(), Path(backup).resolve()
        sid = cls._safe_id(session)
        if not backup.is_dir():
            raise ValueError("backup must be an existing operation directory")
        if not isinstance(original, bytes) or not isinstance(rows, list):
            raise TypeError("original must be bytes and rows must be a list")
        state_path = path.parents[2] / "state.json"
        try:
            current_state_bytes = state_path.read_bytes()
            state = json.loads(current_state_bytes)
        except (OSError, ValueError) as exc:
            raise ValueError("Kimi session state is missing or invalid") from exc
        if state.get("id") != sid or path.name != "wire.jsonl" or path.parent.name != "main" or path.parent.parent.name != "agents":
            raise ValueError("Kimi wire path and session ID do not match")
        if state.get("version") != 2:
            raise ValueError("unsupported Kimi session state version")
        try:
            existing_records = [json.loads(line) for line in original.splitlines() if line.strip()]
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("original Kimi wire is not valid JSONL") from exc
        if not existing_records or existing_records[0].get("type") != "metadata":
            raise ValueError("original Kimi wire has no metadata header")
        protocol = existing_records[0].get("protocol_version")
        if protocol not in {"1.0", "1.5"}:
            raise ValueError(f"unsupported Kimi wire protocol: {protocol!r}")
        normalized = []
        for index, row in enumerate(rows):
            if not isinstance(row, dict) or row.get("kind") not in {"message", "compact"}:
                raise ValueError(f"invalid portable row at index {index}")
            text, role = row.get("text"), row.get("role")
            if not isinstance(text, str):
                raise ValueError(f"portable row text at index {index} must be a string")
            if row["kind"] == "message" and role not in {"user", "assistant"}:
                raise ValueError(f"unsupported portable role at index {index}")
            if row["kind"] == "compact" and role is not None:
                raise ValueError(f"compact row at index {index} must have null role")
            normalized.append({"id": str(row.get("id", index)), "kind": row["kind"], "role": role, "text": text})
        if not normalized:
            raise ValueError("no rows to append")

        current_wire = path.read_bytes()
        original_hash = hashlib.sha256(original).hexdigest()
        appended_records: list[dict] = []
        if current_wire != original:
            if not current_wire.startswith(original):
                raise ValueError("Kimi wire changed since snapshot; refusing to append")
            appended_bytes = current_wire[len(original):]
            if not original.endswith((b"\n", b"\r")):
                if not appended_bytes.startswith(b"\n"):
                    raise ValueError("Kimi wire changed since snapshot; refusing to append")
                appended_bytes = appended_bytes[1:]
            try:
                appended_records = [json.loads(line) for line in appended_bytes.splitlines() if line.strip()]
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError("Kimi wire has invalid appended JSONL") from exc
            if not appended_records:
                raise ValueError("Kimi wire changed since snapshot; refusing to append")
        def without_time(record):
            result = dict(record)
            result.pop("time", None)
            return result

        base_turn_offset = sum(record.get("type") == "turn.prompt" for record in existing_records)
        base_message_count = cls._context_message_count(existing_records)

        def batch_records(batch, stamp_ms, turn_offset, message_count, *, legacy_ids=False, row_offset=0):
            rows_hash = None
            if legacy_ids:
                rows_hash = hashlib.sha256(json.dumps(batch, ensure_ascii=False, sort_keys=True,
                    separators=(",", ":")).encode("utf-8")).hexdigest()
            messages = []
            for row_index, row in enumerate(batch):
                if legacy_ids:
                    message_id = uuid.uuid5(cls._NAMESPACE,
                        f"{sid}:{original_hash}:{rows_hash}:{row_index}").hex
                else:
                    row_key = json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                    message_id = uuid.uuid5(cls._NAMESPACE,
                        f"{sid}:{original_hash}:row:{row_offset + row_index}:{row_key}").hex
                if row["kind"] == "compact":
                    messages.append({"type": "context.apply_compaction", "summary": row["text"]})
                else:
                    message = {"role": row["role"], "content": [{"type": "text", "text": row["text"]}],
                               "toolCalls": [], "id": message_id}
                    messages.append({"type": "context.append_message", "message": message})
            return list(cls._turn_records(messages, stamp_ms, turn_offset, message_count))

        # New return IDs are stable per portable row, so repeated and
        # incremental returns can be checked in one linear pass. Recognize a
        # pre-upgrade single-batch suffix separately for backward compatibility.
        matched_rows = 0
        base_stamp = appended_records[0].get("time") if appended_records else 0
        row_event_count = sum(record.get("type") in {
            "context.append_message", "context.apply_compaction"} for record in appended_records)
        if appended_records and isinstance(base_stamp, int) and 0 < row_event_count <= len(normalized):
            stable = batch_records(normalized[:row_event_count], base_stamp,
                                   base_turn_offset, base_message_count, row_offset=0)
            if ([without_time(r) for r in appended_records] == [without_time(r) for r in stable]):
                matched_rows = row_event_count

        if appended_records and not matched_rows:
            # Legacy compaction-only batches have no message UUID to identify
            # their boundary; their leading native checkpoint count does.
            leading_compacts = 0
            for record in appended_records:
                if record.get("type") != "context.apply_compaction":
                    break
                leading_compacts += 1
            legacy_prefix = leading_compacts if leading_compacts and all(
                row["kind"] == "compact" for row in normalized[:leading_compacts]) else 0

            first_message = next((record.get("message", {}).get("id") for record in appended_records
                                  if record.get("type") == "context.append_message"), None)
            first_message_row = next((i for i, row in enumerate(normalized)
                                      if row["kind"] == "message"), None)
            if isinstance(first_message, str) and first_message_row is not None:
                prefix_hash = hashlib.sha256()
                prefix_hash.update(b"[")
                for index, row in enumerate(normalized):
                    if index:
                        prefix_hash.update(b",")
                    prefix_hash.update(json.dumps(row, ensure_ascii=False, sort_keys=True,
                        separators=(",", ":")).encode("utf-8"))
                    if index >= first_message_row:
                        candidate = prefix_hash.copy()
                        candidate.update(b"]")
                        digest = candidate.hexdigest()
                        candidate_id = uuid.uuid5(cls._NAMESPACE,
                            f"{sid}:{original_hash}:{digest}:{first_message_row}").hex
                        if candidate_id == first_message:
                            legacy_prefix = index + 1
                            break

            matched_legacy = False
            if legacy_prefix:
                if not isinstance(base_stamp, int):
                    raise ValueError("Kimi wire suffix does not match the requested rows")
                legacy = batch_records(normalized[:legacy_prefix], base_stamp,
                    base_turn_offset, base_message_count, legacy_ids=True)
                if [without_time(r) for r in appended_records[:len(legacy)]] != [without_time(r) for r in legacy]:
                    raise ValueError("Kimi wire suffix does not match the requested rows")
                tail = appended_records[len(legacy):]
                if legacy_prefix == len(normalized):
                    if tail:
                        raise ValueError("Kimi wire suffix does not match the requested rows")
                    matched_rows, matched_legacy = legacy_prefix, True
                elif not tail:
                    matched_rows, matched_legacy = legacy_prefix, True
                else:
                    tail_stamp = tail[0].get("time")
                    if not isinstance(tail_stamp, int):
                        raise ValueError("Kimi wire suffix does not match the requested rows")
                    tail_rows = sum(record.get("type") in {
                        "context.append_message", "context.apply_compaction"} for record in tail)
                    if tail_rows > len(normalized) - legacy_prefix:
                        raise ValueError("Kimi wire suffix does not match the requested rows")
                    prior_records = existing_records + appended_records[:len(legacy)]
                    stable_tail = batch_records(normalized[legacy_prefix:legacy_prefix + tail_rows], tail_stamp,
                        sum(record.get("type") == "turn.prompt" for record in prior_records),
                        cls._context_message_count(prior_records), row_offset=legacy_prefix)
                    if [without_time(r) for r in tail] != [without_time(r) for r in stable_tail]:
                        raise ValueError("Kimi wire suffix does not match the requested rows")
                    matched_rows, matched_legacy = legacy_prefix + tail_rows, True
            if not matched_legacy:
                raise ValueError("Kimi wire suffix does not match the requested rows")

        stamp_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        desired = batch_records(normalized[matched_rows:], stamp_ms,
            sum(record.get("type") == "turn.prompt" for record in existing_records + appended_records),
            cls._context_message_count(existing_records + appended_records),
            row_offset=matched_rows) if matched_rows < len(normalized) else []

        wire_backup = backup / "original-wire.jsonl"
        state_backup = backup / "original-state.json"
        if wire_backup.exists():
            if wire_backup.read_bytes() != current_wire:
                raise ValueError("backup contains different Kimi wire bytes")
        else:
            cls._write_exclusive(wire_backup, current_wire)
        if state_backup.exists():
            try:
                if state_backup.read_bytes() != current_state_bytes:
                    raise ValueError("backup contains different Kimi session state")
            except (OSError, ValueError) as exc:
                raise ValueError("backup contains an invalid Kimi session state") from exc
        else:
            cls._write_exclusive(state_backup, current_state_bytes)

        if desired:
            separator = b"" if current_wire.endswith((b"\n", b"\r")) else b"\n"
            suffix = b"".join(json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n" for record in desired)
            updated_wire = current_wire + separator + suffix
            if state_path.read_bytes() != current_state_bytes or path.read_bytes() != current_wire:
                raise ValueError("Kimi session changed before append")
            cls._atomic_write(path, updated_wire)
            current_wire = updated_wire
        stamp_ms = int(datetime.now(timezone.utc).timestamp() * 1000)

        updated = dict(state)
        updated["updatedAt"] = stamp_ms
        updated["lastTurnReason"] = "completed"
        latest_user = next((row["text"] for row in reversed(normalized) if row["kind"] == "message" and row["role"] == "user"), None)
        if latest_user is not None:
            updated["lastPrompt"] = latest_user[:200]
        updated_bytes = (json.dumps(updated, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        if path.read_bytes() != current_wire or state_path.read_bytes() != current_state_bytes:
            raise ValueError("Kimi session changed during return; the original wire is in the backup")
        if current_state_bytes != updated_bytes:
            cls._atomic_write(state_path, updated_bytes)
        return path

    @staticmethod
    def _write_exclusive(path: Path, data: bytes) -> None:
        with path.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())

    @staticmethod
    def _atomic_write(path: Path, data: bytes) -> None:
        temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
        try:
            with temp.open("xb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)

    @staticmethod
    def source(home: Path, session_id: str) -> tuple[Path, Path, str | None]:
        """Locate one native Kimi session by ID without exposing its messages."""
        sid = KimiSession._safe_id(session_id)
        root = Path(home).resolve()
        sessions = root / "sessions"
        matches: list[tuple[Path, Path, str | None]] = []
        if not sessions.is_dir():
            raise FileNotFoundError(f"Kimi session not found: {sid}")
        for session_dir in sessions.glob(f"*/{sid}"):
            resolved = session_dir.resolve()
            if not resolved.is_relative_to(sessions.resolve()) or not resolved.is_dir():
                continue
            try:
                state = json.loads((resolved / "state.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if state.get("id") != sid:
                continue
            cwd = state.get("cwd")
            if not isinstance(cwd, str) or not cwd:
                continue
            wire = resolved / "agents" / "main" / "wire.jsonl"
            if wire.is_file():
                matches.append((wire, Path(cwd), state.get("title") if isinstance(state.get("title"), str) else None))
        if not matches:
            raise FileNotFoundError(f"Kimi session not found or invalid: {sid}")
        if len(matches) > 1:
            raise ValueError(f"duplicate Kimi session ID: {sid}")
        return matches[0]

    @staticmethod
    def _safe_id(session_id: str) -> str:
        if (not isinstance(session_id, str) or session_id in {".", ".."}
                or not re.fullmatch(r"[A-Za-z0-9_.-]+", session_id)):
            raise ValueError("invalid Kimi session ID")
        return session_id

    @classmethod
    def import_rows(
        cls, home: Path, project: Path, rows: list, identity: str, title: str
    ) -> tuple[str, Path]:
        home, project = Path(home), Path(project).resolve()
        if not isinstance(rows, list):
            raise TypeError("rows must be a list")
        canonical = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        last_prompt = next((str(r["text"])[:200] for r in reversed(rows) if isinstance(r, dict)
                            and r.get("kind") == "message" and r.get("role") == "user"
                            and str(r.get("text") or "").strip()), "")
        # Desktop 1.4.3 hides sessions whose lastPrompt is empty. Use the title
        # for the index only. Do not invent a user turn or edit an earlier import.
        seed = str(identity) if last_prompt else f"{identity}\nKimi Code indexed preview v1"
        session_id = "ses_" + uuid.uuid5(cls._NAMESPACE, seed).hex
        bucket = cls._workdir_bucket(str(project))
        session_dir = home / "sessions" / bucket / session_id
        wire_path = session_dir / "agents" / "main" / "wire.jsonl"
        generation = 1
        while cls._legacy_import_has_compact(session_dir, identity, digest, len(rows)):
            seed = f"{identity}\nKimi Code native compaction repair {generation}"
            session_id = "ses_" + uuid.uuid5(cls._NAMESPACE, seed).hex
            session_dir = home / "sessions" / bucket / session_id
            wire_path = session_dir / "agents" / "main" / "wire.jsonl"
            generation += 1
        stamp_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        marker = {"mindcore_identity": str(identity), "mindcore_rows_sha256": digest, "mindcore_row_count": len(rows)}

        messages = []
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                raise TypeError(f"rows[{index}] must be a dict")
            kind, role = row.get("kind"), row.get("role")
            text = str(row.get("text") or "")
            if kind == "compact":
                messages.append({"type": "context.apply_compaction", "summary": text})
                continue
            if kind != "message" or role not in ("user", "assistant"):
                raise ValueError(f"unsupported portable row at index {index}: kind={kind!r}, role={role!r}")
            messages.append({"type": "context.append_message", "message": {
                "role": role, "content": [{"type": "text", "text": text}], "toolCalls": [],
            }})

        wire_records = [{"type": "metadata", "protocol_version": "1.0", "created_at": stamp_ms},
                        *cls._turn_records(messages, stamp_ms)]

        state = {
            "id": session_id, "version": 2, "cwd": str(project), "createdAt": stamp_ms, "updatedAt": stamp_ms,
            "archived": False, "title": title, "titleKind": "generated", "isCustomTitle": False,
            "lastPrompt": last_prompt or (str(title or "").strip() or "MindSkiff")[:200],
            "lastTurnReason": "completed",
            "agents": {"main": {"homedir": str(session_dir / "agents" / "main"), "type": "main", "parentAgentId": None}},
            "custom": {"imported_from": "mindcore", **marker},
        }
        index_entry = {"sessionId": session_id, "sessionDir": str(session_dir), "workDir": str(project)}
        sessions_dir = home / "sessions"
        sessions_dir.mkdir(parents=True, exist_ok=True)
        session_dir.parent.mkdir(parents=True, exist_ok=True)
        if not session_dir.exists():
            temp_dir = session_dir.with_name(session_id + ".tmp-" + uuid.uuid4().hex)
            try:
                wire_dir = temp_dir / "agents" / "main"
                wire_dir.mkdir(parents=True)
                data = ''.join(json.dumps(record, ensure_ascii=False) + '\n' for record in wire_records)
                (wire_dir / "wire.jsonl").write_text(data, encoding="utf-8")
                (temp_dir / "state.json").write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
                temp_dir.rename(session_dir)
            finally:
                if temp_dir.exists():
                    shutil.rmtree(temp_dir)
        native_state = json.loads((session_dir / 'state.json').read_bytes())
        if any(native_state.get('custom', {}).get(key) != value for key, value in marker.items()):
            raise FileExistsError(f'已有 Kimi 会话的迁移元数据不匹配：{session_dir}')
        with wire_path.open('rb') as wire:
            for expected in wire_records:
                actual = json.loads(wire.readline())
                if expected['type'] == 'metadata' and actual.get('protocol_version') == '1.5':
                    # Kimi upgrades the imported 1.0 header the first time it loads the session.
                    expected = {**expected, 'protocol_version': '1.5'}
                if any(actual.get(key) != value for key, value in expected.items() if key not in ('time', 'created_at')):
                    raise ValueError(f'已有 Kimi 会话的迁移前缀不匹配：{wire_path}')
        if not cls._index_has(home, session_id):
            with (home / 'session_index.jsonl').open('a', encoding='utf-8', newline='\n') as stream:
                stream.write(json.dumps(index_entry, ensure_ascii=False) + '\n')
        return session_id, wire_path

    @classmethod
    def _legacy_import_has_compact(cls, session_dir, identity, digest, row_count):
        state_path = session_dir / "state.json"
        wire_path = session_dir / "agents" / "main" / "wire.jsonl"
        try:
            state = json.loads(state_path.read_bytes())
            custom = state.get("custom", {})
            if (state.get("id") != session_dir.name
                    or custom.get("mindcore_identity") != str(identity)
                    or custom.get("mindcore_rows_sha256") != digest
                    or custom.get("mindcore_row_count") != row_count):
                return False
            with wire_path.open(encoding="utf-8") as wire:
                return any(
                    isinstance(record, dict) and record.get("type") == "context.append_message"
                    and "mindcoreCompact" in record
                    for record in (json.loads(line) for line in wire if line.strip())
                )
        except (OSError, ValueError, TypeError):
            return False

    @classmethod
    def bind(cls, home, project, session, wire, model, timeout):
        current = cls.bound_model(wire)
        if current and (not model or current == model):
            return current
        try:
            command = Runner.executable('kimi')
        except AgentError:
            if model:
                raise
            return None
        default, model_env = cls.model_env(home, model)
        if not model and not default:
            return None
        profile = {**Runner.DEFAULTS['kimi-code'], 'command': command, 'env': {'KIMI_CODE_HOME': str(home)}}
        profile['inherit_env'] = [*profile['inherit_env'], *model_env]
        Acp.prepare(profile, project, session, model, timeout)
        current = cls.bound_model(wire)
        if not current or (model and current != model):
            raise AgentError('Kimi 未写入所选模型的会话绑定')
        return current

    @classmethod
    def model_env(cls, home, model):
        """Return the configured default model and safe API key environment names."""
        config_path = Path(home) / 'config.toml'
        try:
            with config_path.open('rb') as stream:
                config = tomllib.load(stream)
        except FileNotFoundError:
            config = {}
        except tomllib.TOMLDecodeError:
            raise ValueError(f'Kimi 配置格式无效：{config_path}') from None
        default = config.get('default_model')
        models = config.get('models', {})
        providers = config.get('providers', {})
        env_names = []
        for alias in (default, model):
            provider = providers.get(models.get(alias, {}).get('provider'), {})
            key_name = provider.get('api_key_env')
            if isinstance(key_name, str) and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', key_name):
                normalized = key_name.upper()
                if normalized not in env_names:
                    env_names.append(normalized)
        return default, tuple(env_names)

    @staticmethod
    def bound_model(wire):
        alias = None
        with wire.open('rb') as stream:
            for line in stream:
                row = json.loads(line)
                if (row.get('agentId') == 'main' and 'modelAlias' in row
                        and row.get('type') in {'profile.bind', 'config.update'}):
                    alias = row.get('modelAlias')
        return alias

    @staticmethod
    def _turn_records(messages, stamp_ms, turn_offset=0, initial_message_count=0):
        entries, turn = [], []
        active_message_count = initial_message_count
        for event in messages:
            compact = event["type"] == "context.apply_compaction"
            if turn and (compact or event["message"]["role"] == "user"):
                entries.append(("turn", turn))
                turn = []
            if compact:
                summary = event.get("summary", "")
                entries.append(("compact", {
                    "type": "context.apply_compaction",
                    "agentId": "main",
                    "compactedCount": active_message_count if summary else 0,
                    "summary": summary,
                    "time": stamp_ms,
                }))
                active_message_count = 1 if summary else active_message_count + 1
                continue
            turn.append(event)
            active_message_count += 1
        if turn:
            entries.append(("turn", turn))
        turn_id = turn_offset
        for kind, payload in entries:
            if kind == "compact":
                yield payload
                continue
            turn = payload
            first = turn[0]["message"]
            opener = first if first["role"] == "user" else None
            yield {"type": "turn.prompt", "agentId": "main", "input": opener["content"] if opener else [],
                   "origin": {"kind": "user"} if opener else {"kind": "system_trigger", "name": "imported_orphan"},
                   "time": stamp_ms}
            yield from turn
            if any(event["message"]["role"] == "assistant" for event in turn):
                yield {"type": "turn.ended", "agentId": "main", "turnId": turn_id, "reason": "completed", "time": stamp_ms}
            turn_id += 1

    @staticmethod
    def _context_message_count(records):
        count = 0
        pending_tool_results = set()
        deferred_messages = 0

        def flush_deferred_messages():
            nonlocal count, deferred_messages
            if not pending_tool_results and deferred_messages:
                count += deferred_messages
                deferred_messages = 0

        def close_pending_tool_results():
            nonlocal count
            if not pending_tool_results:
                return
            count += len(pending_tool_results)
            pending_tool_results.clear()
            flush_deferred_messages()

        for record in records:
            if not isinstance(record, dict):
                continue
            if record.get("type") == "context.append_message":
                if pending_tool_results:
                    deferred_messages += 1
                else:
                    count += 1
            elif record.get("type") == "context.append_loop_event":
                event = record.get("event")
                if not isinstance(event, dict):
                    continue
                event_type = event.get("type")
                if event_type == "step.begin":
                    close_pending_tool_results()
                    count += 1
                elif event_type == "step.end":
                    flush_deferred_messages()
                elif event_type == "tool.call":
                    tool_call_id = event.get("toolCallId")
                    if isinstance(tool_call_id, str) and tool_call_id:
                        pending_tool_results.add(tool_call_id)
                elif event_type == "tool.result":
                    tool_call_id = event.get("toolCallId")
                    if isinstance(tool_call_id, str) and tool_call_id in pending_tool_results:
                        pending_tool_results.remove(tool_call_id)
                        count += 1
                        flush_deferred_messages()
            elif record.get("type") == "context.apply_compaction":
                compacted = record.get("compactedCount")
                if compacted is None:
                    compacted = record.get("count", 0)
                if not isinstance(compacted, int) or isinstance(compacted, bool) or compacted < 0:
                    compacted = 0
                count = 1 + max(0, count - compacted)
                pending_tool_results.clear()
                deferred_messages = 0
            elif record.get("type") == "context.clear":
                count = 0
                pending_tool_results.clear()
                deferred_messages = 0
        # Session replay calls finish() after loading the wire and records a
        # synthetic failed tool result for every call that never got a result.
        close_pending_tool_results()
        return count

    @staticmethod
    def _workdir_bucket(project: str) -> str:
        normalized = project.replace("\\", "/").rstrip("/")
        base = normalized.split("/")[-1]
        slug = re.sub(r"[^a-z0-9._-]+", "-", base.lower()).strip("-")[:40].strip("-") or "workspace"
        digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:12]
        return f"wd_{slug}_{digest}"

    @staticmethod
    def _index_has(home: Path, session_id: str) -> bool:
        path = home / "session_index.jsonl"
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                try:
                    if json.loads(line).get("sessionId") == session_id:
                        return True
                except (ValueError, AttributeError):
                    continue
        except OSError:
            return False
        return False

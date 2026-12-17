"""Write MindSkiff history into DeepSeek Harness' native v4 session log."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path


class DshSession:
    VERSION = 4
    IMPORT_REVISION = 3
    LOG_NAME = "session.v4.jsonl.zstd"
    NAMESPACE = uuid.UUID("c539e638-9a04-4c65-9df0-a15f3c462d48")

    @classmethod
    def source(cls, home: Path, session_id: str) -> tuple[Path, Path, str | None]:
        """Locate and validate one DSH v4 session by ID without printing it."""
        if (not isinstance(session_id, str) or session_id in {".", ".."}
                or not re.fullmatch(r"[A-Za-z0-9_.-]+", session_id)):
            raise ValueError("invalid DSH session ID")
        root = Path(home).resolve()
        sessions = root / "sessions"
        if not sessions.is_dir():
            raise FileNotFoundError(f"DSH session not found: {session_id}")
        zstd = cls._zstd()
        matches: list[tuple[Path, Path, str | None]] = []
        for target in sessions.glob(f"*/{session_id}/{cls.LOG_NAME}"):
            resolved = target.resolve()
            if not resolved.is_relative_to(sessions.resolve()) or not resolved.is_file():
                continue
            records = cls._decode(resolved.read_bytes(), zstd)
            header = records[0]
            if header.get("id") != session_id:
                continue
            cwd = header.get("cwd")
            if not isinstance(cwd, str) or not cwd:
                continue
            title = next((str(record.get("data", {}).get("title")) for record in reversed(records)
                          if record.get("type") == "session/title"
                          and isinstance(record.get("data", {}).get("title"), str)), None)
            matches.append((resolved, Path(cwd), title))
        if not matches:
            raise FileNotFoundError(f"DSH v4 session not found or invalid: {session_id}")
        if len(matches) > 1:
            raise ValueError(f"duplicate DSH session ID: {session_id}")
        return matches[0]

    @classmethod
    def import_rows(cls, home: Path, project: Path, rows: list, identity: str, title: str):
        """Import ordered public rows; return (session_id, native_log_path).

        `home` is the DSH_HOME root. The implementation only writes beneath it.
        Repeated calls are idempotent for the same source identity and rows; a
        pre-existing valid prefix is retained, including later native events.
        """
        home, project = Path(home).resolve(), Path(project).resolve()
        # Older imports may lack the system head or Desktop's turn/end reason.
        # Reimport into a fresh ID, leaving existing sessions and receipts intact.
        fingerprint = json.dumps(
            {"identity": str(identity), "project": str(project), "importRevision": cls.IMPORT_REVISION},
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        )
        session_id = str(uuid.uuid5(cls.NAMESPACE, fingerprint))
        project_key = "--" + str(project).replace(":", "").replace("\\", "-").replace("/", "-") + "--"
        directory = home / "sessions" / project_key / session_id
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / cls.LOG_NAME

        header = {"type": "session", "version": cls.VERSION, "id": session_id,
                  "cwd": str(project), "createdAt": int(time.time() * 1000),
                  "isSeeded": False, "delegationDepth": 0}
        desired = [header, *cls._events(session_id, rows, title=title, seed_system_head=True)]
        zstd = cls._zstd()
        if not target.exists():
            temp = target.with_name(target.name + "." + uuid.uuid4().hex + ".tmp")
            try:
                with temp.open("xb") as output:
                    output.write(cls._encode(desired, zstd))
                if os.name == 'nt':
                    temp.rename(target)
                else:
                    os.link(temp, target)
            except FileExistsError:
                pass
            finally:
                temp.unlink(missing_ok=True)
        actual = cls._decode(target.read_bytes(), zstd)[:len(desired)]
        if not cls._match(actual, desired):
            raise ValueError("existing DSH session does not match imported prefix")
        return session_id, target

    @classmethod
    def return_rows(cls, path: Path, original: bytes, session: str, rows: list, backup: Path) -> Path:
        if path.name != cls.LOG_NAME or path.parent.name != session or path.is_symlink():
            raise ValueError("请指定原 DSH 会话目录下的 session.v4.jsonl.zstd")
        path = path.resolve(strict=True)
        zstd = cls._zstd()
        prior = cls._decode(original, zstd)
        if prior[0].get("id") != session:
            raise ValueError("DSH 原会话 ID 与历史快照不符")
        first_surface = next((entry for entry in prior[1:] if "surfaceOp" in entry), None)
        if (first_surface and first_surface["type"] != "system/message"
                and any(entry["type"] == "system/message" for entry in prior[1:])):
            raise ValueError("DSH 原会话缺少开头的系统消息。请先把原日志迁入新的 DSH 会话再继续")
        started, ended, latest_turn, seq = 0, 0, 0, -1
        for entry in prior[1:]:
            number = entry.get("seq")
            if not isinstance(number, int) or number <= seq:
                raise ValueError("DSH 原会话事件编号没有严格递增")
            seq = number
            turn = (entry.get("data") or {}).get("turn")
            if isinstance(turn, int):
                latest_turn = max(latest_turn, turn)
                if entry["type"] == "turn/start":
                    started = turn
                if entry["type"] == "turn/end":
                    ended = turn
        if started > ended:
            raise ValueError("DSH 原会话有未结束的轮次，请先在 DSH 中结束该轮次")
        before = path.read_bytes()
        if not before.startswith(original):
            raise ValueError("DSH 原会话与迁出时的历史快照不匹配")
        existing_records = cls._decode(before, zstd)
        newer = existing_records[len(prior):]
        if len(existing_records) < len(prior):
            raise ValueError("DSH 原会话与迁出时的历史快照不匹配")
        if before != original:
            # Preserve the old exact-retry rule, including native events after
            # the returned prefix. A cumulative extension requires the entire
            # appended suffix to be a known MindCore prefix.
            added = cls._events(session, rows, seq=seq + 1, turn=latest_turn)
            if cls._match(newer[:len(added)], added):
                return path
            prefix_count = sum(entry.get("type") in {"user/message", "assistant/message"} for entry in newer)
            if (not prefix_count or prefix_count >= len(rows)
                    or not newer or newer[-1].get("type") != "turn/end"
                    or not cls._match(newer, added[:len(newer)])):
                raise ValueError("DSH 原会话在迁出后已有其他新增内容")
            last = existing_records[-1]
            current_turn = max((int((r.get("data") or {}).get("turn", 0)) for r in existing_records
                                if isinstance((r.get("data") or {}).get("turn", 0), int)), default=latest_turn)
            added = cls._events(session, rows[prefix_count:], seq=last["seq"] + 1, turn=current_turn)
        else:
            added = cls._events(session, rows, seq=seq + 1, turn=latest_turn)
        suffix = cls._encode(added, zstd)
        combined = before + suffix
        if not cls._match(cls._decode(combined, zstd)[len(existing_records):], added):
            raise ValueError("DSH 回迁新增事件核对失败")
        with (backup / cls.LOG_NAME).open("xb") as previous:
            previous.write(before)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
            stage = Path(file.name)
        try:
            stage.write_bytes(combined)
            shutil.copymode(path, stage)
            if path.read_bytes() != before:
                raise ValueError("DSH 原会话正在写入，请结束会话后重试")
            stage.replace(path)
        finally:
            stage.unlink(missing_ok=True)
        if not path.read_bytes().startswith(combined):
            raise ValueError("DSH 回迁后的日志核对失败，原日志已备份")
        return path

    @classmethod
    def _events(cls, session, rows, seq=0, turn=0, title=None, seed_system_head=False):
        if not isinstance(rows, list) or not rows:
            raise ValueError("DSH import needs at least one history row")
        desired = []
        step = 0
        open_turn = False
        open_step = False
        titled = False

        def event(kind, data):
            nonlocal seq
            entry = {"seq": seq, "time": int(time.time() * 1000), "type": kind, "data": data}
            if kind in {"system/message", "user/message", "assistant/message"}:
                entry["surfaceOp"] = "append"
            desired.append(entry)
            seq += 1

        for index, row in enumerate(rows):
            if not isinstance(row, dict) or row.get("kind") not in {"message", "compact"}:
                raise ValueError("invalid MindCore session row")
            text = row.get("text")
            if not isinstance(text, str):
                raise ValueError("session row text must be a string")
            compact = row["kind"] == "compact"
            if (compact and row.get("role") is not None) or (
                    not compact and row.get("role") not in {"user", "assistant"}):
                raise ValueError("invalid DSH session row role")
            role = "user" if compact else row["role"]
            if role == "user" and open_turn:
                if open_step:
                    event("step/end", {"turn": turn, "step": step})
                    open_step = False
                event("turn/end", {"turn": turn, "reason": {"kind": "completed"}})
                open_turn = False
            if not open_turn:
                turn += 1
                step = 0
                event("turn/start", {"turn": turn})
                open_turn = True
            if not open_step:
                step += 1
                event("step/start", {"turn": turn, "step": step})
                open_step = True
            if seed_system_head and index == 0:
                # DSH fills the protected head with its own system prompt on the first native turn.
                system_id = str(uuid.uuid5(cls.NAMESPACE, f'{session}:system'))
                event("system/message", {"turn": turn, "step": step, "message": {
                    "id": system_id, "role": "system", "source": {"kind": "system-prompt"}, "content": [],
                }})
            message_id = str(uuid.uuid5(cls.NAMESPACE, f'{session}:{row.get("id", "")}:{seq}'))
            message_text = '[上下文压缩]\n' + text if compact else text
            message = {"content": [{"type": "text", "text": message_text}], "id": message_id, "role": role,
                       "source": ({"kind": "user"} if role == "user" else
                                  {"kind": "model", "provider": "deepseek-official", "model": "deepseek-chat"})}
            if compact:
                message['mindcoreCompact'] = row['text']
            if role == "user":
                event("user/message", message)
                if not titled and title:
                    event("session/title", {"title": str(title), "messageSeqs": [seq - 1],
                                            "source": {"kind": "fallback"}})
                    titled = True
            else:
                event("assistant/message", {"message": message, "step": step, "turn": turn, "stream": [],
                                            "usage": {"inputTokens": 0, "outputTokens": 0, "totalTokens": 0,
                                                      "cacheReadTokens": 0, "reasoningTokens": 0}})
                event("step/end", {"turn": turn, "step": step})
                open_step = False
        if open_turn and open_step:
            event("step/end", {"turn": turn, "step": step})
        if open_turn:
            event("turn/end", {"turn": turn, "reason": {"kind": "completed"}})
        return desired

    @staticmethod
    def _zstd():
        zstd = shutil.which("zstd") or shutil.which("zstd.exe")
        if not zstd:
            raise FileNotFoundError("DSH 会话需要 PATH 上的 zstd")
        return zstd

    @staticmethod
    def _encode(records, zstd):
        frames = []
        for record in records:
            payload = (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
            result = subprocess.run([zstd, "-q", "-c"], input=payload, capture_output=True, timeout=60,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if result.returncode:
                raise ValueError("zstd failed to encode DSH session frame")
            frames.append(result.stdout)
        return b"".join(frames)

    @classmethod
    def _decode(cls, raw, zstd):
        result = subprocess.run([zstd, "-d", "-c"], input=raw, capture_output=True, timeout=60,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode:
            raise ValueError("existing DSH session has invalid Zstandard frames")
        lines = [line for line in result.stdout.splitlines() if line.strip()]
        records = []
        for line in lines:
            try:
                records.append(json.loads(line.decode("utf-8")))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError("existing DSH session contains invalid JSON") from exc
        if (not records or any(not isinstance(entry, dict) for entry in records)
                or records[0].get("type") != "session" or records[0].get("version") != cls.VERSION):
            raise ValueError("existing DSH session has no v4 header")
        return records

    @classmethod
    def _match(cls, actual, expected):
        return [cls._stable(entry) for entry in actual] == [cls._stable(entry) for entry in expected]

    @staticmethod
    def _stable(record):
        result = dict(record)
        result.pop("time", None)
        result.pop("createdAt", None)
        if result.get("type") == "turn/end" and "reason" not in result["data"]:
            # A return written by revision 2 must still be recognized on retry.
            result["data"] = {**result["data"], "reason": {"kind": "completed"}}
        if result.get('type') == 'session/title':
            result['data'] = {key: value for key, value in result['data'].items() if key != 'title'}
        return result

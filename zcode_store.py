"""Offline projection and guarded append for ZCode 0.16.9 and 0.18.4."""

from contextlib import contextmanager, closing
import json
from pathlib import Path
import re
import sqlite3
import time
from uuid import NAMESPACE_URL, uuid5

from zcode_runtime import ensure_database


def _id(kind, seed):
    return kind + "_" + str(uuid5(NAMESPACE_URL, "mindcore:zcode:" + kind + ":" + seed))


def _wire(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


class ZCodeStore:
    SUMMARY = "[MindCore 上下文摘要]"
    _DB = Path("cli/db/db.sqlite")
    _REQUIRED = {
        "session": "id project_id slug directory path title version time_created time_updated title_source time_archived time_compacting",
        "message": "id session_id time_created time_updated data sequence",
        "part": "id message_id session_id time_created time_updated data sequence",
        "session_entry": "id session_id type time_created time_updated data",
    }

    @classmethod
    def _schema(cls, db):
        for table, names in cls._REQUIRED.items():
            cls._require_columns(cls._columns(db, table), names.split(), table)

    @classmethod
    def writable_home(cls, home):
        if not home:
            raise ValueError("写入 ZCode 需显式指定已关闭的独立配置目录")
        home = Path(home).expanduser().resolve()
        path = home / cls._DB
        default = (Path.home() / ".zcode" / cls._DB).resolve()
        if path.resolve() == default or path.resolve() != path or (path.exists() and path.stat().st_nlink != 1):
            raise ValueError("ZCode 日常会话库和链接库仅供读取")
        if any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
            raise ValueError("请先关闭 ZCode，等待会话库完成写入，保留所有 WAL 和日志文件")
        return home

    @classmethod
    def supports_return(cls, home):
        if not home:
            return False
        try:
            path = cls.writable_home(home) / cls._DB
            # A normal read-only open of a closed WAL database creates sidecars.
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
                cls._schema(db)
            return True
        except (OSError, ValueError, sqlite3.Error):
            return False

    @staticmethod
    def selection(model):
        if not model:
            return None
        if not isinstance(model, str) or not re.fullmatch(r"[\w.-]+/[\w.-][\w./:-]*", model):
            raise ValueError("ZCode 的 --model 应为已配置的 provider/model")
        if model.startswith("opencode-go/"):
            raise ValueError("ZCode 续聊需要独立配置中已登记的模型，Go 压缩请使用 --compact-provider opencode-go")
        provider, name = model.split("/", 1)
        return {"providerId": provider, "modelId": name, "options": {"reasoningLevel": "high"}}

    @classmethod
    def bound_model(cls, snapshot):
        for item in reversed(snapshot["session_entries"]):
            if item["type"] == "runtime/model_selection":
                return cls._decode_record(item).get("modelSelection")
        return None

    @classmethod
    def prepare(cls, home, model):
        cls.selection(model)
        path = ensure_database(cls.writable_home(home))
        if not cls.supports_return(home):
            raise ValueError("ZCode 会话库不支持离线写入，请核对版本并关闭窗口")
        return path

    @classmethod
    @contextmanager
    def _write(cls, path):
        if path != cls.writable_home(path.parents[2]) / cls._DB:
            raise ValueError("ZCode 回迁路径必须指向 cli/db/db.sqlite")
        try:
            with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=1)) as db, db:
                db.execute("PRAGMA foreign_keys = ON")
                db.execute("BEGIN IMMEDIATE")
                cls._schema(db)
                yield db
        except sqlite3.Error as exc:
            raise ValueError("无法写入 ZCode 会话库，请确认客户端已关闭且数据库版本匹配") from exc

    @classmethod
    def _append(cls, db, sid, project, rows, seed, start, parent=None, *, offset=0):
        if not rows:
            raise ValueError("ZCode 需要非空的会话记录")
        stamp = int(time.time() * 1000)
        for i, row in enumerate(rows):
            kind, role, text = row["kind"], row["role"], row["text"]
            compact = kind == "compact" and role is None
            if not isinstance(text, str) or not compact and (
                    kind != "message" or role not in ("user", "assistant") or not text.strip()):
                raise ValueError("ZCode 仅支持用户、助手正文和压缩段")
            if compact:
                text, role = cls.SUMMARY + ("\n" + text if text else ""), "assistant"
            at = stamp + i
            mid = _id("msg", seed + ":" + str(offset + i))
            data = dict(role=role, time=dict(created=at), agent="zcode-agent")
            if role == "user":
                parent = mid
            else:
                data["time"]["completed"] = at
                if parent:
                    data["parentID"] = parent
                if compact:
                    data["mindcoreCompact"] = True
                data.update(path=dict(cwd=str(project), root=str(project)), mode="build", cost=0,
                            tokens=dict(input=0, output=0, reasoning=0, cache=dict(read=0, write=0)),
                            finish="stop")
            db.execute("INSERT INTO message(id,session_id,time_created,time_updated,data,sequence) VALUES(?,?,?,?,?,?)",
                       (mid, sid, at, at, _wire(data), start + i))
            db.execute("INSERT INTO part(id,message_id,session_id,time_created,time_updated,data,sequence) "
                       "VALUES(?,?,?,?,?,?,0)", (_id("part", mid), mid, sid, at, at, _wire(dict(type="text", text=text))))
        db.execute("UPDATE session SET time_updated=? WHERE id=?", (stamp + len(rows) - 1, sid))

    @classmethod
    def _matches(cls, snapshot, rows, seed, offset):
        messages = snapshot["messages"][offset:offset + len(rows)]
        if len(messages) != len(rows):
            return False
        parts = {}
        for part in snapshot["parts"]:
            parts.setdefault(part["message_id"], []).append(part)
        for i, (message, row) in enumerate(zip(messages, rows)):
            mid = _id("msg", seed + ":" + str(i))
            if message["id"] != mid or len(parts.get(mid, [])) != 1:
                return False
            data = cls._decode_record(message)
            part = cls._decode_record(parts[mid][0])
            compact = row["kind"] == "compact"
            text = row["text"]
            if compact:
                text = cls.SUMMARY + ("\n" + text if text else "")
            if (bool(data.get("mindcoreCompact")) != compact or data.get("role") != (row["role"] or "assistant")
                    or part.get("type") != "text" or part.get("text") != text):
                return False
        return True

    @classmethod
    def import_rows(cls, home, project, rows, identity, title, model=None):
        selection = cls.selection(model)
        project = str(Path(project).resolve())
        sid = _id("sess", _wire([identity, project, selection]))
        path = cls.prepare(home, model)
        with cls._write(path) as db:
            if db.execute("SELECT 1 FROM session WHERE id=?", (sid,)).fetchone():
                raw, cwd, _ = cls._snapshot(db, sid)
                current = json.loads(raw)
                owner = current["session"].get("owner_project_path")
                if owner and Path(owner) != Path(project):
                    raise ValueError("ZCode 已导入会话的所属项目已改变")
                if selection and cls.bound_model(current) != selection:
                    raise ValueError("ZCode 已导入会话的绑定模型或推理级别发生变化，未覆盖原选择")
                if cwd != Path(project) or not cls._matches(current, rows, sid, 0):
                    raise ValueError("ZCode 同 ID 会话已有不同内容")
                return sid, path
            stamp = int(time.time() * 1000)
            pid = "proj_" + (re.sub("[^a-z0-9._-]+", "-", project.lower()).strip("-")[:80] or "session")
            # The projected message format is still 0.16.9. Newer stores
            # additionally distinguish the owning project from the working dir.
            fields = dict(id=sid, project_id=pid, slug=sid, directory=project, path=project,
                          title=title, version="0.16.9", time_created=stamp, time_updated=stamp,
                          title_source="custom")
            if "owner_project_path" in cls._columns(db, "session"):
                fields["owner_project_path"] = project
            db.execute(f"INSERT INTO session({','.join(fields)}) VALUES({','.join('?' for _ in fields)})",
                       tuple(fields.values()))
            if selection:
                db.execute("INSERT INTO session_entry(id,session_id,type,time_created,time_updated,data) "
                           "VALUES(?,?,'runtime/model_selection',?,?,?)",
                           (sid + ":runtime-model-selection", sid, stamp, stamp, _wire({"modelSelection": selection})))
            cls._append(db, sid, project, rows, sid, 0)
        return sid, path

    @classmethod
    def return_rows(cls, path, original, session, rows, run):
        path = Path(path).absolute()
        cls.parse(original, session)
        before = json.loads(original)
        with cls._write(path) as db:
            raw, project, _ = cls._snapshot(db, session)
            current = json.loads(raw)
            messages = before["messages"]
            n = len(messages)
            ids = {msg["id"] for msg in messages}
            if (current["messages"][:n] != messages or
                    [p for p in current["parts"] if p["message_id"] in ids] != before["parts"] or
                    any(current["session"].get(k) != v for k, v in before["session"].items() if k != "time_updated")):
                raise ValueError("原 ZCode 会话的历史已改变")
            seed = session + ":return:" + str(n)
            if cls._matches(current, rows, seed, n):
                return path
            previous = len(current["messages"]) - n
            before.setdefault("session_entries", [])
            if (previous >= len(rows) or current["session_entries"] != before["session_entries"]
                    or (not previous and current != before)
                    or not cls._matches(current, rows[:previous], seed, n)):
                raise ValueError("原 ZCode 会话有其他变更，无法追加")
            if db.execute("SELECT time_compacting FROM session WHERE id=?", (session,)).fetchone()[0] is not None:
                raise ValueError("ZCode 会话正在压缩")
            backup = Path(run) / "original-zcode.json"
            if not backup.exists():
                with backup.open("xb") as out:
                    out.write(raw)
            elif backup.read_bytes() != raw:
                raise ValueError("ZCode 回迁目录中已有不同快照")
            messages = current["messages"]
            parent = None
            for message in reversed(messages):
                data = cls._decode_record(message)
                if data.get("role") == "user" and not cls._hidden(data):
                    parent = message["id"]
                    break
            start = max((m["sequence"] for m in messages if isinstance(m["sequence"], int)), default=-1) + 1
            cls._append(db, session, project, rows[previous:], seed, start, parent, offset=previous)
            updated = json.loads(cls._snapshot(db, session)[0])
            if not cls._matches(updated, rows, seed, n):
                raise ValueError("ZCode 回迁后的历史核对失败")
        return path

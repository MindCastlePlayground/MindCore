"""Read an individual Grok App journal by its sidebar ID, independently of the CLI."""
import base64
import binascii
import json
import os
from pathlib import Path
from uuid import UUID


class GrokAppHistory:
    FORMAT = "grok-app-journal-v1"

    @staticmethod
    def default_home():
        if os.environ.get("GROK_APP_HOME"):
            return Path(os.environ["GROK_APP_HOME"])
        return Path(os.environ["APPDATA"]) / "grokapp" / "grok-app" / "data"

    @staticmethod
    def _id(value):
        if not isinstance(value, str) or str(UUID(value)) != value:
            raise ValueError("请指定 Grok App 侧栏会话的完整 UUID")
        return value

    @staticmethod
    def _read(home, *parts):
        path = Path(home).resolve(strict=True).joinpath(*parts)
        if path.resolve(strict=True) != path or not path.is_file():
            raise ValueError("Grok App 索引或会话文件指向外部目录")
        before = path.stat()
        data = path.read_bytes()
        after = path.stat()
        if (before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns):
            raise ValueError("Grok App 会话正在写入，请稍后重试")
        return data

    @staticmethod
    def _list(data):
        rows = json.loads(data)
        if not isinstance(rows, list) or not all(isinstance(item, dict) for item in rows):
            raise ValueError("Grok App 索引或消息列表格式不匹配")
        return rows

    @classmethod
    def _find(cls, home, name, key):
        items = [row for row in cls._list(cls._read(home, name)) if row.get("id") == key]
        if len(items) != 1:
            raise ValueError(f"Grok App 在 {name} 中找不到唯一匹配的 ID")
        return items[0]

    @classmethod
    def entry(cls, home, app_id):
        return cls._find(home, "sessions_index.json", cls._id(app_id))

    @classmethod
    def _project(cls, home, entry):
        if not entry.get("projectId"):
            return None
        item = cls._find(home, "projects.json", entry["projectId"])
        if item.get("ssh") or item.get("sshHost") or item.get("remote"):
            return None
        path = entry.get("worktreePath") or item.get("path")
        return Path(path) if isinstance(path, str) and Path(path).is_absolute() else None

    @classmethod
    def project(cls, home, app_id):
        return cls._project(home, cls.entry(home, app_id))

    @classmethod
    def _raw(cls, home, app_id):
        return cls._read(home, "sessions", cls._id(app_id), "messages.json")

    @classmethod
    def messages(cls, home, app_id):
        return cls._list(cls._raw(home, app_id))

    @classmethod
    def source(cls, home, session):
        entry = cls.entry(home, session)
        project = cls._project(home, entry)
        data = cls._raw(home, session)
        if entry != cls.entry(home, session):
            raise ValueError("Grok App 会话索引已变化，请等待写入结束后重试")
        snap = {"format": cls.FORMAT, "sessionId": session, "agentSessionId": entry.get("agentSessionId"),
                "projectId": entry.get("projectId"), "messages": base64.b64encode(data).decode("ascii")}
        return json.dumps(snap, sort_keys=True).encode(), project, entry.get("title")

    @classmethod
    def parse(cls, raw, native_hint=None):
        snap = json.loads(raw)
        if not isinstance(snap, dict) or snap.get("format") != cls.FORMAT:
            raise ValueError("需要 MindCore 导出的单条 Grok App 会话快照")
        session = cls._id(snap.get("sessionId"))
        if native_hint is not None and native_hint != session:
            raise ValueError("Grok App 会话 ID 不匹配")
        try:
            data = base64.b64decode(snap.get("messages"), validate=True)
        except (TypeError, binascii.Error) as exc:
            raise ValueError("Grok App 消息快照无效") from exc
        rows, opaque, invalid = [], 0, []
        for index, msg in enumerate(cls._list(data), 1):
            marker, role = msg.get("marker"), msg.get("role")
            compact = marker == "context_compact"
            if msg.get("isError") or not compact and (marker or role not in ("user", "assistant")):
                opaque += 1
                continue
            text = msg.get("content")
            if not isinstance(text, str):
                invalid.append(index)
                continue
            if compact or text.strip():
                rows.append({"id": msg.get("id") or f"app-{index}", "kind": "compact" if compact else "message",
                             "role": None if compact else role, "text": text})
            if msg.get("thought") or msg.get("attachments") or not text.strip():
                opaque += 1
        if not rows:
            raise ValueError("Grok App 记录中没有可迁移消息")
        return session, rows, opaque, invalid

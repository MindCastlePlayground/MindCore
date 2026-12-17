"""Grok App sidebar journals and their independent Grok Build session pairs."""
import base64
import binascii
import json
import os
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid5, NAMESPACE_URL

from grok_session import GrokSession


def _encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()


def _stamp():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _same_history(native, journal, messages):
    if len(native) != len(journal):
        return False
    # Grok Build 1.0.92 removes one blank line after the dispatch header.
    # Compare only this known variant. Keep both native byte streams intact.
    from agent_runner import Runner
    delegated = {(m.get("id") or f"app-{i}", m.get("content")) for i, m in enumerate(messages, 1)
                 if m.get("marker") == "auto_wake" and m.get("role") == "user"
                 and isinstance(m.get("content"), str)}
    for cli, app in zip(native, journal):
        if (cli["kind"], cli.get("role")) != (app["kind"], app.get("role")):
            return False
        text = app["text"]
        if cli["text"] == text:
            continue
        if (app.get("role") != "user" or (app["id"], text) not in delegated
                or not text.startswith(Runner.EXECUTOR)
                or cli["text"] != Runner.EXECUTOR[:-1] + text[len(Runner.EXECUTOR):]):
            return False
    return True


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
        if any(item.get(k) for k in ("ssh", "sshHost", "sshAlias", "remote")):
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
    def source(cls, home, session, *, paired=True, active=False):
        entry = cls.entry(home, session)
        project = cls._project(home, entry)
        data = cls._raw(home, session)
        if entry != cls.entry(home, session):
            raise ValueError("Grok App 会话索引已变化，请等待写入结束后重试")
        snap = {"format": cls.FORMAT, "sessionId": session, "agentSessionId": entry.get("agentSessionId"),
                "projectId": entry.get("projectId"), "messages": base64.b64encode(data).decode("ascii"),
                "projectionVersion": 2}
        if (paired and project and entry.get("agentSessionId") and not cls.is_default(home)
                and cls.independent(home)):
            # The host must be running for an API continuation. This path is
            # read-only and still checks both histories and the index below.
            root = cls._safe(Path(home).absolute()) if active else cls.writable_home(home)
            cli_id = cls._id(entry["agentSessionId"])
            path = cls._cli_path(root, project, cli_id)
            if path.is_file() and all(path.with_name(name).is_file() for name in ("summary.json", "chat_history.jsonl")):
                cls._check_link(root, session, cli_id)
                archive = GrokSession.snapshot(path, cls._read(path.parent, path.name))
                events = path.with_name("events.jsonl")
                if path != events and events.is_file():
                    snap["cliEvents"] = base64.b64encode(cls._read(events.parent, events.name)).decode("ascii")
                _, native, _, bad = GrokSession.parse(archive, cli_id)
                _, journal, _, invalid = cls.parse(_encode(snap))
                if bad or invalid or not _same_history(native, journal, cls._list(data)):
                    raise ValueError("Grok App 侧栏和关联 CLI 历史不一致，无法安全回迁")
                if data != cls._raw(root, session) or entry != cls.entry(root, session):
                    raise ValueError("Grok App 会话在导出期间发生变化")
                snap.update(cliSnapshot=base64.b64encode(archive).decode("ascii"), cwd=str(project.resolve()))
        return json.dumps(snap, sort_keys=True).encode(), project, entry.get("title")

    @classmethod
    def parse(cls, raw, native_hint=None):
        snap = json.loads(raw)
        if not isinstance(snap, dict) or snap.get("format") != cls.FORMAT:
            raise ValueError("需要 MindSkiff 导出的单条 Grok App 会话快照")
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
            delegated = snap.get("projectionVersion") == 2 and marker == "auto_wake" and role == "user"
            if msg.get("isError") or not compact and not delegated and (marker or role not in ("user", "assistant")):
                opaque += 1
                continue
            text = msg.get("content")
            if not isinstance(text, str):
                invalid.append(index)
                continue
            if compact or text.strip():
                rows.append({"id": msg.get("id") or f"app-{index}", "kind": "compact" if compact else "message",
                             "role": None if compact else role, "text": text})
            # Legacy journal-only receipts counted empty compact markers as opaque.
            if msg.get("thought") or msg.get("attachments") or (
                    not text.strip() and not (compact and snap.get("cliSnapshot"))):
                opaque += 1
        if not rows:
            raise ValueError("Grok App 记录中没有可迁移消息")
        return session, rows, opaque, invalid

    @classmethod
    def independent(cls, home):
        if not home or not (Path(home) / "settings.json").is_file():
            return False
        settings = json.loads(cls._read(home, "settings.json"))
        return (isinstance(settings, dict) and settings.get("sessionDataMode") == "independent"
                and settings.get("cliBackend", "native") == "native"
                and all(isinstance(settings.get(k), str) for k in ("theme", "mode", "permissionPolicy"))
                and all(isinstance(settings.get(k), bool) for k in ("onboardingDone", "setupSkipped")))

    @staticmethod
    def _safe(path):
        if path.resolve() != path or path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            raise ValueError("Grok App 独立配置中存在重定向路径")
        return path

    @staticmethod
    def is_default(home):
        root = Path(home).expanduser().resolve()
        defaults = [Path.home() / ".grok", Path.home() / ".grok-app"]
        if os.environ.get("APPDATA"):
            defaults.append(Path(os.environ["APPDATA"]) / "grokapp" / "grok-app" / "data")
        return any(root.is_relative_to(p.resolve()) for p in defaults)

    @classmethod
    def writable_home(cls, home):
        if not home:
            raise ValueError("写入 Grok App 需要用 --target-home 指定已关闭的独立配置目录")
        root = cls._safe(Path(home).expanduser().absolute())
        if cls.is_default(root):
            raise ValueError("请为 Grok App 指定独立目录，不能写入日常配置")
        cls._safe(root / "agent-home")
        if (root / "session-api.json").exists():
            raise ValueError("请先关闭使用此独立配置的 Grok App，确认本地会话 API 已退出")
        if root.exists() and any(root.iterdir()) and not cls.independent(root):
            raise ValueError("Grok App 需要空目录或已设置 independent 的原生独立配置")
        return root

    @classmethod
    @contextmanager
    def _locked(cls, root, journal):
        # Same sidecar names and file ranges as Grok App v0.2.50 store_lock.rs.
        with ExitStack() as stack:
            for path in (root / "settings.json", root / "projects.json", root / "sessions_index.json",
                         root / "deleted_cli_sessions.json", journal):
                lock = cls._safe(path.with_name(path.name + ".lock"))
                lock.parent.mkdir(parents=True, exist_ok=True)
                f = stack.enter_context(lock.open("a+b"))
                f.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            cls.writable_home(root)
            yield

    @classmethod
    def _cli_path(cls, root, project, cli_id):
        directory = cls._safe(root / "agent-home" / "sessions" /
                              GrokSession._cwd_group(str(project.resolve())) / cls._id(cli_id))
        for name in ("summary.json", "chat_history.jsonl", "updates.jsonl", "events.jsonl"):
            cls._safe(directory / name)
        checkpoints = cls._safe(directory / "compaction_checkpoints")
        if checkpoints.exists():
            for path in checkpoints.iterdir():
                cls._safe(path)
        summary = directory / "summary.json"
        if summary.exists():
            info = json.loads(summary.read_bytes()).get("info") or {}
            if (info.get("id") != cli_id or not info.get("cwd")
                    or Path(info["cwd"]).resolve() != project.resolve()):
                raise ValueError("关联的 Grok CLI 会话 ID 或项目路径已变更")
        return directory / ("updates.jsonl" if (directory / "updates.jsonl").exists() else "events.jsonl")

    @classmethod
    def _index(cls, root, name):
        return cls._list(cls._read(root, name)) if cls._safe(root / name).exists() else []

    @classmethod
    def _check_link(cls, root, session, cli_id):
        tombstones = cls._safe(root / "deleted_cli_sessions.json")
        if tombstones.exists() and cli_id in json.loads(tombstones.read_bytes())["ids"]:
            raise ValueError("已在 Grok App 删除这个关联会话，请改用新的迁移标识")
        index = cls._index(root, "sessions_index.json")
        links = [r for r in index if r.get("id") == session or r.get("agentSessionId") == cli_id]
        if links and (len(links) != 1 or links[0].get("id") != session
                      or links[0].get("agentSessionId") != cli_id):
            raise ValueError("Grok App 侧栏 ID 与 CLI ID 未唯一配对")
        return index, links

    @staticmethod
    def _messages(session, offset, rows, stamp):
        messages = []
        for i, row in enumerate(rows, start=offset):
            compact = row["kind"] == "compact"
            msg = {"id": str(uuid5(UUID(session), str(i))), "role": "tool" if compact else row["role"],
                   "content": row["text"], "createdAt": stamp, "thought": None, "isError": False}
            if compact:
                msg["marker"] = "context_compact"
            messages.append(msg)
        return messages

    @classmethod
    def target_project(cls, root, project):
        projects = cls._index(root, "projects.json")
        existing = [p for p in projects if p.get("path") and Path(p["path"]).is_absolute()
                    and Path(p["path"]).resolve() == project]
        if len(existing) > 1 or existing and any(existing[0].get(k) for k in
                                                ("ssh", "sshHost", "sshAlias", "remote", "system")):
            raise ValueError("Grok App 本地项目登记有歧义或指向远端")
        pid = existing[0].get("id") if existing else str(uuid5(NAMESPACE_URL, project.as_uri()))
        if not pid or len([p for p in projects if p.get("id") == pid]) != len(existing):
            raise ValueError("Grok App 项目 ID 缺失或冲突")
        return projects, pid, bool(existing)

    @classmethod
    def import_rows(cls, home, project, rows, identity, title):
        root, project = cls.writable_home(home), Path(project).resolve(strict=True)
        if not project.is_dir() or not rows:
            raise ValueError("Grok App 需要可用的本地项目和非空历史")
        session = str(uuid5(NAMESPACE_URL, "mindcore:grok-app:" + str(identity)))
        cli_identity = "grok-app:" + session
        cli_id = GrokSession.import_id(cli_identity)
        journal = cls._safe(root / "sessions" / session / "messages.json")
        if not (root / "settings.json").exists():
            root.mkdir(parents=True, exist_ok=True)
            GrokSession._write_exclusive(root / "settings.json", _encode({
                "sessionDataMode": "independent", "theme": "system", "permissionPolicy": "ask",
                "mode": "agent", "onboardingDone": False, "setupSkipped": False}))
        with cls._locked(root, journal):
            stamp = _stamp()
            projects, pid, existing = cls.target_project(root, project)
            index, links = cls._check_link(root, session, cli_id)
            cli = cls._cli_path(root, project, cli_id)
            if links:
                if links[0].get("projectId") != pid or cls.project(root, session) != project:
                    raise ValueError("Grok App 会话已绑定其他项目")
                if not journal.is_file():
                    raise ValueError("Grok App 已登记的会话缺少消息文件")
                if cli.name != "updates.jsonl":
                    raise ValueError("Grok App 已登记的会话缺少原关联 CLI 历史")
            if journal.exists():
                prior = cls.messages(root, session)
                if not prior or prior != cls._messages(session, 0, rows, prior[0].get("createdAt")):
                    raise ValueError("Grok App 侧栏记录已有变动，未覆盖")
            GrokSession.import_rows(root / "agent-home", project, rows, cli_identity, title)
            if links:
                return session, journal
            if not existing:
                projects.append({"id": pid, "path": str(project), "name": project.name or str(project),
                                 "trusted": False, "lastOpenedAt": stamp, "pathOk": True})
                GrokSession._atomic_write(root / "projects.json", _encode(projects))
            if not journal.exists():
                GrokSession._atomic_write(journal, _encode(cls._messages(session, 0, rows, stamp)))
            index.append({"id": session, "agentSessionId": cli_id, "projectId": pid,
                          "title": title or "MindSkiff", "createdAt": stamp, "updatedAt": stamp,
                          "modelId": None, "source": "mindcore"})
            GrokSession._atomic_write(root / "sessions_index.json", _encode(index))
        return session, journal

    @classmethod
    def return_rows(cls, path, original, session, rows, backup):
        journal = cls._safe(Path(path).absolute())
        root = cls.writable_home(journal.parents[2])
        snap = json.loads(original)
        if (journal != root / "sessions" / cls._id(session) / "messages.json"
                or not snap.get("cliSnapshot") or not rows or not cls.independent(root)):
            raise ValueError("回迁需要来自独立 Grok App 目录的配对快照、原消息路径和增量")
        cls.parse(original, session)
        cli_id = cls._id(snap["agentSessionId"])
        before = base64.b64decode(snap["messages"], validate=True)
        archive = base64.b64decode(snap["cliSnapshot"], validate=True)
        prefix = cls._list(before)
        with cls._locked(root, journal):
            index, links = cls._check_link(root, session, cli_id)
            project = cls.project(root, session)
            if (not links or links[0].get("projectId") != snap["projectId"] or not project
                    or project.resolve() != Path(snap["cwd"])):
                raise ValueError("Grok App 配对项目或会话在迁出后已变更")
            cli = cls._cli_path(root, project, cli_id)
            events = cli.with_name("events.jsonl")
            if cli != events:
                current_events = cls._read(events.parent, events.name) if events.is_file() else None
                saved_events = base64.b64decode(snap["cliEvents"], validate=True) if "cliEvents" in snap else None
                if current_events != saved_events:
                    raise ValueError("Grok App 关联 CLI 事件记录已变更，未追加")
            current = cls._raw(root, session)
            after = cls._list(current)
            if after[:len(prefix)] != prefix:
                raise ValueError("Grok App 原会话出现其他改动，未追加")
            returned = after[len(prefix):]
            # The native client strips extension fields on its next turn.
            # Match deterministic IDs and the full native message instead.
            if len(returned) > len(rows):
                raise ValueError("Grok App 原会话出现其他改动，未追加")
            prior = cls._messages(session, len(prefix), rows[:len(returned)], None)
            for item, expected_item in zip(returned, prior, strict=True):
                expected_item["createdAt"] = item.get("createdAt")
                if not isinstance(item.get("createdAt"), str) or item != expected_item:
                    raise ValueError("Grok App 原会话出现其他改动，未追加")
            already = len(returned) == len(rows)
            stamp = returned[-1]["createdAt"] if already and returned else _stamp()
            added = cls._messages(session, len(after), rows[len(returned):], stamp)
            end = current.rindex(b"]")
            extension = b"" if already else ((b"," if len(after) else b"") + _encode(added)[1:-1])
            expected = current[:end] + extension + current[end:]
            if not already:
                if not Path(backup).is_dir():
                    raise ValueError("Grok App 回迁需要已存在的备份目录")
                app_backup = Path(backup) / "original-grok-app-messages.json"
                if app_backup.exists():
                    if app_backup.read_bytes() != current:
                        raise ValueError("Grok App 备份已包含不同回迁前侧栏记录")
                else:
                    GrokSession._write_exclusive(app_backup, current)
            GrokSession.return_rows(cli, archive, cli_id, rows, backup)
            if not already:
                if cls._raw(root, session) != current:
                    raise ValueError("Grok App 会话正在写入，请核对两份记录")
                GrokSession._atomic_write(journal, expected)
            if links[0].get("updatedAt") != stamp:
                links[0]["updatedAt"] = stamp
                GrokSession._atomic_write(root / "sessions_index.json", _encode(index))
        return journal

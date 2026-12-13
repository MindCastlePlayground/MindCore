"""WorkBuddy's project-scoped JSONL history, including the packaged CodeBuddy runtime."""

import hashlib
from itertools import groupby
import json
import os
from pathlib import Path, PureWindowsPath
import re
import time
from uuid import UUID, NAMESPACE_URL, uuid5

from claude_session import ClaudeSession


class WorkBuddyHistory:
    DEFAULT = ".workbuddy"

    @staticmethod
    def _session(value):
        if not isinstance(value, str) or str(UUID(value)) != value:
            raise ValueError("WorkBuddy 需要完整的会话 UUID")
        return value

    @staticmethod
    def _id(seed):
        return str(uuid5(NAMESPACE_URL, "mindcore:workbuddy:" + seed))

    @classmethod
    def writable_home(cls, home):
        if not home:
            raise ValueError("写入 WorkBuddy 需要指定已关闭的独立配置目录")
        home = Path(home).expanduser().resolve()
        root = home / "projects"
        if (home.is_relative_to((Path.home() / cls.DEFAULT).resolve()) or root.resolve() != root
                or root.is_relative_to((Path.home() / cls.DEFAULT / "projects").resolve())):
            raise ValueError("WorkBuddy 日常配置和链接目录仅供读取")
        return home

    @classmethod
    def path(cls, home, session):
        root = Path(home).expanduser().resolve() / "projects"
        files = list(root.glob(f"*/{cls._session(session)}.jsonl"))
        if not files:
            raise FileNotFoundError("未找到 WorkBuddy 项目会话")
        if len(files) != 1 or files[0].resolve() != files[0] or not files[0].is_file():
            raise ValueError("WorkBuddy 会话 ID 重复或文件路径异常")
        return files[0]

    @classmethod
    def source(cls, home, session):
        raw = cls.path(home, session).read_bytes()
        _, _, _, project, _, _ = cls._decode(raw, session)
        return raw, project, None

    @staticmethod
    def _question(value):
        # The desktop prepends project/system context, including examples of the tag.
        if "<user_query>" in value or "</user_query>" in value:
            tags = list(re.finditer(r"(?m)^<user_query>", value))
            if len(tags) != 1:
                raise ValueError("WorkBuddy 用户提问边界不明确")
            match = re.fullmatch(r"(.*?)</user_query>\s*", value[tags[0].end():], re.S)
            if not match or "</user_query>" in match[1]:
                raise ValueError("WorkBuddy 用户提问标签不完整")
            value = match[1]
        value = re.sub(r"<image_local_path>.*?</image_local_path>", "", value, flags=re.S)
        if re.search(r"</?image_local_path\b", value):
            raise ValueError("WorkBuddy 图片引用未闭合")
        return value

    @classmethod
    def _text(cls, event, data):
        role = event["role"]
        parts = event.get("content")
        if not isinstance(parts, list):
            raise ValueError("WorkBuddy 正文格式无效")
        texts = []
        hidden = 0
        for part in parts:
            kind = part.get("type") if isinstance(part, dict) else None
            if kind in ("image_blob_ref", "reasoning", "function_call", "function_call_result"):
                hidden += 1
                continue
            if kind != ("input_text" if role == "user" else "output_text") or not isinstance(part.get("text"), str):
                raise ValueError("WorkBuddy 正文分段格式未知")
            text = part["text"]
            if role == "user" and data.get("mindcoreProjection") is not True:
                text = cls._question(text)
            if text.strip():
                texts.append(text)
        return "\n".join(texts), hidden

    @classmethod
    def _decode(cls, raw, hint):
        session = project = tip = None
        seen, rows = set(), []
        opaque = latest = 0
        internal = False
        for index, line in enumerate(raw.splitlines(), 1):
            if not line.strip():
                continue
            event = json.loads(line)
            if not isinstance(event, dict):
                raise ValueError(f"WorkBuddy 第 {index} 行格式无效")
            kind = event.get("type")
            if kind == "file-history-snapshot":
                opaque += 1
                continue
            sid, cwd, uid = event.get("sessionId"), event.get("cwd"), event.get("id")
            session = session or cls._session(sid)
            if session != sid or (hint is not None and session != hint):
                raise ValueError("WorkBuddy 会话 ID 不匹配")
            if (not isinstance(cwd, str) or not (Path(cwd).is_absolute() or PureWindowsPath(cwd).is_absolute())
                    or (project and Path(cwd) != project)):
                raise ValueError("WorkBuddy 项目路径缺失或不一致")
            project = Path(cwd)
            data = event.get("providerData") or {}
            if not isinstance(data, dict) or not isinstance(uid, str) or not uid:
                raise ValueError("WorkBuddy 事件标识或元数据无效")
            role = event.get("role")
            boundary = kind == "message" and role == "user" and (
                data.get("isCompactInternal") is True or data.get("isCompacted") is True)
            if event.get("parentId") != tip and not boundary:
                raise ValueError(f"WorkBuddy 第 {index} 行的事件链断开")
            tip = uid
            if kind in ("reasoning", "function_call", "function_call_result"):
                # Parallel calls can share a provider event ID.
                opaque += 1
                continue
            if kind != "message" or role not in ("user", "assistant") or uid in seen:
                raise ValueError("WorkBuddy 消息类型不支持或 ID 重复")
            seen.add(uid)
            timestamp = event.get("timestamp")
            if not isinstance(timestamp, int) or timestamp < latest:
                raise ValueError("WorkBuddy 消息时间无效或顺序异常")
            latest = timestamp
            if role == "user":
                internal = data.get("isCompactInternal") is True
            if (internal or data.get("isCompactInternal") or data.get("skipRun") or data.get("error")
                    or event.get("status") not in (None, "completed")):
                opaque += 1
                continue
            if data.get("isCompacted") and not data.get("isSummary"):
                # A desktop transcript copy can embed tool calls and prior user text.
                rows.append({"id": uid, "kind": "compact", "role": None, "text": ""})
                opaque += 1
                continue
            text, hidden = cls._text(event, data)
            opaque += hidden
            if data.get("mindcoreCompact") is True:
                prefix = ClaudeSession.COMPACT_MARKER
                if role != "assistant" or (text != prefix and not text.startswith(prefix + "\n")):
                    raise ValueError("WorkBuddy 压缩标识与正文不一致")
                text = text[len(prefix) + 1:]
            elif not text.strip():
                continue
            elif data.get("isSummary") is not True:
                rows.append({"id": uid, "kind": "message", "role": role, "text": text})
                continue
            rows.append({"id": uid, "kind": "compact", "role": None, "text": text})
        if not rows:
            raise ValueError("WorkBuddy 会话缺少可迁移的正文")
        return session, rows, opaque, project, tip, latest

    @classmethod
    def parse(cls, raw, native_hint=None):
        session, rows, opaque, *_ = cls._decode(raw, native_hint)
        return session, rows, opaque, []

    @staticmethod
    def slug(project):
        path = str(Path(project).resolve())
        if os.name == "nt":
            path = path[:1].lower() + path[1:]
        return re.sub(r"[-/\\:]+", "-", path).strip("-")

    @classmethod
    def _encode(cls, session, project, rows, seed, tip=None, latest=0, *, returning=False):
        if not rows:
            raise ValueError("WorkBuddy 需要至少一条记录")
        start = max(latest + 1, int(time.time() * 1000) - len(rows))
        lines = []
        for i, row in enumerate(rows):
            compact = row["kind"] == "compact"
            role = "assistant" if compact else row["role"]
            if role not in ("user", "assistant") or row["kind"] not in ("compact", "message"):
                raise ValueError("WorkBuddy 仅接收用户、助手和摘要记录")
            text = row["text"]
            data = {"mindcoreProjection": True}
            if returning:
                data["mindcoreReturn"] = seed
            if compact:
                text = ClaudeSession.COMPACT_MARKER + ("\n" + text if text else "")
                data["mindcoreCompact"] = True
            item = {"id": cls._id(f"{seed}:{i}"), "sessionId": session, "cwd": str(project),
                    "timestamp": start + i, "type": "message", "role": role, "providerData": data,
                    "content": [{"type": "input_text" if role == "user" else "output_text", "text": text}]}
            if tip:
                item["parentId"] = tip
            if role == "assistant":
                item["status"] = "completed"
            tip = item["id"]
            lines.append(json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n")
        return "".join(lines).encode("utf-8")

    @staticmethod
    def _same(actual, expected):
        def public(records):
            return [(r["kind"], r["role"], r["text"]) for r in records]
        return public(actual) == public(expected)

    @classmethod
    def import_rows(cls, home, project, rows, identity, title):
        home = cls.writable_home(home)
        project = Path(project).resolve(strict=True)
        session = cls._id("session:" + identity)
        path = home / "projects" / cls.slug(project) / (session + ".jsonl")
        if path.resolve() != path:
            raise ValueError("WorkBuddy 目标不可为链接路径")
        raw = cls._encode(session, project, rows, session)
        _, expected, _, _ = cls.parse(raw, session)
        if not cls._same(expected, rows):
            raise ValueError("WorkBuddy 写入正文校验失败")
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            existing = cls.path(home, session)
        except FileNotFoundError:
            with path.open("xb") as stream:
                stream.write(raw)
        else:
            _, found, _, cwd, _, _ = cls._decode(existing.read_bytes(), session)
            if existing != path or cwd != project or found[:len(expected)] != expected:
                raise ValueError("WorkBuddy 目标已有其他历史，拒绝覆盖")
        return session, path

    @classmethod
    def return_rows(cls, path, original, session, rows, run):
        path = Path(path).absolute()
        if path.parent.parent.name != "projects" or path.resolve(strict=True) != path:
            raise ValueError("WorkBuddy 原会话路径无效")
        home = cls.writable_home(path.parents[2])
        if cls.path(home, session) != path or path.stat().st_nlink != 1:
            raise ValueError("WorkBuddy 原会话位置不一致或存在链接")
        _, prior, _, project, tip, latest = cls._decode(original, session)
        def batch_seed(digest, batch):
            value = digest.copy()
            value.update(json.dumps([(r["kind"], r["role"], r["text"]) for r in batch],
                                    ensure_ascii=False).encode())
            return value.hexdigest()

        with path.open("r+b", buffering=0) as stream:
            # Lock the original prefix and planned suffix through the final readback.
            # Closing the descriptor releases the lock, including on any error.
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 2**31 - 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            current = stream.read()
            offset = 0
            digest = hashlib.sha256(original)
            separator = b"" if original.endswith(b"\n") else b"\n"
            if current != original:
                if not current.startswith(original + separator):
                    raise ValueError("WorkBuddy 原会话在迁出后发生变化")
                _, _, _, _, current_tip, latest = cls._decode(current, session)
                lines = current[len(original + separator):].splitlines(keepends=True)
                if not lines or any(not line.strip() for line in lines):
                    raise ValueError("WorkBuddy 原会话在迁出后发生变化")
                events = [json.loads(line) for line in lines]
                # Earlier versions returned a single untagged deterministic batch.
                for tag, group in groupby(events, lambda e: (e.get("providerData") or {}).get("mindcoreReturn")):
                    actual = list(group)
                    end = offset + len(actual)
                    batch = rows[offset:end]
                    seed = batch_seed(digest, batch)
                    if (end > len(rows) or (tag is None and offset) or
                            (tag is not None and tag != seed)):
                        raise ValueError("WorkBuddy 原会话在迁出后发生变化")
                    encoded = cls._encode(session, project, batch, seed, tip, returning=tag is not None)
                    for item, raw in zip(actual, encoded.splitlines(), strict=True):
                        expected = json.loads(raw)
                        expected["timestamp"] = item.get("timestamp")
                        if item != expected:
                            raise ValueError("WorkBuddy 原会话在迁出后发生变化")
                    if not offset:
                        digest.update(separator)
                    digest.update(b"".join(lines[offset:end]))
                    offset, tip = end, actual[-1]["id"]
                if offset == len(rows):
                    return path
                tip = current_tip
            missing = rows[offset:]
            added = (b"" if current.endswith(b"\n") else b"\n") + cls._encode(
                session, project, missing, batch_seed(digest, missing), tip, latest, returning=True)
            combined = current + added
            _, expected, _, _ = cls.parse(combined, session)
            if not cls._same(expected, prior + rows):
                raise ValueError("WorkBuddy 回迁正文校验失败")
            backup_path = Path(run) / path.name
            if backup_path.exists():
                if backup_path.read_bytes() != current:
                    raise ValueError("WorkBuddy 备份已包含不同原始快照")
            else:
                with backup_path.open("xb") as backup:
                    backup.write(current)
            if stream.seek(0, os.SEEK_END) != len(current):
                raise ValueError("WorkBuddy 原会话正在写入")
            if stream.write(added) != len(added):
                raise ValueError("WorkBuddy 回迁未能写完整，请保留备份")
            os.fsync(stream.fileno())
            stream.seek(0)
            if stream.read() != combined:
                raise ValueError("WorkBuddy 回迁校验失败，请保留备份")
        return path

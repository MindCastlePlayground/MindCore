"""Read Gemini CLI recordings and write resumable JSONL sessions."""

import hashlib
import json
import os
import re
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid5


class GeminiSession:
    NAMESPACE = UUID("b7d42b7f-2af6-5f9b-9d5e-bc0a8fd6b3d8")
    COMPACT = "mindcore_compact"
    EMPTY_COMPACT = "[上下文压缩边界]"
    SESSION_CONTEXT = "<session_context>\nThis is the Gemini CLI. We are setting up the context for our chat."
    MESSAGE_TYPES = {"user": "user", "gemini": "assistant"}

    @staticmethod
    def project_hash(project):
        return hashlib.sha256(str(project.resolve()).encode()).hexdigest()

    @staticmethod
    def registry(home):
        path = home / "projects.json"
        if not path.is_file():
            return {}
        projects = json.loads(path.read_bytes()).get("projects", {})
        return {Path(project): slug for project, slug in projects.items()
                if Path(project).is_absolute() and re.fullmatch(r"[a-z0-9-]+", slug)}

    @staticmethod
    def patch(messages, patch):
        for update in (patch, *patch.get("updates", [])):
            message = messages.get(update.get("id"))
            if message is not None and "content" in update:
                message["content"] = update["content"]
        for identity in patch.get("removeIds", []):
            messages.pop(identity, None)
        for identity in patch.get("orderIds", []):
            if identity in messages:
                messages[identity] = messages.pop(identity)

    @classmethod
    def load(cls, raw):
        try:
            document = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError):
            document = None
        if isinstance(document, dict) and isinstance(document.get("messages"), list):
            metadata = {key: value for key, value in document.items() if key != "messages"}
            messages = document["messages"]
            opaque, bad = 0, []
        else:
            metadata, indexed, opaque, bad = {}, {}, 0, []
            for line_number, line in enumerate(raw.splitlines(), 1):
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                    if not isinstance(record, dict):
                        opaque += 1
                    elif "$rewindTo" in record:
                        rewind = record["$rewindTo"]
                        if rewind not in indexed:
                            indexed.clear()
                        else:
                            while indexed:
                                if indexed.popitem()[0] == rewind:
                                    break
                    elif "$set" in record:
                        update = dict(record["$set"])
                        if isinstance(replacement := update.pop("messages", None), list):
                            indexed = {message["id"]: message for message in replacement}
                        metadata.update(update)
                    elif "$patch" in record:
                        cls.patch(indexed, record["$patch"])
                    elif isinstance(record.get("id"), str):
                        indexed[record["id"]] = record
                    elif isinstance(record.get("sessionId"), str) and isinstance(record.get("projectHash"), str):
                        metadata.update(record)
                    else:
                        opaque += 1
                except (ValueError, KeyError, TypeError, AttributeError):
                    bad.append(line_number)
            messages = list(indexed.values())
        if not isinstance(metadata.get("sessionId"), str) or not metadata.get("projectHash"):
            raise ValueError("未识别出 Gemini CLI 会话元数据")
        return metadata, messages, opaque, bad

    @classmethod
    def parse(cls, raw):
        meta, messages, opaque, bad = cls.load(raw)
        rows = []
        for record in messages:
            if not isinstance(record, dict) or not isinstance(record.get("id"), str):
                opaque += 1
                continue
            identity, kind = record["id"], record.get("type")
            if kind in ("info", "gemini") and isinstance(record.get(cls.COMPACT), str):
                rows.append({"id": identity, "kind": "compact", "role": None, "text": record[cls.COMPACT]})
                continue
            content = record.get("content", [])
            parts = content if isinstance(content, list) else [content]
            texts = []
            for part in parts:
                if isinstance(part, str):
                    texts.append(part)
                elif isinstance(part, dict) and isinstance(part.get("text"), str) and not part.get("thought"):
                    texts.append(part["text"])
                    opaque += int(set(part) != {"text"})
                else:
                    opaque += 1
            if kind in cls.MESSAGE_TYPES:
                text = "".join(texts)
                if (kind == "user" and re.fullmatch(r"[0-9a-f]{32}", identity)
                        and text.startswith(cls.SESSION_CONTEXT)):
                    opaque += 1
                    continue
                rows.append({"id": identity, "kind": "message", "role": cls.MESSAGE_TYPES[kind],
                             "text": text})
                opaque += int(bool(record.get("toolCalls") or record.get("thoughts")))
            else:
                opaque += 1
        return meta["sessionId"], rows, opaque, bad

    @classmethod
    def source(cls, home, session_id):
        root = home / "tmp"
        found = []
        for suffix in ("jsonl", "json"):
            for path in root.glob(f"*/chats/session-*.{suffix}"):
                if not path.resolve().is_relative_to(home.resolve()) or path.is_symlink():
                    continue
                try:
                    meta, _, _, _ = cls.load(path.read_bytes())
                except ValueError:
                    continue
                if meta["sessionId"] == session_id:
                    found.append((path, meta))
        # The CLI may keep both the old JSON and the hash-bucket copy after migrating storage.
        modern = [item for item in found if item[0].suffix == ".jsonl"]
        if len(modern) == 1 and all(path.with_suffix(".jsonl") == modern[0][0] for path, _ in found):
            found = modern
        projects = cls.registry(home)
        if len(found) > 1:
            preferred = [item for item in modern if item[0].parents[1].name in projects.values()]
            if len(preferred) == 1:
                active, metadata = preferred[0]
                legacy_bucket = metadata["projectHash"]
                if all(path.stem == active.stem and meta["projectHash"] == legacy_bucket
                       and path.parents[1].name in (legacy_bucket, active.parents[1].name)
                       for path, meta in found):
                    found = preferred
        if not found:
            raise FileNotFoundError(f"未找到 Gemini CLI 会话 {session_id}")
        if len(found) != 1:
            raise ValueError(f"Gemini CLI 会话 ID 重复，请指定源文件：{session_id}")
        path, meta = found[0]
        bucket = path.parent.parent
        marker = bucket / ".project_root"
        if marker.is_file():
            project = Path(marker.read_text(encoding="utf-8").strip())
        else:
            project = next((p for p, slug in projects.items() if slug == bucket.name), None)
            if project is None and isinstance(meta.get("project"), str):
                project = Path(meta["project"])
        return path, project if project and project.is_absolute() else None, meta.get("summary")

    @classmethod
    def existing(cls, home, session, project, rows):
        try:
            path, _, _ = cls.source(home, session)
        except FileNotFoundError:
            return None
        meta, _, _, bad = cls.load(path.read_bytes())
        _, observed, _, _ = cls.parse(path.read_bytes())
        fields = ("kind", "role", "text")
        expected = [tuple(row[key] for key in fields) for row in rows]
        prefix = [tuple(row[key] for key in fields) for row in observed[:len(rows)]]
        if bad or meta["projectHash"] != cls.project_hash(project) or expected != prefix:
            raise ValueError(f"现有 Gemini CLI 会话与导入前缀不符：{session}")
        return session, path

    @classmethod
    def messages(cls, rows, seed, stamp):
        for index, row in enumerate(rows):
            message = {"id": str(uuid5(cls.NAMESPACE, f"{seed}:{index}")), "timestamp": stamp}
            if row["kind"] == "compact":
                summary = row["text"]
                message.update(type="gemini", content=[{"text": summary or cls.EMPTY_COMPACT}],
                               **{cls.COMPACT: summary})
            else:
                message.update(type="user" if row["role"] == "user" else "gemini",
                               content=[{"text": row["text"]}])
            yield message

    @staticmethod
    def encode(records):
        return b"".join((json.dumps(record, ensure_ascii=False) + "\n").encode() for record in records)

    @classmethod
    def import_rows(cls, home, project, rows, identity, title):
        project = project.resolve(strict=True)
        if not project.is_dir() or not rows:
            raise ValueError("Gemini CLI 导入需要存在的项目目录和会话记录")
        session = str(uuid5(cls.NAMESPACE, identity))
        if existing := cls.existing(home, session, project, rows):
            return existing
        project_hash = cls.project_hash(project)
        bucket = cls.registry(home).get(project, project_hash)
        directory = home / "tmp" / bucket / "chats"
        if not directory.resolve().is_relative_to(home.resolve()):
            raise ValueError("Gemini CLI 会话目录超出指定数据目录")
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"session-mindcore-{session}-{session[:8]}.jsonl"
        stamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        records = [{"sessionId": session, "projectHash": project_hash, "startTime": stamp,
                    "lastUpdated": stamp, "project": str(project), "summary": title, "kind": "main"}]
        records.extend(cls.messages(rows, session, stamp))
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as output:
            staged = Path(output.name)
            output.write(cls.encode(records))
        try:
            os.link(staged, path)
        except FileExistsError:
            if existing := cls.existing(home, session, project, rows):
                return existing
            raise
        finally:
            staged.unlink()
        return session, path

    @classmethod
    def return_rows(cls, path, original, session, rows, backup):
        if path.suffix.lower() != ".jsonl" or not path.name.startswith("session-") or path.is_symlink():
            raise ValueError("Gemini 回迁需要原会话的 JSONL；旧 JSON 请先用 Gemini CLI 打开升级")
        path = path.resolve(strict=True)
        metadata, _, _, bad = cls.load(original)
        if metadata["sessionId"] != session or bad:
            raise ValueError("Gemini 原会话 ID 不匹配或历史损坏")
        before = path.read_bytes()
        digest = hashlib.sha256(original + cls.encode(
            {field: row[field] for field in ("kind", "role", "text")} for row in rows)).hexdigest()
        messages = list(cls.messages(rows, f"{session}:return:{digest}", metadata.get("lastUpdated", "")))
        separator = b"" if original.endswith(b"\n") else b"\n"
        after = original + separator + cls.encode(messages)
        if before == after:
            return path
        if before != original:
            raise ValueError("Gemini 原会话已在迁出后修改")
        shutil.copy2(path, backup / path.name)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
            stage = Path(output.name)
            output.write(after)
        try:
            shutil.copymode(path, stage)
            if path.read_bytes() != before:
                raise ValueError("Gemini 原会话正在写入，请结束会话后重试")
            stage.replace(path)
        finally:
            stage.unlink(missing_ok=True)
        return path

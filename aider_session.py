"""Portable, file based Aider history support.

Aider has no native session identifier. MindCore therefore identifies an
isolated ``.aider.chat.history.md`` file and makes continuation explicitly
depend on that file.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from pathlib import Path


class AiderSession:
    PREFIX = "aider-file:"
    HEADER = "# MindCore Aider import v1"
    _ROW_PREFIX = "# mindcore-row: "
    _IMPORT_END = "# mindcore-imported-history-end"

    @staticmethod
    def _digest(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    @staticmethod
    def _normalize(rows):
        if not isinstance(rows, list) or not rows:
            raise ValueError("Aider import requires at least one row")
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
            normalized.append({"id": str(row.get("id", index)), "kind": row["kind"],
                               "role": role, "text": text})
        return normalized

    @classmethod
    def _render(cls, rows, identity, title, project):
        meta = {"identity": identity, "title": title, "project": str(project), "format": 1}
        lines = [cls.HEADER, "# mindcore-session: " + base64.urlsafe_b64encode(
            json.dumps(meta, ensure_ascii=False, separators=(",", ":")).encode()).decode().rstrip("="), ""]
        for index, row in enumerate(rows):
            encoded = base64.urlsafe_b64encode(json.dumps(row, ensure_ascii=False,
                separators=(",", ":")).encode("utf-8")).decode("ascii").rstrip("=")
            lines.append(cls._ROW_PREFIX + encoded)
            # Aider's reader ignores Markdown headings. This prompt/answer pair
            # is a readable projection; comments retain the exact portable role
            # and compaction boundary for MindCore re-import.
            if row["kind"] == "message" and row["role"] == "user":
                lines.extend(("#### " + part) if part else "####" for part in row["text"].split("\n"))
                lines.append("")
            else:
                if row["kind"] == "compact":
                    lines.extend(["#### [MindCore imported summary]", ""])
                elif index == 0 or rows[index - 1].get("role") != "user":
                    lines.extend(["#### [MindCore imported assistant response]", ""])
                lines.extend(row["text"].split("\n"))
                lines.append("")
        lines.append(cls._IMPORT_END)
        return "\n".join(lines).rstrip() + "\n"

    @classmethod
    def import_rows(cls, home, project, rows, identity, title):
        home, project = Path(home).resolve(), Path(project).resolve()
        if not isinstance(identity, str) or not identity or not isinstance(title, str):
            raise ValueError("identity and title must be strings")
        if not project.is_dir():
            raise ValueError("Aider project directory does not exist")
        home.mkdir(parents=True, exist_ok=True)
        normalized = cls._normalize(rows)
        seed = json.dumps({"identity": identity, "project": str(project), "rows": normalized},
                          ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        project_key = cls._digest(str(project))[:20]
        session_key = cls._digest(seed)[:32]
        relative = Path("projects") / project_key / session_key / ".aider.chat.history.md"
        target = home / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        session_id = cls.PREFIX + relative.as_posix()
        content = cls._render(normalized, session_id, title, project).encode("utf-8")
        if target.is_symlink():
            raise ValueError("refusing to write through an Aider history symlink")
        if target.exists():
            if not target.is_file() or target.read_bytes() != content:
                raise ValueError("Aider history path already contains different data")
        else:
            try:
                with target.open("xb") as stream:
                    stream.write(content)
            except FileExistsError:
                if target.read_bytes() != content:
                    raise ValueError("Aider history path already contains different data") from None
        return session_id, target

    @classmethod
    def create(cls, home, project, title=""):
        """Create a new, isolated empty history and return its file identity."""
        home, project = Path(home).resolve(), Path(project).resolve()
        if not project.is_dir():
            raise ValueError("Aider project directory does not exist")
        home.mkdir(parents=True, exist_ok=True)
        project_key = cls._digest(str(project))[:20]
        relative = Path("projects") / project_key / ("new-" + secrets.token_hex(16)) / ".aider.chat.history.md"
        target = home / relative
        target.parent.mkdir(parents=True, exist_ok=False)
        session_id = cls.PREFIX + relative.as_posix()
        content = cls._render([], session_id, title, project).encode("utf-8")
        with target.open("xb") as stream:
            stream.write(content)
        return session_id, target

    @classmethod
    def source(cls, home, session=None, *, source_file=None):
        home = Path(home).resolve(strict=True)
        if source_file is not None:
            candidate = Path(source_file)
            if candidate.is_symlink():
                raise ValueError("Aider history must be a regular file")
            path = candidate.resolve(strict=True)
        else:
            if not isinstance(session, str) or not session.startswith(cls.PREFIX):
                raise ValueError("Aider continuation requires an aider-file session ID or source_file")
            rel = Path(session[len(cls.PREFIX):])
            if rel.is_absolute() or ".." in rel.parts:
                raise ValueError("invalid Aider file session ID")
            candidate = home / rel
            if candidate.is_symlink():
                raise ValueError("Aider history must be a regular file")
            path = candidate.resolve(strict=True)
            if not path.is_relative_to(home):
                raise ValueError("Aider session path escapes its home")
        if path.is_symlink() or not path.is_file():
            raise ValueError("Aider history must be a regular file")
        project, title = None, None
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("# mindcore-session: "):
                token = line.split(": ", 1)[1]
                try:
                    meta = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
                    if isinstance(meta.get("project"), str):
                        project = Path(meta["project"])
                    title = meta.get("title") if isinstance(meta.get("title"), str) else None
                except (ValueError, TypeError, json.JSONDecodeError):
                    pass
                break
        return path, project, title

    @classmethod
    def verify_import_prefix(cls, path):
        """Check the Markdown Aider will restore from a MindCore import."""
        raw = Path(path).read_bytes()
        if not raw.startswith(cls.HEADER.encode() + b"\n"):
            raise ValueError("Aider 历史没有可校验的 MindCore 导入头")
        boundary = b"\n" + cls._IMPORT_END.encode() + b"\n"
        content, marker, _ = raw.partition(boundary)
        if not marker:
            raise ValueError("Aider 历史缺少 MindCore 导入结束标记")
        prefix = content + marker
        metadata = prefix.split(b"\n", 2)[1]
        tag = b"# mindcore-session: "
        try:
            if not metadata.startswith(tag):
                raise ValueError("missing session metadata")
            token = metadata[len(tag):]
            details = json.loads(base64.urlsafe_b64decode(token + b"=" * (-len(token) % 4)))
            if (not isinstance(details, dict) or details.get("format") != 1
                    or any(not isinstance(details.get(key), str) for key in ("identity", "title", "project"))):
                raise ValueError("invalid session metadata")
            _, rows, _, invalid = cls.parse(prefix)
            if invalid or not rows:
                raise ValueError("missing or invalid imported rows")
            expected = cls._render(cls._normalize(rows), details["identity"],
                                   details["title"], details["project"]).encode("utf-8")
        except ValueError:
            raise ValueError("Aider 历史的 MindCore 导入元数据无效") from None
        if expected != prefix:
            raise ValueError("Aider 导入时的 Markdown 正文与迁入记录不一致")

    @classmethod
    def parse(cls, raw, native_hint=None):
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="strict")
        if not isinstance(raw, str):
            raise TypeError("Aider history must be text or UTF-8 bytes")
        rows, source_rows, returned, opaque, invalid = [], [], {}, 0, []
        identity = native_hint
        raw_lines = raw.splitlines()
        imported_file = cls.HEADER in raw_lines
        end_index = raw_lines.index(cls._IMPORT_END) if imported_file and cls._IMPORT_END in raw_lines else -1
        for line_no, line in enumerate(raw_lines, 1):
            if line.startswith("# mindcore-session: "):
                try:
                    token = line.split(": ", 1)[1]
                    meta = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
                    identity = meta.get("identity", identity)
                except (ValueError, TypeError, json.JSONDecodeError):
                    invalid.append(line_no)
                continue
            if line.startswith(cls._ROW_PREFIX):
                try:
                    token = line[len(cls._ROW_PREFIX):]
                    row = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
                    if imported_file and (end_index < 0 or line_no - 1 < end_index):
                        source_rows.append(row)
                    else:
                        returned[line_no] = cls._normalize([row])[0]
                except (ValueError, TypeError, json.JSONDecodeError):
                    invalid.append(line_no)

        # Native Aider transcript parsing: #### introduces user input; ordinary
        # lines until the next prompt are assistant output. Aider's `> ` lines
        # are serialized tool calls; exclude the whole block until next prompt.
        user, assistant, active = [], [], False
        tool_mode = False
        def flush():
            nonlocal user, assistant, active
            if active:
                rows.append({"id": f"aider-{len(rows)}", "kind": "message", "role": "user",
                             "text": "\n".join(user).rstrip()})
                answer = "\n".join(assistant).strip()
                if answer:
                    rows.append({"id": f"aider-{len(rows)}", "kind": "message",
                                 "role": "assistant", "text": answer})
            user, assistant, active = [], [], False
        # A native turn can follow any returned block. Skip only its rendered
        # Markdown, retaining both the portable row and later native messages.
        skip = end_index + 1
        for line_no, line in enumerate(raw_lines, 1):
            if line_no <= skip:
                continue
            if line_no in returned:
                flush()
                tool_mode = False
                row = returned[line_no]
                body = cls._return_body(row, rows[-1] if rows else None)
                if raw_lines[line_no:line_no + len(body)] != body:
                    body = cls._return_body(row, None)
                if raw_lines[line_no:line_no + len(body)] != body:
                    invalid.append(line_no)
                skip = line_no + len(body)
                rows.append(row)
                continue
            if line.startswith("# "):
                continue
            if line.startswith("#### "):
                tool_mode = False
                flush()
                user.append(line[5:])
                active = True
            elif line == "####":
                tool_mode = False
                flush()
                user.append("")
                active = True
            elif line.startswith("> "):
                if active:
                    flush()
                tool_mode = True
            elif tool_mode:
                continue
            elif cls._is_aider_status(line):
                continue
            elif active:
                assistant.append(line)
            elif line.strip():
                opaque += 1
                invalid.append(line_no)
        flush()
        return identity, source_rows + rows, opaque, invalid

    @staticmethod
    def _return_body(row, previous):
        parts = row["text"].split("\n")
        if row["kind"] == "message" and row["role"] == "user":
            return ["#### " + part if part else "####" for part in parts]
        if row["kind"] == "compact":
            return ["#### [MindCore returned summary]", *parts]
        if not previous or previous.get("role") != "user":
            return ["#### [MindCore returned assistant response]", *parts]
        return parts

    @staticmethod
    def _is_aider_status(line):
        stripped = line.strip().lower()
        return stripped.startswith(("aider v", "model:", "weak model:", "tokens:",
                                    "repo-map:", "cost:", "litellm cost:"))

    @classmethod
    def return_rows(cls, path, original, session, rows, backup=None):
        """Append readable Aider turns, requiring an exact snapshot match.

        The source file is Aider's continuation state; appending creates a
        file-based continuation, never a native Aider session ID.
        """
        path = Path(path)
        if path.is_symlink() or not path.is_file():
            raise ValueError("Aider history must be a regular file")
        if not isinstance(session, str) or not session.startswith(cls.PREFIX):
            raise ValueError("Aider return requires a file-based aider-file session ID")
        if not isinstance(original, bytes):
            raise TypeError("original must be bytes")
        normalized = cls._normalize(rows)
        current = path.read_bytes()
        if backup is not None:
            backup = Path(backup)
            backup.mkdir(parents=True, exist_ok=True)
            saved = backup / "original-aider-history.md"
            if saved.exists() and saved.read_bytes() != current:
                raise ValueError("backup contains different Aider history bytes")
            if not saved.exists():
                with saved.open("xb") as stream:
                    stream.write(current)

        def returned_bytes(delta):
            parts, boundaries = [], []
            rendered_length = 0
            for i, row in enumerate(delta):
                row_lines = []
                encoded = base64.urlsafe_b64encode(json.dumps(row, ensure_ascii=False,
                    separators=(",", ":")).encode("utf-8")).decode("ascii").rstrip("=")
                row_lines.append(cls._ROW_PREFIX + encoded)
                row_lines.extend(cls._return_body(row, delta[i - 1] if i else None))
                if parts:
                    parts.append(b"\n")
                    rendered_length += 1
                row_bytes = ("\n".join([*row_lines, ""])).encode("utf-8")
                parts.append(row_bytes)
                rendered_length += len(row_bytes)
                boundaries.append(rendered_length)
            separator = b"" if original.endswith((b"\n", b"\r")) or not original else b"\n"
            base = original + separator
            expected = base + b"".join(parts)
            return expected, [len(base) + offset for offset in boundaries]

        expected, boundaries = returned_bytes(normalized)
        if current == expected:
            return path
        if current != original:
            if len(current) not in boundaries or not expected.startswith(current):
                raise ValueError("Aider history changed since snapshot; refusing to append")
        with path.open("ab") as stream:
            if path.read_bytes() != current:
                raise ValueError("Aider history changed before append")
            stream.write(expected[len(current):])
        return path

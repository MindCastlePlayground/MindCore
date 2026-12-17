"""Apply complete public turns to a closed, explicitly selected IDE profile."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import sqlite3
import tempfile
import time
import uuid
from contextlib import closing
from pathlib import Path

from cursor_archive import ASSET, _COLUMNS, restore, state_report
from cursor_history import CursorHistory
from grok_agents_history import GrokAgentsHistory
from cursor_state import decode_head, payload
from cursor_turns import _bytes_field, append_turns, text_field


DB = Path("User/globalStorage/state.vscdb")


def independent(home):
    if not home:
        return False
    home = Path(home).expanduser().resolve()
    default = Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming")) / "Cursor"
    database = home / DB
    return (not home.is_relative_to(default.resolve()) and database.is_file()
            and database.resolve() == database and database.stat().st_nlink == 1)


def ensure_closed(home):
    database = home / DB
    locks = [home / "code.lock", home / "SingletonLock", Path(str(database) + ".lock")]
    logs = [Path(str(database) + suffix) for suffix in ("-wal", "-journal")]
    if (any(lock.exists() or lock.is_symlink() for lock in locks)
            or any(log.is_symlink() or log.exists() and log.stat().st_size for log in logs)):
        raise ValueError("Grok Build IDE 配置仍在使用或有未合并的日志，请关闭后重试")


def _snapshot(home, session, db):
    assets = {}
    native, project, _ = CursorHistory.source(home, session, assets=assets, transaction=db)
    if state_report(assets)["issues"]:
        raise ValueError("IDE 会话未结束或原生状态不完整，未写入")
    return native, assets, project


def _composer_raw(db, session):
    row = db.execute("SELECT value FROM cursorDiskKV WHERE key = ?", ("composerData:" + session,)).fetchone()
    if not row:
        raise ValueError("找不到原 IDE 会话")
    return row[0]


def _composer(db, session):
    return json.loads(_composer_raw(db, session))


def _extend_index(raw, state, additions):
    """Splice the two top-level values, preserving every previous reference verbatim."""
    text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
    decoder = json.JSONDecoder()
    edits = {}
    pos = text.index("{") + 1
    while True:
        start = text.index('"', pos)
        key, end = decoder.raw_decode(text, start)
        pos = text.index(":", end) + 1
        while text[pos].isspace():
            pos += 1
        value, end = decoder.raw_decode(text, pos)
        if key in edits:
            raise ValueError("IDE 会话存在重复的索引字段")
        if key == "conversationState":
            edits[key] = (pos, end, json.dumps(state))
        elif key == "fullConversationHeadersOnly":
            if not isinstance(value, list):
                raise ValueError("IDE 消息索引格式无效")
            extra = ("," if value else "") + ",".join(json.dumps(ref) for ref in additions)
            edits[key] = (end - 1, end - 1, extra)
        pos = end
        while text[pos].isspace():
            pos += 1
        if text[pos] == "}":
            break
    if len(edits) != 2:
        raise ValueError("IDE 会话缺少原生索引")
    for start, end, replacement in sorted(edits.values(), reverse=True):
        text = text[:start] + replacement + text[end:]
    return text.encode("utf-8") if isinstance(raw, bytes) else text


def _append(db, session, rows):
    if not rows:
        return
    raw = _composer_raw(db, session)
    previous = json.loads(raw)["conversationState"]
    head, bubbles, blobs = append_turns(decode_head(previous), session, rows)
    state = "~" + base64.b64encode(head).decode() if previous.startswith("~") else head.hex()
    # The native table uses ON CONFLICT REPLACE. Never use that default to
    # overwrite a shared blob or a bubble belonging to an existing conversation.
    insert = "INSERT OR ABORT INTO cursorDiskKV (key,value) VALUES (?,?)"
    for digest, value in blobs.items():
        key = "agentKv:blob:" + digest
        existing = db.execute("SELECT value FROM cursorDiskKV WHERE key=?", (key,)).fetchone()
        if existing is None:
            db.execute(insert, (key, value))
        elif payload(existing[0]) != value:
            raise ValueError("IDE 已有同名记录的内容不符，未写入")
    refs = []
    for bubble in bubbles:
        key = f"bubbleId:{session}:{bubble['bubbleId']}"
        db.execute(insert, (key, json.dumps(bubble, ensure_ascii=False)))
        refs.append({"bubbleId": bubble["bubbleId"], "type": bubble["type"]})
    db.execute("UPDATE cursorDiskKV SET value=? WHERE key=?",
               (_extend_index(raw, state, refs), "composerData:" + session))


def _append_original(home, db, snapshot, session, rows, run):
    current = _snapshot(home, session, db)
    # Reconstruct the last accepted prefix from immutable source records. This
    # rejects concurrent changes, including edits invisible in the public text.
    with tempfile.TemporaryDirectory(dir=run) as folder:
        shadow = Path(folder) / "source"
        if restore(snapshot, shadow) != session:
            raise ValueError("IDE 快照与回迁 ID 不符")
        with closing(sqlite3.connect(shadow / DB)) as expected:
            offset = (len(_composer(db, session)["fullConversationHeadersOnly"])
                      - len(_composer(expected, session)["fullConversationHeadersOnly"]))
            if not 0 <= offset <= len(rows) or offset % 2:
                raise ValueError("原 IDE 历史长度已改变，无法匹配新增轮次")
            _append(expected, session, rows[:offset])
            if _snapshot(shadow, session, expected) != current:
                raise ValueError("原 IDE 会话或关联记录已改变，停止追加")
            if offset == len(rows):
                return
            (run / "original-cursor.zip").write_bytes(current[0])
            (run / ASSET).write_bytes(current[1][ASSET])
            _append(db, session, rows[offset:])
            _append(expected, session, rows[offset:])
            if _snapshot(home, session, db) != _snapshot(shadow, session, expected):
                raise ValueError("IDE 新增轮次核对失败，已撤销")


def return_original(path, snapshot, session, rows, run):
    path = Path(path).expanduser().absolute()
    home = path.parents[2] if len(path.parents) >= 3 else None
    if not independent(home) or path != home / DB:
        raise ValueError("回迁需要已关闭的 Grok Build IDE 独立配置，不能写入日常目录")
    ensure_closed(home)
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        _append_original(home, db, snapshot, session, rows, run)
    return path


def _workspace(home, project):
    matches = []
    storage = home / "User/workspaceStorage"
    if storage.resolve() == storage and storage.is_dir():
        for folder in storage.iterdir():
            registered = CursorHistory._project_from_workspace(home, folder.name)
            if registered and registered == project:
                matches.append(folder.name)
    if len(matches) != 1:
        raise ValueError("Grok Build IDE 需要唯一匹配当前项目的本地工作区，请先在独立配置中打开项目再退出")
    return matches[0]


def import_rows(home, project, rows, identity, title, *, origin=None):
    """Write one leading public summary and/or Q/A pairs to a separate composer."""
    if not independent(home):
        raise ValueError("请用 --target-home 指定已关闭且已登记项目的 Grok Build IDE 独立配置")
    home = Path(home).resolve()
    ensure_closed(home)
    project = Path(project).resolve(strict=True)
    summary, pairs = None, rows
    if rows and isinstance(rows[0], dict) and rows[0].get("kind") == "compact":
        summary, pairs = rows[0].get("text"), rows[1:]
        if (set(rows[0]) != {"id", "kind", "role", "text"} or rows[0]["role"] is not None
                or not isinstance(summary, str) or not summary.strip()):
            raise ValueError("Grok Build IDE 需要非空的纯文本摘要")
    session = str(uuid.uuid5(uuid.NAMESPACE_URL, "mindcore:grok-ide:" + identity))
    initial = text_field(9, project.as_uri())
    summary_blob = summary_digest = None
    if summary is not None:
        summary_blob = json.dumps(GrokAgentsHistory.summary_message(summary), ensure_ascii=False,
                                  separators=(",", ":")).encode()
        summary_digest = hashlib.sha256(summary_blob).digest()
        initial += _bytes_field(1, summary_digest)
    try:
        if pairs:
            expected, bubbles, _ = append_turns(initial, session, pairs)
        elif summary is not None:
            expected, bubbles = initial, []
        else:
            raise ValueError("Grok Build IDE 需要摘要或完整问答")
    except ValueError as exc:
        raise ValueError("Grok Build IDE 仅允许开头一条摘要，其余内容须为完整公开问答") from exc
    with closing(sqlite3.connect((home / DB).as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        binding = None
        if origin:
            _, _, registered = _snapshot(home, origin, db)
            if not registered or registered.resolve() != project:
                raise ValueError("Grok Build IDE 新分支须使用原工作区")
            workspace, old_header = db.execute(
                "SELECT workspaceId,value FROM composerHeaders WHERE composerId=?", (origin,)).fetchone()
            binding = json.loads(old_header).get("workspaceIdentifier")
        else:
            workspace = _workspace(home, project)
        existing = db.execute("SELECT 1 FROM composerHeaders WHERE composerId=?", (session,)).fetchone()
        if not existing:
            now = time.time_ns() // 1_000_000
            header = {"type": "head", "composerId": session, "name": title, "createdAt": now,
                      "lastUpdatedAt": now, "unifiedMode": "agent"}
            if binding:
                header["workspaceIdentifier"] = binding
            db.execute("INSERT OR ABORT INTO composerHeaders (composerId,workspaceId,createdAt,"
                       "lastUpdatedAt,isArchived,isSubagent,recency,checkpointAt,value) "
                       "VALUES (?,?,?,?,0,0,?,0,?)", (session, workspace, now, now, now, json.dumps(header)))
            composer = {**header, "status": "completed", "fullConversationHeadersOnly": [],
                        "conversationMap": {}, "conversationState": initial.hex()}
            db.execute("INSERT OR ABORT INTO cursorDiskKV (key,value) VALUES (?,?)",
                       ("composerData:" + session, json.dumps(composer)))
            if summary_blob is not None:
                key = "agentKv:blob:" + summary_digest.hex()
                existing_blob = db.execute("SELECT value FROM cursorDiskKV WHERE key=?", (key,)).fetchone()
                if existing_blob is None:
                    db.execute("INSERT OR ABORT INTO cursorDiskKV (key,value) VALUES (?,?)", (key, summary_blob))
                elif payload(existing_blob[0]) != summary_blob:
                    raise ValueError("IDE 已有同名摘要记录的内容不符，未写入")
            if pairs:
                _append(db, session, pairs)
        raw, _, branch_project = _snapshot(home, session, db)
        _, records, opaque, invalid = CursorHistory.parse(raw, session)
        summary_count = 1 if summary is not None else 0
        if (not branch_project or branch_project.resolve() != project or invalid or opaque
                or decode_head(_composer(db, session)["conversationState"]) != expected
                or [r["id"] for r in records[summary_count:]] != [b["bubbleId"] for b in bubbles]
                or [(r["role"], r["text"]) for r in records] != [(r["role"], r["text"]) for r in rows]):
            raise ValueError("IDE 的项目、会话状态或正文不符，未覆盖已有记录")
    return session, home / DB


def prepare_import(home, project):
    """Read-only preflight for an isolated, idle profile bound to this project."""
    if not independent(home):
        raise ValueError("请用 --target-home 指定独立的 Grok Build IDE 配置")
    home = Path(home).expanduser().resolve()
    project = Path(project).expanduser().resolve(strict=True)
    if not project.is_dir():
        raise ValueError("Grok Build IDE 项目目录不存在")
    ensure_closed(home)
    database = home / DB
    if database.is_symlink() or not database.is_file() or database.stat().st_nlink != 1:
        raise ValueError("Grok Build IDE 配置缺少独立的本地数据库")
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        db.execute("BEGIN")
        required = {
            "composerHeaders": {"composerId", "workspaceId", "value", *_COLUMNS},
            "cursorDiskKV": {"key", "value"},
        }
        for name, columns in required.items():
            present = {column[1] for column in db.execute(f"PRAGMA table_info({name})")}
            if not columns.issubset(present):
                raise ValueError("Grok Build IDE 数据库结构不受支持")
        _workspace(home, project)
        db.rollback()


def branch(home, source, rows, project, identity):
    origin = source["native_session_id"]
    return import_rows(home, project, source["records"] + rows, identity,
                       "MindSkiff branch " + origin, origin=origin)

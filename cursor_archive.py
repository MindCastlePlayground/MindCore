"""Recover a Grok Build IDE chat in a fresh profile, keeping native IDs and bytes."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from io import BytesIO
from pathlib import Path

from cursor_history import CursorHistory
from cursor_state import collect, workspace_key


ASSET = "cursor-state.zip"
_COLUMNS = ("createdAt", "lastUpdatedAt", "isArchived", "isSubagent", "recency",
            "checkpointAt", "subagentTypeName")


def capture_state(connection, manifest, composer, bubbles, assets):
    """Use the same SQLite read transaction as the v1 archive of messages."""
    def lookup(digest):
        row = connection.execute("SELECT value FROM cursorDiskKV WHERE key = ?",
                                 ("agentKv:blob:" + digest,)).fetchone()
        return row[0] if row else None

    heads = [json.loads(raw).get("conversationState") for _, raw in bubbles.values()]
    blobs, issues = collect(composer.get("conversationState"), heads, lookup)
    columns = {row[1] for row in connection.execute("PRAGMA table_info(composerHeaders)")}
    selected = [key for key in _COLUMNS if key in columns]
    fields = {}
    if selected:
        row = connection.execute("SELECT " + ",".join(selected) +
                                 " FROM composerHeaders WHERE composerId = ?",
                                 (manifest["composer_id"],)).fetchone()
        fields = dict(zip(selected, row))
    if len(selected) != len(_COLUMNS):
        issues["incomplete-header"] = 1
    if (composer.get("status") == "generating" or composer.get("generatingBubbleIds")
            or composer.get("unfinishedRunAt") is not None):
        issues["unsettled"] = 1
    index = {"version": 1, "session": manifest["composer_id"], "header": fields,
             "issues": issues, "blobs": {key: "text" if isinstance(value, str) else "blob"
                                         for key, value in sorted(blobs.items())}}
    stream = BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        CursorHistory._write_member(archive, "index.json", json.dumps(index, sort_keys=True).encode())
        for digest in sorted(blobs):
            raw = blobs[digest]
            CursorHistory._write_member(archive, digest, raw.encode() if isinstance(raw, str) else raw)
    assets[ASSET] = stream.getvalue()


def state_report(assets):
    with zipfile.ZipFile(BytesIO(assets[ASSET])) as archive:
        index = json.loads(archive.read("index.json"))
    return {"blobCount": len(index["blobs"]), "issues": index["issues"]}


def _rebuild(path, native, state, session, workspace):
    with zipfile.ZipFile(BytesIO(native)) as records, zipfile.ZipFile(BytesIO(state)) as archive:
        index = json.loads(archive.read("index.json"))
        if index["version"] != 1 or index["session"] != session or index["issues"]:
            raise ValueError("Grok Build 原生状态不完整或不属于此会话，无法恢复")
        meta = json.loads(records.read(CursorHistory._MANIFEST))
        header = records.read(CursorHistory._HEADER).decode()
        composer = records.read(CursorHistory._COMPOSER).decode()
        path.parent.mkdir(parents=True)
        if workspace is not None:
            if not workspace_key(meta["workspace_id"]):
                raise ValueError("Grok Build 工作区 ID 无效")
            directory = path.parent.parent / "workspaceStorage" / meta["workspace_id"]
            directory.mkdir(parents=True)
            (directory / "workspace.json").write_bytes(workspace)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE ItemTable (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
            db.execute("CREATE TABLE cursorDiskKV (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
            db.execute("CREATE TABLE composerHeaders (composerId TEXT PRIMARY KEY, workspaceId TEXT, "
                       "createdAt INTEGER, lastUpdatedAt INTEGER, isArchived INTEGER, isSubagent INTEGER, "
                       "recency INTEGER, checkpointAt INTEGER, subagentTypeName TEXT, value TEXT)")
            fields = [index["header"][name] for name in _COLUMNS]
            db.execute("INSERT INTO composerHeaders VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (session, meta["workspace_id"], *fields, header))
            insert = "INSERT OR ABORT INTO cursorDiskKV VALUES (?, ?)"
            db.execute(insert, ("composerData:" + session, composer))
            for item in meta["bubbles"]:
                key = item["key"]
                if key not in {f"bubbleId:{owner}:{item['bubble_id']}"
                               for owner in (session, meta["workspace_id"])}:
                    raise ValueError("Grok Build 消息所属会话不一致")
                db.execute(insert, (key, records.read(item["entry"]).decode()))
            for digest, storage in index["blobs"].items():
                value = archive.read(digest)
                db.execute(insert, ("agentKv:blob:" + digest, value.decode() if storage == "text" else value))


def restore(snapshot, target):
    from session_flow import SessionFlow

    snapshot, target = Path(snapshot), Path(target).expanduser()
    data = SessionFlow.verify(snapshot)
    if data["provider"] != "grok-ide" or data["invalid_lines"]:
        raise ValueError("需要可完整读取的 Grok Build IDE 迁出快照")
    entries = {item["path"]: item for item in data.get("owned_assets", [])}
    if ASSET not in entries:
        raise ValueError("此快照仅包含 IDE 正文记录，缺少原生状态。请按原会话 ID 重新迁出")
    native = snapshot.with_name(data["raw_file"]).read_bytes()
    saved = {name: (snapshot.parent / "assets" / name).read_bytes()
             for name in (ASSET, "workspace.json") if name in entries}
    if (hashlib.sha256(native).hexdigest() != data["raw_sha256"]
            or any(hashlib.sha256(raw).hexdigest() != entries[key]["sha256"] for key, raw in saved.items())):
        raise ValueError("恢复期间快照已更改")
    if target.is_symlink() or target.exists():
        raise FileExistsError("请指定尚不存在的独立用户数据目录，不能覆盖已有配置")
    target = target.resolve()
    if os.environ.get("APPDATA") and target.is_relative_to((Path(os.environ["APPDATA"]) / "Cursor").resolve()):
        raise ValueError("不能恢复到 Grok Build 日常配置")
    session = data["native_session_id"]
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".restore-") as folder:
        profile = Path(folder) / "profile"
        database = profile / "User" / "globalStorage" / "state.vscdb"
        try:
            _rebuild(database, native, saved[ASSET], session, saved.get("workspace.json"))
        except (zipfile.BadZipFile, KeyError, TypeError, UnicodeError) as exc:
            raise ValueError("Grok Build 原生状态包无效") from exc
        # Re-traverse from the actual restored roots. Unreferenced injected rows,
        # bad hashes, missing references or changed records must not be published.
        assets = {}
        restored, _, _ = CursorHistory.source(profile, session, assets=assets)
        if restored != native or assets != saved or state_report(assets)["issues"]:
            raise ValueError("恢复后会话或关联记录与迁出快照不符")
        profile.rename(target)
    return session

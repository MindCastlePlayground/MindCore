"""Offline Agent Host v2 sessions for the Agents Window in Grok Build 3.33.23."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import struct
import tempfile
import time
import uuid
from contextlib import closing, contextmanager
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from cursor_state import _children, _varint
from cursor_turns import _bytes_field, _row_text, append_turns, text_field
from grok_agents_history import GrokAgentsHistory as History


MANIFEST = "agentHost:sessionManifest"
LISTING = "agentHost:listingProjection"
FLOOR = "agentHost:readerFloor"
STORE = Path("agent-host-daemon")
SESSIONS = STORE / "sessions"
DATABASE = "session.sqlite"
METADATA = "meta.json"


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def independent(home):
    if not home:
        return False
    home = Path(home).expanduser().resolve()
    daily = [Path.home() / ".grok"]
    if os.environ.get("GROK_HOME"):
        daily.append(Path(os.environ["GROK_HOME"]).expanduser())
    return (not any(home.is_relative_to(p.resolve()) for p in daily)
            and (not home.exists() or home.is_dir())
            and (home / SESSIONS).resolve() == home / SESSIONS)


def _directory(home, session=None):
    if not independent(home):
        raise ValueError("Agents Window 需要已关闭的独立配置，不能写入日常目录")
    base = Path(home).expanduser().resolve() / STORE
    folder = base if session is None else base / "sessions" / History._safe_session_id(session)
    if folder.resolve() != folder or (folder.exists() and not folder.is_dir()):
        raise ValueError("Agents Window 会话目录无效")
    for directory, db in ((base, "data.sqlite"), (folder, DATABASE)):
        for name in ("daemon.lock", "code.lock", "SingletonLock", db + ".lock", db + "-wal", db + "-journal"):
            path = directory / name
            if path.is_symlink() or (path.exists() and (not name.endswith(("-wal", "-journal"))
                                                     or not path.is_file() or path.stat().st_nlink != 1
                                                     or path.stat().st_size)):
                raise ValueError("Agents Window 正在运行或有未合并的日志，请先退出")
        for name in (db, db + "-shm", METADATA):
            path = directory / name
            if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
                raise ValueError("Agents Window 配置包含链接或异常文件")
    if session is not None and folder.exists():
        allowed = {DATABASE, METADATA, DATABASE + "-wal", DATABASE + "-shm", DATABASE + "-journal"}
        if any(item.name not in allowed for item in folder.iterdir()):
            raise ValueError("Agents Window 存在未识别的会话文件，只能迁出")
    return folder


def _schema(db):
    for name in ("ItemTable", "cursorDiskKV"):
        db.execute(f"CREATE TABLE {name} (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")


def _item(db, key):
    row = db.execute("SELECT value FROM ItemTable WHERE key=?", (key,)).fetchone()
    if row is None:
        return None
    return History._json_object(row[0], "session index")


def _put(db, key, value):
    db.execute("INSERT OR REPLACE INTO ItemTable VALUES (?,?)", (key, _json(value)))


@contextmanager
def _exclusive(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN EXCLUSIVE")
        if db.execute("SELECT 1 FROM sqlite_master WHERE type IN ('trigger','view')").fetchone():
            raise ValueError("Agents Window 数据库结构不受支持")
        yield db
        db.commit()


@contextmanager
def _profile(home, *, create=False):
    directory = _directory(home)
    path = directory / "data.sqlite"
    if not path.exists() and create:
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=directory) as stage:
            fresh = Path(stage) / path.name
            with closing(sqlite3.connect(fresh)) as db, db:
                _schema(db)
                _put(db, FLOOR, {"layoutRevision": 1, "writtenAtMs": time.time_ns() // 1_000_000})
            os.link(fresh, path)
    if not path.is_file():
        raise ValueError("Agents Window 缺少独立配置的版本信息")
    with _exclusive(path) as db:
        if (_item(db, FLOOR) or {}).get("layoutRevision") != 1:
            raise ValueError("Agents Window 存储版本不兼容")
        yield


def prepare_import(home):
    """Reject occupied or incompatible destinations before billing for a summary."""
    directory = _directory(home)
    if directory.exists() and any(directory.iterdir()):
        with _profile(home):
            pass


def _root_bytes(header, scalars):
    raw = _json(header).encode()
    return struct.pack("<I", len(raw)) + raw + scalars


def _fields(data):
    """Keep opaque scalar fields verbatim while inserting the host's list fields."""
    pos = 0
    while pos < len(data):
        start = pos
        tag, pos = _varint(data, pos)
        number, wire = divmod(tag, 8)
        if wire == 0:
            _, pos = _varint(data, pos)
        elif wire == 2:
            length, pos = _varint(data, pos)
            pos += length
        elif wire in (1, 5):
            pos += 8 if wire == 1 else 4
        else:
            raise ValueError("Agents Window 原生字段无法解析")
        if number == 0 or pos > len(data):
            raise ValueError("Agents Window 原生字段损坏")
        yield number, data[start:pos]


def _materialize(scalars, prompts, turns, archives):
    fields = list(_fields(scalars))
    if any(n in (1, 8, 13) for n, _ in fields):
        raise ValueError("Agents Window 消息列表与状态字段冲突")
    for number, values in ((1, prompts), (8, turns), (13, archives)):
        fields.extend((number, _bytes_field(number, value)) for value in values)
    return b"".join(raw for _, raw in sorted(fields, key=lambda f: f[0]))


def _list(db, name, interval):
    start, end = interval
    rows = db.execute("SELECT key,value FROM cursorDiskKV WHERE key>=? AND key<? ORDER BY key",
                      (f"agentHost:{name}:{start:012d}", f"agentHost:{name}:{end:012d}"))
    values = []
    for index, (key, value) in enumerate(rows, start):
        if key != f"agentHost:{name}:{index:012d}" or not isinstance(value, bytes) or len(value) != 32:
            raise ValueError("Agents Window 消息或轮次索引异常")
        values.append(value)
    if len(values) != end - start:
        raise ValueError("Agents Window 消息或轮次索引不完整")
    return values


def _verify_references(db, state):
    """Check nested turn/step blobs and the host's prior-state references."""
    seen = set()
    stack = [("state", state)]
    while stack:
        name, value = stack.pop()
        if name.startswith("*"):
            if len(value) != 32:
                raise ValueError("Agents Window 原生引用长度异常")
            if (name, value) in seen:
                continue
            seen.add((name, value))
            digest = value.hex()
            if name == "*state":
                # A migrated IDE structure can point to an equivalent host
                # layout. The native converter marks such anchors exact=false.
                anchor = _item(db, "agentHost:anchor:" + digest)
                if anchor is not None:
                    root_id = anchor.get("rootBlobIdHex")
                    root = History._blob_row(db, root_id)
                    if (anchor.get("kind") != "layout" or type(anchor.get("exact")) is not bool
                            or not root or _digest(root) != root_id):
                        raise ValueError("Agents Window 历史状态引用损坏")
                    History._decode_root(root)
                    end = 4 + struct.unpack_from("<I", root)[0]
                    if anchor["exact"] and json.loads(root[4:end]).get("structureId") != digest:
                        raise ValueError("Agents Window 历史状态标识不匹配")
                    continue
            value = History._blob_row(db, digest)
            if value is None or _digest(value) != digest:
                raise ValueError("Agents Window 引用内容已改变")
            name = name[1:]
        if name != "raw":
            stack.extend(_children(name, value))


def _state(db, meta):
    manifest = _item(db, MANIFEST)
    if (not manifest or manifest.get("manifestVersion") != 2 or meta.get("schemaVersion") != 1
            or manifest.get("origin") not in ("host-native", "migrated-from-renderer-cas")
            or any(meta.get(k) != manifest.get(k) for k in ("sessionId", "latestRootBlobIdHex", "origin", "createdAtMs"))):
        raise ValueError("Agents Window 元数据与原生会话不符")
    digest = manifest.get("latestRootBlobIdHex")
    if not isinstance(digest, str) or not History._BLOB_ID.fullmatch(digest):
        raise ValueError("Agents Window 缺少有效的根状态标识")
    root = History._blob_row(db, digest)
    if not root or _digest(root) != digest:
        raise ValueError("Agents Window 原生状态校验失败")
    History._decode_root(root)
    offset = 4 + struct.unpack_from("<I", root)[0]
    header, scalars = json.loads(root[4:offset]), root[offset:]
    if (header.get("structureId") != manifest.get("latestStructureIdHex")
            or header.get("epoch", 0) != manifest.get("conversionEpoch", 0)
            or manifest.get("listHeads") != _heads(header)):
        raise ValueError("Agents Window 原生列表头不一致")
    prompts = [bytes.fromhex(v) for v in header["promptPrefix"] + header["summarySlot"]]
    prompts.extend(_list(db, "prompt", header["body"]))
    turns = _list(db, "turns", header["turns"])
    if header.get("lastTurn"):
        turns.append(bytes.fromhex(header["lastTurn"]))
    archives = [bytes.fromhex(i) for i in History._read_archive_ids(db, header["archives"])]
    if any(number == 4 for number, _ in _fields(scalars)):
        raise ValueError("Agents Window 仍有未完成的工具调用")
    state = _materialize(scalars, prompts, turns, archives)
    _verify_references(db, state)
    if _digest(state) != header.get("structureId"):
        raise ValueError("Agents Window 消息顺序或状态校验失败")
    return manifest, header, scalars, prompts, turns, archives


def _heads(header):
    return {"turns": header["turns"][1], "prompt": header["body"][1], "archives": header["archives"][1]}


def _insert(db, key, value):
    existing = db.execute("SELECT value FROM cursorDiskKV WHERE key=?", (key,)).fetchone()
    if existing is None:
        db.execute("INSERT OR ABORT INTO cursorDiskKV VALUES (?,?)", (key, value))
    elif not key.startswith("agentKv:blob:") or value != existing[0]:
        raise ValueError("Agents Window 已有同名记录，停止写入")


def _save(db, header, scalars):
    raw = _root_bytes(header, scalars)
    digest = _digest(raw)
    _insert(db, "agentKv:blob:" + digest, raw)
    return digest


def _check_pairs(rows):
    if (not rows or len(rows) % 2 or any(not isinstance(r, dict) or r.get("kind", "message") != "message"
                                         or r.get("role") != ("user", "assistant")[i % 2]
                                         for i, r in enumerate(rows))):
        raise ValueError("Agents Window 仅允许开头一条摘要，其余内容须为完整公开问答")
    for index, row in enumerate(rows):
        _row_text(row, index)


def _extend(db, meta, rows):
    _check_pairs(rows)
    manifest, header, scalar, prompts, turns, archives = _state(db, meta)
    for index in range(0, len(rows), 2):
        # The user record points to the state immediately before its turn.
        prior = _materialize(scalar, prompts, turns, archives)
        key = "agentHost:anchor:" + header["structureId"]
        anchor = {"rootBlobIdHex": meta["latestRootBlobIdHex"], "kind": "layout", "exact": True}
        if _item(db, key) not in (None, anchor):
            raise ValueError("Agents Window 既有轮次的引用不一致")
        _put(db, key, anchor)
        extended, _, blobs = append_turns(prior, meta["sessionId"], rows[index:index + 2])
        # Each turn is one turn reference and two separately addressed prompt messages.
        refs = list(_children("state", extended[len(prior):]))
        if [name for name, _ in refs] != ["*raw", "*raw", "*turn"]:
            raise ValueError("Agents Window 新增轮次缺少消息引用")
        pair = [refs[0][1], refs[1][1]]
        turn = refs[2][1]
        for digest, raw in blobs.items():
            if raw != prior:
                _insert(db, "agentKv:blob:" + digest, raw)
        for value in pair:
            _insert(db, f"agentHost:prompt:{header['body'][1]:012d}", value)
            header["body"][1] += 1
            prompts.append(value)
        if header.get("lastTurn"):
            _insert(db, f"agentHost:turns:{header['turns'][1]:012d}", turns[-1])
            header["turns"][1] += 1
        turns.append(turn)
        header["lastTurn"] = turn.hex()
        header["structureId"] = _digest(_materialize(scalar, prompts, turns, archives))
        meta["latestRootBlobIdHex"] = _save(db, header, scalar)
    manifest.update(latestRootBlobIdHex=meta["latestRootBlobIdHex"], listHeads=_heads(header),
                    latestStructureIdHex=header["structureId"])
    _put(db, MANIFEST, manifest)
    _state(db, meta)


def _new_session(folder, session, project, title, rows, summary):
    now = time.time_ns() // 1_000_000
    scalars = text_field(9, project.as_uri())
    empty = {"version": 1, "promptPrefix": [], "summarySlot": [], "body": [0, 0], "turns": [0, 0],
             "archives": [0, 0], "structureId": _digest(scalars)}
    with closing(sqlite3.connect(folder / DATABASE)) as db, db:
        _schema(db)
        if summary is not None:
            raw = _json(History.summary_message(summary)).encode()
            digest = _digest(raw)
            _insert(db, "agentKv:blob:" + digest, raw)
            empty["summarySlot"] = [digest]
            empty["structureId"] = _digest(_materialize(scalars, [bytes.fromhex(digest)], [], []))
        shared = {"sessionId": session, "origin": "host-native", "createdAtMs": now,
                  "latestRootBlobIdHex": _save(db, empty, scalars)}
        _put(db, MANIFEST, {"manifestVersion": 2, **shared, "migratedBlobCount": 0,
                           "listHeads": _heads(empty), "latestStructureIdHex": empty["structureId"]})
        _put(db, LISTING, {"title": title})
        meta = {"schemaVersion": 1, **shared, "title": title, "isArchived": False, "workspacePaths": [str(project)]}
        if rows:
            _extend(db, meta, rows)
    (folder / METADATA).write_text(_json(meta), encoding="utf-8")


def _meta(folder):
    meta = History._json_object((folder / METADATA).read_bytes(), "metadata")
    if meta.get("sessionId") != folder.name or meta.get("isArchived") is not False:
        raise ValueError("Agents Window 会话 ID 不符或已归档")
    return meta


def _inspect(folder):
    meta = _meta(folder)
    path = folder / DATABASE
    with closing(sqlite3.connect(path.as_uri() + "?immutable=1", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("SELECT 1 FROM sqlite_master WHERE type IN ('trigger','view')").fetchone():
            raise ValueError("Agents Window 数据库结构不受支持")
        _state(db, meta)
    return meta


def state_report(home, session):
    if not independent(home):
        return {"issues": {"read-only": 1}}
    try:
        folder = _directory(home, session)
        with _profile(home):
            _inspect(folder)
    except (ValueError, OSError, KeyError, sqlite3.Error, TypeError):
        return {"issues": {"unavailable-native-state": 1}}
    return {"issues": {}}


def _assert_match(folder, session, project, rows):
    meta = _inspect(folder)
    if History._workspace_paths(meta) != [project]:
        raise ValueError("Agents Window 已有会话属于其他项目")
    _, saved, _, invalid = History._parse_database(folder / DATABASE, session, meta)
    if invalid or [(r["role"], r["text"]) for r in saved] != [(r["role"], r["text"]) for r in rows]:
        raise ValueError("Agents Window 已有会话内容不同，不覆盖已有记录")


def import_rows(home, project, rows, identity, title):
    summary, pairs = None, rows
    if rows and isinstance(rows[0], dict) and rows[0].get("kind") == "compact":
        summary, pairs = rows[0].get("text"), rows[1:]
        if (set(rows[0]) != {"id", "kind", "role", "text"} or rows[0]["role"] is not None
                or not isinstance(summary, str) or not summary.strip()):
            raise ValueError("Agents Window 需要非空的纯文本摘要")
    if pairs or summary is None:
        _check_pairs(pairs)
    project = Path(project).resolve(strict=True)
    if not project.is_dir():
        raise ValueError("Agents Window 项目目录不存在")
    session = str(uuid.uuid5(uuid.NAMESPACE_URL, "mindcore:grok-agents:" + identity))
    folder = _directory(home, session)
    with _profile(home, create=True):
        if folder.exists():
            _assert_match(folder, session, project, rows)
        else:
            folder.parent.mkdir(exist_ok=True)
            with tempfile.TemporaryDirectory(dir=folder.parent.parent) as stage:
                fresh = Path(stage) / session
                fresh.mkdir()
                _new_session(fresh, session, project, title, pairs, summary)
                _assert_match(fresh, session, project, rows)
                fresh.rename(folder)
    return session, folder


def target_history(home, session, project):
    folder = _directory(home, session)
    with _profile(home):
        meta = _inspect(folder)
        raw, located, _ = History.source(Path(home), session)
        if located is None or located.resolve() != project or History._workspace_paths(meta) != [located]:
            raise ValueError("Agents Window 目标项目与迁入记录不一致")
    return raw


def _contents(db):
    return [db.execute(f"SELECT key, value FROM {table} ORDER BY key").fetchall()
            for table in ("ItemTable", "cursorDiskKV")]


def _pending(db, meta, original, rows, stage):
    # Rebuild each already accepted pair from the departure snapshot. Include
    # metadata and every opaque blob in the comparison, not just public text.
    with ZipFile(BytesIO(original)) as archive:
        previous = History._json_object(archive.read("native/session.json"), "metadata")
        path = stage / DATABASE
        path.write_bytes(archive.read("native/session.sqlite"))
        if "native/session.sqlite-wal" in archive.namelist() and archive.getinfo("native/session.sqlite-wal").file_size:
            raise ValueError("Agents Window 原快照含未合并的日志")
    with closing(sqlite3.connect(path)) as expected:
        expected.execute("PRAGMA trusted_schema=OFF")
        if expected.execute("SELECT 1 FROM sqlite_master WHERE type IN ('trigger','view')").fetchone():
            raise ValueError("Agents Window 快照结构不受支持")
        _, head, *_ = _state(expected, previous)
        count = _item(db, MANIFEST)["listHeads"]["prompt"] - head["body"][1]
        if not 0 <= count <= len(rows) or count % 2:
            raise ValueError("Agents Window 原会话已有其他新增记录")
        if count:
            _extend(expected, previous, rows[:count])
        if previous != meta or _contents(expected) != _contents(db):
            raise ValueError("Agents Window 原会话或私有记录已变化，停止追加")
    return rows[count:]


def _replace_meta(folder, data):
    with tempfile.TemporaryDirectory(dir=folder.parent.parent) as stage:
        path = Path(stage) / METADATA
        path.write_bytes(data)
        os.replace(path, folder / METADATA)


def append_rows(home, session, rows, *, original=None, run=None):
    _check_pairs(rows)
    folder = _directory(home, session)
    path = folder / DATABASE
    with _profile(home):
        # Windows locks the WAL shared-memory file during BEGIN EXCLUSIVE.
        # Capture first, then verify the backup against the locked database.
        backup = History.source(Path(home), session)[0] if original is not None else None
        replaced = False
        try:
            with _exclusive(path) as db:
                meta = _meta(folder)
                _state(db, meta)
                before = (folder / METADATA).read_bytes()
                if original is not None:
                    with tempfile.TemporaryDirectory(dir=run) as temp:
                        rows = _pending(db, meta, original, rows, Path(temp))
                        if not rows:
                            return path
                        _pending(db, meta, backup, [], Path(temp))
                    (run / "original-grok-agents.zip").write_bytes(backup)
                _extend(db, meta, rows)
                if before != (folder / METADATA).read_bytes():
                    raise ValueError("Agents Window 元数据在回迁时已变化")
                _replace_meta(folder, _json(meta).encode())
                replaced = True
        except BaseException:
            if replaced:
                _replace_meta(folder, before)
            raise
    return path


def return_original(path, original, session, rows, run):
    path = Path(path).expanduser().absolute()
    if len(path.parents) < 4:
        raise ValueError("Agents Window 路径无效")
    home = path.parents[3]
    if path != _directory(home, session) / DATABASE:
        raise ValueError("Agents Window 会话路径与原 ID 不符")
    return append_rows(home, session, rows, original=original, run=run)


def restore(snapshot, target):
    """Restore just this session. Do not copy account data or live SQLite locks."""
    from session_flow import SessionFlow

    snapshot, target = Path(snapshot), Path(target).expanduser()
    data = SessionFlow.verify(snapshot)
    if data["provider"] != "grok-agents" or data["invalid_lines"]:
        raise ValueError("需要可完整读取的 Agents Window 迁出快照")
    session = History._safe_session_id(data["native_session_id"])
    raw = snapshot.with_name(data["raw_file"]).read_bytes()
    if _digest(raw) != data["raw_sha256"]:
        raise ValueError("恢复期间快照已更改")
    if target.is_symlink() or target.exists() or not independent(target):
        raise ValueError("请指定尚不存在的独立目录，不能覆盖已有配置或写入日常目录")
    target = target.resolve()
    with ZipFile(BytesIO(raw)) as archive:
        allowed = {"snapshot.json", "native/session.sqlite", "native/session.json",
                   "native/session.sqlite-wal", "native/session.sqlite-shm"}
        if set(archive.namelist()) - allowed or ("native/session.sqlite-wal" in archive.namelist()
                and archive.getinfo("native/session.sqlite-wal").file_size):
            raise ValueError("快照含未合并日志或其他会话文件，不能独立恢复")
        database, metadata = archive.read("native/session.sqlite"), archive.read("native/session.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".restore-") as stage:
        home = Path(stage) / "profile"
        with _profile(home, create=True):
            folder = _directory(home, session)
            folder.mkdir(parents=True)
            (folder / DATABASE).write_bytes(database)
            (folder / METADATA).write_bytes(metadata)
            _inspect(folder)
            restored = History.source(home, session)[0]
            with ZipFile(BytesIO(restored)) as archive:
                if (archive.read("native/session.sqlite") != database
                        or archive.read("native/session.json") != metadata):
                    raise ValueError("恢复后原生会话与迁出快照不符")
        home.rename(target)
    return session

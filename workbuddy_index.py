"""Explicit registration of one completed transcript in an offline WorkBuddy 5.4.4 profile."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import time

from workbuddy_history import WorkBuddyHistory


def register(home, session, reference, title=None):
    home = WorkBuddyHistory.writable_home(home)
    db = home / "workbuddy.db"
    if (not db.is_file() or db.resolve() != db or db.stat().st_nlink != 1
            or any(Path(str(db) + suffix).exists() for suffix in ("-wal", "-shm", "-journal"))):
        raise ValueError("请使用已关闭的 WorkBuddy 独立配置，保留未合并的数据库日志")
    if session == reference:
        raise ValueError("请选择同项目已有的另一条 WorkBuddy 会话作为登记依据")
    raw, project, _ = WorkBuddyHistory.source(home, session)
    _, origin, _ = WorkBuddyHistory.source(home, reference)
    if (not project.is_dir() or project.resolve() != origin.resolve()
            or any(WorkBuddyHistory.path(home, sid).parent.name != WorkBuddyHistory.slug(project)
                   for sid in (session, reference))):
        raise ValueError("WorkBuddy 两条会话必须位于同一项目")
    items = [json.loads(line) for line in raw.splitlines() if line.strip()]
    messages = [item for item in items if item["type"] == "message"]
    last = messages[-1]
    if last["role"] != "assistant" or last.get("status") != "completed":
        raise ValueError("仅可登记有完整末轮回答的 WorkBuddy 会话")
    # The desktop reads the owner from sessions. Never create an ownerless row,
    # copy another session's permissions, or replace an existing desktop entry.
    with closing(sqlite3.connect(db.as_uri() + "?mode=rw", uri=True, timeout=0)) as connection:
        connection.execute("PRAGMA trusted_schema=OFF")
        connection.execute("BEGIN IMMEDIATE")
        if (not connection.execute("SELECT 1 FROM sqlite_master WHERE name='sessions' AND type='table'").fetchone()
                or connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE tbl_name='sessions' AND type='trigger'").fetchone()):
            raise ValueError("WorkBuddy 索引结构不兼容")
        row = connection.execute(
            "SELECT cwd,user_id,project_id FROM sessions WHERE id=? AND deleted_at IS NULL "
            "AND is_playground=0 AND COALESCE(is_background_automation,0)=0", (reference,)).fetchone()
        if (not row or Path(row[0]).resolve() != project.resolve()
                or not isinstance(row[1], str) or not row[1].strip()):
            raise ValueError("WorkBuddy 参考会话缺少有效的项目或账号归属")
        cwd, owner, project_id = row
        previous = connection.execute(
            "SELECT cwd,user_id,project_id,deleted_at FROM sessions WHERE id=?", (session,)).fetchone()
        if previous:
            if previous != (cwd, owner, project_id, None):
                raise ValueError("WorkBuddy 目标 ID 已有其他归属或已删除，不覆盖")
            return False
        if WorkBuddyHistory.path(home, session).read_bytes() != raw:
            raise ValueError("WorkBuddy 仍在更新会话，请关闭后重试")
        now = int(time.time() * 1000)
        connection.execute(
            "INSERT INTO sessions (id,cwd,user_id,project_id,title,status,created_at,updated_at,"
            "last_activity_at,is_playground) VALUES (?,?,?,?,?,'Completed',?,?,?,0)",
            (session, cwd, owner, project_id, title or "MindSkiff " + session[:8],
             min(messages[0]["timestamp"], now), now, now))
        connection.commit()
        return True

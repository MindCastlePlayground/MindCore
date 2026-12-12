"""Synthetic, account-bound WorkBuddy index registration tests."""

from contextlib import closing
import sqlite3

import pytest

from workbuddy_history import WorkBuddyHistory
from workbuddy_index import register


def seed(home, project, identity):
    rows = [{"kind": "message", "role": "user", "text": "Synthetic question"},
            {"kind": "message", "role": "assistant", "text": "Synthetic answer"}]
    return WorkBuddyHistory.import_rows(home, project, rows, identity, "fixture")


def test_workbuddy_index_preserves_ownership_and_transcripts(tmp_path):
    home = tmp_path / ".workbuddy"
    reference, src = seed(home, tmp_path, "original")
    session, dest = seed(home, tmp_path, "destination")
    before = (src.read_bytes(), dest.read_bytes())
    db = home / "workbuddy.db"
    with closing(sqlite3.connect(db)) as c:
        c.execute("""CREATE TABLE sessions(
          id TEXT PRIMARY KEY, cwd TEXT NOT NULL, user_id TEXT NOT NULL,
          project_id TEXT, title TEXT, status TEXT NOT NULL, created_at INTEGER NOT NULL,
          updated_at INTEGER NOT NULL, last_activity_at INTEGER, deleted_at INTEGER,
          is_playground INTEGER NOT NULL DEFAULT 0, is_background_automation INTEGER, permission_mode TEXT)""")
        c.execute("""INSERT INTO sessions(id,cwd,user_id,project_id,status,created_at,updated_at,permission_mode)
                     VALUES (?,?,'','test-project','Completed',1,2,'test-mode')""", (reference, str(tmp_path)))
        c.commit()
        with pytest.raises(ValueError):
            register(home, session, reference)
        c.execute("UPDATE sessions SET user_id='synthetic-owner'")
        c.commit()
        assert register(home, session, reference, "Test")
        assert not register(home, session, reference, "Do not change the title")
        assert c.execute("SELECT user_id,project_id,title,permission_mode FROM sessions WHERE id=?",
                         (session,)).fetchone() == ("synthetic-owner", "test-project", "Test", None)
        assert (src.read_bytes(), dest.read_bytes()) == before
        c.execute("UPDATE sessions SET user_id='other-owner' WHERE id=?", (session,))
        c.commit()
        with pytest.raises(ValueError, match="已有其他归属"):
            register(home, session, reference)
        c.execute("UPDATE sessions SET user_id='synthetic-owner' WHERE id=?", (session,))
        c.execute("UPDATE sessions SET deleted_at=2 WHERE id=?", (session,))
        c.commit()
        with pytest.raises(ValueError):
            register(home, session, reference)
        other = tmp_path / "elsewhere"
        other.mkdir()
        another, _ = seed(home, other, "unrelated")
        with pytest.raises(ValueError):
            register(home, another, reference)
        assert c.execute("SELECT count(*) FROM sessions").fetchone()[0] == 2

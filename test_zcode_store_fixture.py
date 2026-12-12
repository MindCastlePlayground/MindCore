"""Create isolated ZCode 0.16.9 stores for migration tests."""

import sqlite3
from contextlib import closing
from pathlib import Path


def init_zcode_home(home):
    """Initialize the synthetic native store and return its database path."""
    database = Path(home) / "cli" / "db" / "db.sqlite"
    database.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.executescript("""
        PRAGMA foreign_keys = ON;
        CREATE TABLE IF NOT EXISTS session (
          id text primary key, project_id text not null, workspace_id text, parent_id text,
          slug text not null, directory text not null, path text, title text not null,
          version text not null, share_url text, summary_additions integer, summary_deletions integer,
          summary_files integer, summary_diffs text, revert text, permission text,
          time_created integer not null, time_updated integer not null, time_compacting integer,
          time_archived integer, task_type text not null default 'interactive',
          title_source text not null default 'first_input'
            check(title_source in ('default', 'first_input', 'generated', 'custom')),
          title_message_id text, time_title_updated integer, trace_id text
        );
        CREATE TABLE IF NOT EXISTS message (
          id text primary key, session_id text not null references session(id) on delete cascade,
          time_created integer not null, time_updated integer not null, data text not null,
          sequence integer
        );
        CREATE TABLE IF NOT EXISTS part (
          id text primary key, message_id text not null references message(id) on delete cascade,
          session_id text not null, time_created integer not null, time_updated integer not null,
          data text not null, sequence integer
        );
        CREATE TABLE IF NOT EXISTS session_entry (
          id text primary key, session_id text not null references session(id) on delete cascade,
          type text not null, time_created integer not null, time_updated integer not null,
          data text not null
        );
        """)
    return database

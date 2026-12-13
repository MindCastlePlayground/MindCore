"""Isolated native source fixtures for receipt-bound continuation tests."""

from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess

from agent_matrix import READ_ONLY
from agy_session import AgySession
from compact_matrix_fixtures import isolate, seed
from opencode_session import OpenCodeSession
from session_flow import SessionFlow
from test_compact_matrix import invoke
from test_cursor_inbound import _read_return_history, _return_alias
from test_roundtrip_matrix import receipt, verify_opencode_queue
from test_transfer_matrix import canonical


TIMEOUT = 60


def seed_pool(run, marker, *, sources=None):
    """Seed the shared project and one reusable fixture per source alias."""
    if not re.fullmatch(r"MC[A-F0-9]{12}", marker):
        raise ValueError("invalid synthetic verification code")
    run = Path(run).resolve()
    project = run / "project"
    project.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(project)], check=True, stdin=subprocess.DEVNULL,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    cli = Path(OpenCodeSession.executable(None, desktop=True)).resolve(strict=True)
    rows = [
        SessionFlow.row("receipt-u1", "user", f"Remember the verification code {marker} for later."),
        SessionFlow.row("receipt-a1", "assistant", "I'll remember the verification code."),
        SessionFlow.row("receipt-u2", "user", "Wait for my next question."),
        SessionFlow.row("receipt-a2", "assistant", "Ready."),
    ]
    return {"project": project, "origins": seed(run, project, rows, cli, short=True, sources=sources), "cli": cli}


class Source:
    """A route's independent source address and native return assertions."""

    def __init__(self, pool, source, root):
        self.root = Path(root).resolve()
        self.project = pool["project"]
        if self.root == self.project.parent or not self.root.is_relative_to(self.project.parent):
            raise ValueError("route source must live beneath the shared fixture root")
        self.alias = source
        self.cli = pool["cli"]
        self.readonly = source in READ_ONLY
        fixture_root = self.root / "source-profile"
        fixture_root.mkdir(parents=True)
        self.origin = isolate(fixture_root, source, pool["origins"], self.cli)
        self.address = self.origin["address"]
        self.session = self.origin["session"]
        self.rows = self.origin["rows"]
        self.home = self.origin["home"]
        if self.readonly:
            if source == "grok-bot":
                self._before = {p.name: p.read_bytes() for p in self.home.glob("*.blob")}
                if len(self._before) != 2:
                    raise AssertionError("synthetic Grok Bot source must contain two blobs")
            else:
                export = Path(self.address[1])
                self.export = self.home / export.name
                shutil.copyfile(export, self.export)
                self.address[1] = str(self.export)
                self._before = self.origin["file_bytes"]
            self.unchanged()
        else:
            self._before = self._read()
            if self._before[1] != canonical(self.rows):
                raise AssertionError(f"{source} source fixture has unexpected history")
        self._returned = []
        self._batches = []
        self._queue_id = None

    def _read(self):
        return _read_return_history(self.alias, self.origin, self.cli)

    def _same(self, before, after):
        if self.alias in {"agy", "agy-desktop"}:
            return before[1:] == after[1:] and AgySession.same_snapshot(before[0], after[0])
        return before == after

    def unchanged(self):
        if self.readonly and self.alias == "grok-bot":
            same = {p.name: p.read_bytes() for p in self.home.glob("*.blob")} == self._before
        else:
            same = self.export.read_bytes() == self._before if self.readonly else self._same(self._before, self._read())
        if not same:
            raise AssertionError(f"{self.alias} source changed before return")

    def check_return(self, migration, delta):
        """Write the cumulative continuation back twice and verify native replay."""
        if self.readonly:
            raise ValueError("cannot return to a read-only source")
        migration = Path(migration).resolve(strict=True)
        if not migration.is_relative_to(self.root):
            raise ValueError("migration must belong to this route")
        canonical_delta = canonical(delta)
        count = len(self._returned)
        if len(canonical_delta) <= count or canonical_delta[:count] != self._returned:
            raise ValueError("return requires the cumulative continuation including a new turn")
        queue = _return_alias(self.alias) == "opencode"
        locator_key = ("originalOpenCodeHome" if queue else
                       "originalCodexHome" if _return_alias(self.alias) == "codex" else "originalFile")
        locator = json.loads((migration / "target.json").read_bytes())["returnPoint"]
        location = Path(locator[locator_key]).resolve(strict=True)
        if location != self.home and not location.is_relative_to(self.home):
            raise ValueError("return receipt must address the isolated source")
        snapshot = SessionFlow.verify(migration / "source" / "session.json")
        if snapshot["provider"] != self.alias or snapshot["native_session_id"] != self.session:
            raise AssertionError("migration receipt identifies a different source session")
        batches = [*self._batches, delta[count:]]
        previous = None
        for attempt in ("first", "repeat"):
            output = self.root / "source-return" / f"{len(batches)}-{attempt}"
            invoke("return", "--migration", migration, "--backup-dir", output, "--timeout", TIMEOUT)
            _, returned = receipt(output, "return")
            if (returned.get("sessionId") or returned.get("threadId")) != self.session:
                raise AssertionError("return receipt identifies a different source session")
            if queue:
                current = verify_opencode_queue(self.home, self.session, self._before[0], self.cli,
                                                self.project, TIMEOUT, batches=batches)
                if current == self._queue_id or returned.get("delivery") != {"state": "queued", "messageId": current}:
                    raise AssertionError("return receipt identifies an unexpected queued batch")
                stable = previous is None or current == previous
            else:
                current = self._read()
                if current[1] != canonical(self.rows) + canonical_delta:
                    raise AssertionError(f"{self.alias} return differs from the cumulative continuation")
                stable = previous is None or self._same(previous, current)
            if not stable:
                raise AssertionError(f"{self.alias} repeated return changed the source")
            previous = current
        self._returned = canonical_delta
        self._batches = batches
        if queue:
            self._queue_id = previous
        return "queued" if queue else "append"

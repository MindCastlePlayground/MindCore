"""Synthetic IDE state. The user profile and installed application are never opened."""
from contextlib import closing
from io import BytesIO
import base64
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import test_cursor_history
from cursor_archive import ASSET, restore, state_report
from cursor_history import CursorHistory
from cursor_state import collect
from mindskiff import Cli
from session_flow import SessionFlow


def _varint(n):
    return bytes([(n & 127) | 128]) + _varint(n >> 7) if n >= 128 else bytes([n])


def field(number, value):
    if isinstance(value, str):
        value = value.encode()
    return _varint(number * 8 + 2) + _varint(len(value)) + value


def native_fixture(root, question="synthetic prompt"):
    home, database, session, *_ = test_cursor_history.CursorHistoryTests().fixture(root, question=question)
    values = {}

    def link(payload, *, text=False):
        digest = hashlib.sha256(payload).digest()
        value = payload or b"\x00"
        values[digest.hex()] = value.hex() if text else value
        return digest

    archived = link(b'{"role":"assistant","content":"PRIVATE ARCHIVE"}', text=True)
    archive = link(field(1, archived) + field(2, "old summary") + field(4, archived))
    prior = field(13, archive)
    attachment = field(1, field(1, link(b"PRIVATE IMAGE")))
    user = link(field(1, question) + field(2, "bubble-user") + field(3, attachment) + field(10, link(prior)))
    answer = link(field(1, field(1, "synthetic answer")))
    turn = link(field(1, field(1, user) + field(2, answer) + field(10, "bubble-user")))
    subagent = link(field(1, field(1, archived)))
    head = (prior + field(8, turn) + field(15, field(1, "example") + field(2, field(1, link(b""))))
            + field(31, field(1, "child") + field(2, subagent)))
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("UPDATE cursorDiskKV SET key=replace(key,'bubbleId:workspace-fixture:',?)",
                   (f"bubbleId:{session}:",))
        db.execute("UPDATE cursorDiskKV SET value=json_set(value,'$.conversationState',?) WHERE key=?",
                   ("~" + base64.b64encode(head).decode(), "composerData:" + session))
        db.execute("UPDATE cursorDiskKV SET value=json_set(value,'$.conversationState',?) WHERE key=?",
                   (prior.hex(), f"bubbleId:{session}:bubble-user"))
        db.executemany("INSERT INTO cursorDiskKV VALUES (?,?)",
                       [(f"agentKv:blob:{key}", value) for key, value in values.items()])
        db.execute("INSERT INTO cursorDiskKV VALUES (?,?)",
                   ("agentKv:blob:" + hashlib.sha256(b"UNRELATED").hexdigest(), b"UNRELATED"))
    return home, database, session, values


class CursorArchiveTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home, self.db, self.session, self.values = native_fixture(self.root)

    def snapshot(self):
        assets = {}
        raw, *_ = CursorHistory.source(self.home, self.session, assets=assets)
        folder = self.root / "source"
        SessionFlow.capture_raw(raw, "grok-ide", folder, owned_assets=assets)
        return folder / "session.json", assets

    def test_cli_rebuilds_only_this_chat_and_preserves_ids_bytes_and_blob_types(self):
        baseline = self.db.read_bytes()
        before, *_ = CursorHistory.source(self.home, self.session)
        args = ["mindskiff.py", "transfer", "--from", "grok-ide", "--session", self.session,
                "--source-home", str(self.home), "--project", str(self.root),
                "--to", "aider", "--target-home", str(self.root / "aider"), "--backup-dir", str(self.root)]
        with patch.object(sys, "argv", args):
            self.assertEqual(Cli.main(), 0)
        migration, = self.root.glob("transfer-*")
        receipt = json.loads((migration / "target.json").read_bytes())
        self.assertEqual(receipt["grokIdeState"], {"blobCount": len(self.values), "issues": {}})
        snapshot = migration / "source/session.json"
        data = SessionFlow.verify(snapshot)
        self.assertEqual(data["raw_sha256"], hashlib.sha256(before).hexdigest())
        self.assertNotIn(b"PRIVATE", Path(receipt["path"]).read_bytes())
        self.assertNotIn(b"PRIVATE", snapshot.read_bytes())
        asset = snapshot.parent / "assets" / ASSET
        self.assertNotIn(b"UNRELATED", asset.read_bytes())
        target = self.root / "restored"
        with patch.object(sys, "argv", ["mindskiff.py", "restore-grok-ide", "--snapshot", str(snapshot),
                                        "--target-home", str(target)]):
            self.assertEqual(Cli.main(), 0)
        self.assertEqual(CursorHistory.source(target, self.session)[0], before)
        self.assertEqual(CursorHistory.source(target, self.session)[1], CursorHistory.source(self.home, self.session)[1])
        workspace = Path("User/workspaceStorage/workspace-fixture/workspace.json")
        self.assertEqual((target / workspace).read_bytes(), (self.home / workspace).read_bytes())
        recovered = target / "User/globalStorage/state.vscdb"
        with closing(sqlite3.connect(recovered)) as db:
            values = db.execute("SELECT substr(key,14),value FROM cursorDiskKV WHERE key GLOB 'agentKv:blob:*'")
            self.assertEqual(dict(values), self.values)
        self.assertEqual(self.db.read_bytes(), baseline)
        with self.assertRaises(FileExistsError):
            restore(snapshot, target)
        self.assertEqual(self.db.read_bytes(), baseline)

    def test_missing_or_damaged_blob_preserves_text_and_prevents_partial_restore(self):
        keys = list(self.values)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("DELETE FROM cursorDiskKV WHERE key=?", ("agentKv:blob:" + keys[0],))
            db.execute("UPDATE cursorDiskKV SET value=? WHERE key=?", (b"damaged", "agentKv:blob:" + keys[2]))
        snapshot, assets = self.snapshot()
        self.assertEqual(SessionFlow.verify(snapshot)["records"][0]["text"], "synthetic prompt")
        self.assertEqual(set(state_report(assets)["issues"]), {"missing-blob", "hash-mismatch"})
        with self.assertRaisesRegex(ValueError, "不完整"):
            restore(snapshot, self.root / "never")
        self.assertFalse((self.root / "never").exists())

    def test_untrusted_asset_and_v1_snapshot(self):
        raw = CursorHistory.source(self.home, self.session)[0]
        SessionFlow.capture_raw(raw, "grok-ide", self.root / "old")
        with self.assertRaisesRegex(ValueError, "原生状态"):
            restore(self.root / "old/session.json", self.root / "never")
        snapshot, assets = self.snapshot()
        payload = BytesIO(assets[ASSET])
        with zipfile.ZipFile(payload, "a") as zf:
            zf.writestr("extra", b"other chat")
        (snapshot.parent / "assets" / ASSET).write_bytes(payload.getvalue())
        with self.assertRaisesRegex(ValueError, "资产"):
            restore(snapshot, self.root / "never")
        forged = self.root / "forged"
        SessionFlow.capture_raw(raw, "grok-ide", forged, owned_assets={ASSET: payload.getvalue()})
        with self.assertRaisesRegex(ValueError, "不符"):
            restore(forged / "session.json", self.root / "never")
        self.assertFalse((self.root / "never").exists())

    def test_malformed_head_and_untyped_bytes_are_not_followed(self):
        for head in ["~!", "12", "00", "not-hex", "0a0101", "feff"]:
            self.assertTrue(collect(head, [], self.fail)[1])
        opaque = field(35, b"a" * 32)
        self.assertEqual(collect(opaque.hex(), [], self.fail), ({}, {}))
        link = field(6, b"a" * 32)
        self.assertEqual(collect(link.hex(), [123], lambda key: 100),
                         ({}, {"undecodable-head": 1, "invalid-blob": 1}))


if __name__ == "__main__":
    unittest.main()

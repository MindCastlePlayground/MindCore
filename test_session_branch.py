import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from claude_session import ClaudeSession
from session_branch import branch


class SessionBranchTests(unittest.TestCase):
    def test_claude_native_clone_keeps_private_events_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            project = root / "project"
            project.mkdir()
            home = root / "branch-home"
            run = root / "run"
            run.mkdir()
            old_id = "11111111-1111-4111-8111-111111111111"
            parent = "22222222-2222-4222-8222-222222222222"
            user_id = "33333333-3333-4333-8333-333333333333"
            records = [
                {"type": "assistant", "uuid": parent, "parentUuid": None, "sessionId": old_id,
                 "timestamp": "2026-12-12T01:00:00.000Z", "cwd": str(project),
                 "version": "2.1.284", "message": {"role": "assistant", "content": [
                     {"type": "thinking", "thinking": "synthetic private marker", "signature": "opaque"},
                     {"type": "text", "text": "prior"}] }},
                {"type": "user", "uuid": user_id, "parentUuid": parent, "sessionId": old_id,
                 "timestamp": "2026-12-12T01:00:01.000Z", "cwd": str(project),
                 "version": "2.1.284", "message": {"role": "user", "content": "next"}},
            ]
            raw = b"".join((json.dumps(item) + "\n").encode() for item in records)
            snapshot_path = root / "session.json"
            snapshot_path.write_text(json.dumps({"provider": "claude-code"}), encoding="utf-8")
            (root / "native.jsonl").write_bytes(raw)
            source = {"provider": "claude-code", "native_session_id": old_id,
                      "raw_file": "native.jsonl", "raw_sha256": __import__("hashlib").sha256(raw).hexdigest(),
                      "invalid_lines": 0}
            args = SimpleNamespace(original=snapshot_path, original_file=None, migration=None,
                                   branch_home=home, branch_model=None, allow_projection=False)
            asset = "file-history/" + old_id + "/snapshot"
            original = root / "assets" / asset
            original.parent.mkdir(parents=True)
            original.write_bytes(b"test asset")
            source["owned_assets"] = [{"path": asset, "sha256": __import__("hashlib").sha256(original.read_bytes()).hexdigest()}]
            rows = [{"kind": "message", "role": "user", "text": "branch question", "id": "r1"},
                    {"kind": "message", "role": "assistant", "text": "branch answer", "id": "r2"}]

            receipt = branch(args, source, rows, run, project)
            branch_path = Path(receipt["path"])
            cloned = [json.loads(line) for line in branch_path.read_text(encoding="utf-8").splitlines()]
            self.assertNotEqual(receipt["sessionId"], old_id)
            self.assertEqual((home / "file-history" / receipt["sessionId"] / "snapshot").read_bytes(), original.read_bytes())
            self.assertEqual(receipt["retention"].split(";")[0], "native-history-clone")
            self.assertEqual(cloned[0]["version"], "2.1.284")
            self.assertEqual(cloned[0]["message"]["content"][0]["signature"], "opaque")
            self.assertTrue(all(item.get("sessionId") == receipt["sessionId"] for item in cloned))
            self.assertEqual([item["message"]["content"] for item in cloned[-2:]],
                             ["branch question", [{"type": "text", "text": "branch answer"}]])
            self.assertEqual(branch(args, source, rows, run, project), receipt)
            self.assertEqual((root / "native.jsonl").read_bytes(), raw)

    def test_projection_requires_explicit_opt_in(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            project = root / "project"
            project.mkdir()
            run = root / "run"
            run.mkdir()
            args = SimpleNamespace(original=root / "session.json", original_file=None, migration=None,
                                   branch_home=root / "branch-home", branch_model=None,
                                   allow_projection=False)
            source = {"provider": "dsh", "native_session_id": "dsh-id", "raw_sha256": "abc",
                      "invalid_lines": 0}
            with self.assertRaisesRegex(ValueError, "allow-projection"):
                branch(args, source, [{"kind": "message", "role": "user", "text": "x"}], run, project)
            self.assertFalse((root / "branch-home").exists())


if __name__ == "__main__":
    unittest.main()

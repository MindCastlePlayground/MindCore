import argparse
import json
import sys
import tempfile
import unittest
from pathlib import Path

import client_bundle


class ClientBundleTests(unittest.TestCase):
    def test_registers_host_and_output(self):
        parser = argparse.ArgumentParser()
        commands = parser.add_subparsers(dest="action", required=True)
        client_bundle.register(commands)
        args = parser.parse_args(["plugin", "--host", "codex", "--output", "package"])
        self.assertEqual((args.host, args.output), ("codex", Path("package")))

    def test_generates_native_hosts_and_refuses_overwrite(self):
        base = Path(__file__).resolve().parent / ".mindskiff"
        base.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="client-bundle-", dir=base) as temporary:
            root = Path(temporary)
            expected = {
                "codex": ".codex-plugin/plugin.json",
                "claude": ".claude-plugin/plugin.json",
                "dsh": None,
            }
            for host, manifest_rel in expected.items():
                output = root / host
                self.assertEqual(client_bundle.execute(argparse.Namespace(host=host, output=output)), 0)
                skills = list(output.rglob("SKILL.md"))
                self.assertEqual(len(skills), 1)
                content = skills[0].read_text(encoding="utf-8")
                self.assertEqual("--codex-app-turn" in content, host == "codex")
                self.assertEqual("此步骤没有发送消息" in content, host == "codex")
                for required in (
                    "--mode new", "--mode resume", "--mode live", "job status",
                    "job inbox", "job ack", "matrix --local", "禁止静默替换",
                    str(Path(sys.executable).resolve()),
                    str((Path(__file__).resolve().parent / "mindskiff.py").resolve()),
                ):
                    self.assertIn(required, content)
                if manifest_rel:
                    manifest = json.loads((output / manifest_rel).read_text(encoding="utf-8"))
                    self.assertEqual(manifest["name"], "mindskiff-delegation")
                    self.assertEqual(manifest["version"], "1.0.0")
                else:
                    self.assertFalse((output / ".dsh-plugin").exists())
                    self.assertFalse((output / ".codex-plugin").exists())
                    self.assertFalse((output / ".claude-plugin").exists())
                before = skills[0].read_bytes()
                self.assertEqual(client_bundle.execute(argparse.Namespace(host=host, output=output)), 2)
                self.assertEqual(skills[0].read_bytes(), before)


if __name__ == "__main__":
    unittest.main()

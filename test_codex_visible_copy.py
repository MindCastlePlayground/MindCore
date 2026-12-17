"""Offline acceptance for copying a DSH continuation into a new Codex thread.

Run explicitly with: python -B test_codex_visible_copy.py
This script creates all stores beneath a temporary directory and never uses a
user Codex library or asks a model for a response.
"""

from __future__ import annotations

import json
from pathlib import Path
import tempfile

from claude_session import ClaudeSession
from dsh_session import DshSession
from migration_resume import MigrationResume
from mindskiff import Archive, Codex, PortableMigration
from session_flow import SessionFlow
from test_compact_matrix import invoke
from test_transfer_matrix import seed_codex


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def one(folder, prefix="transfer"):
    matches = list(folder.glob(f"{prefix}-*/target.json"))
    check(len(matches) == 1, f"expected one {prefix} receipt in {folder.name}")
    return matches[0]


def transfer(root, source, home, sid, project, target, marker):
    invoke("transfer", "--from", source, "--source-home", home, "--session", sid,
           "--project", project, "--to", target, "--target-home", root / (target + "-home"),
           "--codex-home", root / "codex-home", "--backup-dir", root / marker)
    return one(root / marker).parent


def main():
    with tempfile.TemporaryDirectory(prefix="mindskiff-codex-visible-copy-") as temporary:
        root = Path(temporary)
        project = root / "project"
        project.mkdir()
        seed_rows = [SessionFlow.row("seed-u", "user", "Please retain the original thread."),
                     SessionFlow.row("seed-a", "assistant", "I will retain it.")]
        claude_home = root / "claude-home"
        claude_home.mkdir()
        claude_id, _ = ClaudeSession.import_rows(claude_home, project, seed_rows,
                                                 "visible-copy-seed", "Synthetic source")
        codex_home, source_id = seed_codex(root / "codex-seed", project, claude_home, claude_id)
        original_path, _, _ = PortableMigration.codex_source(codex_home, source_id, 60)
        original_before = original_path.read_bytes()

        migration = transfer(root, "codex", codex_home, source_id, project, "dsh", "to-dsh")
        receiver = json.loads((migration / "target.json").read_bytes())
        dsh_path = Path(receiver["path"])
        extra = [SessionFlow.row("copy-u", "user", "The visible-copy marker is MC-VISIBLE-73."),
                 SessionFlow.row("copy-a", "assistant", "MC-VISIBLE-73 is recorded.")]
        dsh_update_backup = root / "dsh-update-backup"
        dsh_update_backup.mkdir()
        DshSession.return_rows(dsh_path, dsh_path.read_bytes(), receiver["sessionId"], extra,
                               dsh_update_backup)
        dsh_before_copy = dsh_path.read_bytes()

        output = root / "copy-one"
        invoke("return", "--migration", migration, "--destination", "new",
               "--codex-visible-copy", "--codex-home", codex_home,
               "--backup-dir", output, "--project", project)
        first_receipt = one(output, "return")
        first = json.loads(first_receipt.read_bytes())
        check(first.get("threadId") and first["threadId"] != source_id,
              "copy must return an independent Codex thread ID")
        binding = MigrationResume(first_receipt.parent, "codex")
        check(binding.session == first["threadId"], "resume binding did not reopen the copied thread")

        # Retrying from a different operation directory must resolve to the same copy.
        retry_dir = root / "copy-retry"
        invoke("return", "--migration", migration, "--destination", "new",
               "--codex-visible-copy", "--codex-home", codex_home,
               "--backup-dir", retry_dir, "--project", project)
        retry = json.loads(one(retry_dir, "return").read_bytes())
        check(retry.get("threadId") == first["threadId"], "retry created a different Codex thread")

        with Codex(codex_home, 60) as codex:
            turns, items, _, _ = codex.history(first["threadId"], 2)
        messages = Archive.target_records(items)
        for row in extra:
            check(messages.count((row["role"], row["text"])) == 1,
                  f"copied Codex history must contain {row['role']} text once")
        check(turns and len(messages) >= 2, "paginated history did not expose the new conversation")
        check(original_path.read_bytes() == original_before, "source Codex thread bytes changed")
        check(dsh_path.read_bytes() == dsh_before_copy, "receiver snapshot bytes changed")

        # Parameter/source compatibility: reject non-Codex origin and original destination.
        dsh_migration = transfer(root, "dsh", root / "dsh-home", receiver["sessionId"], project,
                                 "claude-code", "dsh-again")
        for label, args in (
            ("non-Codex source", ["--migration", dsh_migration, "--destination", "new",
                                  "--codex-visible-copy"]),
            ("original destination", ["--migration", migration, "--destination", "original",
                                       "--codex-visible-copy"]),
        ):
            try:
                invoke("return", *args, "--backup-dir", root / ("reject-" + label.replace(" ", "-")),
                       "--codex-home", codex_home, "--project", project)
            except (RuntimeError, SystemExit) as error:
                if isinstance(error, SystemExit) and error.code in (None, 0):
                    raise AssertionError(f"accepted --codex-visible-copy for {label}") from error
                continue
            raise AssertionError(f"accepted --codex-visible-copy for {label}")

        def handback(name, *options):
            invoke("return", "--migration", migration, "--codex-home", codex_home,
                   "--backup-dir", root / name, *options)
            receipt = one(root / name, "return")
            data = json.loads(receipt.read_bytes())
            check(MigrationResume(receipt.parent, "codex").session == data["threadId"], "resume binding")
            return data

        handback("model-only")
        hidden = original_path.read_bytes()
        display = "--codex-visible-turns"
        repaired = handback("display", display)
        visible = original_path.read_bytes()
        check(visible.startswith(hidden) and visible != hidden, "old model-only suffix was not retained")
        check(repaired["threadId"] == source_id and len(repaired["verifiedTurnIds"]) == 1, "original ID")
        check(handback("repeat", display)["verifiedTurnIds"] == repaired["verifiedTurnIds"], "turn IDs")
        check(original_path.read_bytes() == visible, "duplicate display wrote to the original")
        extra += [SessionFlow.row("more-u", "user", "Another question?"),
                  SessionFlow.row("more-a", "assistant", "Next answer.")]
        again = root / "again"
        again.mkdir()
        DshSession.return_rows(dsh_path, dsh_before_copy, receiver["sessionId"], extra[2:], again)
        second = handback("second", display)
        final = original_path.read_bytes()
        check(final.startswith(visible) and len(second["verifiedTurnIds"]) == 2, "incremental return")
        expected = [(r["role"], r["text"]) for r in seed_rows + extra]
        projection = SessionFlow.projection(final, "codex")
        check([(r["role"], r["text"]) for r in projection["records"]] == expected, "duplicate model text")
        branch = handback("branch", "--destination", "new", display)
        check(branch["threadId"] != source_id and len(branch["verifiedTurnIds"]) == 2, "branch turns")
        check(original_path.read_bytes() == final, "fork changed parent")
        for sid in (source_id, branch["threadId"]):
            with Codex(codex_home, 60) as codex:
                turns, items, _, _ = codex.history(sid, 2)
            check(len(turns) == 3 and Archive.target_records(items)[-4:] == expected[-4:], "turn order")
        print("PASS: visible model-only repair, retry, second return and native fork")
        print(f"PASS: copied DSH history into independent Codex thread {first['threadId']}; "
              "retry ID, resume binding, history, and rejection checks matched")


if __name__ == "__main__":
    main()

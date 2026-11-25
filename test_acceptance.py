from itertools import permutations
from pathlib import Path

from acceptance import RETURN_SOURCES, apply_result, catalog, exit_status
from acceptance_cases import CLIENTS, CLONES, DIRECTED, SOURCE_ALIASES, TARGET_ALIASES
from mindcore import PortableMigration


def test_catalog_covers_all_routes_and_requirements():
    rows = catalog()
    assert set(TARGET_ALIASES) == set(PortableMigration.TARGETS) == set(SOURCE_ALIASES)
    assert len(CLIENTS) == 14
    assert len(set(DIRECTED)) == 182
    assert set(DIRECTED) == set(permutations(CLIENTS, 2))
    assert len(set(CLONES)) == len(TARGET_ALIASES) == 13
    assert len({row["id"] for row in rows}) == len(rows)
    assert {row["requirement"] for row in rows} == {
        *(f"R{index:02}" for index in range(1, 11)),
        *(f"D{index:02}" for index in range(1, 10)),
    }
    forward = [row for row in rows if row["check"] == "forward-native-id"]
    assert sum(row["status"] == "NOT_RUN" for row in forward) == 182
    assert sum(row["status"] == "BLOCKED" for row in forward) == 13
    returning = [row for row in rows if row["check"] == "return-id-and-delta"]
    assert sum(row["status"] != "BLOCKED" for row in returning) == len(RETURN_SOURCES) * len(TARGET_ALIASES)
    assert all(row["status"] in ("NOT_RUN", "BLOCKED")
               for row in rows if row["automation"] in ("desktop", "authenticated"))
    mcp = [row for row in rows if row["requirement"] == "R09" and row["scope"] == "client"]
    assert len(mcp) == 2 * len(TARGET_ALIASES)
    assert {row["source"] for row in mcp} == set(TARGET_ALIASES)


def test_filters_and_pass_evidence():
    rows = catalog("codex", "agy")
    assert {(row["source"], row["target"]) for row in rows if "target" in row} == {("codex", "agy")}
    missing = {}
    apply_result(missing, None, {"report": "missing.json"})
    assert missing["status"] == "FAIL"
    no_assertion = {}
    apply_result(no_assertion, {"status": "PASS"}, {}, success=False)
    assert no_assertion["status"] == "PENDING"
    assert exit_status([no_assertion], {}, require_complete=False) == 0
    assert exit_status([no_assertion], {}, require_complete=True) == 1
    assert exit_status([], {"suite": {"status": "FAIL"}}, require_complete=False) == 1
    assert exit_status([{"status": "NOT_APPLICABLE"}], {}, require_complete=True) == 0


def test_release_files():
    root = Path(__file__).resolve().parent
    readme = (root / "README.md").read_text(encoding="utf-8")
    assert "(ACCEPTANCE.md)" in readme
    assert "(LOSSLESS-ACCEPTANCE.md)" in readme
    assert "assets/logo.png" in readme
    assert (root / "assets" / "logo.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert (root / "ACCEPTANCE.md").is_file()
    assert (root / "LOSSLESS-ACCEPTANCE.md").is_file()

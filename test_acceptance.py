from collections import Counter
from itertools import permutations
from pathlib import Path

from acceptance import RETURN_SOURCES, apply_result, catalog, exit_status, routes
from agent_matrix import MANUAL_TARGETS, TEXT_PAIR_TARGETS
from acceptance_cases import CLIENTS, CLONES, DIRECTED, SOURCE_ALIASES, STORAGE, TARGET_ALIASES, route_plan
from mindskiff import PortableMigration


def test_catalog_covers_all_routes_and_requirements():
    rows = catalog()
    # The multi-checkpoint fixture cannot be sent to a public-pairs-only store.
    # Its two directions are exercised by test_cursor_matrix and test_cursor_inbound.
    assert set(TARGET_ALIASES) == set(SOURCE_ALIASES)
    assert set(TARGET_ALIASES).isdisjoint(TEXT_PAIR_TARGETS)
    assert set(TARGET_ALIASES) | set(TEXT_PAIR_TARGETS) | set(MANUAL_TARGETS) == set(PortableMigration.TARGETS)
    client_count = len(CLIENTS)
    assert len(set(DIRECTED)) == client_count * (client_count - 1)
    assert set(DIRECTED) == set(permutations(CLIENTS, 2))
    assert len(set(CLONES)) == len(TARGET_ALIASES)
    assert len({row["id"] for row in rows}) == len(rows)
    assert {row["requirement"] for row in rows} == {
        *(f"R{index:02}" for index in range(1, 11)),
        *(f"D{index:02}" for index in range(1, 10)),
    }
    forward = [row for row in rows if row["check"] == "forward-native-id"]
    assert len(forward) == len(SOURCE_ALIASES) * len(TARGET_ALIASES)
    assert {(row["source"], row["target"]) for row in forward} == set(routes())
    assert all(row["status"] == "NOT_RUN" for row in forward)
    returning = [row for row in rows if row["check"] == "return-id-and-delta"]
    direct = {(a, b) for a, b in routes() if STORAGE[a] != "opencode"}
    queued = {(a, b) for a, b in routes() if STORAGE[a] == "opencode"}
    assert set(RETURN_SOURCES) == set(CLIENTS)
    assert {(row["source"], row["target"]) for row in returning} == direct
    for check in ("return-queued", "consume-return-queue"):
        assert {(row["source"], row["target"]) for row in rows if row["check"] == check} == queued
    kimi_inbound = {(a, b) for a, b in routes() if STORAGE[b] == "kimi"}
    assert {(row["source"], row["target"]) for row in rows if row["check"] == "kimi-native-target-compaction"} == kimi_inbound
    assert all(row["status"] in ("NOT_RUN", "BLOCKED")
               for row in rows if row["automation"] in ("desktop", "authenticated"))
    mcp = [row for row in rows if row["requirement"] == "R09" and row["scope"] == "client"]
    assert len(mcp) == 2 * len(TARGET_ALIASES)
    assert {row["source"] for row in mcp} == set(TARGET_ALIASES)


def test_route_plans_distinguish_read_write_reopen_and_return():
    plans = [route_plan(a, b) for a, b in routes()]
    storage_sizes = Counter(STORAGE.values())
    shared_pairs = sum(size * (size - 1) for size in storage_sizes.values())
    clone_pairs = len(CLIENTS)
    total_pairs = len(CLIENTS) ** 2
    assert Counter(plan["relation"] for plan in plans) == {
        "cross-storage": total_pairs - shared_pairs - clone_pairs,
        "shared-storage": shared_pairs,
        "clone": clone_pairs,
    }
    assert len({tuple(plan["roundtripAliases"]) for plan in plans}) == len(storage_sizes) ** 2
    assert all([step["id"] for step in plan["steps"]] == [
        "read-source", "write-target", "reopen-target", "continue-target", "return-origin", "reopen-origin",
    ] for plan in plans)

    to_kimi = {step["id"]: step["action"] for step in route_plan("codex", "kimi-desktop")["steps"]}
    to_codex = {step["id"]: step["action"] for step in route_plan("kimi-desktop", "codex")["steps"]}
    assert "App Server" in to_kimi["read-source"] and "wire" in to_codex["read-source"]
    assert "wire" in to_kimi["write-target"] and "rollout" in to_codex["write-target"]
    assert "桌面会话列表" in to_kimi["reopen-target"] and "桌面会话列表" in to_codex["reopen-origin"]
    assert "local_" in route_plan("claude-desktop", "codex")["steps"][0]["action"]
    assert "持久输入队列" in route_plan("opencode", "codex")["steps"][4]["action"]
    assert "旧 JSON" in route_plan("gemini-cli", "codex")["steps"][4]["action"]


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
    for name in ("logo", "banner", "console"):
        path = f"assets/{name}.png"
        assert f"({path})" in readme
        assert (root / path).read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert "(docs/guide.md)" in readme
    assert (root / "docs" / "guide.md").is_file()
    assert (root / "ACCEPTANCE.md").is_file()
    assert (root / "LOSSLESS-ACCEPTANCE.md").is_file()

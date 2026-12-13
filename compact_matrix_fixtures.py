"""Synthetic source fixtures for local compression-matrix acceptance runs.

All session stores and exports created here are rooted under the caller's
temporary directory. The supplied OpenCode executable is invoked only by the
existing offline fixture helpers; no model request is made.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import html
import json
from pathlib import Path
import re
import shutil

from cursor_history import CursorHistory
from cursor_return import import_rows as import_ide_rows
from gemini_takeout import GeminiTakeout
from grok_agents_history import GrokAgentsHistory
from grok_bot_history import GrokBotHistory
from grok_agents_return import import_rows as import_agents_rows
from session_flow import SessionFlow
from trae_history import TraeHistory
from test_cursor_archive import native_fixture


def _canonical(rows):
    return [(row.get("kind"), row.get("role"), row.get("text")) for row in rows]


def _validate_rows(rows, *, short=False):
    if not isinstance(rows, (list, tuple)) or len(rows) != 4:
        raise ValueError("rows must contain exactly two complete synthetic turns")
    expected_roles = ("user", "assistant", "user", "assistant")
    for row, role in zip(rows, expected_roles):
        if (not isinstance(row, dict) or row.get("kind") != "message" or row.get("role") != role
                or not isinstance(row.get("text"), str) or not row["text"].strip()
                or not row["text"].isascii()):
            raise ValueError("rows must be two non-empty user/assistant pairs")
    if short:
        if not re.fullmatch(r"Remember the verification code MC[A-F0-9]{12} for later\.", rows[0]["text"]):
            raise ValueError("the first synthetic question must contain a verification code")
        return [dict(row) for row in rows]
    if not re.search(r"\bDOCKET-[A-Z0-9]{4}\b", rows[0]["text"]):
        raise ValueError("the first synthetic question must contain a DOCKET-XXXX marker")
    if sum(len(row["text"]) for row in rows) not in range(2700, 3301):
        raise ValueError("synthetic English history must total approximately 3,000 characters")
    return [dict(row) for row in rows]


def _readonly_sources(root: Path, project: Path, rows: list[dict]) -> dict:
    root.mkdir(parents=True, exist_ok=True)
    origins = {}
    trae_path = root / "sample.chat.json"
    trae_payload = {
        "responderUsername": "Synthetic assistant",
        "responderAvatarIconUri": None,
        "initialLocation": "chat",
        "fixtureNote": "UNRELATED_METADATA_MUST_NOT_BECOME_A_MESSAGE",
        "requests": [
            {"requestId": "fixture-request-1", "message": {"text": rows[0]["text"], "parts": []},
             "response": [rows[1]["text"]], "timestamp": 1785580800000, "variableData": None},
            {"requestId": "fixture-request-2", "message": {"text": rows[2]["text"], "parts": []},
             "response": [rows[3]["text"]], "timestamp": 1785580860000, "variableData": None},
        ],
    }
    trae_raw = json.dumps(trae_payload, ensure_ascii=False, indent=2).encode("utf-8")
    trae_path.write_bytes(trae_raw)
    trae_id, trae_rows, opaque, invalid = TraeHistory.parse(trae_raw)
    if opaque or invalid or _canonical(trae_rows) != _canonical(rows):
        raise RuntimeError("synthetic TRAE export did not project to the canonical rows")
    origins["trae-ide"] = {
        "home": root, "session": trae_id, "project": project,
        "address": ["--source-file", str(trae_path)], "raw": trae_raw,
        "file_bytes": trae_raw, "rows": rows,
    }

    takeout_path = root / "MyActivity.json"
    stamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
    takeout = [{
        "header": "Gemini", "title": "Prompted UNRELATED_CHAT_SENTINEL",
        "titleUrl": "https://gemini.google.com/app/c/other",
        "time": (stamp - timedelta(seconds=1)).isoformat().replace("+00:00", "Z"),
        "safeHtmlItem": "<p>UNRELATED_CHAT_SENTINEL</p>",
    }]
    for index in range(2):
        question, answer = rows[index * 2]["text"], rows[index * 2 + 1]["text"]
        takeout.append({
            "header": "Gemini", "title": "Prompted " + question,
            "titleUrl": "https://gemini.google.com/app/c/mc123?source=synthetic",
            "time": (stamp + timedelta(seconds=index * 2)).isoformat().replace("+00:00", "Z"),
            "safeHtmlItem": "<p>" + html.escape(answer) + "</p>",
        })
    takeout_raw = json.dumps(takeout, ensure_ascii=False, indent=2).encode("utf-8")
    takeout_path.write_bytes(takeout_raw)
    selected = GeminiTakeout.select(takeout_raw, "mc123")
    takeout_id, takeout_rows, opaque, invalid = GeminiTakeout.parse(selected)
    if (opaque or invalid or _canonical(takeout_rows) != _canonical(rows)
            or b"UNRELATED_CHAT_SENTINEL" in selected):
        raise RuntimeError("synthetic Gemini Takeout did not project to the canonical rows")
    origins["gemini-app"] = {
        "home": root, "session": takeout_id, "project": project,
        "address": ["--source-file", str(takeout_path), "--takeout-chat", "mc123"],
        "raw": selected, "file_bytes": takeout_raw, "rows": rows,
    }
    return origins


def bot_fixture(root, project, rows):
    bot_home = root / "sources" / "grok-bot"
    bot_home.mkdir(parents=True)
    bot_session = "compact-matrix-grok-bot"
    bot_index = {"schemaVersion": 4, "value": {"rows": [
        {"id": bot_session, "newestEntryId": "bot-end", "lastActivityAt": 4000, "isGroup": False},
    ]}}
    bot_messages = {"schemaVersion": 1, "value": {"entries": [
        {"kind": "message", "role": "user", "content": rows[0]["text"],
         "isStreaming": False, "id": "bot-u1", "seq": 1},
        {"kind": "send-message", "message": {"type": "text", "content": rows[1]["text"]},
         "id": "bot-a1", "seq": 2},
        {"kind": "message", "role": "user", "content": rows[2]["text"],
         "isStreaming": False, "id": "bot-u2", "seq": 3},
        {"kind": "send-message", "message": {"type": "text", "content": rows[3]["text"]},
         "id": "bot-end", "seq": 4, "timestampMs": 4000},
    ]}}
    (bot_home / "sessions.blob").write_bytes(json.dumps(bot_index, separators=(",", ":")).encode("utf-8"))
    (bot_home / "messages.blob").write_bytes(json.dumps(bot_messages, separators=(",", ":")).encode("utf-8"))
    bot_file_bytes = {p.name: p.read_bytes() for p in bot_home.glob("*.blob")}
    bot_raw = GrokBotHistory.select(bot_home, bot_session)
    _, bot_rows, bot_opaque, bot_invalid = GrokBotHistory.parse(bot_raw, bot_session)
    if bot_opaque or bot_invalid or _canonical(SessionFlow.portable_rows("grok-bot", bot_rows)) != _canonical(rows):
        raise RuntimeError("synthetic Grok Bot source did not project to canonical rows")
    return {
        "home": bot_home, "session": bot_session, "project": project,
        "address": ["--session", bot_session, "--source-home", str(bot_home)],
        "raw": bot_raw, "file_bytes": bot_file_bytes, "rows": rows,
    }


def seed(root: Path, project: Path, rows: list, cli: Path, *, short=False, sources=None) -> dict:
    """Prepare source fixtures for inbound tests, including dependencies used by isolate()."""
    root = Path(root).resolve()
    project = Path(project).resolve(strict=True)
    cli = Path(cli).resolve(strict=True)
    if not project.is_dir() or not project.is_relative_to(root):
        raise ValueError("project must be an existing directory beneath the temporary root")
    rows = _validate_rows(rows, short=short)
    root.mkdir(parents=True, exist_ok=True)

    from test_cursor_inbound import COMMON, READONLY
    from test_transfer_matrix import seed_sources, seed_codex, source_key

    seed_root = root / "source-seed"
    seed_root.mkdir()
    available = set(COMMON) | {"grok-ide", "grok-agents", "grok-bot", *READONLY}
    wanted = available.copy() if sources is None else set(sources)
    if not wanted or not wanted <= available:
        raise ValueError("unknown or empty source selection")
    if wanted & {"codex", "codex-desktop"}:
        wanted.add("claude-code")
    aliases = tuple(alias for alias in COMMON if alias in wanted)
    homes, ids, archives = seed_sources(seed_root, project, rows, cli, aliases=aliases)
    origins = {}
    for alias in aliases:
        source_home = homes[source_key(alias)]
        isolated_home = root / "sources" / alias
        isolated_home.parent.mkdir(parents=True, exist_ok=True)
        session = ids[alias]
        if alias in ("codex", "codex-desktop"):
            isolated_home, session = seed_codex(
                root / "codex-isolated" / alias, project, homes["claude"], ids["claude-code"])
        else:
            shutil.copytree(source_home, isolated_home)
        origins[alias] = {
            "home": isolated_home, "session": session, "project": project,
            "address": ["--session", session, "--source-home", str(isolated_home)],
            "raw": archives[alias], "rows": rows,
        }

    ide_home, _, _, _ = native_fixture(root / "sources" / "grok-ide")
    workspace_id = "workspace-fixture"
    workspace_file = ide_home / "User" / "workspaceStorage" / workspace_id / "workspace.json"
    workspace_file.write_text(json.dumps({"folder": project.as_uri()}), encoding="utf-8")
    ide_session, _ = import_ide_rows(
        ide_home, project, rows, "compact-matrix-grok-ide", "Synthetic Grok Build IDE")
    ide_raw, found_project, _ = CursorHistory.source(ide_home, ide_session)
    _, ide_rows, _, ide_invalid = CursorHistory.parse(ide_raw, ide_session)
    if ide_invalid or found_project is None or found_project.resolve() != project:
        raise RuntimeError("synthetic Grok Build IDE source did not resolve to the shared project")
    if _canonical(SessionFlow.portable_rows("cursor", ide_rows)) != _canonical(rows):
        raise RuntimeError("synthetic Grok Build IDE source did not project to canonical rows")
    origins["grok-ide"] = {
        "home": ide_home, "session": ide_session, "project": project,
        "address": ["--session", ide_session, "--source-home", str(ide_home)],
        "raw": ide_raw, "rows": rows,
    }

    agents_home = root / "sources" / "grok-agents"
    agents_home.mkdir(parents=True)
    agents_session, _ = import_agents_rows(
        agents_home, project, rows, "compact-matrix-grok-agents", "Synthetic Agents Window")
    agents_raw, agents_project, _ = GrokAgentsHistory.source(agents_home, agents_session)
    _, agents_rows, _, agents_invalid = GrokAgentsHistory.parse(agents_raw, agents_session)
    if agents_invalid or agents_project is None or agents_project.resolve() != project:
        raise RuntimeError("synthetic Agents Window source did not resolve to the shared project")
    if _canonical(SessionFlow.portable_rows("grok-agents", agents_rows)) != _canonical(rows):
        raise RuntimeError("synthetic Agents Window source did not project to canonical rows")
    origins["grok-agents"] = {
        "home": agents_home, "session": agents_session, "project": project,
        "address": ["--session", agents_session, "--source-home", str(agents_home)],
        "raw": agents_raw, "rows": rows,
    }
    if "grok-bot" in wanted:
        origins["grok-bot"] = bot_fixture(root, project, rows)
    origins.update(_readonly_sources(root / "readonly", project, rows))

    origins = {alias: origin for alias, origin in origins.items() if alias in wanted}
    if set(origins) != wanted:
        raise RuntimeError(f"missing source fixtures: {wanted - set(origins)}")
    for alias, origin in origins.items():
        if origin["project"].resolve() != project or _canonical(origin["rows"]) != _canonical(rows):
            raise RuntimeError(f"source {alias} does not share the requested project and rows")
    return origins


def isolate(root: Path, source: str, origins: dict, cli: Path) -> dict:
    """Copy one fixture to an independent profile while preserving its address contract."""
    from test_transfer_matrix import seed_codex

    root = Path(root).resolve()
    if source not in origins:
        raise KeyError(f"unknown synthetic source: {source}")
    if not root.is_dir() or any(root.iterdir()):
        raise ValueError("isolate root must be an existing empty directory")
    original = origins[source]
    home = root / "home"
    home.parent.mkdir(parents=True, exist_ok=True)
    session = original["session"]
    if source in {"trae-ide", "gemini-app"}:
        home.mkdir(parents=True, exist_ok=False)
        address = list(original["address"])
    elif source in {"codex", "codex-desktop"}:
        claude = origins["claude-code"]
        home, session = seed_codex(root / "codex", original["project"], claude["home"], claude["session"])
        address = ["--session", session, "--source-home", str(home)]
    else:
        shutil.copytree(original["home"], home)
        address = ["--session", session, "--source-home", str(home)]

    if "--from" in address or "--project" in address or "--opencode-cli" in address:
        raise RuntimeError("isolated source address contains a caller-owned option")
    if source in {"trae-ide", "gemini-app"}:
        if "--source-file" not in address:
            raise RuntimeError("read-only source address must use --source-file")
    elif not {"--session", "--source-home"}.issubset(set(address)):
        raise RuntimeError("writable source address must include --session and --source-home")
    return {**original, "home": home, "session": session, "address": address}

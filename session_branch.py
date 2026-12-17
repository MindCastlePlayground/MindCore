"""Create a separate native or explicitly projected branch of a session."""

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from agy_session import AgySession
from aider_session import AiderSession
from claude_session import ClaudeSession
from dsh_session import DshSession
from gemini_session import GeminiSession
from grok_session import GrokSession
from kimi_session import KimiSession
from session_flow import SessionFlow
from void_history import VoidHistory
from workbuddy_history import WorkBuddyHistory
from grok_app import GrokAppHistory
from zcode_history import ZCodeHistory


def _identity(source, rows, model):
    canonical = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    material = "\n".join((source["provider"], source["native_session_id"],
                           source["raw_sha256"], model or "", canonical))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _source_bytes(args, source):
    snapshot = Path(args.original)
    raw = snapshot.with_name(source["raw_file"]).read_bytes()
    if hashlib.sha256(raw).hexdigest() != source["raw_sha256"]:
        raise ValueError("source snapshot bytes changed")
    return raw


def _branch_home(args, provider):
    home = getattr(args, "branch_home", None)
    if home is not None:
        return Path(home).expanduser().resolve()
    migration = getattr(args, "migration", None)
    if migration:
        try:
            locator = json.loads((Path(migration) / "target.json").read_text(encoding="utf-8"))["returnPoint"]
        except (OSError, ValueError, KeyError, TypeError):
            locator = {}
        names = {
            "aider": ("originalAiderHome",),
            "void": ("originalVoidHome",),
            "workbuddy": ("originalWorkBuddyHome", "originalFile"),
            "grok-app": ("originalGrokAppHome", "originalFile"),
            "cursor": ("originalCursorHome",),
            "grok-agents": ("originalGrokAgentsHome",),
            "zcode": ("originalZcodeHome",),
            "claude": ("originalClaudeHome", "originalClaudeFile", "originalFile"),
            "dsh": ("originalDshHome", "originalDshFile", "originalFile"),
            "kimi": ("originalKimiHome", "originalKimiFile", "originalFile"),
            "agy": ("originalAgyHome", "originalAgyFile", "originalFile"),
            "grok": ("originalGrokHome", "originalGrokFile", "originalFile"),
            "gemini": ("originalGeminiHome", "originalGeminiFile", "originalFile"),
        }.get(provider, ())
        for key in names:
            value = locator.get(key)
            if not value:
                continue
            path = Path(value)
            if key.endswith("Home"):
                return path.expanduser().resolve()
            if key.endswith("File") or key == "originalFile":
                return _home_from_file(path, provider)
    original_file = getattr(args, "original_file", None)
    if original_file:
        return _home_from_file(Path(original_file), provider)
    raise ValueError("branch requires --branch-home or a migration returnPoint with the native data root")


def _home_from_file(path, provider):
    path = Path(path).resolve(strict=True)
    parts = path.parts
    anchor = {"claude": "projects", "workbuddy": "projects", "dsh": "sessions", "kimi": "sessions",
              "agy": "conversations", "grok": "sessions", "grok-app": "sessions", "gemini": "tmp"}.get(provider)
    if anchor not in parts:
        raise ValueError(f"cannot infer {provider} data root from source file")
    index = len(parts) - 1 - tuple(reversed(parts)).index(anchor)
    return Path(*parts[:index])


def _clone_assets(snapshot, source, home, directory, new_id):
    old_id = source['native_session_id']
    base = snapshot.parent / 'assets'
    for asset in source.get('owned_assets', []):
        parts = Path(asset['path']).parts
        if len(parts) >= 4 and parts[0] == 'projects' and parts[2] == old_id:
            target = directory / new_id / Path(*parts[3:])
        elif len(parts) >= 3 and parts[:2] == ('file-history', old_id):
            target = home / 'file-history' / new_id / Path(*parts[2:])
        else:
            raise ValueError('资产不属于原会话')
        if target.resolve() != target or not target.is_relative_to(home) or '..' in parts:
            raise ValueError('分支资产目录指向其他位置')
        data = (base / asset['path']).read_bytes()
        if hashlib.sha256(data).hexdigest() != asset['sha256']:
            raise ValueError('分支资产与原件不一致')
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            ClaudeSession.install(target, data)
        if target.read_bytes() != data:
            raise ValueError('重复创建分支时发现资产冲突')


def _claude_branch(source, raw, rows, project, home, identity, snapshot):
    old_id = source["native_session_id"]
    new_id = str(uuid.uuid5(ClaudeSession.NAMESPACE, identity))
    try:
        records = [json.loads(line) for line in raw.decode("utf-8-sig").splitlines() if line.strip()]
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Claude source is not valid JSONL") from exc
    if not records or any(not isinstance(item, dict) for item in records):
        raise ValueError("Claude source has no valid event stream")
    if any(record.get("sessionId") not in (None, old_id) for record in records):
        raise ValueError("Claude source contains mixed session IDs")
    uuid_map = {}
    for record in records:
        value = record.get("uuid")
        if isinstance(value, str):
            uuid_map.setdefault(value, str(uuid.uuid5(uuid.UUID(new_id), value)))
    for record in records:
        value = record.get("parentUuid")
        if isinstance(value, str) and value not in uuid_map:
            uuid_map[value] = str(uuid.uuid5(uuid.UUID(new_id), value))
    for record in records:
        if record.get("sessionId") == old_id:
            record["sessionId"] = new_id
        if isinstance(record.get("uuid"), str):
            record["uuid"] = uuid_map[record["uuid"]]
        if isinstance(record.get("parentUuid"), str):
            record["parentUuid"] = uuid_map[record["parentUuid"]]
        message = record.get("message")
        if isinstance(message, dict) and isinstance(message.get("id"), str):
            message["id"] = "msg_" + hashlib.sha256((new_id + message["id"]).encode()).hexdigest()[:32]
    # New rows use the same parent chain and deterministic row IDs on retries.
    tip = None
    for record in reversed(records):
        if (record.get("sessionId") == new_id and not record.get("isSidechain")
                and record.get("uuid") and "parentUuid" in record
                and (record.get("type") in ("user", "assistant") or record.get("subtype") == "compact_boundary")):
            tip = record
            break
    if tip is None:
        raise ValueError("Claude source has no main conversation chain")
    entries = list(ClaudeSession.entries(rows, new_id, project, tip))
    source_stamp = tip.get("timestamp")
    try:
        base_time = datetime.fromisoformat(source_stamp.replace("Z", "+00:00"))
        if base_time.tzinfo is None:
            base_time = base_time.replace(tzinfo=timezone.utc)
    except (AttributeError, TypeError, ValueError):
        base_time = datetime(2000, 1, 1, tzinfo=timezone.utc)
    for index, entry in enumerate(entries, 1):
        entry["timestamp"] = (base_time + timedelta(milliseconds=index)).astimezone(timezone.utc).isoformat(
            timespec="milliseconds").replace("+00:00", "Z")
    encoded = ClaudeSession.encode(entries)
    records_bytes = ClaudeSession.encode(records)
    directory = ClaudeSession.project_dir(home, project, new_id)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{new_id}.jsonl"
    desired = records_bytes + encoded
    _clone_assets(snapshot, source, home, directory, new_id)
    if path.exists():
        if path.read_bytes() != desired:
            raise ValueError("deterministic Claude branch already exists with different contents")
    else:
        ClaudeSession.install(path, desired)
    return new_id, path


def branch(args, source, rows, run, project) -> dict:
    """Create an idempotent branch without changing the source conversation.

    Claude Code keeps the complete source event stream while assigning a new
    session and event chain. Other currently supported providers use their
    native import writers to create an explicitly gated portable projection.
    """
    provider = SessionFlow.FORMATS.get(source.get("provider"))
    if provider not in {"claude", "dsh", "kimi", "agy", "grok", "grok-app", "cursor", "grok-agents", "gemini", "aider", "void", "zcode", "workbuddy"}:
        raise ValueError("branch provider is not supported by this adapter")
    if not isinstance(rows, list) or not rows:
        raise ValueError("branch requires at least one added row")
    if source.get("invalid_lines"):
        raise ValueError("cannot branch a source snapshot with invalid records")
    project = Path(project).resolve(strict=True)
    if not project.is_dir():
        raise ValueError("branch project path is not a directory")
    run = Path(run).resolve(strict=True)
    if not run.is_dir():
        raise ValueError("branch run path is not a directory")
    model = getattr(args, "branch_model", None)
    identity = _identity(source, rows, model)
    home = _branch_home(args, provider)
    if provider == "claude":
        raw = _source_bytes(args, source)
        session_id, path = _claude_branch(source, raw, rows, project, home, identity, Path(args.original))
        retention = "native-history-clone; owned assets copied, service acceptance of signatures unverified"
    elif provider == "grok-agents":
        from grok_agents_return import import_rows, DATABASE
        if not getattr(args, "allow_projection", False) or model:
            raise ValueError("Agents Window 新分支可继承开头摘要和公开问答，请指定 --allow-projection 并省略模型")
        session_id, folder = import_rows(home, project, source["records"] + rows, identity,
                                         f"MindSkiff branch {source['native_session_id']}")
        path = folder / DATABASE
        retention = "portable-row projection; no private Agent Host state copied to a different ID"
    elif provider == "cursor":
        from cursor_return import branch as ide_branch
        if not getattr(args, "allow_projection", False):
            raise ValueError("Grok Build IDE 新分支可保留开头摘要和完整公开问答，请显式指定 --allow-projection")
        if model:
            raise ValueError("Grok Build IDE 新分支不支持指定模型")
        session_id, path = ide_branch(home, source, rows, project, identity)
        retention = "portable-row projection; no private IDE state copied to a different ID"
    else:
        if not getattr(args, "allow_projection", False):
            raise ValueError(f"{provider} native branching is not lossless; pass --allow-projection to create a public-row projection")
        title = f"MindSkiff branch {source['native_session_id']}"
        adapters = {"aider": AiderSession, "dsh": DshSession, "kimi": KimiSession, "agy": AgySession,
                    "grok": GrokSession, "gemini": GeminiSession, "void": VoidHistory, "zcode": ZCodeHistory,
                    "workbuddy": WorkBuddyHistory, "grok-app": GrokAppHistory}
        options = {"desktop": True} if source["provider"] == "agy-desktop" else {}
        if provider == "zcode":
            options["model"] = model
        session_id, path = adapters[provider].import_rows(home, project, source['records'] + rows, identity, title, **options)
        retention = "portable-row projection; native private state and external assets omitted"
    return {"provider": source["provider"], "sessionId": session_id, "path": str(path),
            "retention": retention, "model": model, "rowCount": len(rows),
            "sourceSessionId": source["native_session_id"]}

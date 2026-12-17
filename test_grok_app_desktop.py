"""Prepare and verify synthetic Grok App v0.2.50 sidebar sessions.

This harness writes only below a fresh isolated test root. ``prepare`` does not
start Grok App or contact its API. ``verify`` invokes the documented read-only
``grok-app.exe --sessions`` command, which reads the isolated session index.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

from grok_app import GrokAppHistory
from session_flow import SessionFlow


ROOT = Path(__file__).resolve().parent
KEEP_ENV = {
    "SYSTEMROOT", "WINDIR", "PATH", "COMSPEC", "OS", "PROCESSOR_ARCHITECTURE",
    "NUMBER_OF_PROCESSORS", "PROGRAMFILES", "PROGRAMFILES(X86)",
    "COMMONPROGRAMFILES", "PUBLIC", "PROGRAMDATA", "PATHEXT", "SYSTEMDRIVE",
}


def isolated_env(root: Path, app_home: Path) -> dict[str, str]:
    profile = root / "profile"
    local = profile / "AppData" / "Local"
    roaming = profile / "AppData" / "Roaming"
    temp = root / "temp"
    for directory in (profile, local, roaming, temp, app_home):
        directory.mkdir(parents=True, exist_ok=True)
    env = {key: value for key, value in os.environ.items() if key.upper() in KEEP_ENV}
    env.update(
        HOME=str(profile), USERPROFILE=str(profile),
        APPDATA=str(roaming), LOCALAPPDATA=str(local),
        TEMP=str(temp), TMP=str(temp),
        GROK_APP_HOME=str(app_home), GROK_HOME=str(app_home / "agent-home"),
        WEBVIEW2_USER_DATA_FOLDER=str(root / "webview2"),
        NO_PROXY="localhost,127.0.0.1,::1",
        no_proxy="localhost,127.0.0.1,::1",
        HTTP_PROXY="http://127.0.0.1:1", HTTPS_PROXY="http://127.0.0.1:1",
        ALL_PROXY="socks5://127.0.0.1:1",
        http_proxy="http://127.0.0.1:1", https_proxy="http://127.0.0.1:1",
        all_proxy="socks5://127.0.0.1:1",
        GROK_APP_DISABLE_TELEMETRY="1",
    )
    return env


def _rows(*, compact: bool) -> list[dict]:
    rows = [
        SessionFlow.row("synthetic-user-1", "user", "Synthetic Grok App migration: first marker MINDSKIFF_GROK_APP_ALPHA."),
        SessionFlow.row("synthetic-assistant-1", "assistant", "Synthetic reply: ALPHA was the first marker."),
    ]
    if compact:
        rows.append({"id": "synthetic-compact-1", "kind": "compact", "role": None,
                     "text": "Synthetic compressed context: retain marker MINDSKIFF_GROK_APP_ALPHA."})
        rows.extend([
            SessionFlow.row("synthetic-user-2", "user", "After compaction, recall the marker."),
            SessionFlow.row("synthetic-assistant-2", "assistant", "MINDSKIFF_GROK_APP_ALPHA"),
        ])
    return rows


def prepare(root: Path, *, compact: bool) -> tuple[str, Path]:
    root = root.resolve()
    if root.exists() and any(root.iterdir()):
        raise ValueError(f"test root must be new or empty: {root}")
    root.mkdir(parents=True, exist_ok=True)
    app_home = root / "app-data"
    project = root / "MINDSKIFF_GROK_APP_PROJECT"
    project.mkdir()
    env = isolated_env(root, app_home)
    identity = "mindcore-grok-app-test:" + uuid4().hex
    title = "MindCore Synthetic Grok App " + ("Compacted" if compact else "Complete")

    app_id, path = GrokAppHistory.import_rows(app_home, project, _rows(compact=compact), identity, title)
    entry = GrokAppHistory.entry(app_home, app_id)
    if entry.get("agentSessionId") is None:
        raise AssertionError("synthetic sidebar session has no linked Agent session ID")
    if GrokAppHistory.project(app_home, app_id).resolve() != project.resolve():
        raise AssertionError("synthetic sidebar session resolved to a different project")
    if not path.is_file():
        raise AssertionError("Grok App import did not produce its native session journal")
    _, actual, opaque, invalid = GrokAppHistory.parse(GrokAppHistory.source(app_home, app_id)[0], app_id)
    expected = _rows(compact=compact)
    if [(r["kind"], r.get("role"), r["text"]) for r in actual] != [
            (r["kind"], r.get("role"), r["text"]) for r in expected]:
        raise AssertionError("synthetic Grok App journal did not round-trip through its native reader")
    if opaque or invalid:
        raise AssertionError("synthetic journal contains unexpected opaque or invalid records")

    # Ensure the settings file and all generated app records stay under this root.
    if not path.resolve().is_relative_to(root) or not app_home.resolve().is_relative_to(root):
        raise AssertionError("Grok App import escaped the isolated test root")
    (root / "test-info.json").write_text(json.dumps({
        "appId": app_id, "agentSessionId": entry["agentSessionId"],
        "project": str(project), "title": title, "compact": compact,
        "appHome": str(app_home),
    }, indent=2), encoding="utf-8")
    print(f"Prepared synthetic sidebar ID: {app_id}")
    print(f"Linked Agent session ID: {entry['agentSessionId']}")
    print(f"Project: {project}")
    print(f"Isolated app data: {app_home}")
    print(f"Journal: {path}")
    print("Network mode: outbound proxies point to closed loopback port 127.0.0.1:1; no app was started")
    print("Test mode: " + ("compaction" if compact else "complete transcript"))
    return app_id, path


def ensure_app_closed(exe: Path) -> None:
    if os.name != "nt":
        return
    if exe.name.lower() != "grok-app.exe":
        raise ValueError("expected grok-app.exe")
    script = "Get-Process -Name grok-app -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Id; exit 0"
    check = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, text=True, timeout=10, check=False)
    if check.returncode:
        raise RuntimeError("could not confirm the target Grok App process state")
    if check.stdout.strip():
        raise RuntimeError("close the target Grok App process before running the isolated --sessions check")


def verify(exe: Path, root: Path) -> None:
    exe = exe.resolve(strict=True)
    ensure_app_closed(exe)
    root = root.resolve(strict=True)
    info = json.loads((root / "test-info.json").read_text(encoding="utf-8"))
    app_home = Path(info["appHome"]).resolve(strict=True)
    if app_home != root / "app-data" or Path(info["project"]).resolve() != root / "MINDSKIFF_GROK_APP_PROJECT":
        raise ValueError("test metadata points outside the isolated root")
    env = isolated_env(root, app_home)
    # The upstream v0.2.50 CLI documents --sessions as a disk-index read when
    # the app is closed, or a loopback read when it is already running.
    result = subprocess.run([str(exe), "--sessions"], cwd=Path(info["project"]), env=env,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8", timeout=30, check=False)
    if result.returncode:
        raise RuntimeError(f"grok-app --sessions failed with exit code {result.returncode}")
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise AssertionError("native --sessions output was not valid JSON") from exc
    sessions = payload.get("sessions") if isinstance(payload, dict) else payload
    if not isinstance(sessions, list):
        raise AssertionError("native --sessions JSON did not contain a session list")
    expected = GrokAppHistory.entry(app_home, info["appId"])
    matches = [item for item in sessions if isinstance(item, dict) and item.get("id") == info["appId"]]
    if len(matches) != 1:
        raise AssertionError("native --sessions did not return exactly one matching sidebar ID")
    listed = matches[0]
    if listed.get("title") != info["title"]:
        raise AssertionError("native --sessions title did not match the synthetic session")
    if listed.get("projectId") != expected.get("projectId"):
        raise AssertionError("native --sessions project ID did not match the synthetic project")
    if listed.get("projectName") != Path(info["project"]).name:
        raise AssertionError("native --sessions project name did not match the synthetic project")
    print(f"PASS grok-app --sessions listed synthetic sidebar ID {info['appId']}")
    print("The output matched ID, title, project ID, and project name; raw output was not echoed.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    prep = sub.add_parser("prepare", help="write synthetic records under a fresh isolated directory")
    prep.add_argument("--root", type=Path, help="new/empty test directory; defaults to a temp directory under .mindcore")
    prep.add_argument("--compact", action="store_true", help="include a synthetic compaction marker and later turn")
    check = sub.add_parser("verify", help="read the isolated session list using the documented native CLI")
    check.add_argument("--root", type=Path, required=True)
    check.add_argument("--exe", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "prepare":
        base = ROOT / ".mindskiff"
        base.mkdir(exist_ok=True)
        root = args.root or Path(tempfile.mkdtemp(prefix="grok-app-ui-", dir=base))
        prepare(root, compact=args.compact)
    else:
        verify(args.exe, args.root)


if __name__ == "__main__":
    main()

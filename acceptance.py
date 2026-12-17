"""List and run the MindSkiff acceptance matrix using isolated synthetic data."""

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from xml.etree import ElementTree

from acceptance_cases import (
    ACCOUNT, CLIENTS, CLONES, DESKTOP, DESKTOP_DIRECTION, DESKTOPS, DIRECTED, DIRECTION,
    FORWARD, KIMI_DESKTOP_CHECK, KIMI_TARGET_CHECK, OPENCODE_CONSUME_CHECK, OPENCODE_QUEUE_CHECK, RETURN,
    STORAGE_ALIAS, UNIT, Scenario, direction_block, route_plan,
)
from mindskiff import PortableMigration
from opencode_session import OpenCodeSession
from session_flow import SessionFlow
from test_transfer_matrix import STORAGE, TARGET_ALIASES


ROOT = Path(__file__).resolve().parent
SCHEMA = "mindcore.acceptance.v1"
RETURN_SOURCES = {
    alias for alias in TARGET_ALIASES
    if SessionFlow.FORMATS[alias] in {"codex", "claude", "opencode", *PortableMigration.RETURN_ADAPTERS}
}
STATUS = ("PASS", "FAIL", "BLOCKED", "PENDING", "NOT_RUN", "NOT_APPLICABLE")


def case(scenario, source=None, target=None, reason="", node=None, scope="common"):
    prefix = f"{source}__{target}/" if target else (f"{source}/" if source else "")
    row = {"id": f"{prefix}{scenario.requirement}/{scenario.name}",
           "scope": scope, "requirement": scenario.requirement, "check": scenario.name,
           "assertion": scenario.assertion, "automation": scenario.automation,
           "runner": scenario.runner or ("pytest" if node else None)}
    if source:
        row["source"] = source
    if target:
        row["target"] = target
    if node:
        row["pytestNode"] = node
    if reason:
        row.update(status="BLOCKED", reason=reason)
    elif row["runner"]:
        row.update(status="NOT_RUN", reason="本次未运行对应自动检查")
    elif scenario.automation in (ACCOUNT, DESKTOP, "review"):
        row.update(status="NOT_RUN", reason="需要真实账号、桌面交互或发布记录")
    else:
        row.update(status="PENDING", reason="待提供隔离样本或接入自动断言")
    return row


def routes(source=None, target=None):
    return [(a, b) for a, b in (*DIRECTED, *CLONES) if (not source or a == source) and (not target or b == target)]


def catalog(source=None, target=None):
    rows = [case(scenario, node=node) for scenario, node in UNIT]
    rows.extend((
        case(Scenario("R09", "mcp-poll-disconnect-in-flight", "请求轮询时传输断开，后端进程继续，重连读取同一任务状态")),
        case(Scenario("R10", "publish-visibility", "核对 MindCastlePlayground 远端可见性与 README 中的公开发布阻塞", "review")),
        case(Scenario("R10", "live-evidence", "验收记录包含方向、版本、合成会话 ID、结果和复现依据", "review")),
    ))
    for alias in TARGET_ALIASES:
        checks = (
            Scenario("R09", "live-executor-resume", "真实执行方在重连后复用原生会话 ID 并返回回执", ACCOUNT),
            Scenario("R09", "live-caller-wake", "真实调用方原生 ID 收到并消费唤起，确认可重复", ACCOUNT),
        )
        rows.extend(case(scenario, alias, scope="client") for scenario in checks)
    for alias in CLIENTS:
        rows.append(case(Scenario("R10", "runtime-version-and-ids", "记录真实客户端和运行时版本、合成会话 ID 及原生续聊结果", "review"), alias, scope="client"))
    for alias in DESKTOPS:
        rows.append(case(Scenario("R08", "old-and-new-version", "更新前后版本分别从原生入口打开旧会话，记录各自运行时版本", DESKTOP), alias, scope="client"))
    for a, b in routes(source, target):
        scope = "clone" if a == b else "direction"
        scenarios = (*DIRECTION, *DESKTOP_DIRECTION) if b in DESKTOPS else DIRECTION
        if b == "kimi-desktop":
            scenarios = (*scenarios, KIMI_DESKTOP_CHECK)
        if STORAGE[b] == "kimi":
            scenarios = (*scenarios, KIMI_TARGET_CHECK)
        if STORAGE.get(a) == "opencode":
            scenarios = (*(scenario for scenario in scenarios if scenario.name != "return-id-and-delta"),
                         OPENCODE_QUEUE_CHECK, OPENCODE_CONSUME_CHECK)
        rows.extend(case(scenario, a, b, direction_block(a, scenario, RETURN_SOURCES), scope=scope) for scenario in scenarios)
    return sorted(rows, key=lambda row: row["id"])


def apply_result(row, result, evidence, success=True):
    if not result:
        row.update(status="FAIL", reason="当前运行缺少此用例的结果", evidence=evidence)
        return
    status = result["status"]
    if status == "PASS" and not success:
        status = "PENDING"
    reason = result.get("error") or result.get("reason")
    if status == "PENDING" and not reason:
        reason = "此用例的具体断言尚未接入"
    row.update(status=status, evidence=evidence)
    if reason:
        row["reason"] = reason
    else:
        row.pop("reason", None)


class Runner:
    def __init__(self, args, rows, output):
        self.args = args
        self.rows = rows
        self.output = output
        self.output.mkdir(parents=True, exist_ok=True)
        self.suites = {}
        self.versions = {"python": platform.python_version(), "platform": platform.platform()}

    def launch(self, name, command, timeout):
        log = self.output / f"{name}.log"
        try:
            completed = subprocess.run(command, cwd=ROOT, encoding="utf-8", errors="replace",
                                       capture_output=True, timeout=timeout,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                       env={**os.environ, "PYTHONIOENCODING": "utf-8"})
            log.write_text(completed.stdout + "\n" + completed.stderr, encoding="utf-8")
            self.suites[name] = {"status": "PASS" if completed.returncode == 0 else "FAIL",
                                 "exitCode": completed.returncode, "log": str(log)}
            return completed.stdout
        except (OSError, subprocess.TimeoutExpired) as error:
            log.write_text(str(error), encoding="utf-8")
            self.suites[name] = {"status": "FAIL", "reason": str(error), "log": str(log)}
            return ""

    def unit(self):
        junit = self.output / "pytest.xml"
        rows = [row for row in self.rows if row["runner"] == "pytest"]
        nodes = sorted({row["pytestNode"] for row in rows})
        self.launch("pytest", [sys.executable, "-m", "pytest", "-q", f"--junitxml={junit}", *nodes], 300)
        results = {}
        if junit.is_file():
            for result in ElementTree.parse(junit).iter("testcase"):
                parts = result.attrib["classname"].split(".")
                node = "::".join((parts[0] + ".py", *parts[1:], result.attrib["name"]))
                status = "FAIL" if result.find("failure") is not None or result.find("error") is not None else "NOT_RUN" if result.find("skipped") is not None else "PASS"
                results[node] = {"status": status}
        for row in rows:
            node = row["pytestNode"]
            group = [value for key, value in results.items()
                     if key == node or key.startswith((node + "::", node + "["))]
            status = next((label for label in ("FAIL", "NOT_RUN", "PASS") if any(item["status"] == label for item in group)), None)
            apply_result(row, {"status": status} if status else None, {"junit": str(junit), "node": node})

    def native_versions(self):
        for key, find in (
            ("codex", lambda: shutil.which("codex.exe") or shutil.which("codex")),
            ("opencode", lambda: OpenCodeSession.executable(None, desktop=False)),
            ("opencodeDesktopFallback", lambda: OpenCodeSession.executable(None, desktop=True)),
            ("zstd", lambda: shutil.which("zstd")),
        ):
            try:
                executable = find()
                if not executable:
                    self.versions[key] = "not found"
                    continue
                probe = subprocess.run([str(executable), "--version"], cwd=ROOT, capture_output=True,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                       text=True, encoding="utf-8", errors="replace", timeout=15, check=True)
                self.versions[key] = probe.stdout.strip()
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                self.versions[key] = type(error).__name__

    def forward(self):
        rows = [row for row in self.rows if row["runner"] == FORWARD and row["status"] == "NOT_RUN"]
        if not any("target" in row for row in rows):
            return
        command = [sys.executable, "test_transfer_matrix.py", "--workers", str(self.args.workers)]
        for option in ("source", "target"):
            if value := getattr(self.args, option):
                command.extend((f"--{option}", value))
        stdout = self.launch("forward", command, 1800)
        report = {}
        path = None
        try:
            path = Path(json.loads(stdout.splitlines()[-1])["run"]) / "matrix.json"
            report = self.read_report(path)
        except (IndexError, KeyError, ValueError):
            pass
        results = {(item["source"], item["target"]): item for item in report.get("results", [])}
        for row in rows:
            result = results.get((row["source"], row["target"]))
            evidence = {"report": str(path) if path else self.suites["forward"]["log"]}
            for name in ("nativeSessionId", "recordCount", "compactCount", "receipt", "transferLog", "repeatLog", "log"):
                if result and name in result:
                    evidence[name] = result[name]
            if row["check"] == KIMI_TARGET_CHECK.name:
                asserted = bool(result and result.get("assertions", {}).get(row["check"]))
                evidence["nativeAssertion"] = asserted
                apply_result(row, result, evidence, success=asserted)
            else:
                apply_result(row, result, evidence)

    @staticmethod
    def read_report(path):
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}

    def roundtrip(self):
        rows = [row for row in self.rows if row["runner"] == RETURN and row["status"] == "NOT_RUN"]
        if not rows:
            return
        path = self.output / "roundtrip.json"
        command = [sys.executable, "test_roundtrip_matrix.py", "--output", str(path),
                   "--workers", str(self.args.workers)]
        command.append("--all")
        for option in ("source", "target"):
            if value := getattr(self.args, option):
                command.extend((f"--{option}", STORAGE_ALIAS[STORAGE[value]]))
        self.launch("roundtrip", command, 1800)
        results = {(item["source"], item["target"]): item for item in self.read_report(path).get("results", [])}
        for row in rows:
            a, b = (STORAGE_ALIAS[STORAGE[row[key]]] for key in ("source", "target"))
            result = results.get((a, b))
            evidence = {"report": str(path), "testedStorageAliases": [a, b]}
            for name in ("originalSessionId", "targetSessionId", "returnedSessionId", "targetDeltaMethod", "forward", "reverse"):
                if result and name in result:
                    evidence[name] = result[name]
            asserted = bool(result and result.get("assertions", {}).get(row["check"]))
            apply_result(row, {"status": "PASS"} if asserted else result, evidence, success=asserted)

    def run(self):
        self.unit()
        if self.args.profile == "native":
            self.native_versions()
            self.forward()
            self.roundtrip()


def exit_status(rows, suites, require_complete):
    if any(row["status"] == "FAIL" for row in rows) or any(suite["status"] == "FAIL" for suite in suites.values()):
        return 1
    if require_complete and any(row["status"] not in ("PASS", "NOT_APPLICABLE") for row in rows):
        return 1
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list", action="store_true", help="generate the case catalog without running tests")
    parser.add_argument("--profile", choices=("quick", "native"), default="quick")
    parser.add_argument("--source", choices=CLIENTS)
    parser.add_argument("--target", choices=CLIENTS)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--output", type=Path, help="matrix JSON path")
    parser.add_argument("--require-complete", action="store_true", help="fail on any uncovered applicable requirement")
    args = parser.parse_args()
    if args.workers < 1 or (args.list and args.require_complete):
        parser.error("--workers must be positive; --require-complete requires a test run")
    now = datetime.now(timezone.utc)
    path = (args.output or ROOT / ".mindskiff" / "acceptance" / now.strftime("%Y%m%dT%H%M%S%fZ") / "matrix.json").resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = catalog(args.source, args.target)
    runner = Runner(args, rows, path.parent / ("evidence-" + now.strftime("%Y%m%dT%H%M%S%fZ")))
    if not args.list:
        runner.run()
    statuses = Counter(row["status"] for row in rows)
    report = {"schema": SCHEMA, "generatedAt": now.isoformat(), "mode": "catalog" if args.list else args.profile,
              "selection": {"source": args.source, "target": args.target}, "versions": runner.versions,
              "directions": len({(row["source"], row["target"]) for row in rows if row["scope"] == "direction"}),
              "clones": len({row["source"] for row in rows if row["scope"] == "clone"}),
              "routes": [route_plan(a, b) for a, b in routes(args.source, args.target)],
              "counts": {status: statuses[status] for status in STATUS}, "suites": runner.suites, "cases": rows}
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"report": str(path), "directions": report["directions"], "clones": report["clones"],
                      **report["counts"]}, ensure_ascii=False))
    return exit_status(rows, runner.suites, args.require_complete)


if __name__ == "__main__":
    raise SystemExit(main())

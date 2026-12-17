import base64
import hashlib
import http.client
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import time
from contextlib import closing, contextmanager
from pathlib import Path
from queue import Empty, Queue
from threading import Thread

from session_flow import SessionFlow


class OpenCodeSession:
    """Read, import and extend OpenCode sessions through native interfaces."""

    @staticmethod
    def _environment(data_home, database=None):
        env = os.environ.copy()
        if database is not None:
            env["OPENCODE_DB"] = str(database)
        if data_home is None:
            return env
        root = data_home.resolve()
        env.update({
            "XDG_DATA_HOME": str(root / "data"),
            "XDG_CONFIG_HOME": str(root / "config"),
            "XDG_STATE_HOME": str(root / "state"),
            "XDG_CACHE_HOME": str(root / "cache"),
            "OPENCODE_DATA_DIR": str(root / "data"),
            "OPENCODE_CONFIG_DIR": str(root / "config"),
            "OPENCODE_DB": str(root / "db" / "opencode.db"),
        })
        for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
            Path(env[name]).mkdir(parents=True, exist_ok=True)
        Path(env["OPENCODE_DB"]).parent.mkdir(parents=True, exist_ok=True)
        return env

    @staticmethod
    def executable(executable=None, desktop=False):
        if executable:
            cli = str(Path(executable).resolve(strict=True))
        else:
            native = shutil.which("opencode.exe") or shutil.which("opencode")
            app_data = os.environ.get("LOCALAPPDATA")
            bundled = (Path(app_data) / "Programs" / "ai.opencode.desktop" / "resources" / "opencode-cli.exe"
                       if os.name == "nt" and app_data else None)
            desktop_cli = str(bundled) if bundled and bundled.is_file() else None
            if native and Path(native).suffix.lower() in {".cmd", ".bat"} and desktop_cli:
                native = desktop_cli
            cli = (desktop_cli or native) if desktop else (native or desktop_cli)
        if not cli:
            raise FileNotFoundError("找不到 OpenCode CLI")
        if os.name == "nt" and Path(cli).suffix.lower() in {".cmd", ".bat"}:
            raise ValueError("请用 --opencode-cli 指定 OpenCode 的原生可执行文件")
        return cli

    @classmethod
    def database(cls, project, executable):
        path = cls._run(executable, cls._environment(None), ["debug", "paths", "db"], project).strip()
        if path == ":memory:":
            raise ValueError("OpenCode 会话迁移需要持久数据库，可用 --target-home 指定")
        if not Path(path).is_absolute():
            raise ValueError("OpenCode 未返回可用的数据库路径")
        return Path(path).resolve()

    @staticmethod
    def _id(prefix, seed):
        # Deterministic IDs for imports use an alphabetic prefix and a hex suffix.
        suffix = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:26]
        return f"{prefix}_{suffix}"

    @classmethod
    def _run(cls, cli, env, args, cwd, missing=None):
        result = subprocess.run([cli, *map(str, args)], cwd=str(cwd), env=env,
                                capture_output=True, text=True, encoding="utf-8", errors="replace",
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                timeout=120, check=False)
        if result.returncode:
            if missing and (result.stderr or result.stdout).strip() == f"Session not found: {missing}":
                return None
            raise ValueError(f"OpenCode {args[0]} {args[1]} 失败，退出码 {result.returncode}")
        return result.stdout

    @staticmethod
    def selection(model: str) -> tuple[str, str]:
        if not isinstance(model, str) or "/" not in model:
            raise ValueError("OpenCode 目标需要 --model provider/model")
        provider_id, model_id = model.split("/", 1)
        if not provider_id.strip() or not model_id.strip():
            raise ValueError("OpenCode 目标需要 --model provider/model")
        return provider_id, model_id

    @classmethod
    def import_rows(cls, data_home: Path | None, project: Path, rows: list, identity: str,
                    title: str, model: str, run: Path, executable=None, database=None) -> tuple[str, Path]:
        cli = cls.executable(executable)
        project = Path(project).resolve()
        if not project.is_dir():
            raise ValueError(f"项目目录不存在：{project}")
        if not rows:
            raise ValueError("会话没有可导入记录")
        provider_id, model_id = cls.selection(model)

        env = cls._environment(data_home, database)
        session_id = cls._id("ses", identity)
        now = time.time_ns() // 1_000_000
        messages, expected = [], []
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                raise ValueError(f"第 {index + 1} 条记录格式无效")
            kind, role, text = row.get("kind"), row.get("role"), row.get("text", "")
            if kind not in {"message", "compact"} or not isinstance(text, str):
                raise ValueError(f"第 {index + 1} 条记录格式无效")
            if kind == "message" and role not in {"user", "assistant"}:
                raise ValueError(f"第 {index + 1} 条消息角色无效")
            msg_id = cls._id("msg", f"{identity}:{index}")
            created = now + index
            base = {"id": msg_id, "metadata": {}, "time": {"created": created}}
            if kind == "compact":
                message = {**base, "type": "compaction", "status": "completed",
                           "reason": "manual", "summary": text, "cost": 0,
                           "tokens": {"input": 0, "output": 0, "reasoning": 0,
                                      "cache": {"read": 0, "write": 0}}}
            else:
                message = {**base, "type": role}
                if role == "user":
                    message.update({"text": text, "files": [], "agents": [], "skills": []})
                else:
                    message.update({"agent": "build", "model": {"providerID": provider_id,
                                                                    "id": model_id},
                                    "content": [{"type": "text", "text": text}],
                                    "finish": "stop", "cost": 0,
                                    "tokens": {"input": 0, "output": 0, "reasoning": 0,
                                               "cache": {"read": 0, "write": 0}},
                                    "time": {"created": created, "streamed": created,
                                             "completed": created}})
            messages.append(message)
            expected.append((kind, role, text))

        export = {"info": {"id": session_id, "projectID": "global", "title": title,
                           "cost": 0,
                           "tokens": {"input": 0, "output": 0, "reasoning": 0,
                                      "cache": {"read": 0, "write": 0}},
                           "location": {"directory": str(project)},
                           "time": {"created": now, "updated": now + len(rows)}},
                  "messages": messages, "location": {"directory": str(project)}}
        export_cmd = ["session", "export", session_id, "--standalone"]
        raw = cls._run(cli, env, export_cmd, project, missing=session_id)
        existing = raw is not None
        if not existing:
            with tempfile.TemporaryDirectory(prefix="opencode-import-", dir=run) as work:
                source = Path(work) / "session.json"
                source.write_text(json.dumps(export, ensure_ascii=False), encoding="utf-8")
                cls._run(cli, env, ["session", "import", source, "--directory", project, "--standalone"], project)
            raw = cls._run(cli, env, export_cmd, project)
        actual_id, records, _, _ = SessionFlow.opencode(raw)
        actual = [(row['kind'], row['role'], row['text']) for row in records]
        if actual_id != session_id or actual[:len(expected)] != expected or (not existing and actual != expected):
            raise ValueError("OpenCode 持久历史和待导入内容不一致")
        out_path = run / f"{session_id}.json"
        out_path.write_text(raw, encoding="utf-8")
        return actual_id, out_path

    @classmethod
    def export_session(cls, data_home, project, session_id, executable=None, database=None, *, environment=None) -> str:
        """Return the native JSON export of one OpenCode session.

        When `data_home` is None, the CLI uses the caller's current OpenCode
        environment. Otherwise all XDG paths and the SQLite database are
        redirected beneath `data_home`.
        """
        cli = cls.executable(executable)
        project = Path(project).resolve(strict=True)
        if not project.is_dir():
            raise ValueError(f"项目目录不存在：{project}")
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session_id 不能为空")
        if data_home is not None:
            data_home = Path(data_home).resolve(strict=True)
            if not data_home.is_dir():
                raise ValueError(f"OpenCode source home 不是目录：{data_home}")
        env = cls._environment(data_home, database) if environment is None else environment
        raw = cls._run(cli, env, ["session", "export", session_id, "--standalone"], project)
        try:
            exported = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError("OpenCode 导出内容不是有效 JSON") from exc
        info = exported.get("info") if isinstance(exported, dict) else None
        if not isinstance(info, dict) or info.get("id") != session_id:
            raise ValueError("OpenCode 导出的会话 ID 与请求不符")
        return raw

    @staticmethod
    @contextmanager
    def _server(cli, env, project, timeout):
        # Match OpenCode's own standalone client: a loopback port and a parent-held stdin.
        token = secrets.token_urlsafe(32)
        env = {**env, "OPENCODE_PASSWORD": token, "OPENCODE_DISABLE_MODELS_FETCH": "1"}
        cmd = [cli, "serve", "--stdio", "--hostname", "127.0.0.1", "--port", "0"]
        with subprocess.Popen(cmd, env=env, cwd=project, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                              text=True, encoding="utf-8", errors="replace") as proc:
            try:
                startup = Queue()
                Thread(target=lambda: startup.put(proc.stdout.readline()), daemon=True).start()
                try:
                    url = json.loads(startup.get(timeout=timeout))["url"]
                except Empty as exc:
                    raise ValueError("OpenCode 本地服务启动超时") from exc
                except (KeyError, TypeError, ValueError) as exc:
                    raise ValueError("OpenCode 本地服务未返回连接地址，需要 OpenCode 2.x") from exc
                address = re.fullmatch(r"http://127\.0\.0\.1:([0-9]{1,5})/?", url) if isinstance(url, str) else None
                if not address:
                    raise ValueError("OpenCode 本地服务未绑定 127.0.0.1")
                auth = base64.b64encode(f"opencode:{token}".encode()).decode()
                yield int(address[1]), auth
            finally:
                proc.stdin.close()
                try:
                    proc.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()

    @staticmethod
    def _request(server, timeout, path, payload=None):
        port, auth = server
        headers = {"Authorization": f"Basic {auth}", "Content-Type": "application/json"}
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        try:
            with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)) as conn:
                conn.request("POST" if body is not None else "GET", path, body, headers)
                response = conn.getresponse()
                raw = response.read()
        except http.client.HTTPException as exc:
            raise ValueError(f"OpenCode 本地服务未完成 {path} 请求") from exc
        if response.status == 409:
            raise ValueError("OpenCode 原会话的回迁输入有冲突")
        if response.status != 200:
            raise ValueError(f"OpenCode {path} 返回 HTTP {response.status}")
        return json.loads(raw)["data"]

    @staticmethod
    def _return_payload(rows):
        return {
            "text": SessionFlow.context({"format": SessionFlow.HANDOFF, "records": rows}),
            "description": "MindSkiff 回迁的续聊记录",
            "metadata": {"source": SessionFlow.OPENCODE_RETURN,
                         "rows": [[row["kind"], row["role"], row["text"]] for row in rows]},
        }

    @classmethod
    def _return_progress(cls, first_id, rows, settled, inbox):
        """Validate whole, ordered batches including the original single-message format."""
        offset, identity = 0, first_id
        consumed = {item["id"] for item in settled}
        other_changes = False
        for state, entries in (("consumed", settled), ("queued", inbox)):
            for item in entries:
                # The inbox is read first. A consumer may since have moved an item into history.
                if state == "queued" and item["id"] in consumed:
                    continue
                if item["id"] != identity:
                    # A real turn can insert model-switched before the first synthetic item.
                    # Allow confirming a completed return, but never append across other writes.
                    other_changes = True
                    continue
                if item["type"] != "synthetic":
                    raise ValueError("OpenCode 原会话已有不同的回迁内容")
                entry = item.get("payload", item)
                records = (entry.get("metadata") or {}).get("rows")
                if not isinstance(records, list) or not records:
                    raise ValueError("OpenCode 原会话缺少回迁内容")
                end = offset + len(records)
                expected = cls._return_payload(rows[offset:end])
                if end > len(rows) or any(entry.get(k) != v for k, v in expected.items()):
                    raise ValueError("OpenCode 原会话已有不同的回迁内容")
                if end == len(rows):
                    return end, identity, {"messageId": identity, "state": state}
                offset = end
                identity = cls._id("msg", f"{first_id}:{offset}")
        if other_changes:
            raise ValueError("OpenCode 原会话已有其他新增内容或排队输入")
        return offset, identity, None

    @classmethod
    def return_rows(cls, data_home, original, session, rows, run, timeout, executable=None, database=None):
        cli = cls.executable(executable)
        source = json.loads(original)
        info, before = source["info"], source["messages"]
        if info["id"] != session or not re.fullmatch(r"ses_[A-Za-z0-9]+", session):
            raise ValueError("OpenCode 原会话 ID 与迁出快照不一致")
        if any("type" not in message for message in before):
            raise ValueError("OpenCode 原会话回迁需要 2.x 原生导出")
        location = info.get("location") or source.get("location") or {}
        project = Path(location["directory"]).resolve(strict=True)
        root = Path(data_home).resolve(strict=True) if data_home is not None else None
        env = cls._environment(root, database)

        # The base history identifies the append slot. A competing delta for
        # that slot must conflict even if both callers read before either writes.
        seed = json.dumps([session, before], ensure_ascii=False, sort_keys=True)
        first_id = cls._id("msg", f"{SessionFlow.OPENCODE_RETURN}:{seed}")
        prefix = f"/api/session/{session}"
        export = f"/api/experimental/session/{session}/export?sanitize=false"

        def progress(server):
            inbox = cls._request(server, timeout, prefix + "/inbox")
            current = cls._request(server, timeout, export)
            messages = current["messages"]
            if current["info"]["id"] != session or messages[:len(before)] != before:
                raise ValueError("OpenCode 原会话与迁出时的历史快照不匹配")
            return current, inbox, cls._return_progress(first_id, rows, messages[len(before):], inbox)

        with cls._server(cli, env, project, timeout) as server:
            current, inbox, (offset, identity, existing) = progress(server)
            if existing:
                return existing
            active = cls._request(server, timeout, "/api/session/active")
            if session in active or current["info"].get("revert"):
                raise ValueError("OpenCode 原会话已有新增内容、排队输入或正在运行")
            (run / "before.json").write_text(json.dumps(current, ensure_ascii=False), encoding="utf-8")
            if inbox:
                (run / "before-inbox.json").write_text(json.dumps(inbox, ensure_ascii=False), encoding="utf-8")
            payload = cls._return_payload(rows[offset:])
            # /active is local to this server. Check the shared store again after
            # the backup, as another client may have advanced the original ID.
            latest, waiting, (_, _, existing) = progress(server)
            if existing:
                return existing
            if (latest["info"].get("revert") or latest["messages"] != current["messages"]
                    or waiting != inbox):
                raise ValueError("OpenCode 回迁期间原会话或输入队列有变化，请核对后重试")
            cls._request(server, timeout, prefix + "/synthetic",
                         {**payload, "id": identity, "delivery": "steer", "resume": False})
            _, _, (_, _, delivery) = progress(server)
            if not delivery or delivery["messageId"] != identity:
                raise ValueError("OpenCode 回迁后的历史核对失败，详见迁回前的备份")
            return delivery

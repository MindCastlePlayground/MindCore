"""Initialize a ZCode database through the packaged Node runtime, without a model turn."""

import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import tempfile


def entrypoint():
    override = os.environ.get("MINDSKIFF_ZCODE_ENTRYPOINT")
    if override:
        return Path(override).expanduser().resolve(strict=True)
    if os.name == "nt":
        import winreg
        uninstall = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, uninstall) as root:
                    for n in range(winreg.QueryInfoKey(root)[0]):
                        try:
                            with winreg.OpenKey(root, winreg.EnumKey(root, n)) as item:
                                name = winreg.QueryValueEx(item, "DisplayName")[0]
                                if not re.fullmatch(r"ZCode(?: \d[\d.]*)?", name, re.I):
                                    continue
                                icon = winreg.QueryValueEx(item, "DisplayIcon")[0]
                                folder = Path(icon.split(",")[0].strip('"')).parent
                                path = folder / "resources/glm/zcode.cjs"
                                if path.is_file():
                                    return path.resolve()
                        except OSError:
                            continue
            except OSError:
                continue
    raise FileNotFoundError("找不到 ZCode 运行时，请设置 MINDSKIFF_ZCODE_ENTRYPOINT 指向安装包中的 zcode.cjs")


def command(home):
    node = shutil.which("node")
    if not node:
        raise FileNotFoundError("初始化 ZCode 会话库需要 Node.js")
    return [node, str(entrypoint())]


def environment(home):
    """0.16.9 locates its SQLite file under os.homedir(), regardless of storage overrides."""
    z = Path(home).resolve()
    if z.name != ".zcode" or z.parent == Path.home().resolve():
        raise ValueError("ZCode 隔离运行时需要独立的 <用户目录>/.zcode")
    base = z.parent
    allowed = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "SYSTEMDRIVE", "PROGRAMFILES",
               "PROGRAMFILES(X86)", "PROGRAMDATA", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS"}
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    for item in ("AppData/Local", "AppData/Roaming", "tmp", ".zcode/cli/db", ".zcode/v2"):
        (base / item).mkdir(exist_ok=True, parents=True)
    bundled = entrypoint().parent.parent / "config/provider/zcode-builtin.json"
    if not bundled.is_file():
        raise FileNotFoundError("缺少 ZCode 安装包的 config/provider/zcode-builtin.json")
    env.update(HOME=str(base), USERPROFILE=str(base), LOCALAPPDATA=str(base / "AppData/Local"),
               APPDATA=str(base / "AppData/Roaming"), TEMP=str(base / "tmp"), TMP=str(base / "tmp"),
               ZCODE_STORAGE_DIR=str(z), ZCODE_DATA_BASE_DIR=str(base),
               ZCODE_BUILTIN_PROVIDER_CONFIG_FILE=str(bundled),
               ZCODE_PERSONAL_PROVIDER_CONFIG_FILE=str(z / "v2/provider_config.json"),
               ZCODE_LOG_DIR=str(z / "cli/log"), NO_COLOR="1", ZCODE_NO_PROXY="localhost,127.0.0.1")
    return env


def ensure_database(home):
    """Use an empty temporary profile so first-run setup never loads user plugins or credentials."""
    database = Path(home).resolve() / "cli/db/db.sqlite"
    if database.is_file():
        return database
    if database.resolve() == (Path.home() / ".zcode/cli/db/db.sqlite").resolve():
        raise ValueError("不能初始化 ZCode 日常配置")
    with tempfile.TemporaryDirectory(prefix="mindskiff-zcode-") as tmp:
        isolated = Path(tmp) / ".zcode"
        try:
            result = subprocess.run([*command(isolated), "app-server"], cwd=tmp,
                                    env=environment(isolated), capture_output=True, input=b"",
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=35)
        except subprocess.TimeoutExpired as exc:
            raise ValueError("ZCode 初始化会话库超时") from exc
        ready = False
        for line in result.stdout.splitlines():
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict) and item.get("method") == "startup/storageState":
                params = item["params"]
                if params.get("databaseKind") == "session":
                    ready = params.get("phase") == "ready"
        native = isolated / "cli/db/db.sqlite"
        if result.returncode or not ready or not native.is_file():
            raise ValueError("本机 ZCode app-server 未完成空会话库初始化")
        database.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=database.parent, prefix=".init-") as staging:
            target = Path(staging) / "db.sqlite"
            src = sqlite3.connect(native.as_uri() + "?mode=ro", uri=True)
            dst = sqlite3.connect(target)
            try:
                if src.execute("select count(*) from session").fetchone()[0]:
                    raise ValueError("ZCode 新会话库中存在其他会话，已取消初始化")
                src.backup(dst)
            finally:
                dst.close()
                src.close()
            # Link a finished database exclusively, never replace a concurrently created one.
            try:
                os.link(target, database)
            except FileExistsError:
                if not database.is_file():
                    raise
    return database

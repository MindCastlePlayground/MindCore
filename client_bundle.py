"""Generate local, non-installed MindCore delegation skill packages."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


HOSTS = ("codex", "claude", "dsh")
SKILL_NAME = "mindcore-delegation"


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _skill_text(host: str) -> str:
    executable = _ps_quote(str(Path(sys.executable).resolve()))
    entrypoint = _ps_quote(str((Path(__file__).resolve().parent / "mindcore.py").resolve()))
    prefix = f"& {executable} {entrypoint}"
    desktop = (
        "\n在 Codex Desktop 内，用户明确授权向指定线程投递且选用官方应用工具时，先用 "
        " `read_thread` 核对目标线程和项目。用 `send_message_to_thread` 投递一次，"
        "通过 `wait_threads` 和 `read_thread` 核对同一线程的新轮次。只把该轮最终回复交还主控。"
        "此路径由宿主执行，不生成 MindCore 后台任务。缺少授权或工具时说明条件并停止。\n"
        if host == "codex" else ""
    )
    return f'''---
name: {SKILL_NAME}
description: 按需将明确的本地 CLI 或桌面会话任务委派给 MindCore，并查询任务结果。
---

# MindCore 按需委派

在用户授权的任务范围内委派或续接。向已打开的桌面会话投递须有明确授权。不要读取、复制或输出凭证。

## 调用

使用当前环境 Python 与本机 MindCore 入口：

```powershell
{prefix} call --to <agent> --mode new --caller <主控标识> --cwd <项目绝对路径> --text <任务文本>
{prefix} call --to <agent> --mode resume --session <原生会话ID> --caller <主控标识> --cwd <项目绝对路径> --text <续接内容>
{prefix} call --to <agent> --mode resume --resume-job-id <任务ID> --caller <主控标识> --cwd <项目绝对路径> --text <续接内容>
{prefix} call --to <agent> --mode live --session <已绑定会话ID> --caller <主控标识> --cwd <项目绝对路径> --text <投递内容>
```

`--mode new` 创建任务；`resume` 必须指定原生 `--session` 或 MindCore `--resume-job-id`；`live` 向已打开并受支持的会话投递。先运行 `{prefix} matrix --local` 确认本机支持范围。对拒绝、超时或不支持的操作如实报告；禁止静默替换 Agent、模型、模式、会话或数据源。

同一主控的收件和续接沿用相同标识。子任务加 `--parent-job-id` 关联直接上级。Aider 只按历史文件标识续接，必须指定 `--model opencode-go/<模型>`。
{desktop}
## 查询与收件

保存 `call` 返回的 job ID，再执行：

```powershell
{prefix} job status <任务ID>
{prefix} job inbox --caller <调用方名称>
{prefix} job ack <任务ID> --caller <调用方名称>
```

只有确认已读取收件结果后才调用 `ack`。不要猜造会话或任务 ID。可先运行 `{prefix} --help`、`{prefix} call --help` 和 `{prefix} job --help` 核实当前 CLI 参数。
'''


def register(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser("plugin", help="生成 Codex、Claude Code 或 DSH 的本地 MindCore 技能包")
    parser.add_argument("--host", choices=HOSTS, required=True)
    parser.add_argument("--output", type=Path, required=True, help="新建包目录；必须尚不存在")


def execute(args: argparse.Namespace) -> int:
    output = Path(args.output).expanduser()
    if output.exists() or output.is_symlink():
        print(f"MindCore plugin: 输出路径已存在，拒绝覆盖：{output}", file=sys.stderr)
        return 2
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.mkdir()
        if args.host == "codex":
            (output / ".codex-plugin").mkdir()
            (output / "skills" / SKILL_NAME).mkdir(parents=True)
            manifest = {
                "name": "mindcore-delegation",
                "version": "1.0.0",
                "description": "按需委派本地 Agent 和管理 MindCore 后台任务。",
                "skills": "./skills/",
            }
            (output / ".codex-plugin" / "plugin.json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            skill_path = output / "skills" / SKILL_NAME / "SKILL.md"
        elif args.host == "claude":
            (output / ".claude-plugin").mkdir()
            (output / "skills" / SKILL_NAME).mkdir(parents=True)
            manifest = {
                "name": "mindcore-delegation",
                "version": "1.0.0",
                "description": "按需委派本地 Agent 和管理 MindCore 后台任务。",
            }
            (output / ".claude-plugin" / "plugin.json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            skill_path = output / "skills" / SKILL_NAME / "SKILL.md"
        elif args.host == "dsh":
            skill_path = output / "SKILL.md"
        else:
            raise ValueError(f"不支持的宿主：{args.host}")
        skill_path.write_text(_skill_text(args.host), encoding="utf-8")
    except (OSError, ValueError) as error:
        print(f"MindCore plugin: {error}", file=sys.stderr)
        return 1
    print(f"已生成 {args.host} 本地技能包：{output.resolve()}")
    return 0

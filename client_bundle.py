"""Generate local, non-installed MindSkiff delegation skill packages."""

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
    entrypoint = _ps_quote(str((Path(__file__).resolve().parent / "mindskiff.py").resolve()))
    prefix = f"& {executable} {entrypoint}"
    desktop = (
        "\n## Codex Desktop 官方工具原位投递\n\n"
        "仅在用户明确授权向指定本地线程投递且选用官方应用工具时使用。先用 `read_thread` 核对目标 ID、"
        "项目、状态 `idle` 和最近完成的轮次 ID。忙碌、未加载或目标不符时停止。\n\n"
        f"用 `{prefix} call --to codex-desktop --mode live --session <目标线程ID> "
        "--codex-app-turn <最近完成的轮次ID> --cwd <目标项目绝对路径> --caller <主控标识> --text <原文>` "
        "登记收件。记下 job_id。此步骤没有发送消息。\n\n"
        "仅在返回 host_action 为 `send_message_to_thread` 且任务仍在运行或排队时，复核目标仍空闲且轮次未变，"
        "用官方 `send_message_to_thread` 向同一线程投递一次原文，沿用目标模型。"
        "有冲突则取消收件。投递结果不明时不要重发。用 `job status` 收件，"
        "再用 `read_thread` 核对完成的轮次 ID。只交还该轮的最终回复，读取后按调用方确认。\n"
        if host == "codex" else ""
    )
    return f'''---
name: {SKILL_NAME}
description: 按需将明确的本地 CLI 或桌面会话任务委派给 MindSkiff，并查询任务结果。
---

# MindSkiff 按需委派

在用户授权的任务范围内委派或续接。向已打开的桌面会话投递须有明确授权。不要读取、复制或输出凭证。

## 调用

使用当前环境 Python 与本机 MindSkiff 入口：

```powershell
{prefix} call --to <agent> --mode new --caller <主控标识> --cwd <项目绝对路径> --text <任务文本>
{prefix} call --to <agent> --mode resume --session <原生会话ID> --caller <主控标识> --cwd <项目绝对路径> --text <续接内容>
{prefix} call --to <agent> --mode resume --resume-job-id <任务ID> --caller <主控标识> --cwd <项目绝对路径> --text <续接内容>
{prefix} call --to <agent> --mode live --session <已绑定会话ID> --caller <主控标识> --cwd <项目绝对路径> --text <投递内容>
```

`--mode new` 创建任务；`resume` 必须指定原生 `--session` 或 MindSkiff `--resume-job-id`；`live` 向已打开并受支持的会话投递。先运行 `{prefix} matrix --local` 确认本机支持范围。对拒绝、超时或不支持的操作如实报告；禁止静默替换 Agent、模型、模式、会话或数据源。

用 `{prefix} threads --to codex --cwd <项目绝对路径>` 查原生会话。Codex 的 `call --mode fork` 可按会话或任务 ID 分叉。用 `{prefix} job steer <任务ID> --turn-id <轮次ID> --text <追加内容>` 追加指令，核对 `job status` 中的 `steering` 是否为 `accepted`。

纯文本讨论用 `call --to agy --mode discuss --caller <主控标识> --text <问题>`，也可指定 `codex` 或 `codex-desktop`。只在用户授权时用 `--evidence <文件>` 共享指定文本。每轮沿用对应执行端的 `--resume-job-id`，只补新增证据或观点。用 `job wait <任务ID>` 等到完成或需要审批，需一次收件确认时加 `--caller <主控标识> --ack`。

同一主控的收件和续接沿用相同标识。子任务加 `--parent-job-id` 关联直接上级。Aider 只按历史文件标识续接，必须指定 `--model opencode-go/<模型>`。

用 `{prefix} models --to <agent> --cwd <项目绝对路径>` 查询执行端模型。指定 `--model` 可查该模型的档位，支持时在 `call` 中传 `--model` 和 `--effort`。agy 接受带档位的 CLI 别名，Claude Code 的别名指向见 `resolvedModel`。可在 `models` 中加 `--provider opencode-go` 查询支持该服务的执行端。用 `job status` 的 `model_id`、`effort` 核对会话确认值，空值表示未确认。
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
    parser = commands.add_parser("plugin", help="生成 Codex、Claude Code 或 DSH 的本地 MindSkiff 技能包")
    parser.add_argument("--host", choices=HOSTS, required=True)
    parser.add_argument("--output", type=Path, required=True, help="新建包目录；必须尚不存在")


def execute(args: argparse.Namespace) -> int:
    output = Path(args.output).expanduser()
    if output.exists() or output.is_symlink():
        print(f"MindSkiff plugin: 输出路径已存在，拒绝覆盖：{output}", file=sys.stderr)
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
                "description": "按需委派本地 Agent 和管理 MindSkiff 后台任务。",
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
                "description": "按需委派本地 Agent 和管理 MindSkiff 后台任务。",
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
        print(f"MindSkiff plugin: {error}", file=sys.stderr)
        return 1
    print(f"已生成 {args.host} 本地技能包：{output.resolve()}")
    return 0

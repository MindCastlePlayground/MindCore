[![MindSkiff](assets/banner.png)](assets/logo.png)

# MindSkiff

在 Codex 里开始会话，换到 Claude Code 继续，再把新增的问答带回原线程。MindSkiff 负责读取本机历史、保存迁移回执和核对增量。也可以通过 MCP 把独立任务交给另一个 Agent，在当前项目里收取结果。

[下载 v0.3.1](https://github.com/MindCastlePlayground/MindSkiff/releases/tag/v0.3.1) · [使用手册](docs/guide.md) · [客户端兼容性](docs/guide.md#跨-agent-迁移单个会话) · [实测记录](ACCEPTANCE.md) · [许可与署名](#许可与署名)

## 安装

MindCore 已更名为 **MindSkiff**。最新正式版 v0.3.1 仍使用原名。下文的 `mindcore` 和 `mindcore-mcp` 命令在正式版和当前源码版均可用。

**Windows x64**　下载 [便携版 ZIP](https://github.com/MindCastlePlayground/MindSkiff/releases/download/v0.3.1/MindCore-0.3.1-windows-x64.zip)，完整解压，双击 `Open Console.cmd`。终端会打印本机地址，按 `Ctrl+C` 关闭服务。要指定项目，可在项目目录用完整路径调用 `mindcore.cmd console --project . --open`。

**已有 Python 3.11 或更新版本**　建议在虚拟环境中安装。命令行和中控台只依赖 Python 标准库。

```shell
python -m pip install https://github.com/MindCastlePlayground/MindSkiff/releases/download/v0.3.1/mindcore_agent-0.3.1-py3-none-any.whl
mindcore --version
```

**使用新名称**　[从源码运行](docs/guide.md#快速开始)时可直接用 `python mindskiff.py` 和 `python mindskiff_mcp.py`。在新的虚拟环境中从仓库根目录运行 `python -m pip install .`，即可使用 `mindskiff` 和 `mindskiff-mcp`。两个版本共用命令和模块，请勿在同一环境中同时安装 `mindcore-agent` 和 `mindskiff-agent`。

各客户端及其账号需单独配置。读取 DSH 压缩日志还需要 `zstd`。桌面端以 Windows 实测记录为准。

## 第一次使用

在项目目录里运行以下命令。便携版在解压目录中把 `mindcore` 换成 `.\mindcore.cmd`。

```shell
mindcore matrix --from codex --to claude-code
mindcore inventory
mindcore console --project . --backup-dir .mindcore/backups --port 0 --open
```

第一条命令可离线查看迁移能力。第二条列出本机识别到的客户端。第三条在 `127.0.0.1` 的空闲端口打开中控台。选择来源和接收方后，页面会提示能否回迁。

![中控台中的 Codex 到 Claude Code 迁移表单与本机客户端统计](assets/console.png)

## 把一次会话带到另一个客户端

以 Codex → Claude Code → Codex 为例。先结束源会话中的写入，保留原项目和客户端数据目录。在 PowerShell 中运行以下命令。

```powershell
$threadId = Read-Host 'Codex 会话 ID'
mindcore transfer --from codex --session $threadId --to claude-code --backup-dir .mindcore/backups
```

在 Claude Code 打开输出的新会话，续聊后关闭两端会话。用上一步输出的“本次操作记录”目录回迁。

```powershell
$transferDir = Read-Host '本次操作记录目录'
mindcore return --migration $transferDir --backup-dir .mindcore/backups
```

MindSkiff 会先核对迁出时的历史，只追加新内容。两端都产生了独立进展时，请[回到新会话](docs/guide.md#回到新会话)。回到 Codex 的增量默认进入模型上下文，需要逐条查看时可选[公开历史副本](docs/guide.md#把续聊内容迁回原会话)。

## 连接 MCP

在支持 stdio 的客户端中，将启动命令设为 `mindcore-mcp`，参数设为 `serve --root <项目绝对路径>`。例如在 Codex 的 `config.toml` 中配置一个项目。

```toml
[mcp_servers.mindcore]
command = "mindcore-mcp"
args = ["serve", "--root", "C:/work/project", "--compact-tools"]
```

重连后，用 `matrix` 查看支持的操作，`models` 查看执行端的模型，`dispatch` 派发任务，`wait` 等待结果。多个项目分别指定 `--root`。详见[授权目录与后台委派](docs/guide.md#用-mcp-派发后台任务)。

## 数据与兼容性

- **历史与备份**　安装版和便携版的任务库在用户目录下的 `.mindcore/jobs.sqlite`。源码版继续使用仓库内的任务库。[切换版本时可指定原库](docs/guide.md)。备份目录可能包含会话原文和项目路径，请将它加入项目的忽略列表。
- **模型与费用**　查看静态矩阵和本机入口无需推理。启用摘要、续聊或委派时，内容可能发往选定服务，并消耗对应账号额度。参阅[计费渠道](docs/guide.md#选择计费渠道)。
- **迁移范围**　不同客户端支持的操作不同。原生会话、只读导出和手动交接材料各有条件。查看[兼容性表](docs/guide.md#跨-agent-迁移单个会话)、[当前限制](docs/guide.md#当前限制)和[无损验收标准](LOSSLESS-ACCEPTANCE.md)。
- **开发与反馈**　参阅[版本号准则](CONTRIBUTING.md#版本号准则)和[构建与验证](CONTRIBUTING.md)。[提交问题](https://github.com/MindCastlePlayground/MindSkiff/issues)时请使用合成示例，并移除账号、路径、会话原文与令牌。

## 许可与署名

MindSkiff 采用 [Apache License 2.0](LICENSE)。分发原版或修改版时，请附上许可证副本，并在改动过的文件中显著标明修改。

无论产品开源还是闭源，分发基于 MindSkiff 的衍生作品时，都须按许可证第 4 条保留 [NOTICE](NOTICE) 中适用的来源声明。可以随产品附带 `NOTICE` 文件，也可以在随附源码、文档或通常展示第三方声明的界面中列出这些信息。

中控台内置的 [Manrope](assets/fonts/Manrope-OFL.txt) 和 [Noto Sans SC](assets/fonts/NotoSansSC-OFL.txt) 字体子集采用 SIL OFL 1.1，随包附带各自的授权文件。

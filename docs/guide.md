# MindSkiff 使用手册

[首页与安装](../README.md) · [本机入口](#本机入口与委派) · [迁移兼容性](#跨-agent-迁移单个会话) · [回迁](#把续聊内容迁回原会话) · [后台任务](#用-mcp-派发后台任务) · [当前限制](#当前限制)

下文使用源码命令。安装 wheel 后，可在任意项目中用 `mindskiff` 代替 `python mindskiff.py`，用 `mindskiff-mcp` 代替 `python mindskiff_mcp.py`。Windows 便携版使用解压目录下的 `mindskiff.cmd` 和 `mindskiff-mcp.cmd`。

安装版和便携版把任务库放在用户目录下的 `.mindskiff/jobs.sqlite`，源码版仍使用仓库下的同名文件。切换版本时，用 `mindskiff console --state <原库路径>` 和 `mindskiff-mcp --state <原库路径> serve --root .` 指向同一份旧库。迁移记录另存于 `--backup-dir` 指定的目录。中控台需要使用相同的项目和备份目录才能看到原记录。

## 快速开始

需要 Python 3.11 或更新版本。调用原生导入、迁移 DSH 压缩记录或派发后台任务时，另需相应客户端的运行时或 `zstd`。

```powershell
git clone https://github.com/MindCastlePlayground/MindSkiff.git
cd MindSkiff
python mindskiff.py --help
python mindskiff_mcp.py --help
```

将下面的源会话 ID 换成要迁移的 Codex 会话。示例会保留源会话，并把备份和迁移记录保存在 `.mindskiff/backups`。

```powershell
$threadId = '填入 Codex 会话 ID'
python mindskiff.py transfer --from codex --session $threadId --to claude-code --backup-dir .mindskiff/backups
```

## 本机入口与委派

```powershell
python mindskiff.py inventory
python mindskiff.py matrix --local --from kimi-code
python mindskiff.py matrix --local --to codex-desktop --json
python mindskiff.py console --project . --backup-dir .mindskiff\backups
```

浏览器打开 `http://127.0.0.1:8767/`，可按 ID 迁出、选择压缩端、从项目记录回迁、查看委派树和操作记录。任务按共用的 `--state` 数据库展示，流转记录按项目筛选。额度池由人填报，可关联多个入口。预期用量按周期进度计算，耗尽时间按本周期的平均消耗估算。未知读数单列。按 Ctrl+C 关闭中控台。

**在中控台接着聊。** 在“会话流转”页找到迁入记录，点“续聊”。核对项目和会话 ID，选择执行端，按需填写模型，直接发送下一条消息。任务在后台运行，关闭对话框后可从同一记录查看最近一次答复。成功后继续提问会沿用这条任务的执行端、模型选择和原生会话。回迁后，在来源项目选择标有“已回原会话”或“已回新会话”的记录即可继续。标有“只读迁出”的记录允许在受支持的接收端续聊，无法把增量写回来源。只有具备后台执行端和历史校验信息的记录才提供续聊按钮。后台续聊不会向已打开的桌面窗口原位投递。

`matrix --local` 读取本机运行时与 Windows 应用登记。每行只描述一个方向。后台列显示目标运行时的能力，发起者仍须配置技能或 MCP。命令行的“桌面复验”列和中控台能力矩阵的“桌面实测”区按发起方列出实际打开、续聊、重启和回迁通过的客户端版本。JSON 的 `desktop_replay` 记录输入模式和计费渠道。它描述独立配置下的历史结果，当前客户端是否在线、能否向已开窗口投递要另查。省略 `--local` 可查看全部内置适配器，包括本机没有安装的兼容入口。

**怎样找回后台任务。** 命令行和中控台的“委派后可见”列出通过[两轮委派和窗口检查](../ACCEPTANCE.md#dispatch-window)的接收端版本。JSON 的 `dispatch_desktop_replay` 只记录接收端。MindSkiff 新建任务、按任务号续接、收件并确认后，在对应桌面的同一项目打开同一个原生会话，可查看两轮对话。测试使用独立配置，本机网关只把合成内容转交给 OpenCode Go。发起端的插件或 MCP、向已开窗口原位投递都要单独核实。

```powershell
python mindskiff.py call --mode new --to dsh --caller review --cwd . --text '检查本次修改，列出风险'
python mindskiff.py job status $jobId --wait-seconds 15
python mindskiff.py call --mode resume --to dsh --caller review --cwd . --resume-job-id $jobId --text '补充复现步骤'
python mindskiff.py job inbox --caller review
python mindskiff.py job ack $jobId --caller review
```

保存新建任务返回的 `job_id`。续接同一任务须沿用调用方和工作目录，也可直接指定 `--session`。用 `--parent-job-id` 记录上级委派。默认并行上限为 4，可用 `MINDSKIFF_MAX_JOBS` 设为 1 至 64。已排队、运行中或等待授权的任务会占用名额和相应工作目录。名额已满或目录相同、上下级重叠时，普通新建请求会被拒绝。独立任务可分配在不同工作树。需要取消时用 `job cancel`，授权请求用 `job review_permission --help` 查看参数。

本机 `grok-app` 是 [Grok App 0.2.50](https://github.com/RongleCat/grok-app/tree/v0.2.50)。使用前打开应用，在已信任的项目根目录中执行 `call --mode new --to grok-app`。续接时传侧栏的 App 会话 ID，或沿用同一调用方和任务 ID。工作目录须匹配，沿用应用模型。应用忙时可能排队，取消等待不会撤回已送达的任务。MindSkiff 只取本次提示之后的新答复，不会把上一轮消息或截断的预览当作结果。已通过真实宿主的[本地 API](https://github.com/RongleCat/grok-app/blob/v0.2.50/docs/llm-wiki/session-api.md)验证新建、按任务 ID 续接和结果确认。重开后可在侧栏找到两轮委派。应用只展示每条后台请求的第一行，建议首行写清任务。新建委派未指定标题时取首行前 80 个字符，完整请求保留在原始记录中。使用独立配置时，给 MindSkiff 设置同一个 `GROK_APP_HOME`，或在运行配置中指定 `agents.grok-app.home`。

向已打开的桌面会话投递，先确认绑定对象。单端绑定只需相应参数。双端协作在同一次 `bind` 同时传两端，使用 `bridge dialogue`。绑定和会话状态存放在 Bridge 根目录下的 `.local`，可用 `bridge --home` 和 `call --bridge-home` 指向同一位置。

```powershell
python mindskiff.py bridge bind --claude-session $claudeSession
python mindskiff.py bridge doctor
python mindskiff.py call --mode live --to claude-desktop --session $claudeSession --text '请补充测试结论'
```

Codex 旧管道绑定使用 `--codex-pipe` 与 `--codex-thread`。当前本机旧管道探测失败。`live` 失败会返回错误，用户可自行决定是否改用后台续接。

### 用迁移回执接着聊

把 `$migration` 设为这次 `transfer` 生成的 `transfer-…` 目录，其中有 `target.json` 和 `source/session.json`。下例接手迁入 Antigravity Desktop 独立库的会话。先关闭使用该库的桌面实例，再明确选择原厂 `agy` 后台运行时。无需复制会话 ID、修改 `AGY_HOME` 或切换工作目录。

```powershell
$first = python mindskiff.py call --mode resume --to agy --migration $migration --caller review --text '从上次停下的地方继续，列出剩余风险' | ConvertFrom-Json
python mindskiff.py job status $($first.job_id) --wait-seconds 15
```

按回执接手和随后按任务号续聊时，MindSkiff 原样发送你的提问，不附加子任务的委派指令。第一轮结束后，可用同一调用方和任务号续聊。命令默认沿用迁入项目。若使用非默认 `--state` 或 `--config`，后续命令也要指定同一份。

```powershell
python mindskiff.py call --mode resume --to agy --resume-job-id $($first.job_id) --caller review --text '只给出最优先处理的一项'
```

- 用 `matrix --local --from <来源> --to <迁入端>` 查“回执续聊”列。`migration_resume_via` 列出可填入 `call --to` 的执行端。`—` 表示没有这条后台接手路径。Grok Build IDE、Agents Window 和 Void 可以接收历史，需在各自客户端继续。
- 回到来源端后，查看同一行的“回迁后续聊”列（`return_resume_via`），把 `--migration` 指向本次回迁目录。例如 agy-desktop 迁往 DSH 时选 `--to dsh`，回迁后选 `--to agy`。两次分别使用迁入和回迁的回执。`return_resume_replay` 单独记录回到原会话及新分支后读到新增内容的实测结果。
- 入队前核对原始快照、目标项目、原生会话库、会话 ID 或历史文件，以及迁入时的历史前缀。后续任务还核对回执内容。显式 `--cwd`、启动配置与回执冲突，或旧回执缺少必要信息时停止。可另行核实原生 ID 后使用 `--session`。`--migration` 与 `--session`、`--resume-job-id`、`--handoff` 互斥，只用于 `resume`。需要向已打开的窗口发消息时另选 `live`。
- 续聊模型优先用本次指定的 `--model`，其次沿用上次任务或迁入时登记的模型。`--compact-model` 只负责摘要。Aider 要显式选 `--model opencode-go/kimi-k3` 等 Go 模型。WorkBuddy 和 ZCode 的后台配置目录分别须为独立用户目录下的 `.workbuddy` 和 `.zcode`。ZCode 迁入时用 `--model provider/model` 绑定模型，已有会话须与原生绑定一致。
- 从 TRAE IDE 或 Gemini App 导出的历史可凭新回执在接收端续聊，源端保持只读。可回迁的来源用同一目录[带回新增问答](#把续聊内容迁回原会话)。回执和源快照请一并保存。

### 回到原会话或新分支后继续

用 `return --migration` 带回对端的新增问答后，把这次生成的 `return-…` 目录传给 `call`。例如从 Kimi Code 迁出后回到 Kimi Code，将 `$back` 指向这次的回迁目录。

```powershell
python mindskiff.py call --mode resume --to kimi-code --migration $back --model opencode-go/kimi-k3 --text '根据带回的审查意见继续'
```

回原会话时沿用原 ID，回新分支时使用新 ID。请保留回迁目录和首次迁出目录，后者包含原会话快照。入队前会核对项目、会话库、原始历史和带回的内容。OpenCode 原会话还会核对待载入的消息。Codex 分支只读取创建分支时继承的父线程内容，原线程后续的发言不会带入分支。原线程用 OpenCode Go 时，请明确指定对应的 Go 模型。

这条路径适用于有匹配后台执行端和可核实来源库的新回执。旧回执、缺少项目定位的文件或单独提供三个快照执行的回迁，仍可按原来的方式核对会话 ID 后继续。

### 在 Codex Desktop 内向另一个已打开的线程发任务

这是 Codex 官方工具和 MindSkiff 配合使用的路径。**发送由桌面宿主完成，MindSkiff 负责登记、核对和收件。** 需要用户明确授权，发起端须能使用 `read_thread` 和 `send_message_to_thread`，且当前进程有宿主提供的 `CODEX_THREAD_ID`。仅支持本机可读取的目标会话。插件生成命令见 `python mindskiff.py plugin --help`。

1. 用 `read_thread` 核对目标线程、项目、最近已完成的轮次 ID 和 `idle` 状态。`notLoaded` 表示尚未加载，需要另选按 ID 续接。不要向忙碌线程插入任务。
2. 在主控线程中执行下面的命令登记收件。MCP 的 `dispatch` 对应字段为 `codex_app_turn`。该参数与旧管道的 `--bridge-home` 互斥，且不能同时请求 `wake_caller` 自动续接主控。

```powershell
python mindskiff.py call --to codex-desktop --mode live --session $targetId --codex-app-turn $lastTurnId --cwd $project --caller $caller --text $task
```

3. 记录 `job_id`。返回 `sent_by_mindskiff=false` 和 `host_action=send_message_to_thread` 时，任务尚未发送。确认任务仍在等待，目标线程仍空闲且轮次未变，再由桌面工具向同一 ID 投递一次 `$task` 原文，沿用目标模型。目标有变就取消收件。
4. 用 `job status` 查结果，核对返回的轮次与桌面一致，再通过 `job inbox` 和 `job ack` 收件、确认。默认等待 300 秒。取消仅停止等待，超时或发送结果不明时请先检查原线程，避免重复计费。

收件只接受登记后紧接着的新一轮。发起线程、任务原文和目标线程均须匹配，最终答复与该轮结束事件一致才会记为完成。当前只验证了[本机两条合成线程](../ACCEPTANCE.md#codex-host)，独立命令行无法替桌面宿主发送。

### 选择计费渠道

默认走所选 Agent 的原生配置。显式使用 OpenCode Go 时，只从进程或 Windows 当前用户环境读取 `OPENCODE_GO_API_KEY`。Codex 使用 Go 时需在迁入时明确选择。按迁移回执续聊会沿用已登记的提供方，直接按会话 ID 续接时也要显式指定同一提供方。Kimi 的 Go 配置只注入执行进程。Aider 使用独立历史文件，续接标识是 `aider-file:…`，当前运行入口只接受 Go。

```powershell
python mindskiff.py call --mode new --to kimi-code --model opencode-go/kimi-k3 --text '检查 README 的启动步骤'
python mindskiff.py transfer --from dsh --session $dshId --to codex --model opencode-go/gpt-6-luna --backup-dir .mindskiff\backups
python mindskiff.py call --mode resume --to codex --session $codexId --model opencode-go/gpt-6-luna --text '继续此前任务'
```

OpenCode 的迁入同样接受 `--model opencode-go/kimi-k3`。未接入 Go 的运行时会拒绝这种调用。`--compact-provider` 独立选择摘要计费渠道。用 `matrix --local --from <来源> --to <目标>` 查看迁前、迁后的可选渠道和参数。Aider、Void、Grok App、Grok Build IDE、Agents Window 和仅迁出的桌面入口在发送侧压缩时须显式选择 Go。Grok Build IDE 和 Agents Window 可接收一条开头摘要、完整问答或两者。TRAE 手动交接文件也支持这三种内容，接收后压缩须显式选择 Go。

**Antigravity Desktop** 作为来源时可用 `--compact before --compact-provider agy-acp`，作为接收方时可用 `--compact after --compact-provider agy-acp`。中控台选择「Antigravity · agy ACP」。这会使用本机 agy 登录账号，若与桌面账号不同，额度归 agy 账号。每个摘要请求都在临时库中运行，不在桌面历史中创建分块对话。需要 Go 时另选 `--compact-provider opencode-go --compact-model kimi-k3`。两种渠道均须明确选择，失败后不会自行切换。见[压缩、续聊和回迁实测](../ACCEPTANCE.md#agy-acp)。

例如从 WorkBuddy 迁到 ZCode，选 `before` 时原生摘要读来源配置，选 `after` 时读目标配置。选择 Go 时两种时机都使用 Go 额度。

```powershell
python mindskiff.py matrix --local --from workbuddy --to zcode
```

| 压缩选择 | 本例需要的摘要参数 |
| --- | --- |
| 迁前，WorkBuddy | `--compact before --source-home <独立配置目录> --compact-model <已启用的模型ID>` |
| 迁后，ZCode | `--compact after --target-home <独立配置目录> --compact-model provider/model` |
| 迁后，OpenCode Go | `--compact after --compact-provider opencode-go --compact-model kimi-k3` |

迁入 ZCode 仍需独立目标目录和匹配的续聊模型。加 `--json` 后，`compact_before` 和 `compact_after` 列出渠道，`compact_before_conditions` 和 `compact_after_conditions` 按渠道列出压缩参数。空参数列表表示该渠道没有额外必填的摘要参数。`transfer_blockers` 说明会话读取或写入缺口，后台新建、续接和原位投递要单独看。

## 当前限制

- **签名和加密思考随原会话保留。** Codex 和 Claude Code 回迁时保留源会话的原始加密或签名条目，并追加可迁移的正文和压缩信息。目标 Agent 无法复用其他提供方的签名，回迁时也无法从明文重建相应的加密内容。原生记录中已有的工具、图片引用等条目保存在原始归档内。独立附件、文件检查点、分支及目标新增非文本数据的完整往返未覆盖。每个方向的完整验收条件见[无损迁移与往返测试设计](../LOSSLESS-ACCEPTANCE.md)。
- **回迁原会话。** Claude Code、Claude Desktop Code、Codex、DSH v4、Kimi Code、Antigravity CLI / Desktop、Grok Build CLI、Void、ZCode、WorkBuddy 和 Grok App 的独立配置和 Gemini CLI JSONL 支持将新增正文及压缩记录写回原 ID。[Grok Build IDE](#grok-ide) 和 [Agents Window](#grok-agents) 的独立配置仅追加完整公开问答。Aider 按原历史文件回迁。OpenCode 2.x 将回迁内容放入原会话的持久输入队列。
- **实测范围。** Antigravity CLI 和 Grok Build CLI 已从迁入的长会话分别完成真实续聊，续聊前后的历史均可再迁入 Codex。隔离环境还验证了五种运行时的 MCP 断连后续接回传，以及 Codex 加密思考、加密压缩及 Claude 签名思考的原 ID 往返。OpenCode Desktop 2.3.0 已在界面中打开迁入会话并续聊，2.4.1 的自带运行时已用旧 ID 打开、续聊并迁出。Kimi CLI 2.3.1 经 Go 完成真实续聊。DSH 迁往 Kimi Desktop 1.4.3、OpenCode Desktop 2.4.2、Void 1.99.30044、Grok App 0.2.50、ZCode 4.2.0，以及 Kimi CLI 迁往 DSH Desktop 0.2.3-alpha.2，均已在独立配置下用完整历史和仅摘要两种输入续聊、重启后打开窗口并回迁。OpenCode 2.4.2 的 CLI 已在真实续聊中消费回迁队列。详情见[本机验收与缺口](../ACCEPTANCE.md#local-20261213)。

完整无损往返仍受各客户端原生格式限制。

## 迁移 Claude Code 会话

先结束待迁移的 Claude 会话，避免它在备份和导入之间继续写入。

```powershell
python mindskiff.py migrate --project 'H:\路径\项目' --backup-dir .mindskiff\backups
```

- `--session` 接受一个 Claude 会话 UUID。省略时处理所选项目目录下的根会话。
- `--source-dir` 可以指定实际的 Claude 项目 JSONL 目录。源文件仍需处于本机 Codex 原生检测范围内。
- `--codex-home` 指定目标 Codex 数据目录。默认使用 `CODEX_HOME`，未设置时使用 `~/.codex`。试迁移时可传入一个已创建的空目录。

工具先备份所选源 JSONL、同一会话目录内的资料和对应的 Claude `file-history`，再导入。`migration.json` 记录源路径、SHA-256、目标线程 ID、原生导入结果和分页核对结果。再次运行时，已导入的源路径会从原生导入记录中找回现有线程并重新核对。命令退出码为 `1` 时，查看报告中的缺项或错误。

核对覆盖 Claude 用户和助手的正文块、出现顺序，以及 Codex 轮次和历史项目的分页。Claude 的工具调用、子代理、图片及外部文件在两种历史里的表示可能不同。源 JSONL 和已备份的附属文件保留原格式。独立子代理会话、外部附件路径和云端导出需要单独处理。

## 修复 Codex 旧格式历史

```powershell
python mindskiff.py repair --thread $threadId --backup-dir .mindskiff\backups
```

工具先备份指定线程的完整 rollout，再调用原生转换，检查分页和转换前后的历史内容、线程 ID、标题及工作目录。遇到写入锁时，先结束该线程的活动或关闭加载它的窗口，再重新运行。转换成功后在 Codex 打开原线程即可查看历史。工具的验收范围是历史读取，模型续聊需在 Codex 中发起。

## 跨 Agent 迁移单个会话

在源会话空闲时执行。用 `--target-home` 指定一个独立目录可先试迁移。

```powershell
python mindskiff.py transfer --from codex --session $threadId --to claude-code --backup-dir .mindskiff\backups
```

命令输出 Claude Code 会话 ID。到源项目目录运行 `claude --resume <会话ID>` 即可打开。通过 `--session` 读取时默认沿用源会话的工作目录。用 `--project` 可指定目标项目，源目录缺失时必须指定。读取隔离配置时，用 `--source-home` 指定源 Agent 的数据目录。Codex 原有的 `--thread` 写法仍可使用。

```powershell
python mindskiff.py transfer --from opencode --source-file $exportJson --to codex --project $project --backup-dir .mindskiff\backups
```

`--source-file` 接受下表中的本地数据。终端和本次操作目录的 `target.json` 会列出目标会话 ID。TRAE IDE 手动交接显示文件位置和内容指纹。选择[手动交接材料](#manual-context)时只生成 `context.txt` 和本地回执。

| Agent | 可读取的来源 | 写入目标 |
| --- | --- | --- |
| Claude Code | 会话 UUID 或项目目录内的会话 JSONL | `claude-code`，用 `claude --resume <ID>` 打开 |
| Claude Desktop · Code | 本地 `local_` ID、Code 会话 UUID、本地会话索引或 Code 会话 JSONL | `claude-desktop`，生成 Desktop 原生接入链接 |
| Codex CLI / Desktop | 会话 ID 或 rollout JSONL | `codex` / `codex-desktop`，原生导入同一类本地线程 |
| OpenCode CLI / Desktop | 通过 OpenCode 2.x CLI 读取会话 ID，或提供 1.x / 2.x 导出的 JSON | `opencode` / `opencode-desktop`，使用 2.x CLI 原生导入到指定数据目录 |
| Kimi Code CLI / Desktop | 会话 ID 或 `agents/main/wire.jsonl` | `kimi-code` / `kimi-desktop`，写入共享的 `KIMI_CODE_HOME` |
| DSH CLI / Desktop | v4 会话 ID、JSONL 或 `session.v4.jsonl.zstd` | `dsh` / `dsh-desktop`，写入 `DSH_HOME` 的 v4 会话目录 |
| Antigravity CLI (`agy`) | 会话 UUID 或 `conversations/<ID>.db` | `agy`，默认库用 `agy --conversation <ID>` 打开 |
| Antigravity Desktop | 独立的 `~/.gemini/antigravity/conversations/<ID>.db` | `agy-desktop`，与 CLI 分库。[已通过 ACP 在独立库续聊](../ACCEPTANCE.md#agy-acp)，桌面窗口待验 |
| Aider | MindSkiff 管理的历史文件标识，或 `--source-file` 指定 Markdown | `aider`，默认写入 `~/.mindskiff/aider` 下的独立文件 |
| Void | `void`，以线程 ID 选中 `void.chatThreadStorageII` 中的一条，或读取单线程 JSON。指定 `--project` | 默认配置只读。关闭独立配置后可按原线程回迁，也可回到新线程 |
| Grok Build IDE | `grok-ide`，Cursor 目录中的 composer ID 或备份 ZIP | 日常配置和旧 ZIP 只读。已关闭的独立配置可[接收开头摘要及完整问答、回原 ID 或新分支](#grok-ide)。按原 ID 恢复快照另有命令 |
| Grok Build Agents Window | `grok-agents`，`~/.grok/agent-host-daemon/sessions` 下的会话 ID 或备份 ZIP | 按原生顺序迁出。已关闭的独立配置可[接收开头摘要及完整问答](#grok-agents)，Agent Host v2 原生状态完整时可回原 ID 或新分支。日常目录和单独的备份只读 |
| Grok App | `grok-app`，侧栏 ID 或单会话快照。`--source-home` 指含 `sessions_index.json` 的目录 | 默认配置只读。关闭独立配置后可迁入。侧栏与原生 CLI 历史配对时可回原 ID 或另建分支 |
| WorkBuddy | `workbuddy`，按 UUID 读取 `~/.workbuddy/projects/` 下的单个 JSONL，或用 `--source-file` 指定文件 | 默认目录和文件来源只读。独立配置可迁入、按原 ID 回迁及另存分支。桌面列表另验 |
| ZCode | `zcode`，按原生 ID 读取 `~/.zcode/cli/db/db.sqlite`，或指定单会话快照 | 日常配置只读。独立配置支持接收、按原 ID 追加及投影到新 ID |
| TRAE IDE | `trae-ide`，用 `--source-file` 指定 VS Code Chat 导出 JSON | [生成手动交接文件](#trae-file)。导入后另存导出文件，方可把新增问答带回受支持的来源。没有原生 ID 写入或 TRAE Agent / SOLO 投递能力 |
| Grok Build CLI | 会话 UUID、`updates.jsonl`、`events.jsonl` 或 MindSkiff 备份的 `native.zip` | `grok`，用 `grok --resume <ID>` 打开 |
| Gemini App | `gemini-app`，指定 Takeout 的 `MyActivity.json` 和聊天 ID | [按活动筛选](#gemini-takeout)，只读迁出。接收时可[手动附上材料，再从 Takeout 带回新增问答](#manual-context)。与 Gemini CLI 分开 |
| Grok Bot | `grok-bot`，[只读迁出单人聊天的缓存文字](#grok-bot-cache) | 接收时仅生成[手动交接材料](#manual-context)，不写回缓存 |
| TRAE SOLO | `trae-solo`，暂缺可核验的单聊天来源 | 可[生成手动交接材料](#manual-context)。尚未验证原生历史导入、按 ID 续聊或回迁 |
| Gemini CLI | 会话 UUID、旧版 JSON 或新版 JSONL | `gemini-cli`，使用支持 JSONL 的版本，在项目目录用 `gemini --resume <ID>` 打开 |

```powershell
python mindskiff.py transfer --from claude-desktop --session $localSessionId --to codex --backup-dir .mindskiff\backups
```

<a id="grok-ide"></a>

**在 Grok Build IDE 中交接。** 本机 3.33.23 沿用 `Cursor` 目录。以下操作使用已关闭的独立用户数据目录。用该目录打开一次本地项目，退出后再迁入。项目须唯一匹配 `workspace.json` 中登记的本地文件夹。多根项目请选择一个已单独登记的主目录，其他根只记入回执。`--target-home` 指向包含 `User` 的配置目录。中控台用 `console --grok-ide-home <目录>`。Agents Window、Grok Build CLI 和第三方 Grok App 各有自己的 ID。

```powershell
python mindskiff.py transfer --from dsh --session <DSH-ID> --to grok-ide --target-home <独立配置> --project <项目目录> --backup-dir <备份目录>
python mindskiff.py transfer --from grok-ide --session <composer-ID> --source-home <独立配置> --to aider --project <项目目录> --backup-dir <备份目录>
python mindskiff.py return --migration <第二次迁出的操作目录> --backup-dir <备份目录>
python mindskiff.py return --migration <第二次迁出的操作目录> --destination new --allow-projection --backup-dir <备份目录>
python mindskiff.py restore-grok-ide --snapshot <第二次迁出的操作目录>\source\session.json --target-home <尚不存在的目录>
```

- **压缩后迁入 IDE** 可在第一条命令末加 `--compact before`，由 DSH 在迁出前生成摘要。也可用 `--compact after --compact-provider opencode-go --compact-model kimi-k3`，接收后分块生成摘要，消耗 Go 额度。两种方式都会在计费前检查独立配置和项目登记。`--keep-recent 0` 只带摘要，保留近期消息时只留下完整问答。关闭压缩时，只接受完整问答和可选的一条开头摘要。
- **回原 ID** 会核对迁出前的原生状态和已回迁轮次，只追加新增的完整问答。写入时同时保留聊天轮次和模型读取的消息顺序。**回新分支** 在原项目创建新 ID，可保留已有的开头摘要和完整公开问答。摘要进入模型上下文，不计作用户提问。回原 ID 时，新增压缩事件或半轮对话会阻止追加。
- **恢复快照** 将迁出时的原 ID、消息、已收集的原生状态和工作区资料恢复到新目录，不带回对端新增内容。查看 `target.json` 中的 `grokIdeState.issues`。缺少状态、引用损坏或仍在生成时可以迁出可读正文，不能用这份快照恢复或回原 ID。回迁还要求回执含 `returnPoint`。
- 隔离配置已验证数据库写入和原生迁移器离线导入。登录后的窗口显示和 IDE 原生续聊待验，详见[验收记录](../ACCEPTANCE.md#grok-ide)。

<a id="grok-agents"></a>

**在 Grok Build Agents Window 中交接。** 使用独立目录，先关闭占用它的窗口和 Agent Host。`$hostHome` 指向包含 `agent-host-daemon` 的目录，首次迁入也可以指定空目录。它与 IDE 的 `User` 目录分开。中控台用 `console --grok-agents-home <独立目录>` 绑定，若要与 IDE 互迁，同时传入 `--grok-ide-home <独立 IDE 配置>`。

```powershell
python mindskiff.py transfer --from dsh --session $sid --to grok-agents --target-home $hostHome --project . --backup-dir .mindskiff\backups
python mindskiff.py transfer --from grok-agents --source-home $hostHome --session $agentHostId --to aider --project . --target-home $aiderHome --backup-dir .mindskiff\backups
python mindskiff.py return --migration $migration --backup-dir .mindskiff\backups
python mindskiff.py return --migration $migration --destination new --allow-projection --backup-dir .mindskiff\backups
```

`$agentHostId` 取第一条命令输出的会话 ID。用第二条命令输出的操作目录作为 `$migration`。在 Aider 完成续聊后，最后两条命令任选其一。

- **回原会话** 会保留原生私有记录，备份当前会话后只追加新增问答。若原会话有其他改动、引用损坏或数据库日志尚未合并，写入会停止。重复回迁不重复追加。
- **回新会话** 会在原项目生成另一个 ID，保留开头的公开摘要和完整问答。密文、工具数据、附件和思考签名留在原件。回迁需要 `target.json` 里的 `returnPoint`。日常 `~/.grok`、`GROK_HOME`、旧版存储和单独的备份只用于迁出。
- **仅恢复迁出时的状态** 可以运行 `python mindskiff.py restore-grok-agents --snapshot "$migration\source\session.json" --target-home $newHostHome`。`$newHostHome` 须为尚不存在的独立目录。恢复完整的 v2 会话 ID、数据库和元数据，不合并后续问答，不复制账号或运行中的锁。
- **压缩与续聊** 从这里交给可接收摘要的应用时，可用 `--compact before` 或 `--compact after`。迁出前压缩须指定 `--compact-provider opencode-go --compact-model kimi-k3`，费用计入 Go。迁入 Agents Window 时可以只带一条摘要，或在摘要后保留最近几轮完整问答。`--keep-recent` 按消息条数计，无法凑成一轮的内容合入摘要。接收后压缩也须显式选择 Go。关闭压缩时，半轮、多个摘要或位于问答中间的摘要会阻止迁入。3.33.23 随包检查器已读回项目、轮次和模型消息，登录后窗口显示及原生续聊[仍待验证](../ACCEPTANCE.md#grok-agents)。

以下示例让 Agents Window 先接收材料，再用 Go 做摘要。历史预算为 4,096，正式会话创建前会检查摘要和近文能否放得下。要改用 DSH 的原生额度，在迁移命令里使用 `--compact before` 并去掉 `--compact-provider` 和 `--compact-model`。

```powershell
python mindskiff.py transfer --from dsh --session $sid --to grok-agents --target-home $hostHome --project . --compact after --compact-provider opencode-go --compact-model kimi-k3 --context-window 8192 --reserve-tokens 4096 --compact-window 16384 --keep-recent 2 --backup-dir .mindskiff\backups
```

<a id="trae-file"></a>

**通过 TRAE IDE 交接文件。** 此路径要求目标工作台已启用 VS Code Chat 的导入、导出命令。本机 3.5.28 的未登录测试窗口没有这两个命令，登录后是否提供待验。请先在命令面板确认。已验证[文件格式和模拟回迁](../ACCEPTANCE.md#trae-file)。生成文件后还需要人手动导入，TRAE Agent、SOLO 和桌面会话列表待验。

```powershell
python mindskiff.py transfer --from dsh --session $sid --to trae-ide --manual-chat-file --project . --backup-dir .mindskiff\backups
```

1. 将输出的操作目录记作 `$migration`。导入里面的 `chat.json`，保留这份原件。文件可包含开头摘要和完整公开问答，省略附件和思考内容。默认不调用模型。若要在发送端压缩，追加 `--compact before`。也可用 `--compact after --compact-provider opencode-go --compact-model kimi-k3` 在暂存后分块摘要，再生成文件。后者消耗 Go 额度。无需指定目标目录或续聊模型。
2. 完成续聊后，另存为项目内的 `continued.chat.json`。中控台在原交接记录上选择“回迁”，填写该文件的项目内相对路径。CLI 可任选下面一条命令回原会话或新分支。

```powershell
python mindskiff.py return --migration $migration --chat-export .\continued.chat.json --backup-dir .mindskiff\backups
python mindskiff.py return --migration $migration --chat-export .\continued.chat.json --destination new --allow-projection --backup-dir .mindskiff\backups
```

回迁会核对交接原件、请求 ID 和原有问答。请求缺失、重复、顺序变化或回复中断都会阻止写回。有新增时在本次回迁目录的 `continuation` 保存重新导出的原件。只把新增完整问答交给来源，重复执行不会重复追加。来源为 TRAE 导出或 Gemini Takeout 时只能生成文件，无法自动写回。`trae-export:sha256:…` 标识文件内容，不能用于恢复 TRAE 桌面会话。

**在 Grok App 中接手。** 使用 [Grok App 0.2.50](https://github.com/RongleCat/grok-app/tree/v0.2.50) 和本地 Grok Build CLI。先退出应用。`--target-home` 可指向空目录，或已关闭且采用 `independent` 模式的原生配置。以下示例在当前 PowerShell 中设置应用目录。

```powershell
$profileDir = Join-Path $env:LOCALAPPDATA 'MindSkiff\GrokApp'
python mindskiff.py transfer --from dsh --session $dshSessionId --project $PWD.Path --to grok-app --target-home $profileDir --backup-dir .mindskiff\backups
if ($LASTEXITCODE -eq 0) {
    $env:GROK_APP_HOME = $profileDir
    & "$env:LOCALAPPDATA\Grok\grok-app.exe"
}
```

从侧栏打开迁入的会话，按需在应用中选择模型、确认项目信任。MindSkiff 不自动授信。要把续聊内容带回 DSH，先退出 Grok App，再按[原会话回迁](#把续聊内容迁回原会话)使用本次迁移目录。反向从 Grok App 迁出并保留回迁能力时，指定 `--source-home $profileDir` 和侧栏 ID。底层 CLI 的 `agentSessionId` 用于校验关联，两种 ID 不可互换。默认目录、单独快照或没有关联 CLI 记录的会话只支持迁出。中控台用 `console --grok-app-home <目录>` 指定独立配置。

Void 的配置目录要和实际启动的 `--user-data-dir` 一致。迁入前关闭使用该目录的窗口，迁出时加 `--source-home` 才能回到原线程。中控台通过 `console --void-home <目录>` 启用该配置。默认目录、锁文件或未完成的数据库日志会阻止写入。只读来源在中控台没有回迁按钮。TRAE 的导出文件须位于当前项目内，填写相对路径。

<a id="gemini-takeout"></a>

**从 Gemini App 取出一条聊天。** 在 [Google Takeout](https://support.google.com/gemini/answer/16920332) 的 My Activity 中选 Gemini Apps，选择 JSON 格式。解压后在本机保管 `MyActivity.json`，无需把整个文件放进项目。把聊天链接 `https://gemini.google.com/app/abc123` 末段的 `abc123` 替换为实际 ID。

```powershell
python mindskiff.py transfer --from gemini-app --source-file "D:\Exports\MyActivity.json" --takeout-chat abc123 --to dsh --project . --backup-dir .mindskiff\history
python mindskiff.py console --project . --backup-dir .mindskiff\history --gemini-takeout "D:\Exports\MyActivity.json"
```

中控台只接受启动时绑定的文件。选择 `gemini-app` 后填写聊天 ID。MindSkiff 分块读取文件，按 `titleUrl` 选中 `/app/<ID>` 或 `/app/c/<ID>`，仅将匹配活动的原始对象归档。正文按含时区的时间排序，支持 [Request 和 Response 字段](https://portable-ai-memory.org/providers/google/)或[英文 Prompted 标题和 safeHtmlItem 回复](https://github.com/Coryrichter94/gemini-to-obsidian/blob/main/gemini-to-obsidian.py)。识别不了内容、缺回复或时间并列时停止。导出前就遗漏或截短的内容无法还原。附件和工具记录不进入模型。要在迁出前压缩，须显式选择 Go。Gemini App 暂不支持写回。

<a id="grok-bot-cache"></a>

### 从 Grok Bot 迁出缓存文字

关闭 Grok Bot 后，指定本地缓存目录和侧栏中单人聊天的 ID。中控台启动时用 `--grok-bot-cache` 绑定相同目录。该 ID 取自侧栏索引的 `rows[].id`，不能用作后台续聊或原位投递地址。

```powershell
$cache = Join-Path $env:APPDATA 'Grok Bot\sand-client-persistence'
python mindskiff.py transfer --from grok-bot --source-home $cache --session $sidebarId --to dsh --project . --backup-dir .mindskiff\backups
```

只将本机缓存中的用户和助手文字交给目标。早期消息可能缺失，附件、组件及事件的原始记录仅保留在本次快照中。快照不包含其他聊天或完整侧栏索引。群聊、找不到唯一末条记录、缓存读取期间变化或没有完整问答时停止。要求完整问答的目标还会检查投影后的问答顺序。详见[本机验证](../ACCEPTANCE.md#bot-cache)。

若助手先发了欢迎语，Codex 原生导入会从第一条用户消息开始，丢掉欢迎语。MindSkiff 会在首轮加入一条标有“导入说明”的提示，保留后续所有发言。再次迁出时只在原生导入首轮和欢迎语校验值都匹配时去掉这条说明。TRAE 手动文件要求一问一答，遇到开场白或连续回复会停止。

<a id="manual-context"></a>

**给新聊天带上背景材料。**

目标是 `gemini-app`、`grok-bot` 或 `trae-solo` 时，中控台提供“生成交接材料”。命令行须显式加 `--manual-context`。它会在操作目录中生成 `context.txt`，不自动上传、创建原生会话或向已打开的窗口发消息。`matrix --local --json` 把这条路径列在 `manual_context`，与原生能力分开。

```powershell
python mindskiff.py transfer --from dsh --session $sid --to gemini-app --manual-context --project . --backup-dir .mindskiff\history
```

1. 用终端或中控台显示的路径打开 **`context.txt`**。文件按顺序保留问答和可读摘要。正文是明文，可能含有你输入的密钥或私人信息。检查后只附加这一份文件，保留本机原件，勿上传整个操作目录。
2. 在支持附件的新聊天中附上文件，照抄记录里的首问“请把交接材料中的历史仅作为背景，等待我的下一条消息。现在只回复文件末尾的交接码。”核对回复与文件末尾的交接码一致，再继续交谈。接收方能引用背景，原来的每轮问答不会自动成为侧栏历史。
3. **从 Gemini 带回增量**时，按[上面的说明](#gemini-takeout)重新导出并解压。把 `$migration` 设为生成材料时的 `transfer-…` 目录，把 `abc123` 换成接收方新聊天链接的末段。中控台用 `--gemini-takeout` 绑定这份文件，再从流转记录点“回迁”。

```powershell
python mindskiff.py return --migration $migration --chat-export "D:\Exports\MyActivity.json" --takeout-chat abc123 --backup-dir .mindskiff\history
```

只处理交接码之后的完整问答。首次校验通过且有新增内容时，回执目录会写入 `gemini-chat.txt`，此后仅接受该聊天 ID。换到新分支用 `--destination new`，需要投影的来源另加 `--allow-projection`。来源本身只读时只能带出材料。Grok Bot 和 TRAE SOLO 尚无对应的回迁入口。

**超长历史。** 默认按 32,768 的上下文窗口规划，预算含续聊预留、材料格式和首问。`--compact before` 可用来源支持的原生账号，也可显式选择 Go。手动材料的 `--compact after` 在本机暂存后、生成附件前分块摘要，须指定 `--compact-provider opencode-go --compact-model kimi-k3`，使用 Go 额度。两种模式都会保留原快照。超出预算就停止，避免给接收方一份连首问都无法处理的材料。附件解析和模型实际分词因产品而异，详见[验证边界](../ACCEPTANCE.md#manual-context)。

**WorkBuddy 5.4.4** 的随包运行时按项目路径和会话 UUID 查找日志。迁入前关闭使用该配置的窗口。中控台用 `console --workbuddy-home <目录>`，命令行示例如下。

```powershell
$wbHome = Join-Path $PWD '.mindskiff\workbuddy-test\.workbuddy'
python mindskiff.py transfer --from dsh --session $sid --to workbuddy --target-home $wbHome --project . --backup-dir .mindskiff\backups
python mindskiff.py transfer --from workbuddy --source-home $wbHome --session $wbId --to dsh --project . --backup-dir .mindskiff\backups
```

第二条命令的 `$wbId` 取自首条回执。若要把新增内容送回原 DSH，会话续聊后直接使用首条回执执行 `return`。工具、图片引用、内部压缩指令和思考保留在源日志中，迁入内容包含公开正文和带标记的摘要。迁出后原件被修改时停止追加。

后台新建和续接使用 Node.js 运行安装包中的 `resources/app.asar.unpacked/cli/bin/codebuddy`。找不到安装目录时用 `MINDSKIFF_WORKBUDDY_ENTRYPOINT` 指定文件。用 `MINDSKIFF_WORKBUDDY_HOME` 或 `agents.workbuddy.home` 指定独立的 `.workbuddy`，明确选择 `models.json` 中已启用的模型 ID。密钥使用独立进程环境变量 `MINDSKIFF_WORKBUDDY_API_KEY`，请勿把密钥明文写进配置。任务仅处理文本，禁用工具。原生压缩须指定同端独立配置和 `--compact-model`。Go 压缩须另选 `--compact-provider opencode-go`。合成验收使用专用回环，仅将已核准的测试文字发给 Go。

随包运行时能按 ID 续聊。独立空配置启动后，桌面索引没有自动收录预写的 JSONL。如果该独立配置已有同账号、同项目的桌面会话，可以关闭应用后，选取其中一条的 UUID 作为 `$existingId`，为有完整末轮回答的会话单独登记索引。

```powershell
python mindskiff.py workbuddy-index --home $wbHome --session $wbId --same-project-session $existingId --title '从 DSH 接手'
```

登记沿用参考会话的账号和项目，不复制权限。账号为空、项目不符、数据库仍有日志或目标 ID 已删除时会停止。重复登记同一归属的 ID 不覆盖已有条目。索引写入与登录后的侧栏显示分开验证，当前尚未验证后者，也不支持向已打开的窗口原位投递。备份可能保留原生工具记录、思考和本地路径，请按敏感文件保管。

**ZCode 需要独立配置。** 关闭占用该配置的窗口，使用 `--target-home` 指向独立用户目录下的 `.zcode`。空库由安装包自带的 `app-server` 初始化，需要 Node.js。Windows 上自动查找安装位置，找不到时可设 `MINDSKIFF_ZCODE_ENTRYPOINT` 指向 `resources/glm/zcode.cjs`。只读迁出时无需指定目录。要回原 ID，迁出时用 `--source-home` 指定支持写入的独立库。中控台用 `console --zcode-home <目录>`。

```powershell
python mindskiff.py transfer --from dsh --session $sid --to zcode --target-home $zcodeHome --project . --model $providerModel --backup-dir .mindskiff\backups
```

`--model` 和新分支的 `--branch-model` 使用该配置已有的 `provider/model`，登记的推理级别是 `high`。留空只导入历史，续聊前需选模型。原始模型选择、工具记录和推理片段继续留在迁出快照，接收端只载入正文和可识别的助手摘要。运行时 0.18.4 还会把环境和工具提示存成用户消息。MindSkiff 根据原生可见性标记过滤这些内容，原始记录仍在快照里。已删除的会话不能按 ID 读取或追加。

**在 ZCode 桌面找回迁入的对话。** 本机安装的 3.14.5 只验过随包运行时 0.16.9，服务端要求桌面至少为 3.15.1。另用 [4.2.0](https://zcode.z.ai/cn/docs/install) 独立副本实测，打开与迁入时相同的用户配置，在「新项目」里选择迁入时的项目目录。已有项目可直接展开。首次登记后若列表仍空，退出并重开桌面。在项目下按原会话标题打开，核对历史和模型后再提问。完整历史和仅摘要都通过[续聊、重启和返回原 DSH 会话](../ACCEPTANCE.md#zcode-window)。

后台委派用 `MINDSKIFF_ZCODE_HOME` 或服务配置 `agents.zcode.home` 指定独立的 `.zcode`。通过 ZCode App Server 新建会话时请求 `plan`。0.16.9 仍可能回报 `build`，所以新建和续接都单独限制工具，只允许 `Read`、`Glob`、`Grep`，临时摘要还会禁用这三项。新任务显式填写匹配该配置默认值的 `provider/model`。续接时指定同项目与原模型，按任务 ID 续接可沿用上次模型。原生压缩需在对应端指定独立目录及 `--compact-model provider/model`。使用 Go 压缩时单独指定 `--compact-provider opencode-go` 和 Go 模型名。ZCode 的 Go 续聊回环仅用于合成验收。参见 [ZCode 运行隔离](https://github.com/zai-org/ZCode/blob/main/apps/zcode-cli/docs/usage/13-automation.md)和[配置说明](https://github.com/zai-org/ZCode/blob/main/apps/zcode-cli/docs/usage/03-config.md)。

**Void 续聊前检查模型窗口。** 本机版本对未识别的自定义模型默认使用 4096 的上下文窗口，同时预留 4096 给输出。即使窗口里能看到整段摘要，模型实际收到的历史也可能被截断。在 Void 的模型列表中打开对应模型的 Advanced Settings，按模型能力设置 `contextWindow` 和 `reservedOutputTokenSpace`。MindSkiff 的 `--context-window` 只约束迁入材料，不会改动客户端设置。若迁入内容只有摘要，Void 历史菜单会显示 `""`。第一次提问后，菜单显示真实问题。

```powershell
python mindskiff.py transfer --from dsh --session $sid --project . --to void --target-home $voidProfile --backup-dir .mindskiff\backups
python mindskiff.py transfer --from grok-agents --session $agentHostId --to codex --project . --backup-dir .mindskiff\backups
python mindskiff.py transfer --from trae-ide --source-file .\exports\demo.chat.json --to dsh --project . --backup-dir .mindskiff\backups
```

使用 `local_` ID 时，MindSkiff 会按桌面索引查找 Claude Code 的 JSONL。Windows 自动查找范围包括 `Claude-3p`、`Claude-Data`、漫游配置及商店应用目录。多份索引指向同一文件和项目时可直接迁出，标题不一致时不沿用标题。若指向不同会话或无法核对，请指定包含 `claude-code-sessions` 的桌面数据目录。例如使用第三方推理配置时，可以这样操作

```powershell
$desktopHome = Join-Path $env:LOCALAPPDATA 'Claude-3p'
python mindskiff.py transfer --from claude-desktop --session $localId --source-home $desktopHome --to dsh --backup-dir .mindskiff/backups
python mindskiff.py console --project . --backup-dir .mindskiff/backups --claude-desktop-home $desktopHome
```

`$localId` 填入完整的 `local_…` 标识。CLI 的 `--claude-home` 指向实际保存 JSONL 的 Claude Code 目录。使用普通 UUID 时，`--source-home` 直接指向 Claude Code 数据目录，中控台的桌面目录选项对普通 UUID 无效。

迁入 Desktop Code 时，工具先写入本地 Claude Code 会话，再输出接入链接。也可在 Desktop 的本地项目里用 `/resume` 选择会话。用 Claude 订阅登录、CLI 至少为 2.1.285 时，可在交互终端运行 `claude --desktop --resume <ID>`。这个启动入口不接受 API 渠道或模型参数。两端要能找到同一个 Claude Code 目录。若用 `--target-home` 创建隔离测试目录，需让目标客户端使用该目录。[Claude Code Desktop 文档](https://code.claude.com/docs/en/desktop#coming-from-the-cli)

读取压缩的 DSH 日志和写入 DSH 目标都需要 PATH 上的 `zstd`。DSH Desktop 和 CLI 共享 `DSH_HOME`，默认使用 `~/.dsh`。导入后可在 Desktop 中选择对应项目和会话，也可用 DSH SDK 的 `session/resume` 恢复。试迁移时，从设置了同一个 `DSH_HOME` 的终端启动已退出的 Desktop。无文件头的 DSH JSONL 和脱离 `state.json` 的 Kimi wire 需要加 `--native-session`。[DeepSeek Harness Desktop 说明](https://github.com/deepseek-ai/deepseek-harness/blob/master/apps/desktop/README.md)

旧版 MindSkiff 导入的 DSH 会话在第一次续聊后可能无法再次打开，原生错误为 `system/message requires a protected first surface head`。DSH Desktop 0.2.3-alpha.2 打开缺少回合结束原因的旧记录时也可能报 `Cannot read properties of undefined (reading 'kind')`。用当前版本重跑原迁移会生成新的 DSH 会话，旧 ID 保持可用。如需保留旧会话里的新增正文，可用 `transfer --from dsh --source-file <旧日志> --to dsh --project <项目>` 迁入新会话。原日志会留在原位，操作目录也会保留一份备份。

Kimi Code CLI 和 Desktop 共享本地会话。在 CLI 用 `kimi session list` 查找导入记录，也可以在 Desktop 打开对应项目后从侧栏选择会话。如果迁移指定了隔离目录，客户端须使用同一个 `KIMI_CODE_HOME`。迁出时，同一用户输入只保留一份，桌面分段保存的回答按步骤合并，压缩段保留摘要正文。迁入 Kimi 时，压缩点写成原生上下文事件。源压缩点只有边界时，保留边界以及压缩前的模型上下文。仅摘要的会话用标题填充侧栏预览，不增加用户发言。旧会话有占位气泡或因预览为空未显示时，可以重跑原迁移，生成一个修正后的 ID，原会话和回执仍可用。[Kimi Code 会话共享文档](https://www.kimi.com/code/docs/en/kimi-code-desktop/project-and-session-management.html#sharing-sessions-with-the-cli)

已安装 Kimi CLI 且目标目录的 `config.toml` 配有 `default_model` 时，迁移会通过本地 ACP 绑定默认模型，无需发起推理。也可以在 `transfer` 中加 `--model <模型别名>` 指定模型。绑定后可直接运行 `kimi -S <会话ID> -p "继续原任务"`。离线导入后，可以在首次续聊时加 `-m <模型别名>` 绑定模型。[Kimi Code 配置说明](https://www.kimi.com/code/docs/en/kimi-code-cli/configuration/config-files.html)

迁入 OpenCode CLI 或 Desktop 时，须用 `--model provider/model` 指定续聊模型。MindSkiff 在发起付费压缩前校验这一格式。请填客户端中的实际模型名。默认通过 `opencode debug paths db` 定位当前环境的数据库。导入后可在使用该数据库的 CLI 打开会话，也可以在 Desktop 顶栏按标题搜索并打开。指定 `--target-home` 时，`data`、`state`、`config`、`cache` 对应 OpenCode 的 XDG 目录，数据库在 `db/opencode.db`。用 `--source-home` 读取这种隔离目录，或让客户端指向该数据库。Windows 下，标准安装的 OpenCode Desktop 可以使用随应用附带的 CLI。自定义安装时可传 `--opencode-cli <原生可执行文件>`。[OpenCode 数据库路径说明](https://opencode.ai/docs/cli#paths)

```powershell
python mindskiff.py transfer --from claude-code --session $claudeId --to opencode-desktop --model $model --backup-dir .mindskiff\backups
```

Antigravity CLI 默认使用 `~/.gemini/antigravity-cli`。本机目录名含 `1.1.22`，实际 `agy --version` 返回 `1.5.10`。迁移时用 `--source-home` 或 `--target-home` 指定会话目录。`agy acp --help` 支持用 `--gemini-dir` 指向父目录，再用 `--app-data-dir` 指定子目录名。MindSkiff 启动 ACP 时会把显式指定的目录转换成这两个参数。

有迁移目录时可直接[用迁移回执接着聊](#用迁移回执接着聊)。只有会话 ID 时，请先关闭使用该独立库的桌面实例。将下面的目录换成迁移时的 `--target-home`，把 `$sessionId` 设为回执中的 `sessionId`，`$project` 设为迁入时的项目目录。示例提交一次后台续聊，使用原厂模型。MindSkiff 会读取 `AGY_HOME` 并为 ACP 指定会话库，直接运行原厂 `agy` 不会据此切换目录。

```powershell
$previousHome = $env:AGY_HOME
try {
    $env:AGY_HOME = 'C:\AgentProfiles\antigravity'
    python mindskiff.py call --mode resume --to agy --session $sessionId --cwd $project --text '接着上一轮总结当前进度'
} finally {
    $env:AGY_HOME = $previousHome
}
```

后续用 `--resume-job-id $jobId` 代替 `--session $sessionId` 时，MindSkiff 沿用该任务选定的会话库，此时可恢复原来的 `AGY_HOME`。工作目录和调用方须与原任务一致。若当前配置文件明确指定了另一个库，续聊会停止。旧任务仅记录了原厂目录参数时，需要保持这些参数一致。

Grok Build 默认使用 `~/.grok`，也接受 `GROK_HOME`。Grok 的原生压缩摘要可能存于会话目录下的 `compaction_checkpoints`。提供原目录中的 `updates.jsonl` 可以一起读取和备份这些检查点。[Antigravity CLI 恢复会话](https://antigravity.google/docs/cli/commands/resume) · [Grok Build 会话文档](https://github.com/xai-org/grok-build/blob/main/crates/codegen/xai-grok-pager/docs/user-guide/17-sessions.md)

Gemini CLI 的源目录和目标目录默认为 `~/.gemini`。设置 `GEMINI_CLI_HOME` 时，使用该目录下的 `.gemini`。要通过原生 CLI 压缩或按回执续聊，独立库须按 `<独立目录>/.gemini` 命名。从独立日志或缺少项目索引的旧目录读取时，传入 `--project` 指定工作区。压缩摘要和空压缩点保存为 Gemini 历史记录，以便重开后仍可读且可进入模型上下文。旧版完整 JSON 可迁出。需要回迁时，先用新版 Gemini CLI 打开旧会话，生成 JSONL 后再启动迁移。[Gemini CLI 会话管理](https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/session-management.md)

```powershell
python mindskiff.py transfer --from agy --session $agyId --to grok --backup-dir .mindskiff\backups
python mindskiff.py transfer --from grok --session $grokId --to codex --backup-dir .mindskiff\backups
```

迁移保留用户和助手正文、压缩位置及可读摘要。Codex 应用转发到其他会话的用户消息也会按原顺序迁移。Codex 本地压缩摘要会与同一轮次的重复输出合并，只有加密内容的压缩段会携带压缩位置。Claude Code 的原生 `/compact` 边界和摘要合为一条压缩记录，命令回显保留在源备份里。Claude 客户端标为 `<synthetic>` 的 `No response requested.` 占位行保留在原件中，新迁移会从正文中去掉这一行。同名用户发言和模型回复照常保留。旧回执沿用旧规则，重新迁移可创建修正后的记录。各客户端按其原生格式呈现压缩记录。源文件中的工具事件、图片和私有思考随原文件保存在本次操作目录的 `source` 下。相同源文件和目标项目重跑，沿用同一备份目录可复用已有导入。缺少 Codex 转发消息或包含重复压缩摘要的旧导入，可以重跑原迁移生成修正后的会话。

### 多目录项目和长会话

`--project` 选定目标主目录。Codex 的工作区根目录和可重复的 `--root` 一起写入 `target.json` 的 `projectMapping`。DSH 等单目录目标只登记主目录，`unmounted` 列出未挂载目录。再次迁出 Codex 分支请按 `--session` 读取，工具按分支点归档每层父线程的字节前缀，保留子线程原文件。

```powershell
python mindskiff.py transfer --from codex --session $threadId --to dsh --compact before --context-window 32768 --reserve-tokens 8192 --backup-dir .mindskiff\backups
python mindskiff.py transfer --from dsh --session $dshId --to codex --compact after --compact-provider opencode-go --compact-model kimi-k3 --context-window 16384 --reserve-tokens 4096 --backup-dir .mindskiff\backups
```

- `none` 为默认值，不发起摘要推理。CLI 只有显式指定 `--context-window` 才拦截超出预算的原文，兼容旧脚本。中控台默认传 32768。
- `before` 由源端做摘要，`after` 在接收区暂存后由目标端做摘要。默认使用相应端的运行时和账号，显式选择 Go 改用 Go 额度。原始快照、缓存和暂存材料含私有数据，请保管好备份目录。
- `--context-window` 减去 `--reserve-tokens` 是可迁入的历史预算。应为目标端的系统指令、工具、下一次提问和回答留足空间。用 UTF-8 字节数加每条记录 96 的开销保守估算历史大小，`--keep-recent` 默认最多保留 4 条近文。
- `--compact-window` 是摘要模型窗口，默认同目标窗口。单次摘要输入预算还要扣除 `--compact-reserve-tokens`（默认沿用 `--reserve-tokens`）和 `--compact-output`（默认 1536）。两个客户端附带的系统内容可能相差很大。比如目标窗口 32,768、预留 26,500，能放 6,268 的历史。另给摘要模型 16,384 的窗口、4,096 的预留，每次可提交 10,752 的材料。按实际客户端开销设置，窗口参数不会修改模型本身。
- Codex 和 Claude 写入压缩段时还要扣除标记长度。Codex 导入以助手开头的原文时，首轮说明也占空间。若摘要端报告的输入加输出预留或实际总量超过摘要窗口，MindSkiff 会在下一次请求及创建目标会话前停止。第一笔请求可能已经计费。没有用量数据时只能按提交前的估算检查。
- 由 Codex 原生压缩时，临时只读进程关闭应用、插件、记忆、命令执行和子代理，并停用该配置中名称仅含英文字母、数字、下划线和连字符的可选 MCP 服务。保留账号、模型和必需服务。配置文件、普通委派和后续对话都不受影响。系统提示仍占窗口，预留量请参考本机实际用量。
- 若错误提示窗口太小，先核实模型实际容量。窗口足够时可同步增加摘要窗口和预留量，保持每块输入上限不变。窗口固定时可增加预留、减小分块。每次沿用相同备份目录时，内容、执行端、模型和请求参数一致的摘要可复用。改变分块后有些请求会重新计费。见[原生 Codex 的实测开销](../ACCEPTANCE.md#native-opening)。
- 需要接手端继续使用某个公开工单号时，可加 `--compact-require MC-502`，多项可重复指定。系统先在迁出正文中逐项查找，生成或复用摘要后再检查将要导入的摘要和近文。每项须在一条记录内原样出现，区分大小写。缺项会停止写入，错误只给出序号。参数不会额外发给模型。请勿把密钥等敏感信息放进命令行。若缓存的摘要漏项，可调整保留的近文范围、切换摘要模型，或在目标预算允许时关闭压缩。
- 单条超长消息也会切分。先分块摘要，再逐层合并，达标后才创建可续聊会话。摘要不收敛、空答复、接口报错都会停止。发起过摘要请求时，CLI 错误信息会列出计费方、已报告的 token 总数、复用次数和用量未知的请求数。缓存命中不重复计费，服务商没返回用量时保留未知状态。用相同参数和备份目录重跑可复用已校验的摘要。`target.json` 的 `compaction` 记录计费端、分块、缓存与可用的用量数据。

在中控台选择「会话流转 → 历史压缩」，再展开「上下文预算」。摘要窗口和系统预留留空时沿用接收方设置。窗口大小须为正数，系统预留填 `0` 表示不预留。要只传摘要，把最近原文条数设为 `0`。核对关键文字时每行填一项，空行忽略。流转记录只统计这次摘要请求，另列复用次数和迁入历史估算，后续聊天用量另计。

## 把续聊内容迁回原会话

**Codex 回迁有两种显示效果。** 回到原线程或原生分支后，模型能使用新增内容，但宿主轮次列表没有单列这些问答。要逐条查阅，请显式选择下文的公开历史副本。[本机实测](../ACCEPTANCE.md#codex-return)覆盖两种效果。

按 ID 读取和回迁 Codex 时，历史文件须位于指定 `CODEX_HOME` 或其关联的 `sessions`、`archived_sessions` 目录中。复制配置后，若索引仍指向原目录，请改用原配置或通过迁移创建独立会话。

从 Claude Code、Claude Desktop 的 Code 会话、Codex、OpenCode 2.x、DSH v4、Kimi Code、Antigravity CLI / Desktop、Grok Build CLI、Void、ZCode、WorkBuddy 的独立配置、Aider 或 Gemini CLI JSONL 迁出后，记下 `transfer` 输出的“本次操作记录”目录。关闭原会话和目标会话后，用该目录把新增正文和压缩段回迁到原会话。

```powershell
python mindskiff.py return --migration $transferDir --backup-dir .mindskiff\backups
```

程序会读取目标会话，核对迁出时的历史前缀，然后把新增部分写回原会话。按会话 ID 迁出时，程序会记住原日志位置或数据目录。从独立 Claude、DSH 或 Kimi Code 日志副本迁出时，用 `--original-file <原会话日志>` 后回迁。DSH 使用原生 `session.v4.jsonl.zstd`，Kimi Code 使用原会话的 `agents/main/wire.jsonl`。Codex 数据目录变更后可用 `--codex-home` 指定。

**再次回迁时继续用第一次的 `$transferDir`。** 接手方新增内容后，再执行相同命令。原端已经接收的部分要与回执和本次读取的内容吻合，程序只追加余下的内容。两端各自继续过时，请保留两边并回到新会话。中控台的「回迁」会按来源列出新分支所需的选项，成功后在页面和审计记录里给出新 ID。具体范围见[连续回迁验收](../ACCEPTANCE.md#successive-returns)。

Antigravity 按原 ID 写回 `conversations/<ID>.db`。Grok 需使用新版 MindSkiff 生成的源快照，以同时核对 `updates.jsonl`、会话摘要、模型历史及压缩检查点。一般的 Claude Code 会话快照也会保留本地的同会话子任务和文件历史；`session_flow.py verify` 会校验关联文件的原字节。

Codex 回迁按原有顺序写入用户、助手和 compact 摘要，保留原线程日志中的加密记录。原线程尚未继续写入时，可用同一份迁移记录再次回迁，只追加目标端新增的内容。使用原模型提供方和模型配置运行 `codex resume <原线程ID>`，Codex 会把可加载的原加密条目和回迁内容带入下一次请求。默认仅写入模型历史。

**让回迁的问答也出现在 Codex 轮次列表。** 关闭目标线程，保留迁出时的备份目录。若接手端新增的都是完整问答，在中控台打开“回迁”，选择原会话或原生分支，勾选“在 Codex 聊天记录中逐轮显示新增问答”。也可运行下列命令。选择原生分支时另加 `--destination new`。

```powershell
python -B mindskiff.py return --migration "<迁移目录>" --backup-dir ".mindskiff\returns" --codex-visible-turns
```

MindSkiff 先由 Codex 写入模型历史，再向带序号的本地分页日志追加对应的显示事件，重新加载并逐条核对，回执的 `verifiedTurnIds` 列出已核对的轮次。已做过普通回迁且原端还没继续发言时，用相同迁移目录加这个选项可补显示，模型不会重复收到正文。重复执行会沿用已有轮次。已在 Codex CLI 0.177.1 和桌面宿主按 ID 读取时验证，窗口侧栏和实时刷新待验。

若增量包含压缩事件、开场白或未答完的问题，请使用普通回迁。原线程已分叉时，可用下文的公开历史副本保留两边。遇到轮次核对失败时，模型历史可能已写入。保留备份并关闭该线程，使用同一迁移目录重试。

OpenCode 把回迁内容排进原会话的持久输入队列，保留正文角色和压缩摘要。用同一数据目录在 CLI 或 Desktop 打开原会话并发出下一条消息，OpenCode 会按顺序载入各批回迁内容。待处理的回迁输入进入上下文后才会出现在 OpenCode 导出里。回执 `delivery` 给出消息 ID 和核验时的状态。`queued` 表示已入队，`consumed` 表示原会话已载入。再次执行同一次回迁会核对队列和历史。回迁时请暂停原端发言。投递前会再次读取历史和队列，但其他客户端仍可能在最后一次检查与写入之间发言。可用 `--opencode-home` 指定原数据目录。

### 回到新会话

```powershell
python mindskiff.py return --migration $transferDir --destination new --backup-dir .mindskiff\backups
```

默认 `original` 只追加目标端的增量。选择 `new` 时，Codex 在原数据目录用原生分支，Claude 按快照复制事件、重建 ID 链并带上会话专属资产。受保护字段在新 ID 下能否继续生效仍取决于原服务。其他来源须显式加 `--allow-projection`，仅继承可迁移的正文和压缩段。OpenCode 还须加 `--branch-model provider/model`。可用 `--branch-home` 指定新数据目录。没有增量时不创建空分支。

**先回 Codex 原会话，再开新分支。** 接手端继续工作后，对同一份迁移记录执行 `return --migration "<迁移目录>" --destination new`。如果迁出时的最后一轮已完成，MindSkiff 用该轮 ID 定位分支，核对继承的原始字节范围，再写入接手端的累计增量。原线程后来的独立发言留在原线程。同样的增量重试会沿用已建分支。

上次回迁写入的上下文可能没有轮次 ID。此时只有原线程新增部分与接手端增量开头完全一致，才能继承已回迁的部分并补齐后续内容。遇到分叉、原历史变化或客户端无法核对分支边界时，停止追加。原生中断提示保存在快照中，只有客户端明确标为宿主生成的提示才从新迁移的可读历史中排除。

**在 Codex 里逐条查看接手端问答。** 在中控台的「本项目的流转」中找到从 Codex CLI 或 Desktop 迁出的记录，点击「回迁」，选择「公开历史副本 · 逐条查看」。完成后，找到带「公开历史副本」标记的新记录，点「续聊」即可接着工作。每次重新打开回迁窗口，默认仍选原会话。

也可以在命令行执行

```powershell
python mindskiff.py return --migration $transferDir --destination new --codex-visible-copy --backup-dir .mindskiff\backups
```

MindSkiff 通过 Codex 原生导入接口，把迁出快照的公开正文、压缩段和接手端累计新增问答写入独立会话。它会核对分页历史和模型可读记录。可用 `--branch-home` 指定目标 Codex 数据目录。副本沿用原提供方，不能指定 `--branch-model`。保留迁出快照目录，用相同的项目、数据目录和增量重试会沿用副本 ID。要继续该副本，请用本次回迁目录作为 `call --mode resume --migration` 的参数。

副本不继承原生分支关系，密文、思考签名和工具状态留在原件。它会重新导入迁出时的公开历史，即使交接给对方时只发送了摘要。长会话请预留续聊空间。默认回原 ID 和原生分支都不会自动改用副本。

### 使用两份快照回迁

早期迁移记录可继续使用快照方式。用 `session_flow.py capture` 分别保存续聊前后的目标会话。以下以迁到 Claude Code 为例，`$claudeLog` 指同一个目标 JSONL。

```powershell
python session_flow.py capture --provider claude-code --source $claudeLog --output .mindskiff\before
# 在 Claude Code 中续聊，结束该会话后再取第二份快照
python session_flow.py capture --provider claude-code --source $claudeLog --output .mindskiff\after
python mindskiff.py return --original $codexSnapshot --foreign-start .mindskiff\before\session.json --returned .mindskiff\after\session.json --backup-dir .mindskiff\backups
```

`return` 用 `target.json` 核对迁出时生成的目标会话 ID，并检查两个目标快照的前缀。

如果原会话是 Claude Code，先关闭该会话，用 `--original-file` 指定它的原生 JSONL。`$claudeSnapshot` 指迁出时生成的 `source/session.json`，`$originalClaudeLog` 指同一会话的实际历史文件。

```powershell
python mindskiff.py return --original $claudeSnapshot --original-file $originalClaudeLog --foreign-start .mindskiff\before\session.json --returned .mindskiff\after\session.json --backup-dir .mindskiff\backups
```

Claude Code 的增量会接在原历史链上，可用原 ID 执行 `claude --resume <ID>`。回迁逐字节保留原历史，包括已有的签名思考、加密记录和原生压缩段。使用原会话的账号和模型配置续聊。外部 Agent 生成的增量仅携带可读历史和压缩摘要。

**核对接手端的历史。** 用 `return --migration` 回到原会话或新分支时，MindSkiff 先保存并校验本次计算增量所用的接手端记录。校验失败会停止写回。回迁目录的 `target.json` 在 `continuation` 中记录快照位置、接手端、会话 ID 和原始数据的 SHA-256。可以随时复查该次回迁的内容。

```powershell
python -B session_flow.py verify --snapshot "<回迁目录>\continuation\session.json"
```

快照保存客户端提供的会话原件或单会话导出，覆盖范围取决于该客户端。Claude 的会话专属工具文件和文件历史也会归档。签名和私有字段留在快照内，不插入其他模型的对话。每次回迁会占用额外磁盘空间，请把备份目录当作含有完整会话的私有数据保管。旧回执和直接传入独立快照的回迁仍按原方式使用。

## 生成按需加载的委派技能

```powershell
python mindskiff.py plugin --host codex --output .mindskiff\packages\codex
python mindskiff.py plugin --host claude --output .mindskiff\packages\claude
python mindskiff.py plugin --host dsh --output .mindskiff\packages\mindskiff-delegation
```

按 [Codex 插件格式](https://developers.openai.com/plugins/build/plugins) 和 [Claude Code 插件格式](https://code.claude.com/docs/en/plugins) 生成清单和技能。DSH 生成文件系统技能目录。输出包含本机 Python 和本仓库绝对路径，须由宿主加载。命令只创建新目录，不更改客户端设置。

## 用 MCP 派发后台任务

后台任务的派发、状态查询和 ACP 会话调度沿用 `agy-mcp` 的模式。在 MCP 客户端里配置 `stdio` 服务，填上脚本、状态文件和允许的工作目录的绝对路径。客户端重新连接时使用同一个状态文件。[agy-mcp 上游仓库](https://github.com/MindCastlePlayground/agy-mcp)

以 Codex 的 `config.toml` 为例。

```toml
[mcp_servers.mindskiff]
command = "python"
args = ["C:/work/MindSkiff/mindskiff_mcp.py", "--state", "C:/work/MindSkiff/.mindskiff/jobs.sqlite", "serve", "--root", "C:/work/project"]
```

在 `serve` 后加 `--compact-tools`，只公开 `matrix`、`models`、`threads`、`dispatch`、`wait`、`status`、`steer`、`review_permission`、`cancel`、`inbox`、`ack`。可用 `matrix(local=true, source=…, target=…)` 按需查询单条路径。完整模式另有 `agents` 和 `wake`。

**项目授权。** 每个固定项目单独指定一次 `--root`。Codex 从项目目录启动服务时，可在 `serve` 后加 `--codex-project`。启动时只额外加入当前目录，且该目录须在 Codex 用户配置的 `projects` 中明确标为 `trusted`。用户主目录、盘根和 Windows 下的 `%LOCALAPPDATA%\OpenAI\Codex` 客户端目录不会自动加入。其他受信项目仍须在对应项目启动服务或显式授权。两种参数都省略时沿用服务启动目录。更改配置后重新连接服务。

### 查询和指定 Agent 模型

`models` 查询当前执行端的模型目录，不发送提示词或创建后台任务。只有一个授权根目录时，可以直接调用 `models(agent="codex")`。如需指定项目，传项目绝对路径 `cwd`。授权项目返回 `scope="project"`。传入未授权目录，或未指定目录且没有唯一授权根时，服务在独立空目录查询，返回 `scope="isolated"` 和 `cwd=null`。此时不会加载目标项目配置，模型列表可能与项目内不同。项目任务、会话列表及交接文件仍须通过原有目录校验。返回的 `source` 标明目录来源，`model.options` 列出候选模型，`thought_level.options` 列出所选模型的推理档位。可指定 `model` 查询另一模型，或同时指定 `effort` 验证组合。没有档位选择器时，`thought_level` 可以为 `null`。

`matrix` 和完整模式的 `agents` 返回 `model_catalog` 和 `effort_mode`，描述执行端如何查询和选档。具体可用值以对应项目的 `models` 为准。

| 执行端 | 模型目录及档位 |
| --- | --- |
| agy、DSH、OpenCode、Kimi Code、Grok CLI、Gemini CLI，包括对应的 ACP 桌面入口 | 打开新 ACP 会话读取选项。只有提供 `thought_level` 的模型可选档。切换模型后重新读取选项，发送提示词前核对选择器。旧版仅支持 `session/set_model` 时，未回报的值留空。 |
| Codex、Codex Desktop | 通过 App Server 的 `model/list` 和 `config/read` 查询。新建、续接、分叉时核对返回的模型与档位，再用同一连接发送 `turn/start`。收到 `model/rerouted` 时记录变更后的模型，保留回复并标记任务失败。 |
| Claude Code、Claude Desktop | 读取 Claude Code 初始化目录，`resolvedModel` 显示别名指向的模型。默认使用 `claude-opus-5-5` 和 `medium`，可显式指定支持的档位。结果只提供一个模型的用量时可确认模型。 |
| Aider | 查询 OpenCode Go 的 Chat Completions 模型。必须指定 `opencode-go/<模型 ID>`，显式选档时校验目录并传入 `reasoning_effort`。历史文件无法确认服务端最终选档。 |
| WorkBuddy、ZCode | 从独立配置读取。WorkBuddy 须指定唯一启用的模型 ID。ZCode 须指定绑定的 `provider/model`，`effort` 只能核对默认配置或续接会话的 `reasoningLevel`。 |
| Grok App、所有 `live` 投递 | 由宿主控制模型和档位，不接受覆盖。Grok App 没有可查询的模型目录，任务完成时可读取宿主提供的 `modelId`。 |

```javascript
const cwd = "C:/work/project"
await mcp__mindskiff__models({agent: "agy", cwd, model: "gemini-4-hydrogen"})
const job = await mcp__mindskiff__dispatch({
  agent: "agy", mode: "new", cwd, model: "gemini-4-hydrogen",
  effort: "high", prompt: "检查 README 的启动步骤"
})
await mcp__mindskiff__status({job_id: job.job_id, wait_seconds: 15})
```

也可在项目目录用 CLI 调用。

```powershell
mindskiff models --to agy --model gemini-4-hydrogen --effort high
mindskiff call --to agy --mode new --model gemini-4-hydrogen-high --text '检查 README 的启动步骤'
mindskiff models --to codex
mindskiff models --to claude-code --model claude-opus-5-5 --effort medium
mindskiff models --to codex-desktop --provider opencode-go
mindskiff models --to aider --model opencode-go/kimi-k3
```

- agy 优先匹配 ACP 原生 ID。仅在没有同名原生 ID 时，才把 CLI 别名末尾的 `-low`、`-medium`、`-high`、`-xhigh`、`-max` 解析为档位。别名与显式 `effort` 冲突时任务失败。
- Codex、OpenCode、Kimi 和对应桌面入口可在 `models` 传 `provider="opencode-go"`，按协议筛选提供商目录。查询或派发特定 Go 模型时用 `model="opencode-go/<模型 ID>"`。Go 目录表示提供商能力，OpenCode 和 Kimi 的实际可选档位还取决于 ACP 会话。
- `model.currentValue`、`thought_level.currentValue` 表示查询选项。原生 CLI 和 Go 的目录查询不会执行任务，顶层 `model_id`、`effort` 留空。指定档位的任务会在发送提示词前检查支持情况。CLI 结果报告的模型或档位与明确请求不符时任务失败，已生成的回复仍可读取。
- `status` 和 `inbox` 中的 `model`、`requested_effort` 记录请求参数，`model_id`、`effort` 记录会话确认值。旧任务或未确认的值为 `null`。按 `resume_job_id` 续接时，省略模型与档位会继承上次的请求。可单独改档位，重新指定模型时按新请求选档。
- 调用方的 `callers` 路由可独立指定唤起时的 `model` 和 `effort`。原位唤起沿用已绑定会话的设置。

### 跨项目讨论和连续收件

Codex、Codex Desktop 的 App Server 和 agy 的 ACP 支持 `mode="discuss"`。用 `matrix` 的 `discuss` 字段检查目标。每个参与方分别保留最近的 `job_id`，下一轮只补新材料和需要评议的发言。讨论使用独立空目录，忽略 `cwd`，不接收项目交接、桌面投递或工具审批授权。Codex 使用只读线程并禁用执行、联网搜索和 MCP，agy 使用独立的原生存储和拒绝文件、命令、网络工具及 MCP 的权限配置。

```javascript
const caller = "review-notifications"
const first = await mcp__mindskiff__dispatch({
  agent: "agy", mode: "discuss", caller,
  model: "gemini-4-neon", effort: "high",
  prompt: "从超时日志提出一个可证伪的假设。",
  evidence: ["C:/shared/events.log"]
})
const result = await mcp__mindskiff__wait({job_id: first.job_id, caller, ack: true})
if (result.status === "completed") {
  const next = await mcp__mindskiff__dispatch({
    agent: "agy", caller, resume_job_id: first.job_id,
    prompt: "结合新的业务约定修订结论。",
    evidence: ["C:/shared/README.md"]
  })
  await mcp__mindskiff__wait({job_id: next.job_id, caller, ack: true})
}
```

- **共享证据**。仅发送 `evidence` 点名的 UTF-8 普通文件，单个最多 256 KiB，每轮合计最多 1 MiB。不接受目录、链接和二进制文件。授权根外的材料须由服务端逐个添加，例如 `serve --root C:/work/project --evidence-file C:/shared/events.log --evidence-file C:/shared/README.md`。文件授权不包含同目录其他文件。也可直接在 `prompt` 中提供文本。派发时生成快照，正文会进入任务库和执行端会话，分享前请去除敏感信息。两端结果中 `evidence` 的文件名、字节数和 SHA-256 可用于核对材料是否一致。
- **续接**。同一执行端沿用同一 `caller`，优先传上一轮的 `resume_job_id`。仅传 `resume_session` 时会查找已知的最近任务。讨论只接受同一调用方已有的讨论会话。普通项目任务还须匹配工作目录。每轮有独立任务号，`parent_job_id` 指向上一轮，`root_job_id` 指向首轮。讨论默认沿用已确认的模型和档位，每轮在发送前复核。显式切换模型时可重新选档。
- **保留进程**。agy 讨论默认空闲保留 90 秒，普通 agy 项目任务默认不保留。可用 `keep_alive_seconds` 设置 0 到 300 秒，0 表示本轮结束后关闭。进程已退出时按原生 ID 恢复。提示词可能已送达时不自动重发。Codex 每轮重新连接 App Server 并恢复原线程。用 `metrics.reused` 区分进程复用，`startup_ms` 和 `resume_ms` 分别记录启动与恢复耗时。首轮没有恢复步骤。执行端上报的缓存读数见 `progress.usage.cachedReadTokens` 或 `cached_input_tokens`。字段缺失表示未知，进程复用和会话连续性都不能证明缓存命中。
- **等待**。`wait` 等到任务结束或需要审批，`timeout` 可限制等待秒数，超时返回当前状态。审批后用同一个任务号继续等待。同一连接可并行等待最多 16 个请求，并继续查询、审批或取消任务。客户端取消等待不会取消后台任务。客户端自身超时后可按原任务号重连。结束后的正文只在 `reply`，进度里保留用量等信息。传 `caller` 和 `ack=true` 可在返回终态时一并确认收件，仍可通过 `status` 读取。需要收到结果再确认时，保留单独的 `ack`。

命令行可用 `mindskiff call --to agy --mode discuss --caller review --text "独立分析" --evidence C:/shared/events.log --keep-alive-seconds 90`。直接运行 CLI 时每个 `--evidence` 明确授权一个文件。续接用 `--resume-job-id <上轮任务ID>`，收件用 `mindskiff job wait <任务ID> --caller review --ack`。

### 原生协议与执行中的任务

`matrix` 的 `protocol`、`fork`、`steer` 和 `review_permission` 表示各执行端的调度能力。Codex 与 Codex Desktop 的后台任务每轮各自启动一个 `codex app-server --listen stdio://`，由后台进程维持连接。临时摘要另开只读、临时线程。已打开的桌面会话仍走宿主授权的 `live` 入口。

```powershell
mindskiff threads --to codex --cwd C:/work/project
mindskiff threads --to codex --cwd C:/work/project --session <会话ID>
mindskiff call --to codex --cwd C:/work/project --mode fork --session <会话ID> --text '在新分支里检查测试'
mindskiff job status <任务ID>
mindskiff job steer <任务ID> --turn-id <轮次ID> --text '优先检查失败用例'
mindskiff job review_permission <任务ID> --request-id <请求ID> --approve
mindskiff job cancel <任务ID>
```

- MCP 的 `threads(agent="codex", cwd=…)` 只列出该项目的原生会话元数据。用 `cursor` 传入上一页的 `nextCursor`，或用 `session_id` 读取单条。分叉用 `dispatch(mode="fork", resume_session=…)`，也可指定同一调用方的 `resume_job_id`。新会话 ID 见 `status.session_id`。
- 运行中的 `status` 可返回 `turn_id` 和 `progress`。不同协议可提供正文片段、工具状态、计划和用量。正文片段最多保留最近 16,000 个字符，完整答复见结束后的 `reply`。模型和档位来自执行端确认，无法据此独立核验供应商内部计算过程。
- `steer(job_id=…, turn_id=…, prompt=…)` 只向 MindSkiff 正在运行的 Codex 轮次追加指令。用返回的 `id` 核对 `status.steering`。排队为 `queued`，发送中为 `sent`，服务端确认收到为 `accepted`，拒绝或未发送为 `rejected`。已发送但连接中断且无法确认时标记为 `unknown`，不会自动重发。取消通过 `turn/interrupt` 发出，以最终状态为准。
- `awaiting_permission` 时先核对 `permission_request`，再用 `review_permission(job_id=…, request_id=…, approve=true/false)` 作答。Codex 的命令和文件修改按请求审批，额外权限申请的授权范围是本轮。未经支持的交互请求不会自动批准。
- Claude Code 和 Claude Desktop 通过双向 `stream-json` 处理输入、增量输出、工具审批和中断。WorkBuddy 也用双向 `stream-json`，保留禁用工具和历史核对。ZCode 用自己的 App Server 订阅并关联本轮事件。ACP 入口使用原生会话、权限请求和取消。Grok App 使用 Session API，Aider 按历史文件续接。

### 任务续接与收件

- 调用 `dispatch` 时传 `agent`、`cwd`、`prompt`，保存返回的 `job_id`。断开连接后后台任务继续运行。重新连接后用 `status` 查看执行结果。需要继续同一个执行方会话时，用新的 `dispatch` 传 `resume_job_id`。续接沿用原任务明确指定的模型，也可以传新的 `model`。
- 传 `caller` 可在客户端重连后使用 `inbox` 收取已结束的任务。处理完用 `ack` 确认。
- 要直接唤起调用方原会话，将下面的配置保存为 JSON 并在启动参数末尾追加 `--config` 和该文件的绝对路径。给 `dispatch` 传同名 `caller` 和 `wake_caller: true`。后台会话结束后，原会话会收到任务状态和回复。回传正文超过 16,000 个字符时，通知包含前 16,000 个字符，完整结果可通过 MCP 的 `status` 读取。也可用 `status` 查询 `wake_job_id`。原会话被占用等原因导致唤起失败时，待会话空闲后调用 `wake` 并传 `retry: true`。

```json
{
  "callers": {
    "project-chat": {
      "agent": "codex-desktop",
      "cwd": "H:\\路径\\项目",
      "session_id": "填入原生会话 ID"
    }
  }
}
```

`callers` 的每条唤起路由可加 `model`，指定调用方继续时使用的模型。省略时使用该 Agent 的默认模型选择。该设置独立于后台任务的模型。CLI 和 Desktop 共享本地会话存储时，唤起会通过对应运行时续接原生 ID。Claude Desktop 使用 Code 会话。

`agents` 列出启动方式。DSH 使用自带的 ACP profile，在 Windows 标准安装下可以直接调用 Desktop 附带的运行时。启动、续接和桌面查看要使用同一个 `DSH_HOME` 和项目，Kimi 对应 `KIMI_CODE_HOME`。DSH 的 ACP 新会话可能仍使用官方默认模型。使用其他提供方时，按 ACP 模型选项原值传入 `--model '["<提供方 ID>","<模型 ID>"]'`，仅在桌面修改默认值可能导致后台任务报 `MISSING_CREDENTIAL`。Gemini CLI 使用 `gemini --acp`，启动和续接使用同一个 `GEMINI_CLI_HOME` 与项目目录。

配置文件的 `agents` 可指定某个 Agent 的 `command`、`args`、`transport`、`env` 或 `inherit_env`。ACP 配置还接受 `mcp_servers`，可在新建或恢复的会话中挂载所需的 MCP 服务。状态库保存在本机，其中包含后台任务提示词和回复。

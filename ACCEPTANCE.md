# MindSkiff 会话迁移验收

<a id="local-20261213"></a>

> 历史验收中的旧产品名、环境变量和 `.mindcore/` 证据路径按当时记录保留。当前操作示例使用 MindSkiff 名称。

## 2026-12-13 本机验收 · MindCore 0.2.0

**本机识别 8 个 CLI 和 16 个桌面入口。** 576 个有向组合含同端复制。324 个方向支持正文和压缩段，再有 76 个涉及 Grok Build IDE 或 Agents Window 的往返方向按完整问答验证。满足回迁条件时，360 个直接追加，40 个进入 OpenCode 原会话队列。另有 60 个方向可单向迁出。合计 460 个方向已用合成历史验证存储读写。另有 23 个方向可生成 TRAE IDE 手动导入文件。余下 93 个方向中，[69 个可生成新聊天的背景材料](#manual-context)，24 个缺少 TRAE SOLO 来源读取路径。两种手动方式均不计入原生读写。两种压缩时机共 [920/920 个存储组合通过](#compact-matrix)。在线压缩和摘要续答共用 128 次 Go 请求，组内只复用完全相同的输入。用 `python mindskiff.py matrix --local --json` 查具体方向和条件。以下分别记录存储、模型答复、桌面显示和委派。

| 范围 | 已通过 | 边界 |
| --- | --- | --- |
| 本机 18 个读写入口 | 324/324 个正向存储用例。按 13 个独立存储回到原会话，169/169 个组合通过 | 288 个入口组合直接追加，36 个由 OpenCode 原 ID 入队。Aider 按历史文件定位。Void、ZCode、WorkBuddy 和 Grok App 要求独立配置，Grok App 回迁还要配对 CLI 历史 |
| [Grok Build IDE](#grok-ide) | 从 IDE 迁往 18 个常规入口，18/18。向 IDE 迁入 22/22，含同端复制。已补测 Agent Host v2 作为可回迁来源。可写来源回原 ID 和新分支均通过。缺少状态的旧样本另验 18 个方向的单向迁出 | 只向已登记当前项目且已关闭的独立配置写入开头摘要及完整问答。新分支不复制密文、工具或附件 |
| [Grok Build Agents Window](#grok-agents) | 迁往常规目标 18/18，迁入 22/22，另验回到 IDE 及双方互迁。20 个可写来源均已验回原 ID 或原队列及新分支 | 关闭的独立配置可接收一条开头摘要、完整问答或两者。原 ID 回迁要求原生状态完整且可核对。应用随包检查器读取和 Aider 真实续聊分开验收 |
| [TRAE 手动交接](#trae-file) | 首批 22/22 个来源生成 `chat.json`。其中 18 个验证直接追加，2 个验证 OpenCode 原队列，这 20 个均另验新分支 | 离线运行随包的聊天导入导出代码。模拟另存续聊文件，未计入桌面收件或原生写入 |
| 首批 2 个只读来源 | TRAE IDE 和 Gemini App 各迁往 18 个常规目标及两个 Grok Build 桌面入口，共 40/40。检查源数据未改和重复迁入 ID 稳定 | TRAE IDE 使用合成的 VS Code Chat 导出文件，未覆盖 TRAE Agent 或 SOLO。Gemini App 只验合成 Takeout。两者均不能回原会话 |
| [手动背景材料](#manual-context) | 23 个来源 × 3 个目标，共 69/69。Gemini 模拟导出回迁覆盖 20 个可写来源 | 本地只生成 `context.txt`，不登记原生会话。模型读取材料与桌面收到附件分别验证 |
| [Grok Bot 只读缓存](#bot-cache) | 新增 20 个存储方向、1 个 TRAE 手动文件、3 个背景材料方向。均验证两种压缩时机 | 单人聊天可见文字，未验证完整云端历史、写回、原位投递或原生推理 |
| TRAE SOLO | 作为目标可生成材料。SOLO 按 TRAE 内的模式计数 | 缺少可核验的单聊天来源。未计入 20 个可读写入口、3 个只读来源或 16 个后台委派接收端 |
| Grok Build 3.33.23 | 安装目录仍为 Cursor。IDE 按 composer 提取，Agents Window 按 Agent Host 会话提取。核对本机 63 份会话元数据，归档顺序、摘要去重和多根目录用合成库验证 | 两种桌面存储与 Grok Build CLI 分开，实际历史未发送给模型 |
| [Void](https://github.com/voideditor/void/blob/main/src/vs/workbench/contrib/void/browser/chatThreadService.ts) | 独立配置中的单个线程可迁入、重开、续聊并回迁。验证同库其他线程不变、重复返回不重写以及占用时拒绝写入 | 只读访问默认配置。统一存储键为 `void.chatThreadStorageII`，快照只保留选中的线程 |
| 回新会话 | 本机独立存储 169/169，加上 Gemini CLI 格式为 196/196。核对新 ID 或文件、重复执行、完整 24 项再迁出、原件和中转会话不变 | Codex 用原生 fork，Claude 复制历史及已归档资产，其他存储要求 `--allow-projection`。这组用例不调用模型 |
| 扩展兼容测试 | 加上本机未安装的 Gemini CLI 格式，带压缩段的正向测试 361/361、另四类保留原件的迁出 76/76、原会话回迁 196/196 | 包含上述本机子集。合成存储能读写不代表原生应用能显示 |
| 中控台 | Chrome 桌面宽 1400、移动宽 390。完成合成 Claude → DSH → 原 Claude 增量回迁、Void → Aider、Void → ZCode → DSH、Void → WorkBuddy → DSH、Void → Grok App → 原 Void、Grok App → Void、会话 ID 错误提示、ZCode 模型格式错误提示、TRAE 项目内文件迁出和越界路径拦截、Gemini Takeout → DSH 单聊迁出和无效 ID 拦截。检查键盘交换方向、只读来源、委派树、审计、矩阵与额度 | 周期过 3/7 时预期为 42.86%，手填 55%。未获取各厂商的实时账单 |
| 自动化 | `python -B -m pytest -q --tb=short -rs --ignore=test_readonly_matrix.py` 在本次桌面修复前通过 167 项。`test_readonly_matrix.py` 分批通过 8 组共 152 个方向，含未配对 Grok App、Void、旧结构 ZCode 和 WorkBuddy 各 19 个方向，与上面矩阵交叉 | 未配置 `MINDCORE_GEMINI_ENTRYPOINT`，跳过 Gemini 原生回环 1 项。合成格式测试独立执行 |

**委派并发。** 6 个线程同时向同一任务库申请不同目录，默认只接受 4 个任务，释放名额后允许再派。用 `MINDCORE_MAX_JOBS=6` 单独测试，5 个目录已占用时，同一目录、父目录和子目录仍拒绝新建，第 6 个独立目录可以执行。测试只核对任务库的登记与领取，不启动模型。

**复测口径。** 逐个方向取最后一次执行结果。加入 Void 读写前，正向首轮 224/225，Antigravity Desktop → OpenCode 在并发导出时报错，单独复测通过。原会话回迁首轮 81/100，修复 Aider 历史解析后，分别以 Aider 作来源和目标复测，各通过 10/10，交集为 Aider 自身。原始报告在本机 `.mindcore/transfer-matrix/`，正向对应 `run-20261212T194634848243Z` 和 `run-20261212T195321516601Z`，回迁对应 `roundtrip-20261212T194801945131Z`、`roundtrip-20261212T195813543470Z` 和 `roundtrip-20261212T200412040170Z`。

<a id="receipt-resume"></a>

### 凭迁移回执接手，再按任务号续聊

**回迁前保留接手端记录。** 2026-12-13 用 Claude Code 合成历史迁往 Antigravity Desktop 独立库，接收后调用原生 agy ACP 压缩。两次真实续聊均从历史答对口令，每轮回迁都核对快照中的接手端、会话 ID、原生数据摘要和完整公开记录。重复回迁没有重复追加。原生通道未报告摘要 token 数。此项未操作桌面窗口。

离线用 DSH 迁往 20 个原生目标，逐一验证迁后压缩、续写和回迁快照。另用 DSH、Grok Build IDE、Agents Window 分别迁往 Claude Code 和 TRAE IDE 手动导入文件，6 个迁前压缩方向通过。经 DSH 中转回到 17 个入口的原会话和新分支，34 项均逐字节核对接手端日志。Claude 的 4 种压缩时机和回迁目的地组合保留了接手端签名及工具文件，写回的对话没有混入接手端私有思考。模拟快照写入失败时，来源保持原样。以上为新增快照的覆盖范围。

**中控台接手。** 2026-12-13 用 Chrome 桌面宽 1400 和移动宽 390 操作隔离项目。将 Antigravity Desktop 合成会话迁入 agy，在流转记录中按 Enter 打开续聊，发送不含口令的原话。第一次答对后按 Esc 关闭，刷新页面，取回答复并再问一次。两次任务的原生 ID 相同，第二次挂在第一次任务下，回迁前来源文件逐字节未变。回到原 ID 后从回迁记录再问，第三次也答对。三次均使用原生 agy ACP，未测试桌面窗口投递。重启中控台后，两条记录能分别读取自己的最新答复，通用状态未包含口令。

从 TRAE IDE 合成导出文件迁入 DSH 后，记录显示只读迁出并提供续聊，不提供回迁。打开续聊后替换回执，发送返回 HTTP 400，草稿保留，未生成新任务。截图在本机 `.mindcore/receipt-ui-35hc5tyj/`，包括 `desktop.png`、`mobile.png`、`returned-chat.png`、`readonly.png` 和 `stale.png`。沿用[控制台分区参考](https://www.pinterest.com/pin/866239309606773349/)和[表单分组参考](https://www.pinterest.com/pin/866239309608227504/)，将续聊与回迁放在对应记录内，窄屏保留会话标识、答复和输入框。

**连续验收。** `python -B receipt_matrix.py` 显示本机剩余方向、正在执行的数量、已核验轮数和失败位置，不调用模型。矩阵中已有双轮实测记录的方向直接跳过。其余结果保存在本机 `.mindcore/receipt-matrix.sqlite`，按来源和目标去重。需要独立复测时另给 `--state <新库路径>`。

运行 `python -B receipt_matrix.py --run-billable --workers 6` 会发送真实请求。可用 `--source` 和 `--target` 限制范围。每个方向先按迁移回执续聊，再按任务号续聊。agy 两个入口使用原生模型，Codex 两个入口用 Go gpt-6-luna，其余使用 Go kimi-k3。验收只使用临时项目和合成历史。各方向使用独立会话库，先核对迁入内容，再核对答复、收件确认和回迁。Grok App 依赖 Windows 的 pywin32，退出独立宿主后一次回迁两轮。只读来源核对原文件保持不变。

队列有空位就会派发下一个可运行的方向。每个工作进程启动时接收一次合成历史，后续只派发来源和目标，每个方向独立创建可写会话库。单个调度进程中，独立配置的 ZCode 可并行两路，其余目标各一路，两个 agy 入口共用一路。连续失败两次会暂停该目标，其他目标继续。重新启动会跳过通过、失败及仍标为运行中的记录。修复后可用 `--retry-failed` 重试失败项，可能再次计费。进程中断留下的运行中记录须先核实，避免重复发送。临时文件被 Windows 短暂占用时，单独重试清理。可在启动进程前把 `TEMP` 和 `TMP` 指向空间充足的临时目录。

**回迁后真实续聊通过 34/34 项。** 17 个入口分别经 DSH 中转，回原会话和新分支各问一次。随机口令只写入中转会话的新增问答。回迁后，后台任务凭回迁目录定位项目、会话库及原 ID 或新分支，答对口令后再从原生库读回完整历史和最后一问一答。OpenCode 原会话从输入队列载入，Codex 分支读取父线程在分支点之前的记录。Grok App 用隔离宿主打开原会话，新分支用单独的库。此处只覆盖 DSH 中转，不能据此外推其他中转端或桌面窗口可见性。

| 实际推理通道 | 回迁入口 | 通过 |
|---|---|---:|
| agy 原生 ACP | agy、Antigravity Desktop 独立库 | 4/4 |
| 直连 OpenCode Go | Codex CLI 和 Desktop 使用 gpt-6-luna。OpenCode、Kimi 的 CLI 和 Desktop 及 Aider 使用 kimi-k3 | 14/14 |
| 隔离测试网关连接 Go kimi-k3 | Claude Code、Claude Desktop、DSH CLI 和 Desktop、Grok Build CLI、Grok App、WorkBuddy、ZCode | 16/16 |

`python -B test_return_resume.py --workers 6` 离线检查项目、身份、历史和快照，34/34 通过。本机这次准备耗时 22 秒，执行耗时 22.4 秒。不同来源用独立进程，同一来源的原会话和新分支共用一次迁移。可用 `--source agy-desktop --destination original` 仅复查指定方向。来源筛选也适用于压缩和双轮续聊测试，准备数据时按需启动 Codex 和 OpenCode。

要重新调用模型，运行 `python -B test_return_resume.py --run-billable --all-local --workers 6 --state .mindcore/return-checks.sqlite`。复用同一进度库可跳过已通过项，另加 `--retry-failed` 重试失败项。单项可将 `--all-local` 换成 `--source agy-desktop --destination original`。进度库与迁入双轮测试分开保存。`matrix --local` 的 `return_resume_replay` 按中转方向标记上述实测。

**首批离线检查。** `python -B test_compact_matrix.py --offline --workers 8` 通过 880/880 个存储组合，覆盖 440 个方向的迁前和迁后压缩。22 个来源可向 17 个有后台续聊入口的目标迁移，共 374 个方向。5 个桌面目标还可以显式选择配对的 CLI，因此每种压缩时机有 484 种执行选择，两种时机合计 968 次。测试运行实际 CLI，在入队前拦截任务，核对执行端、项目、会话 ID 或历史文件、模型和会话库目录。覆盖 16 个不同执行端，未调用模型或打开窗口。调整模型与历史检查后，另用 Gemini App 迁前压缩复测 Codex Desktop、OpenCode Desktop、Aider、ZCode、Kimi Desktop，5/5 通过。

**本机后台续聊 391/391 个方向通过，共 782 轮。** 23 个来源分别迁往 17 个有后台续聊途径的目标。48 个方向使用原生模型，159 个直接使用 OpenCode Go，184 个通过隔离测试网关使用 Go。306 个方向验证追加回原会话，34 个方向验证进入 OpenCode 原队列，51 个方向核对只读来源未改。新增 Grok Bot 来源见[单独记录](#bot-cache)。每个方向只计最终通过的两轮，重试消耗另计。后台答复、桌面可见和向已开窗口投递分别验收。

首批 374 个方向中，前 23 个方向的 46 轮包括 10 轮 agy 原生和 36 轮 Go，见下表和后续记录。其余 351 个方向使用完整合成历史，逐个验证 702 轮，包含失败后复测。2026-12-13 本机共享进度库的成功记录跨时 1,790.7 秒，单项执行时长合计 10,889 秒。合计时长包含并发期间的等待，不能当作串行对照实验。用 `matrix --local` 查看本机结果，`migration_resume_replay.evidence` 区分内置的 23 条记录和本机进度库。离开这台机器后未携带进度库的方向会显示为待验。

**首批 12 个方向共 24 轮。** 用临时项目和合成历史，随机口令只写在迁出前的对话中。首次 `call --mode resume --migration` 从回执确定项目和会话，第二次按 `--resume-job-id` 接续。每轮都经后台进程执行，核对模型答复、原生 ID 或 Aider 文件、目标新增记录、收件和确认。执行环境故意指向另一个空目录，确认没有读写该目录。前两次试验的第二轮显式传入相同项目，其余十次省略项目，按任务记录恢复。

| 来源 → 接收端 | 摘要处理 | 实际续聊 | 回迁检查 |
| --- | --- | --- | --- |
| Gemini App → Aider | 迁前 Go，522 个 token | Go `kimi-k3` | 原导出文件不变 |
| TRAE IDE → Aider | 完整历史 | Go `kimi-k3` | 原导出文件不变 |
| Claude Code → agy CLI | 迁后 agy 原生 | agy 原生 | 原 ID |
| Claude Code → Antigravity Desktop 库 | 迁后 Go，459 个 token | 指定 `agy`，原生 ACP | 原 ID |
| Claude Code → Kimi Code | 迁前 Go，563 个 token | Go `kimi-k3` | 原 ID |
| Claude Code → Codex | 完整历史 | Go `gpt-6-luna` | 原 ID |
| Claude Code → OpenCode | 完整历史 | Go `kimi-k3` | 原 ID |
| Grok Build IDE → agy CLI | 迁后 agy 原生 | agy 原生 | 原 ID 和新分支 |
| Grok Build Agents Window → Antigravity Desktop 库 | 迁前 Go，440 个 token | 指定 `agy`，原生 ACP | 原 ID 和新分支 |
| agy CLI → Aider | 迁前 agy 原生 | Go `kimi-k3` | 原 ID |
| Grok Build IDE → Kimi Code | 完整历史 | Go `kimi-k3` | 原 ID 和新分支 |
| Grok Build Agents Window → agy CLI | 完整历史 | agy 原生 | 原 ID 和新分支 |

10 个可回迁的方向每轮只追加一问一答，逐轮重复回迁，原记录和上次已写入的部分均保持不变。前 10 个方向核对了提问内容和模型答复。移除回执续聊中的子任务指令后，最后两个方向还逐字核对了目标历史中的用户原话，矩阵以 `exact_prompt_verified` 标记。普通任务委派保留原有指令。

4 个以 Grok Build 为来源的方向均另建了新分支，两次执行得到同一个新 ID，完整问答一致。这些测试读写独立合成库，未打开已登录的 Grok Build 窗口。`agy` 读取独立桌面库也不证明桌面窗口可见。

**首批用量。** 上表 4 次 Go 摘要统一用 `kimi-k3`，共报告 1,984 个 token。24 轮续聊中，10 轮用 agy 原生模型，14 轮用显式 Go 模型。续聊和 agy 原生摘要未统一取得 token 数，仍按未知记录。实测中另有两次 agy 原生摘要用于发现和定位下述问题，用量未知。这里的用量与[分组压缩矩阵](#compact-matrix)分别统计。

**第二批 11 个方向共 22 轮。** 每个方向均通过随机口令回忆、两次用户原话逐字核对、原 ID 续聊、收件确认和重复回迁。以 Grok Build 为来源的 8 个方向另验新分支。下表列出实际推理模型。测试网关只向 Go 发送匹配的合成对话，矩阵中以 `inference_via=test-loopback` 标注。

| 来源 | 目标 | 摘要 | 续聊 |
| --- | --- | --- | --- |
| Grok Build Agents Window | Kimi Desktop | 迁前 Go，567 个 token | Go kimi-k3 |
| Grok Build IDE | Codex Desktop | 无 | Go gpt-6-luna |
| Claude Code | OpenCode Desktop | 迁后 Go，395 个 token | Go kimi-k3 |
| Grok Build Agents Window | Claude Code、DSH Desktop、Grok CLI | 无 | 测试网关 → Go kimi-k3 |
| Grok Build IDE | Claude Desktop、DSH CLI、ZCode | 无 | 测试网关 → Go kimi-k3 |
| Claude Code | WorkBuddy | 无 | 测试网关 → Go kimi-k3 |
| DSH CLI | Grok App | 无 | 测试网关 → Go kimi-k3，重启窗口后查看答复 |

Claude 客户端指定 `claude-opus-5-5` 和 medium，实际推理由测试网关转发给 Go，未验证 Claude 原生额度。Grok CLI 1.0.92 在恢复时沿用会话模型，测试显式选择 `mcgateway`。Grok CLI 和 App 发出的额外单条请求未转发。ZCode 首次收到答复后因校验函数名称错误中断，修复后两轮通过。Grok App 用 `python -B test_grok_app_replay.py --receipt --window`，两轮合并回迁，重启后截图位于 `.mindcore/gaui-fw2jtt5r/reopened.png`。其余用 `test_receipt_replay.py --run-billable` 指定来源和目标。

**agy 迁前压缩后回迁。** 首次运行发现 agy 1.5.10 打开来源库后，SQLite 快照在偏移 27、95、98、99 处发生变化，表结构、所有表的记录及会话 ID 均相同。回迁现在只允许 SQLite 文件头的变更计数、版本校验计数和写入库版本在首次追加前发生差异。其余字节仍参与检查。写入前再次核对加锁后的快照。修复后通过上表最后一项，原始快照保持不变。`test_agy_session.py` 另测其他头字段、原有步骤和私有记录被修改时的处理。

**复测。** `test_receipt_replay.py` 只在显式提供 `--run-billable` 时运行。可用下列命令分别核对两种压缩时机和两类 Grok Build 会话。测试会消耗对应额度并在结束后清理临时库。

```powershell
python -B -u test_receipt_replay.py --run-billable --source agy --target aider --compact before --compact-provider native
python -B -u test_receipt_replay.py --run-billable --source grok-ide --target agy --compact after --compact-provider native
python -B -u test_receipt_replay.py --run-billable --source grok-agents --target agy-desktop --compact before --compact-provider opencode-go
```

<a id="compact-matrix"></a>

### 迁前和接收后压缩 · 460 个方向各测两次

**920 个组合均通过。** 23 个来源分别交给 20 个目标，每次使用隔离库或合成导出。输入估值 3,191，接收端总窗口按 6,144 规划，预留 4,096 后可用 2,048。每个组合都核对摘要中的随机口令、保留的最后一轮原文、处理端、摘要计费渠道、正式写入前的预算和迁后暂存。问题只提供新随机值，模型需要从迁入内容中找回旧口令。

| 压缩时机 | 通过 | 回原会话追加 | OpenCode 原 ID 入队 | 只读来源不变 | 实际 Go 请求 | Go 报告的 token |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 迁前 | 460 | 360 | 40 | 60 | 48 | 32,382 |
| 接收后 | 460 | 360 | 40 | 60 | 80 | 54,462 |
| 合计 | 920 | 720 | 80 | 120 | 128 | 86,844 |

每组由 OpenCode Go `kimi-k3` 实际生成一次摘要、回答一次。测试程序只在组内复用完全相同的请求，逐次核对提示词、模型、输出上限和请求会话标识。迁前复用 436 对，接收后复用 420 对。每个组合独立导入、重读、按目标格式写入续答并再次读回。800 个允许回迁的组合各执行两次回迁，第二次核对原记录或队列项未变。120 个只读组合核对来源字节未变。此项验证存储、压缩及模型材料，原生订阅、真实窗口、应用是否已消费队列另行验收。

首批 880 个组合用 84 次请求，共 57,561 个 token，见本机 `.mindcore/compact-live-20261213.log`。补测 Grok Bot 时，Aider 两种时机用 4 次请求，共 2,686 个 token。其余 19 个目标共 38 个组合，使用 40 次请求，共 26,597 个 token，见 `.mindcore/compact-grok-bot-rest-1827.log`。以上仅统计通过用例，不含失败尝试，也不含[手动背景材料](#manual-context)和 TRAE 手动文件。

复测命令为 `python -B -u test_compact_matrix.py --run-go --workers 8`，只验存储时改用 `--offline`，按需加 `--source`、`--target` 或 `--mode before`。OpenCode 两个入口现在会在调用摘要模型前检查续聊模型的 `provider/model` 格式，避免已经生成摘要才发现不能导入。

<a id="grok-ide"></a>

### Grok Build IDE 的独立配置和原生状态

**旧聊天读取。** `Cursor` 目录下 3.33.23 随包的 `cursor-agent-host` 注册了 `cursorAgentHost.developer.migrateLegacyChats`。在隔离进程中只运行 `agent-host-import/import-process.cjs` 的 `VscodeDbSource.openChat` 读取阶段。两份合成 `state.vscdb` 都能由 MindCore 读出一问一答。缺少 `composerData.conversationState` 的样本被客户端跳过，原因为 `no-head`。状态无法解码的样本返回 `undecodable-head`。源文件字节保持不变。这类快照没有自动回迁点。

**往返和恢复。** `python -B test_cursor_matrix.py` 在 `.mindcore/gbi-matrix-zo556edx` 完成 18 个本机目标。每个目标模拟续写一轮，核对回原 ID、另存公开问答、再次执行不重复写入。这组不调用模型。单元测试另验已知关联记录缺失、私有字段改动、占用、未合并日志、半轮问答和新增压缩点会阻止写入。

**迁入 IDE。** `python -B test_cursor_inbound.py --run` 在 `.mindcore/gbi-inbound-rfjxiwaf` 一次通过 22/22 个来源。重复迁入沿用同一个 ID，原会话和已有的 IDE 会话保持不变。模拟在 IDE 增加一轮后，19 个可写来源均能回到新分支，重试不重复建分支，再迁到 DSH 时角色、内容和顺序一致。回原 ID 有 17 个直接追加，OpenCode 的 CLI 和桌面入口各核对同一条持久队列记录，重试不重复入队。当时使用的旧版 Agent Host、TRAE IDE 和 Gemini App 三个只读样本没有回迁入口。已用下述可写 v2 会话单独补验 Agent Host → IDE。Codex 两个入口各用独立生成的原生索引。

**Codex 目录隔离。** 并行测试中，复制配置里的索引仍指向原目录的历史文件。现在按 ID 读取或写回时核对历史路径。单元测试验证其他配置里的原件保持不变，且未发出恢复或追加请求。`.mindcore/gbi-inbound-bgoewb4b` 复测 Codex Desktop → IDE → 原 ID 和新分支，Windows 扩展路径前缀 `\\?\` 与普通盘符路径都能定位同一份历史。

**真实接手。** `python -B test_cursor_replay.py --run-go --go-model kimi-k3` 在 `.mindcore/gbi-vjbd4__x` 将完整合成会话迁入 Aider。Aider 两次答对只在源历史中出现的随机口令，每轮回原 ID 后再重试，数据库字节不再变化。用 `restore-grok-ide` 恢复迁出时的原 ID 和原始内容，另用 `--destination new --allow-projection` 两次得到同一新 ID。3.33.23 随包读取器对这三份数据均报告打开成功，无缺件或丢弃轮次。下表是补写模型消息引用前的读取结果，只记录聊天轮次和关联数据。

| 隔离样本 | 轮数 | 关联数据块 | 压缩归档 |
| --- | ---: | ---: | ---: |
| 恢复迁出时的会话 | 1 | 9 | 1 |
| 回到原 ID，增加两轮 | 3 | 16 | 1 |
| 新分支，仅复制公开问答 | 3 | 11 | 0 |

**迁前和接收后压缩。** 在上面的 `test_cursor_replay.py` 命令后分别加 `--compact before` 和 `--compact after`。Grok Build IDE 迁出前摘要用了 521 个 Go token，Aider 接收后摘要用了 424 个，记录分别在 `.mindcore/gbi-hkn9moro` 和 `.mindcore/gbi-tpzi02cw`。两次均显式使用 Go 的 `kimi-k3`，不计入 IDE 原生额度，数字不含 Aider 续聊。接手时只有一条摘要，Aider 连续两轮答对随机口令。回原 ID、回新分支、再次执行和恢复原件均通过。反向以 IDE 接收的实测见下文。

**DSH 超长历史迁入 IDE。** 在已登记单个项目的独立配置运行 `python -B go_material.py --run --target grok-ide --compact before`，再改用 `--compact after`。目标窗口 8,192，预留 4,096，摘要窗口 16,384。原文估值 14,319。两次均由 OpenCode Go `kimi-k3` 处理两块原文，再合并成一条摘要。接收后压缩先写入暂存区。检查 IDE 供模型读取的首条消息后，仅将摘要和新问题交给 Go，均能答出历史口令与新随机值。两条新增消息回到 DSH 原 ID，源文件逐字节备份，重复回迁未追加副本。

| 摘要时机 | 处理端 | 导入历史估值 | Go 摘要实报 token | Go 续答实报 token |
| --- | --- | ---: | ---: | ---: |
| 迁出前 | DSH | 784 | 5,064 | 549 |
| 接收后 | Grok Build IDE | 760 | 4,991 | 505 |

**中控台和原厂导入。** 在 Chrome 验证项目重复登记会阻止提交。修正后从 TRAE 合成文件迁入 IDE，接收后调用 Go 一次，使用 417 个 token，保留最近一轮。IDE 同端复制时在迁前调用 Go 一次，使用 393 个 token，只保留摘要。截图和两份会话在 `.mindcore/ui-ide-6mi4qi9_`。3.33.23 随包迁移器把它们导入 `.mindcore/isolated-host-ZurLUZ`。原厂检查器分别读到 1 轮、3 条模型消息和 0 轮、1 条模型消息。两边项目、摘要、角色、正文逐项一致。摘要没有被计为用户提问。

**再次交接。** 对上述保留一轮的会话，用独立副本分别从 IDE 和原厂导入后的 Agents Window 迁往 Aider。Aider 使用 Go `kimi-k3`，两次均答对仅存在于摘要的项目口令。回原 ID 和新分支都保留一份开头摘要、原问答及新增一轮，重复回迁未增加副本。恢复快照时核对了 IDE 原生快照与关联记录、Agent Host 数据库和元数据的原字节。运行中的共享内存文件和空日志不随恢复复制。记录在 `.mindcore/ide-resume-cywaovim`。上述测试未使用登录后的 Grok 窗口推理。

**本机原生渠道。** 空白配置中的 DSH 缺少凭证，Grok Build CLI 在 `session/load` 返回需要认证（JSON-RPC `-32000`）。改用已配置的原生入口，测试材料仍为隔离生成的历史。

- DSH 通过 `--source-file` 读取一份合成会话，在 `--compact before --keep-recent 0` 下生成一条摘要。IDE 独立库读回了指定口令。历史估值 412，DSH 没有报告本次实际 token 数。记录在 `.mindcore/native-to-ide-lffyxzyy`。
- 从中控台保留最近一轮的 IDE 样本迁到本机 Grok Build CLI 新测试会话。原生 ACP 按 ID 载入，仅凭摘要答对口令。回到 IDE 原 ID、另建分支及重复执行都保留开头摘要和两轮问答。记录在 `.mindcore/ide-registered-cli-mdnhsy96`。

**中控台。** Chrome 在 1400 像素宽度下，先模拟配置占用并核对没有迁入记录，再解除占用，用键盘提交 IDE 同端复制。新 ID 和原 ID 不同，公开问答一致，原生来源未变化，回执可回迁。切换到 390 像素宽度，键盘交换来源和目标，选 DSH → IDE，选择接收后压缩时禁止提交。能力矩阵会标出完整问答限制。截图在 `.mindcore/ui-gbi-gxeslpbo/desktop.png` 和 `mobile.png`。

**实际客户端重开。** 在 `.mindcore/gb-window-6gh5u4e1` 用 Grok Build 3.33.23 的独立配置首次打开测试项目并退出。把 DSH 一轮合成问答写入该原生库，得到 `0edd434e-e7f3-5691-8966-96e8437064b2`。重开并退出后，原生读取器仍读到 1 轮、4 个数据块，状态头和引用摘要与重开前一致。MindCore 复查项目及回执前缀一致。窗口停在登录页（`native0.png`）。这次重开使用下述修复前的样本。登录后的侧栏、桌面在线导入和 IDE 原生推理仍待验证。

**模型可读的历史。** 用 3.33.23 随包迁移器在隔离目录离线导入上述一轮聊天，界面数据有一问一答，Agent Host 供模型读取的消息却是 0 条（`gbi-host-MuYbaR`）。写入器现为每轮保存聊天内容和模型消息引用。修复后特意连续写两轮相同问答，原生迁移器保留了 4 条消息，重试跳过已导入会话（`gbi-host-mzpfkP`）。

在 `.mindcore/gbi-split-6sdwq95r` 将修复后的两轮聊天交给 Aider。接收端用 Go `kimi-k3` 压缩，消耗 592 个 token，不含续聊。Aider 仅凭摘要答对旧口令，新问题又引入了第二个随机口令。分别回原 ID 和新分支，重试后再离线导入。两份 Agent Host 存储各有 3 轮、6 条模型消息，与 IDE 逐条一致。分别从这两份存储迁往空的 Aider 配置，只问第二个口令，两次均用 Go 答对，来源字节不变。原 ID 对应 `gbi-host-Z6dzfw` 和 `gbi-host-live-xpndfmh1`，分支对应 `gbi-host-C4itNt` 和 `gbi-host-live-_b1tb_q6`。以上覆盖原厂从 IDE 导入的路径。下表单独记录 MindCore 直接读写 Agent Host 的结果。

<a id="grok-agents"></a>

### Grok Build Agents Window · 独立 Agent Host v2

**可离线交接，登录后窗口显示与 Grok 原生续聊待验。** 本机 3.33.23 的 IDE 会话按 composer ID 定位，Agents Window 按 Agent Host ID 定位。测试只使用合成问答和独立配置。没有把历史写入用户的日常目录。

| 操作 | 验收结果 | 本机证据，位于 `.mindcore` |
| --- | --- | --- |
| 向常规端迁出 | `test_cursor_matrix.py --endpoint grok-agents` 通过 18/18。模拟续聊后回原 ID 和新分支，重复操作均未增加记录 | `gbi-matrix-4klswjpf` |
| 向 Agents Window 迁入 | `test_cursor_inbound.py --run --endpoint grok-agents` 通过 22/22。20 个可写来源中 18 个直接追加，2 个 OpenCode 入口进原 ID 队列，均另验新分支。2 个只读来源没有回迁点 | `gbi-inbound-peri6gb4` |
| 从 Agents Window 迁往 IDE | `test_cursor_inbound.py --run --endpoint grok-ide --source grok-agents` 通过。再从 IDE 回原 ID 和新分支，重试均未重复写入 | `gbi-inbound-2rwbineb` |
| 原厂生成的 v2 会话 | 在原厂从 IDE 离线导入的 3 轮副本追加 1 轮。重复回迁字节不变。原生检查器读取到 4 轮、8 条模型消息，重算结构摘要一致 | 来源 `gbi-host-Z6dzfw`，副本 `host-native-wu40_42c`，写入校验加强后另验 `host-native-jkcfopta` |
| 迁出前压缩 | 摘要由来源端请求，Go 报告 486 个 token。Aider 只收到摘要，答对第一条口令 | `host-go-mmeja5ec` |
| 接收后压缩 | 摘要由 Aider 端请求，Go 报告 453 个 token。Aider 同样仅凭摘要答对第一条口令 | `host-go-n8ytoq6l` |
| 中控台双向操作 | 在 Chrome 用键盘提交 IDE → Agents Window，模拟占用时拒绝。解除占用后迁入，续写一轮，再回原 IDE。反向迁入后打开新分支选项，390 像素宽度下验证不能提交压缩请求 | `ui-host-71h_tpe5` 下的 `locked.png`、`desktop.png`、`branch.png` 和 `mobile.png` |

**从 DSH 交给两个 Grok Build 窗口的存储。** 运行 `python -B go_material.py --run --target grok-ide --target grok-agents`。将目标库供模型读取的两条消息与迁入的一问一答逐条核对，随后只将核对过的合成正文和一次性问题发给 Go `kimi-k3`。IDE 用例消耗 440 个 token，Agents Window 用例消耗 517 个 token。两次均答对历史口令和本次问题中的随机值。将真实问答写入各自的独立库，再读回 4 条模型消息，回到 DSH 原 ID。原文件有逐字节备份，重复回迁没有重复记录。此项通过 MindCore 在存储层写入 Go 答复，未调用登录后的 Grok 窗口。

**DSH 超长历史迁入 Agents Window。** 运行 `python -B go_material.py --run --target grok-agents --compact before`，再改用 `--compact after`。目标窗口 8,192，续聊预留 4,096，摘要模型窗口 16,384。原文估值 14,319，超过目标历史预算 4,096。两次都先分别概括两块内容，再合并为一条摘要。接收后压缩先写暂存文件，完整原文没有进入正式会话。两次均检查原生模型消息与摘要一致，只根据该摘要答对历史口令和新的随机问题。新增一问一答回到 DSH 原 ID，原件逐字节备份，重试无重复。

| 摘要时机 | 处理端 | 导入历史估值 | Go 摘要实报 token | Go 续答实报 token |
| --- | --- | ---: | ---: | ---: |
| 迁出前 | DSH | 928 | 5,181 | 561 |
| 接收后 | Agents Window | 907 | 5,246 | 534 |

两端均显式选用 OpenCode Go `kimi-k3`，费用由 Go 承担。Go 续答验证的是迁入材料。登录后的 Grok 客户端推理另验。

**中控台保留最近一轮。** 在 Chrome 对合成 TRAE 导出文件选择接收后压缩。模拟 Agent Host 占用时拒绝提交。关闭测试锁后 Go 摘要调用一次，报告 480 个 token。Grok Build 3.33.23 随包检查器读回 1 轮聊天、3 条模型消息，结构摘要匹配。界面保留 1 轮原文，另有 1 条供模型读取的摘要。截图与独立库在 `.mindcore/ui-manual-3ujrgcas`。

**从 Agents Window 迁往 Aider。** 分别运行 `python -B test_grok_agents_replay.py --run-go --go-model kimi-k3 --compact before` 和 `--compact after`。仅将合成的公开文字交给 OpenCode Go。两项摘要用量不含 Aider 的续聊请求。第一次追问带入另一条随机口令，原 ID 和新分支各回迁两次。原 ID 保留合成私有记录，新分支没有该记录。分别将两者再迁往全新的 Aider 配置，只问第二条口令，四次均答对。Grok Build 随包检查器离线读回这四份会话，均有 2 轮、4 条模型消息，项目匹配，根状态摘要一致。

**恢复原件。** 对上述两次 Go 测试的迁出快照分别运行 `restore-grok-agents`，恢复到各自的 `restored` 目录。两个 ID 及快照字节均与迁出前相同，私有记录保留，均只有原先的一问一答。接收后压缩用例的恢复库经随包检查器复核为 1 轮、2 条模型消息。

**写回保护。** Windows 下，SQLite 加独占锁后读取共享内存文件会报 `PermissionError`。现先备份，再在锁内核对备份、迁出快照、已追加的问答及私有记录。存在未合并日志、其他改动、损坏的消息或历史引用时停止写入。日常配置、独立 ZIP 和旧格式只迁出。定向测试覆盖两次增量与重试、锁和日志、旧版读取、受损引用、错误项目、跨配置回执、计费前拒绝、原件恢复与模型消息，分批去重后 84 项及 9 个子用例通过。

<a id="bot-cache"></a>

### Grok Bot 0.71.2 单人聊天缓存

**2026-12-13** · [迁出方法](docs/guide.md#grok-bot-cache)。本机侧栏索引为版本 4，消息文件为版本 1。不同聊天出现重复的消息 ID。先用侧栏 ID 找唯一单人聊天，再同时匹配 `newestEntryId`、`lastActivityAt` 与消息文件末条的 `id`、`timestampMs`。按递增的 `seq` 读取，允许间隔，不推断缓存包含全部历史。

把本机结构中的 ID、时间和文字替换为合成值后，两份均定位到唯一的文件。一份读出 8 条用户文字、32 条助手文字，另 15 条记录只归档。另一份只有欢迎消息和组件，缺少用户提问，被拒绝迁出。未向模型传输私人聊天。原生缓存写入、云端完整性和桌面续聊均无验证结论。

| 检查 | 结果 |
| --- | --- |
| 合成问答迁出 | 20 个存储目标的迁前、接收后压缩共 40/40。TRAE 文件 2/2。三种背景材料 3/3，另验两种压缩时机 6/6。使用离线摘要，检查只读和问答顺序 |
| 开场白与连续回复 | `python -B test_bot_turns.py` 用 v4 索引和六条合成记录，含两轮提问。19 个存储目标按序读回全部角色和正文，其中 18 个为本机入口，另一个为 Gemini CLI 兼容格式。TRAE 手动文件明确拒绝未成对的历史。此组不含 Grok Build 的两个桌面入口 |
| Codex 开场白 | 原生导入从首个用户回合开始，未加说明时仅保留 5/6 条。现用一条带首条助手正文摘要值的导入说明开启首轮，分页核对包含说明的 7 项。两个入口重新读取均恢复 6 项，旧版快照和回执沿用原投影。未验证这组六条在窗口中的显示 |
| 后台两轮续聊 | 17/17，共 34 轮。agy 与 agy-desktop 使用原生 ACP，codex 和 codex-desktop 使用原生 `gpt-6-luna`，Codex 独立项目保存在本机 `.mindcore/native-receipt-wh1e98eg/`。Aider、Kimi 和 OpenCode 共 5 个方向直连 Go，其余 8 个方向通过隔离测试网关调用 Go |
| 限流后续跑 | 北京时间 18:25:19 恢复后，单个队列以 6 路并发完成剩余 11 个方向，耗时 70.2 秒，未重跑已通过的 6 个方向。见 `.mindcore/receipt-grok-bot-20261213-1623.log`。Claude 两个入口的原生 `claude-opus-5-5`、medium 均返回 HTTP 400，通过的是独立 Go 测试会话 |
| 在线压缩 | 20 个目标各验迁前和接收后压缩，40/40 通过。使用合成 v4 索引和消息缓存，检查口令、原文、续答及只读来源未改。计费见[压缩矩阵](#compact-matrix) |
| 证据范围 | 早期合成矩阵及 Chrome 首次交接使用简化的侧栏索引。后来补测本机 v4 时间匹配。以上结果仅覆盖合成会话，不证明完整云端历史、真实窗口可见或原生 Bot 续聊 |
| 中控台 | Chrome 1360 和 390 像素宽。键盘提交后生成发给 TRAE SOLO 的材料，错误侧栏 ID 被拒绝。沿用[原有表单与结果分区](https://www.pinterest.com/pin/866239309606773349/)，截图位于本机 `.mindcore/bot-ui-um9v4h19/` |

用 `python -B receipt_matrix.py --source grok-bot --retry-failed` 查看剩余项。`local_verified` 统计本机全部方向，包含已有的 23 条内置证据。`selected` 只统计本次筛选后由进度库管理的方向，`ready` 是现在可以运行的数量。加 `--run-billable` 后，空闲进程持续领取可运行方向，跳过成功项。同一进度库保存 Go 返回的 Retry-After，默认跳过仍在限流期的 Go 任务。

要让同一进程等到限流结束，可显式加 `--wait-go 8100`。从启动起最多允许等待 8,100 秒，超过窗口的等待直接跳过。原生任务先执行。全部任务都在等待时，启动阶段不创建测试库和进程池。到期后只派发本次尚未尝试的任务。即使加了 `--retry-failed`，本次已发出或等待期间由其他进程新发出后失败的请求也不会再次领取。429 未给出有效等待时间时停止本轮后续 Go 派发。已启动的客户端可能自行重试。

原生验收使用 `--native-home` 指定登录目录，须明确指定来源，并仅选择 Codex 或 Claude 同一家的目标。保留合成项目和新会话，同库串行写入。两种原生通道均可在 Go 限流时独立运行。模型记录、回执和原生历史分别核对，桌面显示须单独验收。

<a id="native-opening"></a>

#### 开场白、跨端压缩和增量回迁

2026-12-13 用合成 v4 缓存复验。校验码仅出现在首条助手开场白中，随后有连续回复。下列测试覆盖既有方向，不重复计入 391 个方向。

| 操作 | 观察结果 |
| --- | --- |
| Grok Bot → Codex Desktop 对应的后台入口 | 载入 6 条历史。原生 `gpt-6-luna` 首轮按回执、第二轮按任务 ID 续接，均回答正确。读取同一 ID 得到 10 条。见本机 `.mindcore/opening-kn0eddln/` |
| 上述 Codex 会话迁前压缩 → agy → 原 Codex | Codex 端生成摘要，输入 24,627、输出 126 个 token。agy 原生 ACP 仅载入摘要，两轮均答对。原 Codex 从 10 条增至 14 条，旧前缀逐字节相同，重复回迁不再写入。见同目录的 `handoff/` |
| Grok Bot 长消息 → Codex 迁后压缩 | 源历史估算 10,980。暂存后分两块并合并，三次正文请求分别为 6,100、4,983、894 字节。导入摘要和最后一组问答，估算 746，扣除 33 字节标记后可用 2,015。原生 Codex 续聊两轮均答对，3 条增至 7 条。见 `.mindcore/opening-ia4by98i/`。实际摘要请求超出当时的窗口设置，见下文 |
| 只接受完整问答的目标 | Grok Build IDE、Agents Window 和 TRAE 手动文件各验证两种压缩时机，6/6 通过。离线核对前四条全部进入摘要请求，最后一问一答原样保留，缓存未改。另测 Codex、Claude 四个入口的两种压缩时机，8/8 通过 |

**Codex Desktop 宿主复查。** 按原 ID 读取上表 agy 回迁后的线程，模型历史有 14 条，宿主只列出 5 轮，缺少回迁的两轮。显式选择 `return --destination new --codex-visible-copy` 后，独立副本可列出 7 轮，核对 14 条正文一致。原会话及私有状态保留。见本机 `.mindcore/opening-kn0eddln/visible/return-jkl1nrde/`。

从桌面宿主用原生 `gpt-6-luna` 向副本追问。首次问第一组回复的后一段，模型误答了第二组的内容。改用两条原提问限定范围后，两段回复和欢迎消息里的校验码都正确。CLI 重新读取副本共 18 条。另对迁后压缩的线程追问校验码，回答正确，CLI 从 7 条增至 9 条。校验码在此前的续聊中也出现过。这里验证宿主按 ID 读取、发问和 CLI 再读取，未操作窗口侧栏。

**正文分块合规仍可能超窗。** 上述迁后压缩使用本机 Codex 配置，实际输入分别为 25,942、25,665、24,644 个 token，均超过设定的 17,408。三次摘要共报告 76,514 个输入和输出 token，含缓存输入，不能据此推算账单。旧验收仅核对正文大小，漏掉了客户端附加内容。

修复后重放原始用量，首块已触发停止，未发出新请求。将摘要窗口和系统预留分别设为 32,768 和 25,600，保留 1,024 的输出预算，单块材料上限仍为 6,144。目标窗口及预留分别设为 32,768 和 30,720。使用首次缓存和另外两份逐字匹配的已付费响应复验，摘要及近文估算仍为 746。再次执行全部命中缓存。这次调整按已记录的原生数据复验，未重新调用模型，未验证桌面窗口显示。

**精简临时摘要后重新实测。** 2026-12-13 在 Codex CLI 0.177.1 上使用原生 `gpt-6-luna`，保留 17,408 的摘要窗口、10,240 的系统预留和 1,024 的输出预算，最终目标窗口设为 32,768，预留 30,720。复用同一长消息模板，换用新的随机校验码和独立目录。临时只读请求关闭应用、插件、记忆、命令执行、子代理及 11 个可选 MCP 服务。三次输入分别为 16,248、15,970、14,915，均能再容纳 1,024 的输出。三次合计 47,337 个 token，含缓存输入，较前次少约 38%。首块仅余 136 个 token，其他配置仍需按实际开销预留。

迁入的摘要及末轮问答估算为 662，可用 2,015。通过回执和任务号先后追问，两次都返回正确校验码，原 ID 内从 3 条增至 7 条，来源字节不变。见本机 `.mindcore/opening-bppg53kb/`。测试先用临时启动参数跑通，再核对正式实现生成的完整参数完全一致。本项未操作桌面窗口。

<a id="manual-context"></a>

### 新聊天的背景材料与 Gemini 增量回迁

**2026-12-13** · [操作说明](docs/guide.md#manual-context)。22 个可读来源分别生成发给 `gemini-app`、`grok-bot`、`trae-solo` 的材料。66/66 的问答顺序、正文和摘要与来源投影一致。回执有文件指纹和首问，未生成原生会话 ID。这一组不计入 440 个存储方向。

| 范围 | 验证结果 |
| --- | --- |
| Gemini App | 20 个可写来源使用合成 Takeout。18 个直接追加，2 个 OpenCode 入口进入原会话队列。全部另验新分支和重复回迁。TRAE IDE 与 Gemini App 两个只读来源没有回迁起点 |
| 两种压缩时机 | 66 个方向各验迁出前、接收后，离线合成响应 132/132。核对处理端、预算、摘要、最近一轮完整问答和必留工单号。接收后压缩另核对 `incoming.json` 中的完整历史。未增加在线调用 |
| 内容与身份 | 导出中混入的其他聊天不进入归档。首问或交接码不符、问答不完整、材料被修改、绑定后改用其他聊天 ID 时拒绝写回。分批导出只追加新增问答，首轮交接不进入原会话 |
| 大文件 | 用分块读取替代整份 Takeout 载入。核对 UTF-8 BOM、跨块长文本、转义、对象原字节和损坏尾部。另用 67,155,016 字节的合成文件筛出一条 72 字节的记录，筛选期间 `tracemalloc` 记录的 Python 分配峰值为 628,234 字节。此读数不含进程全部内存，实际占用仍受最大单条活动和选中聊天大小影响 |
| 原生边界 | [Gemini 附件](https://support.google.com/gemini/answer/14903178)和 [Grok Bot 文件](https://docs.grok.com/grok-bot/files-and-results)可作上下文。[Grok Bot 链接](https://docs.grok.com/grok-bot/deep-links)不能证明可按聊天 ID 续接。[TRAE 独立 SOLO](https://www.trae.ai/blog/new_solo_beta_0331)的文件能力不能直接推定适用于本机 IDE 内的 SOLO。未向这些客户端上传材料，未用个人账号导出或验证侧栏显示 |

**Codex 原生迁前压缩。** 以临时只读方式处理合成 Codex 历史，生成发给 Gemini App 的材料，未上传。来源估算 4,458，扣除预留和材料开销后可用 2,756，压缩后为 318。摘要保留指定工单号。原文件与归档逐字节一致，模拟加密推理字段没有进入材料。Codex 返回 1 次请求、26,310 个 token，含运行时开销，与历史估算分开统计。

**OpenCode Go 替代验证。** 仅把合成 DSH 问答发给 OpenCode Go 的 `kimi-k3`。每个目标先让模型从实际 `context.txt` 读出交接码，再把材料与首轮回复一起传入第二次独立请求，要求同时答出历史编号和新的随机校验串。两次长历史各分块摘要并合并，迁后路径先写本地暂存。下表预算按 UTF-8 字节与记录开销估计，最后三列为服务返回的实际 token 用量。

| 接收方 | 压缩 | 历史预算变化 | 摘要 token | 首问 token | 续问 token |
| --- | --- | --- | ---: | ---: | ---: |
| Gemini App | 接收后 | 14,319 → 1,042，可用 3,780 | 5,234 | 553 | 922 |
| Grok Bot | 迁出前 | 14,319 → 863，可用 3,782 | 4,938 | 437 | 723 |
| TRAE SOLO | 不压缩 | 两条原始问答记录 | 0 | 308 | 599 |

共 12 次请求、13,714 个 token。Gemini 方向用两次真实回复构造本地 Takeout 样本，带回一问一答，核对原件备份及重复执行。Grok Bot 和 TRAE SOLO 只验材料读取。**这些请求使用 Go 额度，不能证明三款产品的原生账号或桌面已接通。**

```powershell
# 离线验收。其他目标换为 grok-bot 或 trae-solo
python -B test_context_inbound.py --run --workers 6 --target gemini-app
# 三个目标共 132 项离线压缩检查
python -B test_context_inbound.py --offline-compact --workers 6
# 下列三条命令消耗 OpenCode Go 额度
python -B go_material.py --run --target gemini-app --compact after
python -B go_material.py --run --target grok-bot --compact before
python -B go_material.py --run --target trae-solo
```

**中控台。** Chrome 以 1380 × 940 和 390 × 844 两种尺寸打开本机隔离实例。通过键盘生成材料，核对压缩渠道限制、回迁位置、错误 ID 拒绝、正确 ID 写回和能力矩阵。DSH 原始前缀字节不变，只追加了一问一答。截图在本机 `.mindcore/handoff-36iohs80/`，包含 `desktop.png`、`mobile.png`、`return-desktop.png`、`return-mobile.png`、`wrong-chat.png`、`returned.png` 和 `matrix.png`。沿用[已选的主操作与记录分区](https://www.pinterest.com/pin/866239309606773349/)，让首问与材料路径在同一条记录里，窄屏排到操作表单之后。本次[收藏板](https://www.pinterest.com/MooziYuC/ui/)显示登录提示，未刷新私人收藏。

<a id="trae-file"></a>

### TRAE IDE 3.5.28 · 手动交接文件

**本机未登录的 TRAE 工作台没有提供聊天导入或导出命令。** 在独立配置打开只含合成文件的项目，跳过登录并检查命令面板。搜索 `Import Chat`、`Chat: Import`、`Export Chat`、`Chat: Export` 和单独的 `Import`、`Export` 均未找到对应入口。侧栏提示登录后使用 AI。见 `.mindcore/tr-window-cr2eq0bk/ready.png` 和 `commands0.png` 至 `commands5.png`。已关闭测试窗口。登录后是否开放、能否在 TRAE Agent 或 SOLO 续聊尚无证据。下列结果只计入文件交接。

| 检查 | 结果 |
| --- | --- |
| 生成与回迁 | `python -B test_cursor_inbound.py --run --endpoint trae-ide --workers 3` 在 `.mindcore/gbi-inbound-oypw_kz6` 通过 22/22。每份交接文件有独立的请求 ID。模拟续聊后重新导出，20 个可写来源均验证了回原会话或原队列、回新分支和重复执行。TRAE 文件及 Gemini Takeout 两个来源保持只读 |
| 随包代码离线读写 | 从本机 `workbench.desktop.main.js` 提取 `sEt`、`ChatModel.N`、请求与响应模型、`toExport`，在隔离的 Node 环境运行，用测试替身提供事件和界面状态。22 份文件全部保留请求 ID、问答顺序和 Markdown 正文。未运行窗口的文件选择器或推理服务 |
| 真实续答与模拟另存 | `python -B go_material.py --run --target trae-ide` 从交接文件读取一轮合成问答，OpenCode Go `kimi-k3` 用 362 个 token 答对历史口令和本次随机值。另存模拟导出，回到原 DSH 后只增加一轮，重试字节不变，原文件有完整备份 |
| 双阶段压缩 | `python -B test_compact_matrix.py --offline --target trae-ide --workers 6` 通过 44/44。每种时机各 18 个直接追加、2 个回原队列、2 个来源只读。旧版 v2 回执仍按普通问答解析，v3 根据开头标记和摘要内容识别压缩段 |
| 超窗处理 | 上述 `go_material.py` 命令分别追加 `--compact before` 和 `--compact after`。合成历史估算 14,319，窗口 8,192，预留 4,096 和标记开销 249，历史可用 3,847。每次先分两块再合并，迁前和迁后估算分别降至 777 和 884。两次摘要分别用 5,200 和 5,011 个 token，读取文件答对口令另用 507 和 535 个 token。模拟另存后仅增加一问一答 |
| 中控台选择压缩 | Chrome 1400 和 390 像素宽，键盘选择 DSH → TRAE IDE 迁后压缩，原生渠道禁用提交。选 Go kimi-k3 后生成文件，用量 385 个 token。见 `.mindcore/trae-ui-vzu66735/`。沿用原页面的[分区布局参考](https://www.pinterest.com/pin/866239309606773349/)，本次未能访问收藏图板 |
| 兼容与拒绝写入 | 旧快照按原解析规则核对，新迁移可读连续 Markdown 片段。只有公开文字进入后续问答。原件或前缀改变、请求 ID 缺失或重复、请求重排、未完成、取消、隐藏及错误回复均停止回迁 |
| 中控台 | Chrome 用键盘完成 Grok Build IDE → 文件 → 原 IDE。拒绝项目外路径，再选择项目内文件成功，另存的原始字节与 `continuation/native.json` 一致。`.mindcore/ui-manual-cmnwwi3_` 中有 `file.png`、`return.png`、`rejected.png` 和 390 像素宽的 `mobile.png` |

**Grok App 新增方向。** 按目标和来源分别补测，正向各 19 个入口，见 `run-20261212T230746119610Z`、`run-20261212T230813275569Z`。回原会话各 14 个存储，见 `roundtrip-20261212T230748946613Z`、`roundtrip-20261212T230845941323Z`。回新会话各 14 个存储，见 `.mindcore/branch-matrix/` 下的 `run-20261212T230829514208Z` 和 `run-20261212T230934302574Z`。每类中相交的自身方向只算一次。配对时分别检查侧栏 UUID 和 CLI UUID。旧的单侧快照仍按原投影规则读取。

**回到新会话。** `.mindcore/branch-matrix/run-20261212T221310204531Z` 覆盖 13 × 13 个组合，每个组合的新增内容都带有来源和中转端标识。迁出的原始 18 项加上两轮续聊、一个带摘要和一个空的压缩点，得到 24 项。每个来源收到 13 个不同的新会话标识或文件。重试复用原分支，随后把分支再导出到独立的 DSH 目录，核对顺序和正文。首轮 168/169，OpenCode → OpenCode 在准备增量时重命名测试库遇到 `WinError 5`，独立复测 `run-20261212T221725026898Z` 通过。测试改为先保留原库，再直接在指定位置导入增量，避免二次重命名。改后复测 OpenCode → OpenCode 回新会话和 DSH → OpenCode 回原会话均通过，见 `run-20261212T222100074100Z` 和 `roundtrip-20261212T222059808752Z`。

早期经 DSH 中转的分支用例也存放在 `.mindcore/branch-matrix/`。Windows 回执中的原生路径可能带 `\\?\` 前缀。测试改为比较解析后的路径，Codex 定向复测通过（`run-20261212T201838967646Z`）。其余再迁出用例分别见 `run-20261212T201221714657Z` 中的 Claude、OpenCode、DSH、Kimi 和 `run-20261212T202140696958Z` 中的五种存储。

Void 分别作为目标和来源复测 16 个正向入口、11 个原会话存储。两批各包含一次 Void 自身。正向报告为 `run-20261212T203201858834Z` 和 `run-20261212T203201976337Z`。回迁报告为 `roundtrip-20261212T205537311917Z` 和 `roundtrip-20261212T203305641963Z`。分支报告为 `run-20261212T203201784398Z`。

ZCode 分别作为来源和目标复测 17 个正向入口、12 个原会话存储，同端各重复一次。正向报告为 `run-20261212T212651017342Z` 和 `run-20261212T212651051523Z`，回迁为 `roundtrip-20261212T212836354039Z` 和 `roundtrip-20261212T212836482470Z`，分支为 `run-20261212T212650994883Z`。写入覆盖独立配置的 0.16.9 表结构，另用旧结构检查迁出且无回迁入口。原始消息、工具片段和模型选择保存在单会话快照，回原 ID 时原记录不重写。迁出后改过原消息或存在未合并日志时拒绝追加。

WorkBuddy 以 ID 和文件作为来源合成验证，分别迁往 18 个目标。正向来源报告为 `run-20261212T215808099350Z`、`run-20261212T220148219600Z`，目标报告为 `run-20261212T215808081749Z`。回迁两轮各含 13 个存储，见 `roundtrip-20261212T215822369684Z`、`roundtrip-20261212T215822391910Z`。分支报告为 `run-20261212T215808134412Z`。另在本机只读核对 18 份已有日志，项目目录与路径编码全部匹配。遇到 4 个内部压缩请求和 3 个压缩后的历史副本，均未当作新的用户发言。为回迁追加文件锁后，再从 WorkBuddy 迁往 13 个存储并回原 ID，全部通过，见 `roundtrip-20261212T220641100081Z`。

**WorkBuddy 独立索引。** 在 5.4.4 冷启动创建的空库副本中，用合成账号和同项目参考会话运行两次 `workbuddy-index`。首次登记成功，第二次保持原索引，两份会话文件均未改变。数据库只有参考和新增两行，`integrity_check` 通过，记录见 `.mindcore/wb-index-8b55ybts`。另测空账号、不同项目、归属冲突和已删除 ID 均拒绝写入。未使用日常用户配置，仍需登录验证侧栏。

### 真实续聊和计费范围

用合成会话植入随机口令，续聊问题不包含答案。目标按迁入 ID 打开并答对后，回原会话核对原始前缀及增量，重复回迁检查未重复写入。实际运行的入口如下。

| 入口 | 验证结果 | 还需分开的证据 |
| --- | --- | --- |
| Codex 0.177.1、Antigravity CLI 1.5.10、DSH、Grok Build CLI 1.0.92 | 原生模型通过迁入、同 ID 续聊和回迁。Grok 当前会话使用 `grok-4.7`，另一次调用超时 | 不推断桌面侧边栏和重启结果 |
| OpenCode 2.4.2 | 默认模型通过新建和续接。Go `kimi-k3` 通过迁入续聊与回迁。以 OpenCode 为来源另测 DSH 回迁，原 ID 下一轮答对只出现在回迁增量里的口令，重导出角色和顺序正确，重复回迁后队列为空 | CLI 已消费。另在中控台中分别复查“已入队”和“已载入原会话历史”。未重启当前桌面 |
| Codex、Kimi Code 2.3.1、Aider 0.86.2 | 分别使用 Go `gpt-6-luna`、`kimi-k3`、`kimi-k3` 通过迁入、续聊和回迁。Kimi 原生请求被拒。Aider 通过原历史文件恢复 | Go 额度单列。Aider 不提供原生会话 ID |
| Codex Desktop 26.1209.2770.0 | DSH → Codex 的完整历史、仅摘要和超长输入均通过[宿主续聊、回原 ID 和回新分支](#codex-host)。前两组另验已加载线程的原位投递、收件和确认 | 旧 Bridge 管道报 `Codex pipe I/O failed`。未验证日常窗口重启 |
| Kimi Desktop 1.4.3、DSH Desktop 0.2.3-alpha.2、OpenCode Desktop 2.4.2 | 三条迁入路径均通过[原生窗口续聊、重启与回迁](#desktop-replay)。每条各验完整历史和仅摘要 | 仅对应已测方向和独立配置。桌面使用 Go，CLI 原生计费结果另列 |
| Antigravity Desktop 2.40.0 格式库 | [原厂 agy ACP 1.5.10](#agy-acp) 在独立桌面库按 ID 续答和回迁。另验同 ID 不同目录的隔离 | 未验证桌面窗口显示、原位投递和重启 |
| Claude Code 2.1.284、Claude Desktop Code 6.28899.6.0 | 两者的迁入材料均通过 Go 单独核验。Claude CLI 另以 `--model claude-opus-5-5 --effort medium` 接本地测试回环，恢复同一 ID，[完整历史和仅摘要](#claude-return)均用合成上下文答对口令，并回到 DSH 原 ID | 原生 Claude 模型请求返回 400。回环仅作测试，参见 [Claude 网关的协议限制](https://code.claude.com/docs/en/llm-gateway-protocol)。材料验证不证明桌面接入、原生推理或生产网关可用 |
| Void 1.99.30044 | 合成 DSH → Void 在普通历史和只保留摘要两种模式下均通过。OpenAI 兼容测试服务核对完整的历史和问题，只把已核实的合成文字交给 Go `kimi-k3`。重启后答案仍在，返回 DSH 原 ID 仅追加一问一答，重复回迁原文件不变 | Void 使用独立配置。只有摘要时，历史标题在首次提问前显示 `""`。使用默认自定义模型设置曾出现截断，复测条件见下方 |
| ZCode Desktop 3.14.5 自带运行时 0.16.9 | 合成 DSH → ZCode → DSH 完整历史、接收端仅摘要两种模式均按原生 ID 续聊并返回一问一答。回环只把核对过的合成文字交给 Go `kimi-k3`。后台新建、按任务 ID 续接原会话、收件与确认也通过 | 日常库只读，测试使用隔离配置。桌面启动日志两次提示最低版本 3.15.1，主窗口未能打开，侧栏显示、重启与原位投递均未通过验收 |
| ZCode Desktop 4.2.0 自带运行时 0.18.4 | DSH → ZCode → 原 DSH 的完整历史和仅摘要均通过[侧栏定位、窗口续聊、重启与增量回迁](#zcode-window)。另验后台委派两轮在同一 ID 下显示 | 使用临时副本、独立配置和已登记项目，模型由 OpenCode Go 提供。没有向已打开的 ZCode 对话原位投递 |
| WorkBuddy 5.4.4 随包运行时 | DSH → WorkBuddy → DSH 完整历史及仅摘要均找回口令，增量回迁和重复回迁通过。后台新建、按任务 ID 续接同一 UUID、收件和确认通过 | 工具关闭。独立配置未登录，桌面启动约 20 秒后 `workbuddy.db` 的 `sessions` 表仍为空，未自动登记测试 JSONL。没有验证登录后的侧栏显示和原位投递 |
| 旧版 IDE、旧版 Agent Host、TRAE IDE、Gemini App、未配对 Grok App 及旧结构 ZCode | 用合成历史分别迁至 Aider，Go `kimi-k3` 六次均答对口令。另测 Grok Agents 口令只在压缩前的归档中，答复正确 | 验证接手端能使用历史。本项仅调用 Aider 接手端的模型 |
| Grok App 0.2.50 | [真实宿主本地 API](https://github.com/RongleCat/grok-app/blob/v0.2.50/docs/llm-wiki/session-api.md) 新建、按任务 ID 续接同一侧栏会话、收件和确认均通过。回环另测项目不符、排队、超时和拒用旧预览 | [独立目录仍可能使用 CLI 认证](https://github.com/RongleCat/grok-app/blob/v0.2.50/src-tauri/src/agent_proc_home.rs)，未用日常账号测试 |
| 后台任务 | Codex 显式 Go 新建、按任务 ID 续接同一线程、收件和确认。委派按主控和上级任务归档 | 插件包生成经过验证，未在各宿主启用。其余仅识别安装的桌面见[需求矩阵](REQUIREMENTS.md#matrix) |

<a id="dispatch-window"></a>

### 后台委派后在桌面查看

**五个接收端通过两轮委派和窗口核对。** 每个接收端都使用独立项目和配置。MindCore 先用 `new` 交给对端一段随机口令，再用 `resume_job_id` 询问口令。第二次提问不含答案。两次任务编号不同，返回的原生会话 ID 相同。每轮都核对最终回答、收件、确认和确认后收件箱为空，再打开同一条会话查看两轮内容。该检查只覆盖接收端，未验证每个发起端的插件、自动唤醒或原位投递。

| 接收端 | 原生会话 ID | Go 新建 + 续接（token） | 本机 `.mindcore/` 下的窗口截图 |
| --- | --- | ---: | --- |
| Kimi Code Desktop 1.4.3，CLI 2.3.1 | `session_fae005f1-9395-4e52-8eaa-931db13bc4f7` | 227 + 255 | `kimi-desktop-jobs-o4u5q37k/delegated.png` |
| DSH Desktop 0.2.3-alpha.2 | `47b12ed2-3062-4f18-9db0-f20af92f37a6` | 215 + 271 | `dsh-desktop-jobs-3wadtfvk/delegated.png` |
| OpenCode Desktop 2.4.2 | `ses_d92f8a18cffe0Ih9497Z5LJl49` | 238 + 265 | `oc-jobs-window-qhfqondz/delegated.png` |
| ZCode 4.2.0 | `sess_b2c00e4b-b9a8-447c-ae47-5846609cb3a1` | 194 + 296 | `zcode-replay-13z993n_/delegated.png` |
| Grok App 0.2.50 | `644d747a-ed1d-4024-a32c-811ab0c227ac` | 168 + 217 | `gaui-cuca29c5/reopened.png` |

- **Kimi 和 DSH。** 项目目录与后台配置保持一致。任务正文置于执行约束之前，侧栏据此显示任务内容。DSH 在独立配置已登记第三方提供方时，ACP 新会话仍选官方模型，两次在推理前报 `MISSING_CREDENTIAL`。显式选中 ACP 公布的 `["mindcore-fixture","kimi-k3"]` 后通过。回环只返回文本，窗口的 0 tok 不代表没有调用。
- **OpenCode。** 随包运行时和窗口指向同一隔离库。关闭自动取名和自动摘要后，窗口搜索结果为“新建会话”，项目列显示上级仓库 MindCore。按原生 ID 导出核对工作目录为 `mc-demo`。另用下方脚本复验委派与原生导出，`opencode-desktop-jobs-2md_nxql` 中的 `ses_d92f5a9e2ffeASY2Aluf429Pdd` 使用 228 + 201 个 token。脚本不自动检查 OpenCode 窗口。
- **Grok App。** 重启后侧栏可见任务标题，`auto_wake` 只显示每条请求的首行。将任务放在首行，默认标题取首行前 80 个字符。侧栏和配对 CLI `01a26d01-23ea-7e71-82bb-09aed38a9459` 均保留完整请求。旧委派头的兼容规则继续保留。此处验证的是第三方 Grok App。Cursor 目录内的 Grok Build IDE 和 Agents Window 另验历史交接，均未验证后台接收委派。
- **两次回迁。** 调整委派格式后重新执行 `test_grok_app_replay.py --via-aider --incremental`。`gaui-vbrlwy_f` 中的 Grok App 会话 `e7ecfa6c-ee17-4364-ab38-22e46f08fef5` 迁前把 4 项压成一条摘要，Aider 两次续聊后累计回迁 2 项、4 项，每次重试均未重复写入。重开原会话后答出了只在第二批增量中出现的口令。新建、续接、压缩和重开续聊用量依次为 193、300、723 和 277 个 token。

**计费。** 本机测试网关只将指定合成内容交给 Go `kimi-k3`。除上表、OpenCode 脚本复验和两次回迁外，标题调整前的 Kimi 测试用了 204 + 335，Grok App 用了 207 + 178。把 ZCode 两轮委派归入[该版本的 4,028 个 token](#zcode-window)，本节其余测试共报告 4,702 个 token。两批合计 8,730，另有两次 Aider 直接调用未取得用量。未用这些数估算各桌面产品的订阅消耗。

**中控台。** 1400 和 390 像素宽度下分别检查 DSH、Kimi Code 和 OpenCode。用方向键从 DSH 切到 Kimi，已测迁入方向从 5 个变为 1 个。再切到 OpenCode 后只显示独立的委派检查结果。五个接收端保持可见，表格均有 24 行，页面没有横向溢出。截图见 `ui-dispatch-l_8dkayy/desktop.png` 和 `mobile.png`。

**自动化检查。** 本次委派、收件、矩阵、中控台、旧快照和压缩相关测试先通过 104 项。加入 OpenCode 窗口证据后，矩阵、中控台和 OpenCode 增量检查通过 24 项。另启用 `MINDCORE_TEST_OPENCODE=1`，在独立临时库验证重启后队列只保留两批待处理内容，重试没有重复入队。这几组有重叠，数量不相加。

<a id="successive-returns"></a>

### 连续回迁和两端预算

**13 种存储连续回迁。** 本机 18 个可读写入口共用 13 种会话存储。按存储逐对测试，含同端复制，169 个不同组合均通过。结果在 `.mindcore/transfer-matrix/incremental-mc-r73v7buj.json`。早期测试中，Grok 重放旧检查点时曾误报同一 ID 的内容冲突。现在复用原检查点，核对事件顺序、模型历史和摘要，再追加新内容。

```powershell
python -B -u test_roundtrip_matrix.py --local --all --incremental --workers 8 --timeout 120
```

每个组合都在独立目录中用合成数据调用正式迁移和回迁命令。先确认没有新增内容时原端保持不变，再追加包含非空和空压缩记录的 6 项，回原 ID 并重试。接手端再增加一问一答，仍用第一次的回执，回原 ID 后再重试。检查历史内容、目标不变、原 ID 不变及重试不重复写入。Grok App 同时核对侧栏和配对的 CLI 记录。OpenCode 检查两次入队及顺序，实际消费另测。这 169 个组合不消耗模型额度。

**冲突与兼容。** 用真实格式的合成记录核对旧 Kimi、WorkBuddy 批次再追加、Grok 写完事件但尚未写完摘要时恢复、Claude 父消息链和原文前缀。模拟 OpenCode 在备份期间由另一个客户端插入发言，投递前复查拦截了写入。其他客户端仍可在复查和写入的间隙发言，回迁期间应暂停原端发言。

**定向测试。** 19 个测试文件分组执行，去重后共 153 项通过，包含 `MINDCORE_TEST_OPENCODE=1` 的真实运行时队列检查。另用 Chrome 验证中控台，真实计费的续聊单独记录。

**Grok App 0.2.50 两次回迁。** 用 `python -B test_grok_app_replay.py --via-aider --incremental` 在独立配置验证。首轮 `.mindcore/gaui-kcd0nlxd/` 中，重启后应用已答对新口令，收件却超时。对比重启前后的原生记录，客户端保存时会去掉附加的 `mindcoreReturn` 字段。改为按原生消息 ID、角色和完整内容核对，保留对原端改写的拦截。修复后重新从 Grok App 迁出到 13 种存储、从 13 种存储迁入 Grok App，各通过 13/13。两份结果为 `incremental-mc-hd7bb8h5.json` 和 `incremental-mc-ulnvs_v4.json`，位于同一矩阵目录。

新目录 `.mindcore/gaui-kjhprn_d/` 的真实宿主复验通过。新建委派、按任务 ID 续接、收件确认后，用 Go `kimi-k3` 迁前压缩，Aider 只收到一条摘要。Aider 两次分别答对上一轮的口令，向 Grok App 原会话累计回迁 2 项、4 项，每次再执行均保持原样。重开后再次提问，问题中不含答案。Grok App 答对了仅在第二批带回的新口令，MindCore 收件成功，再次迁出时侧栏及 CLI 的 ID 仍配对。新建、续接和摘要分别实报 165、204 和 700 个 Go token。末轮及两次 Aider 调用的用量未计入这三个数。这次检查了宿主接口、实际提交的上下文和重启后的答复，未重复检查侧栏画面。

**浏览器实测。** Chrome 宽度 1,400 和 390。本机 `.mindcore/ui-budget-msdmjyzt/` 记录 Claude Code → Aider → Claude Code。接收窗口 8,192，续聊预留 4,096。原文估值 10,998，未压缩时拒绝写入。改为接收后压缩，指定不存在的第 2 项关键文字时在调用前拦截。改回正确的两项后，摘要窗口 6,144，系统预留和输出上限各 1,024，单次输入上限 4,096。三次分块与一次合并最大输入为 4,052 字节，Go `kimi-k3` 合计实报 4,941 token。目标只含估值 673 的摘要，保留原文 0 条。再次执行复用 4 次，同一目标文件，新增摘要用量为 0。

Aider 通过 Go 续聊，首次提问未给答案，答对项目名和工单号。回原 Claude 后又在 Aider 引入新批号，第二次回迁仅追加 2 项，重复执行追加 0 项。原始 JSONL 字节前缀不变。回新 Claude 分支时两轮问答均在，重复创建返回同一 UUID。两次 Aider 对话的用量未单列。`desktop.png`、`mobile.png`、`error-mobile.png`、`new-id-mobile.png`、`matrix.png` 和 `final-audit.png` 分别留存预算、错误、回迁去向、矩阵和审计结果。

**OpenCode 2.4.2 的两批回迁。** 在同一隔离库调用两次 `synthetic`，均设置 `resume: false`，重开服务后两条消息仍按序排队。原生 [OpenCode 接口](https://opencode.ai/docs/build/api) 的消息列表当时还没有它们。`test_opencode_incremental.py` 另核对待处理批次、重复及冲突。真实消费时，运行时会在合成记录前加入 `model-switched`。首次复验已答对，但该事件使重试误报冲突。修复后用原会话复验，队列为空、历史未重复。全新隔离目录 `.mindcore/live/opencode-desktop-xym4u1_k/` 中，两批分别携带随机值，随包运行时经 Go `kimi-k3` 在原 ID 上一次答对两项。核对导出顺序、重复回迁和空队列均通过。此项验证随包运行时，未检查已打开窗口的实时显示。

**桌面接手的条件。** [Claude 官方说明](https://code.claude.com/docs/en/desktop)中的 `claude --desktop --resume <ID>` 需要 CLI 2.1.285 或更高。本机 PATH 中的 2.1.284 未提供这个参数。桌面本地会话另有 `/resume` 入口，需核对账号、配置目录和桌面实际运行时。[Antigravity 官方导入](https://antigravity.google/docs/cli/commands/resume/)在 CLI 的 `/resume` 中通过 Other 选择桌面会话并复制内容。本机 App 2.40.0、CLI 1.5.10 使用独立目录。隔离合成库可分别写入并解析，未验证这两种桌面的列表显示与续聊。

<a id="agy-acp"></a>

### Antigravity · 用原厂 ACP 接手独立桌面库

**原厂 CLI 能读取桌面格式库，在同一 ID 上继续并把增量带回原会话。** 明确选择 `agy` 驱动，目标存储为 `agy-desktop`。桌面程序未参与本次续答。

**2026-12-13 · 显式选择 agy ACP 压缩。** 本机 agy 1.5.10 生成摘要并以原厂模型续聊，未返回可核对的 token 总数。回执的压缩端为 `agy-desktop`，渠道为 `agy-acp`，执行程序为 `agy`。仅隔离应用子目录时，同级的 `antigravity` 数据库文件头曾改变。现为每次摘要创建临时 Gemini 根目录。测试只用独立目录和合成会话。

| 方向 | 核对结果 |
|---|---|
| Antigravity Desktop → agy，迁出前 | 桌面源库只含原会话。目标仅有摘要，先凭回执再凭任务号连续两轮答对口令。每次回迁只增加一问一答，重复执行内容不变 |
| Claude Code → Antigravity Desktop，接收后 | 原历史估值 38,284，目标预算 12,288。分 4 块再合并，最大单次输入 10,708 字节，预算 10,752。最终一条摘要估值 743。桌面库只有一个会话。原 ID 续聊正确，回到 Claude 后保留原始前缀，重复回迁无新增。记录在 `.mindcore/live/agy-94n2z6yg` |
| 中控台双向操作 | Chrome 1400 和 390 像素宽，键盘选择渠道、切换压缩时机、交换方向、提交并查看回执。桌面库迁前压缩到 DSH、DSH 迁后压缩到桌面库均通过。两次源文件逐字节未变，目标只含带口令的摘要。证据分别在 `.mindcore/acp-ui-8ujpyqxo`、`.mindcore/acp-ui-eo1envr7`。沿用 [Free UI Kits](https://www.pinterest.com/pin/866239309608227504/) 的设置分组，在同一区域显示渠道、模型和计费账号，手机宽度下分行展示 |

复测命令会使用本机 agy 额度。

```powershell
python -B test_receipt_replay.py --run-billable --source agy-desktop --target agy --compact before --compact-provider agy-acp
python -B live_acceptance.py agy --transfer --agy-desktop-store --compact after --compact-provider agy-acp --long --timeout 120
```

- **选对库。** 本机 `agy acp --help` 提供 `--gemini-dir` 和 `--app-data-dir`。后者只接受相对路径。将绝对父目录与末级目录名分别传入这两个参数。只设置 `AGY_HOME` 时，原厂进程仍可能读取默认库。在两份隔离库放入相同 ID 和不同随机值，CLI 与桌面格式各测一次。原厂 `session/load` 均只读到所选库的值。打开 `MINDSKIFF_TEST_AGY=1` 运行 `test_agy_acp_profile.py` 可复测，两例都不发出模型请求。
- **摘要加最后一轮。** DSH 迁到独立桌面库，原文估值 3,191，目标可用 2,048，实际导入估值 577。ACP 加载事件只回放最后一轮问答，未展示摘要。原厂模型仍答出只在摘要里的口令。目标从 3 条变成 5 条，DSH 从 4 条变成 6 条，重试后文件不变。生成摘要消耗 Go 982 个 token。首次检查误把“事件中没有摘要”判为失败，在提问前停止，另消耗 961 个 Go token。
- **超窗后仅凭摘要续聊。** Claude Code 合成历史估值 38,284，目标可用 12,288。先暂存，再分 4 块并合并 1 次，最大单次输入 10,708 字节，低于预算 10,752。最终只写入估值 694 的一条摘要。Go 报告 9,334 个 token。原厂模型答对随机口令，回原 Claude 会话只追加一轮。另用 `mindskiff.py call --mode resume --to agy` 指向该独立库，后台在同一 ID 再次答对，第二批回迁只追加新一轮。
- **按任务 ID 跨进程续聊。** 将 `AGY_HOME` 改为另一个目录，用 `--resume-job-id` 续接上一次后台任务，原厂模型仍在原库的同一 ID 答对口令。原库从 5 条变成 7 条，另一个目录未被创建。第三批回迁只追加一问一答。三批回迁分别重试后，原文件字节均保持不变。另以离线测试核对清空环境变量、配置文件指定冲突目录、旧任务保留原生目录参数的行为。

复测超长输入用 `python -B live_acceptance.py agy --transfer --agy-desktop-store --long --compact after --compact-provider opencode-go --compact-model kimi-k3 --timeout 120`。本机记录在 `.mindcore/live/agy-v3gga78f`。本节与[压缩矩阵](#compact-matrix)合计发出 91 次 Go 请求，含首次检查中止前的摘要，共报告 68,838 个 token。本节的四次原厂续答单独计费，原厂 token 数未取得。

<a id="codex-host"></a>

**Codex Desktop 宿主续聊和原位投递。** 本机 26.1209.2770.0 的官方应用工具能按 ID 读取迁入历史。首次读取状态为 `notLoaded`，在宿主里按 ID 续聊，问题不含口令。首次答对后，另外两次原位委派均先查到 `idle`，再通过 `call --mode live --codex-app-turn` 登记。官方 `send_message_to_thread` 发送要求小写回答的原文，MindCore 按主控线程、目标项目、迁入线程和新增轮次收件。`job status` 的轮次和答复与应用读取结果一致，`inbox` 各有一条，`ack` 后均为空。

| DSH → Codex Desktop | Go 摘要用量 | Codex 首次续聊 | Codex 原位委派 | 本机 `.mindcore/` 证据目录 |
| --- | ---: | ---: | ---: | --- |
| 完整历史 | 无 | 23,993 | 24,403 | `cc-host-kqaph580` |
| 迁后仅摘要 | 494 | 24,044 | 24,448 | `cc-host-7p084b_t` |
| 超长单条消息，迁后仅摘要 | 8,630 | 24,230 | 未执行 | `cc-host-p7iqil22` |

表中单位为 token。摘要为显式 Go `kimi-k3`，宿主首轮选用 `gpt-6-luna`，后续沿用线程设置。Codex 取本轮 `last_token_usage.total_tokens`，包括宿主附加上下文，不据此推算费用。三组都先回到不同的新 DSH 会话，再回原 ID。分支显式允许正文投影，原会话逐字节核对旧前缀。前两组各只新增两问两答，超长组只新增一问一答，重复回迁复用分支和原 ID，Codex 端记录未变化。未重启日常桌面，也未验收窗口侧栏。

同一线程在应用工具中为空闲时，官方 CLI `app-server proxy` 连接的 0.177.4 守护进程返回 `notLoaded`，`thread/loaded/list` 为空。[App Server 文档](https://learn.chatgpt.com/docs/app-server)说明该列表反映当前服务内存中的线程。同一目录能读到记录，不足以证明两个入口控制着同一实例。现有管道失败时不会改用另一个服务恢复会话。

<a id="codex-return"></a>

**Codex 先回原 ID，再从同一交接开新分支。** 2026-12-13 在 Windows 用 Codex CLI 0.177.1 的 app-server、隔离会话库和 DSH 合成历史验证两条路径。两次均在第一轮回到原线程后让 DSH 更新口令，再建分支并重复执行。重试返回相同 ID，分支经 OpenCode Go `gpt-6-luna` 答对新口令，重新读取的历史和模型答复符合预期。原线程从首次回迁结束到分支续聊完成逐字节不变。两次分别耗时 22.2 秒和 23.6 秒，均未操作桌面窗口。

- Codex CLI 从完整轮次分支。原生 `thread/fork` 使用 `lastTurnId`，核对分支的父线程 ID、字节范围和分页历史。独立样本在父线程增长至 94,898 字节后，分支仍只继承迁出时的 30,482 字节。
- Codex Desktop 入口多做了一次往返，迁出位置是上次注入的上下文。分支继承已回迁的问答，只补后续一轮。首次离线检查发现宿主生成的 226 字符中断提示被当成用户消息。修复后 10 条公开记录逐项一致。新版保留原生记录，按来源元数据排除这类宿主提示。旧回执和用户输入的同名文本维持原有读法。

复测命令为 `python -B test_return_resume.py --run-billable --source codex --source codex-desktop --destination new`。离线运行 `python -B -m pytest -q test_codex_lineage.py test_snapshot_compat.py test_migration_resume.py`，29 项通过，包括历史分界不匹配、旧记录重开和用户原文保留。

**Codex Desktop → Aider → 原线程及原生分支。** 本机 `.mindcore/cc-project-i_pg19u6/reverse/`。桌面工具先核对合成线程可读且尚未加载。`before` 调用本端 Codex CLI 的 `gpt-6-luna`，输入 24,521、输出 41 个 token，其中输入有 11,264 个缓存 token。`--keep-recent 0` 只传一条摘要，`--compact-require` 核对公开项目名。Aider 使用 Go `kimi-k3` 回答原名，在本次提问中首次引入新项目名。Aider 此次用量未单列。

先回原生分支，再回原 ID，各执行两次。首次分支写入后，旧校验未识别 `memories.instructions` 和 `plugins.recommendations`，报历史不一致。只对自动生成的开发者说明补充识别，保留用户输入和注入正文的冲突检查。复测复用已有分支，核对原线程历史前缀及重复回迁不变。两条线程均由宿主用 `gpt-6-luna` 续聊，问题不含项目名。两者都答出仅在 Aider 增量中出现的新名字，本轮用量分别为 35,390 和 35,458 个 token。重新解析原线程和分支，三组问答的角色和原文逐项匹配，分支按分叉时的父线程字节范围读取。

**普通回迁的显示范围。** `thread/inject_items` 写入了模型上下文。两条线程的 `read_thread` 轮次列表都没有单列 Aider 那一问一答。下面另验显式补写显示记录。

<a id="codex-visible-turns"></a>

**原线程和原生分支逐轮显示。** 2026-12-13，Codex CLI 0.177.1。关闭合成线程后，`return --codex-visible-turns` 在模型历史之外追加原生导入格式的轮次事件，再经 app-server 重载和分页核对。下表的桌面读取使用 Codex Desktop 宿主按 ID 查询，未检查窗口侧栏、实时刷新和重启。

| 方向 | 回迁及重开 | 真实续聊 |
| --- | --- | --- |
| Codex Desktop → agy → 原 ID | 在[先前只列出 5 轮的线程](#native-opening)补回 2 轮，宿主列出 7 轮，模型正文仍为 14 条。补写前 202,504 字节不变。见 `.mindcore/opening-kn0eddln/turns/return-v0kzgm3m/` | 原生 `gpt-6-luna` 回答了开场校验码，复述连续回复时漏掉第一段、混入下一问的回答。宿主列出 8 轮，CLI 读回 16 条。校验码已在原历史出现，不能单凭此题认定模型能读到回迁增量 |
| 上述原 ID → DSH → Codex 原生分支 | DSH 隔离库添加一组合成问答，随机标记只出现在新问题。分支列出 9 轮，重试 ID 和文件不变，原线程 264,014 字节全部继承且未改。见同目录下 `branch-turns-45z15vkd/` | 宿主用原生 `gpt-6-luna` 追问，不附答案，返回准确标记。宿主再读有 10 轮，CLI 合并父线程前缀后读回 20 条。验证了跨端新增内容进入分支模型上下文，未单独核实加密字段在服务端的复用 |

`python -B test_codex_visible_copy.py` 在隔离库验证旧回迁补显示、重复回迁、再追加一轮、回执重开、原生分支与公开副本。每轮只向模型写一次正文。另执行 `python -B -m pytest -q test_codex_lineage.py test_agent_matrix.py test_snapshot_compat.py test_migration_resume.py`，46 项通过，覆盖旧快照、模型历史与显示不匹配、写入冲突及分支边界。未将这两次复验重复计入双轮矩阵。

**中控台逐轮显示。** 在 Chrome 用独立 Codex 库和合成 DSH 增量测试。1400 像素宽用 Tab 和空格勾选，切换到公开副本时选项清空并隐藏，切回原会话后执行成功。390 像素宽度重新打开默认不勾选，方向键选择原生分支，按 Enter 提交。两次各核对 1 轮。再给 DSH 增加一条没有回答的问题，提交返回 HTTP 400，两个 Codex 文件长度和回执数均未变化。截图在本机 `.mindcore/turns-ui-urw50dhf/turns-*.png`。沿用 [Free UI Kits](https://www.pinterest.com/pin/866239309608227504/) 的设置分组，将显示选项放在回迁位置下方，便于窄屏在同一区域选择目的地和查看条件。

**Codex Desktop → DSH → 公开历史副本。** 2026-12-13 在本机 `.mindcore/cc-visible-p7dq8ed6/` 用合成历史运行 `return --destination new --codex-visible-copy`。宿主读到两轮独立问答，分别来自迁出快照和 DSH 增量。向副本提问时没有附上随机码，原生 `gpt-6-luna` 准确答出只在 DSH 增量中出现的值。宿主再次读取有三轮。换回执目录重试得到同一 ID，回执可重新打开，原 Codex 文件与迁出快照逐字节一致。仅核对宿主轮次及续聊，未检查侧栏、窗口渲染或重启。

在另一份隔离库中，来源含一条合成压缩段和一轮问答，DSH 追加一轮。副本用回执经 `opencode-go/gpt-6-luna` 真实续聊一次，答对随机码。重新读取的前五条记录类型、角色和内容一致，新增两条问答，原件未改。此例使用已有压缩段，没有调用摘要模型。离线复测可运行 `python -B test_codex_visible_copy.py`，覆盖换目录重试、分页读取、两端原件和错误参数。

**中控台回迁副本。** 复用上面的合成迁出记录，在独立 Codex 目录验证。Chrome 在 1400 像素宽度用方向键依次选择原会话、原生分支和公开历史副本，在 390 像素宽度用 Enter 提交，返回 4 条已核对记录。流转卡片、审计和续聊框显示相同的新 ID。重新打开默认选中原会话。打开表单后改变合成回执，提交返回 HTTP 400，记录数保持不变。已还原合成回执。此项没有新增模型请求。截图保存在 `.mindcore/cc-visible-p7dq8ed6/`，文件名以 `copy-` 开头。

本次未能通过 Chrome 扩展刷新收藏，沿用已有 [Free UI Kits](https://www.pinterest.com/pin/866239309608227504/) 表单分组。把三种位置和保留范围放在同一选择框下，窄屏也能在提交前看到区别。

**摘要漏项。** 另一次 `.mindcore/cc-host-lyeqq06o/reverse/` 测试中，原生摘要只描述了“验证码”，省略了合成值。该次输入 24,523、输出 157 个 token。加入 `--compact-require` 后，重用原摘要复测，确认报告缺项、没有创建新目标、没有额外模型调用。检查仅用于公开非敏感文字。

**定向检查。** 桌面收件、Bridge、插件、矩阵、MCP 重连、压缩、验收入口、Grok App 运行时、Claude 回环与旧快照兼容用例通过 85 项。两个需真实 Go 额度的 Claude 用例在常规测试中跳过，计费实测单列如下。

<a id="claude-return"></a>

**Claude Code CLI 2.1.284。** 用 `python -B test_claude_return_replay.py --scenario both --go-model kimi-k3` 实测 DSH → Claude CLI → 原 DSH。CLI 以 `--model claude-opus-5-5 --effort medium` 恢复迁入 ID，连接本地测试网关。网关核对 Claude 实际收到的合成历史或摘要，以及不含答案的问题，只把白名单文字交给 Go。推理来自 Go，未验证 Anthropic 原生额度或 Claude Desktop 窗口。

完整历史续聊使用 208 个 Go token。首次仅摘要测试的压缩和续聊分别使用 407、309 个。检查两份原生记录（`.mindcore/claude-return-replay/3fbcf99f4cdc458db4f55a261cf53347/`）时，发现摘要后有 Claude 客户端生成的 `<synthetic>` 占位回复 `No response requested.`。旧逻辑将它作为额外一条助手消息带回。修正后单独复测 `--scenario summary`（`54799499eeda4dec995c4d37bb55902a/summary`），压缩 523、续聊 237。两种场景最终均核对回迁内容恰好为原问题和正确答案，保留原 ID、原字节前缀，重复回迁不重写。此前调试用量另计 2,014。

<a id="desktop-replay"></a>

**独立窗口续聊。** 下表三条路径各执行两次。第一次迁入完整的合成对话，第二次用 `--compact after --compact-provider opencode-go --compact-model kimi-k3 --keep-recent 0` 迁入，接收端只见摘要。每次都在原生窗口提问，问题中没有口令。回环服务核对桌面提交的完整历史或摘要、角色、顺序和问题，只向 Go 发送指定的合成正文。答对后关闭并重开应用，核对同一会话、项目和回答。回到原 ID 只增加一问一答，原字节前缀不变，再次回迁没有重复写入。

| 迁出入口 → 目标桌面 | 完整历史续聊 | 仅摘要时的压缩 + 续聊 | 本机 `.mindcore/` 下的证据目录，依次为完整历史和仅摘要 |
| --- | ---: | ---: | --- |
| DSH → Kimi Code 1.4.3 | 192 | 445 + 214 | `ki-window-srz7exy_`、`ki-window-0381863_` |
| Kimi Code CLI → DeepSeek Harness 0.2.3-alpha.2 | 183 | 519 + 288 | `ds-window-dnneluw6`、`ds-window-8520_xty` |
| DSH → OpenCode 2.4.2 | 189 | 700 + 267 | `oc-window-kw_sqwom`、`oc-window-vsr4z6cz` |

计量单位为 Go `kimi-k3` 返回的 token。六组共 2,997，另一次 Kimi 仅摘要迁入在窗口显示前失败，压缩已用 572（`ki-window-sbcj6jwt`），合计 3,569。各成功目录下的 `reopened.png` 记录重启结果。两次完整历史测试在 Kimi、DSH 窗口回答后发现回迁内容有误，修复后用已落盘的同一批记录复验回迁。独立配置不涉及日常账号的模型额度，也未验证向已打开会话直接投递。

- **Kimi。** 仅摘要且 `lastPrompt` 为空时，侧栏显示“暂无项目”。现在使用标题作为索引预览，原生压缩区显示“查看摘要”，正文没有虚构提问。读取桌面分段回答时保留文本，跳过签名思考，与 CLI 重复落盘的同一回答只计一次。
- **DSH。** 旧记录缺少 `turn/end` 的结束原因时，CLI 可读但窗口加载失败。新迁入生成修正版 ID，旧记录和回执保留。首次打开前列表可能显示“未命名”。回迁时排除运行环境、技能目录、时间和指令注入，原始快照仍保存这些记录。
- **OpenCode。** 使用[独立测试目录](https://github.com/anomalyco/opencode/blob/v2.4.2/packages/desktop/src/main/lifecycle/configure.ts)，只允许测试代理转发至指定本机服务端口。完整历史的搜索结果显示上级仓库名 `MindCore`，按 ID 检查原生目录仍为 `mc-demo`。本组通过窗口搜索和原生导出核对，以下桌面脚本仅覆盖 Kimi 与 DSH。

**Grok App 窗口和委派。** DSH → Grok App 0.2.50 使用[独立目录](https://github.com/RongleCat/grok-app/blob/v0.2.50/src-tauri/src/paths.rs#L121-L146)和 Grok Build CLI 1.0.92。通过宿主的本地 API 提问。完整历史用 251 个 Go token，迁后仅摘要用 788 个压缩、266 个续聊。分别在 `.mindcore/gaui-6i2ob7ob` 和 `gaui-52hbqpau` 中重启，点击侧栏核对实际回答，截图为 `reopened.png`。回到 DSH 原 ID 仅追加一问一答，原字节前缀不变，重复回迁不再新增。另一次完整历史复验使用 187 个 token，修正首次导览遮挡后复用原回答通过。

`test_grok_app_replay.py --window` 可复验完整历史，追加 `--summary` 复验仅摘要。单独运行 `--dispatch` 验证委派，`gaui-2dzh2cp1` 中新建和续接分别消耗 188、186 个 Go token。退出后两轮委派都能按同一对 ID 迁出。侧栏的 `auto_wake` 记录和 CLI 对委派头后的一个空行处理不同，校验时只容许这一处差异，两端原文分别留存。上述计费均来自测试网关的 `kimi-k3`，未验证 xAI 原生额度、日常配置和已开窗口原位投递。

**从 Grok App 迁出再回原会话。** 运行 `python -B test_grok_app_replay.py --via-aider`，见 `.mindcore/gaui-9hstrc9j`。先在真实宿主中委派两次。迁出前用 `--compact before --keep-recent 0` 和显式 Go 计费，将四条记录压成一条摘要。Aider 用摘要回答第一个口令，并收到新的第二个口令。回迁两次后，原 ID 只新增一问一答。重开 Grok App，提问中不带答案，模型答出了只在回迁增量里出现的第二个口令。再次迁出时，侧栏和底层 CLI 的两个 ID 保持原配对，历史包含新回答。网关实报新建 170、续接 255、迁前压缩 800、重开续聊 257 个 Go token。Aider 另直接调用 Go，本次没有单独取得用量。`gaui-2dzh2cp1` 也通过同一方向，压缩和重开续聊分别使用 661 和 409 个 token。

**中控台复验。** 在 1400 和 390 两种宽度下切换发起方。DSH 显示四条桌面实测结果，未指定 Void 或 Grok App 配置时分别标明。用方向键切换到 Kimi Code 时仅显示 DSH Desktop，切到 OpenCode 则清空提示。每次仍有 24 条方向。矩阵截图在本机 `.mindcore/ui-dregodoy/ga-replay-*.png`。桌面和手机宽度的 Grok App 迁移、回迁截图在 `.mindcore/mc-grok-bk0lqe6m/`。

桌面历史、压缩、快照兼容、分支、矩阵和中控台定向用例共通过 46 项。并发执行的回迁测试曾因时间戳相同共用目录，改为每次独占目录后，DSH 与 Kimi 双向回原会话均通过（`roundtrip-20261212T224844891576Z`、`roundtrip-20261212T224845052617Z`），另测回新会话 4/4（`run-20261212T224722833876Z`）。

**Claude Desktop 6.28899.6.0 的索引与长路径。** 2026-12-13 只读核对本机 `Claude-3p` 的 142 条索引及对应 JSONL 路径，未读取日常会话正文。原定位规则指定目录后找到 135 条。补充长目录和工作树路径后，指定该配置可定位 142 条。跨配置自动查找有 111 条可直接确定，31 条因索引冲突要求指定目录。不能从文件定位推断桌面窗口已显示这些会话。

按[官方会话存储说明](https://code.claude.com/docs/en/agent-sdk/sessions)处理超过 200 个字符的项目目录名。用临时版 Claude Code 2.1.346 在 229 字符的项目路径中创建原生记录，核对了 207 字符的目录名。再用 2.1.284 和 2.1.346 分别在隔离库中重开 MindCore 写入的长路径会话。两次均使用本地回环响应，核对同一 ID、原文件前缀、回复追加和再次读取，未产生重复文件。另用临时版经隔离网关调用一次真实 Go `kimi-k3`，重开后按合成 `Claude-3p` 索引迁出到 DSH，3 条记录及源文件原字节核对通过。

**桌面启动限制。** 本机 Claude Code 2.1.284 低于[官方桌面启动入口](https://code.claude.com/docs/en/desktop#coming-from-the-cli)要求的 2.1.285。临时版 2.1.346 已识别 `--desktop --resume`。本机交互终端用合成会话实测，当前 API 渠道被启动器拒绝。未改日常配置，未验证窗口打开。[桌面内 `/resume`](https://code.claude.com/docs/en/desktop#coming-from-the-cli) 还需应用使用同一配置目录。桌面采用[第三方推理配置](https://code.claude.com/docs/en/llm-gateway-connect#desktop-app)，不能直接沿用 CLI 回环的 `ANTHROPIC_BASE_URL`。Antigravity 独立配置还需[登录](https://antigravity.google/docs/install/)和[定位会话](https://antigravity.google/docs/search/)。把 CLI 会话导入为副本不能证明桌面打开了原 ID。

**Gemini App 只读迁出。** 用两条交错的合成聊天验证 `MyActivity.json`，选中的活动保留对象原文，源文件字节不变。另一条的标记未进入快照、迁入内容或压缩材料。迁出前和接收后两次真实 Go 摘要分别消耗 474 和 679 个 token，常规测试改用模拟响应逐项检查发送内容。另用 `python -B test_readonly_replay.py --run-go --go-model kimi-k3 --source gemini-app` 验证 Aider 续聊，单独计费。桌面和手机宽度的中控台截图在 `.mindcore/ui-dregodoy/takeout*.png`。未访问实际账号或验证 Gemini App 写回。

**WorkBuddy 计费与隔离。** 本机回环核对消息角色和先后顺序，只把指定合成文字交给 Go `kimi-k3`。完整历史续聊使用 202 个 token，仅摘要场景按接收端压缩和续聊分别使用 462、294 个，后台新建和续接分别使用 221、293 个，合计 1,472 个。另以本机模拟模型核对随包运行时的原生压缩通道。记录依次见 `.mindcore/workbuddy-replay-44l5d7p6`、`workbuddy-replay-zgngqrtc`、`workbuddy-replay-eg2j9sd0`。桌面隔离配置在 `.mindcore/wb-gui-i05n0gga`。中控台桌面与移动布局见 `.mindcore/ui-dregodoy/wb-*.png`。

<a id="zcode-window"></a>

**ZCode 4.2.0 窗口与计费。** 用[官方 Windows 包](https://zcode.z.ai/cn/docs/install)的独立副本 4.2.0.11320 测试，保留本机安装的 3.14.5.7961。每次都在独立配置里用「新项目」登记合成项目，重开后从侧栏打开会话。只读核对 `v2/tasks-index.sqlite` 的项目根目录、工作目录和任务 ID。测试后确认 `zcode://` 仍指向日常安装。以下目录均位于本机 `.mindcore/`。

| 场景 | 原始 ID → 接手 ID | Go `kimi-k3` 用量与记录 |
| --- | --- | --- |
| DSH 完整历史 | `c4a1d4fb-9378-556f-bdce-3d38b60699bb` → `sess_1d4c76b5-a4a3-518a-a6a9-1e352b446e45` | 续聊 269，`zcode-replay-rd945771/` |
| DSH 接收后仅摘要 | `3e08544f-cf68-540d-8919-d589fbc1a629` → `sess_8bb8dcef-721d-5274-aed0-1d28a92105b4` | 压缩 513，续聊 306，`zcode-replay-woil5rrg/` |
| 后台新建与续接 | 任务 `536389ec-df3f-44a4-ba68-3b570c0c48cb`、`bd3c95a8-17c2-4f73-ac5f-3ada0ebbb571` → `sess_b2c00e4b-b9a8-447c-ae47-5846609cb3a1` | 新建 194，续接 296，`zcode-replay-13z993n_/delegated.png` |

两次迁入都在窗口追问，问题不含随机口令。仅摘要组用 `--compact after --compact-provider opencode-go --compact-model kimi-k3 --keep-recent 0`，模型只能从摘要找回口令。两组均答对，重启仍显示答案，回原 DSH 只追加一问一答，原字节前缀保留，重复回迁无变化。截图依次为 `before.png`、`answer.png`、`restart.png`。委派组验证了收件和确认，侧栏标题以任务正文开头，打开后可见两轮内容。

随包运行时另测完整历史 255（`zcode-replay-l29pkvjw`）、接收后仅摘要 511 加续聊 260（`zcode-replay-kubdikls`）。加上初次发现隐藏消息的 279、调整标题前的 231 和 241、修复窗口答复定位前的 432 和 241，这批 4.2.0 验证共报告 **4,028 个 Go token**。测试回环仅转交核对过的合成内容，未验证 ZCode 订阅计费。

**升级与回迁。** 在独立配置里用 4.2.0 打开 0.16.9 的测试库副本。原 ID `sess_6fc80696-f843-514a-bc13-34159e652e95` 的四条消息仍可见，原快照字节不变，见 `zcode-upgrade-ov3hdlft/upgrade.png`。0.18.4 把环境和工具提示存为用户消息，窗口样本中有 7 条，命令行样本中有 8 条。按可见性标记跳过这些内容，原始字节留在快照。已删除会话拒绝读取或回写。旧快照仍按原规则核对，新迁移和回迁按当前规则过滤。矩阵、压缩、中控台、旧快照与 ZCode 读写和委派的定向测试通过 61 项。

**ZCode 3.14.5 的计费与隔离。** 完整历史续聊用 295 个 Go token。仅摘要场景的接收端压缩用 585 个，续聊用 272 个。后台新建和续接分别用 194 和 235 个。原生压缩通道另用本机回环核对请求，未计为 ZCode 订阅实测。每次验证均使用[独立目录](https://github.com/zai-org/ZCode/blob/main/apps/zcode-cli/docs/usage/13-automation.md)，本机记录依次在 `.mindcore/zcode-replay-knk8owcm`、`zcode-replay-u181cjca`、`zcode-replay-pycpaynk`。版本限制见 `.mindcore/zcode-ui-91vw9x7d` 内 2026-12-13 的启动日志。

**Void 摘要复测。** 本机版本为自定义模型默认设置了 4096 的上下文和 4096 的输出预留。实测界面仍有全文，模型请求却截断了摘要，首次验证因此拒绝转发。独立配置中通过 Advanced Settings 开启 Override model defaults，使用 `contextWindow=32768`、`reservedOutputTokenSpace=4096`、`supportsSystemMessage="system-role"`。复测收到单独的系统提示、完整助手摘要和用户问题。DSH 原 ID 为 `d10e80ce-0140-5b14-9f29-c1331358ff9d`，Void 线程为 `a4574a2f-d52f-5639-b13f-7519f2a6db8a`。成功这轮的接收后摘要和续聊分别消耗 411、249 个 Go token。截图保存在本机 `.mindcore/void-ui-fotqludq/reopened.png`。

**长会话的两种预留量。** DSH → Codex Desktop 的超长组包含一条超过 39,000 字符的消息。目标窗口按 32,768 规划，给宿主和续聊预留 26,500。原文预算估值 39,780 超过可用 6,268，关闭压缩时拒绝写入，隔离目标没有创建。开启 `after` 后，摘要窗口 16,384，独立预留 4,096，输出 1,536。四次分块和一次合并的最大输入 10,708 字节，低于 10,752 的预算。正式会话只迁入一条估值 1,174 的摘要。包含宿主指令的首轮实际输入 24,215，输出 15。这里的窗口是测试设定的预算，未更改真实模型窗口。不同宿主应按实际附加开销预留。

**单条消息超出接收预算。** 从合成 Claude Code 会话迁至 Aider，随机口令只放在一条超长用户消息里。按 UTF-8 字节保守估算原历史为 38,284，目标窗口按 16,384 规划，留出 4,096 后可用 12,288。两种模式都分四块生成摘要再合并，最大单次输入 10,708 字节，低于 10,752 的摘要输入预算。`after` 先暂存迁入内容，在建立正式目标历史前分块。两次都只写入一条摘要。Aider 依靠摘要答对口令，回迁只追加一问一答，原记录前缀和重复回迁后的文件均保持不变。

| 压缩时机 | 回执中的执行端 | 迁入历史预算估值 | Go 实报摘要 token | 本机 `.mindcore/live/` 目录 |
| --- | --- | ---: | ---: | --- |
| `before` | Claude Code | 724 | 9,495 | `aider-_95zts74` |
| `after` | Aider | 1,312 | 10,260 | `aider-rzga6uwt` |

两次都显式选择 OpenCode Go `kimi-k3`，合计 19,755 个摘要 token，不含 Aider 续聊。执行端表示压缩发生的阶段。本次消耗 Go 额度，未验证两端原生订阅扣费。预算估值不等同于实际模型分词数。

**迁前长会话。** `.mindcore/live/opencode-yfcaxpy7/transfer-p42dowbw/target.json` 记录了 Claude Code → OpenCode 使用 `before` 且明确选择 Go `kimi-k3` 的结果。分四块再合并，摘要调用共 9,830 个 Go token，单次输入最大 10,708 字节。目标会话仅含一条估值 1,136 的摘要，低于 12,288 的历史预算。OpenCode 按 ID 答对随机口令，回到 Claude 原 ID 保留旧字节，重复执行没有新增内容。

**其他长会话。** Antigravity CLI 迁出前由本端生成摘要，Codex 迁入后由目标端生成摘要，分别通过原生续聊。另以超过 38,000 字符的材料迁到 OpenCode，在 16,384 窗口预留 4,096，Go 共执行 5 次分块与合并请求。正式会话只载入预算内的投影，成功答对口令并回到原会话。原始签名、密文和工具记录随源快照保存。换账号、换 ID 后能否由原厂继续使用私有字段仍取决于各客户端。

```powershell
python -B test_transfer_matrix.py --workers 4 --timeout 120
python -B test_roundtrip_matrix.py --all --workers 5 --timeout 120
python -B test_readonly_matrix.py
python -B test_branch_matrix.py --all --workers 6
```

下列命令会调用模型并产生费用。默认迁入隔离目录。使用 `--registered-target` 会在对应原生账户目录创建新的合成会话。

```powershell
python -B live_acceptance.py opencode --transfer --model opencode-go/kimi-k3 --compact after --compact-provider opencode-go --compact-model kimi-k3 --long
python -B live_acceptance.py opencode --consume-queue --model opencode-go/kimi-k3
python -B live_acceptance.py opencode-desktop --isolate --consume-queue --model opencode-go/kimi-k3 --timeout 150
python -B test_claude_replay.py --run-go --go-model kimi-k3
# 中文桌面、Playwright、Git 和 zstd。另加 --summary-only 会多调用一次 Go 生成摘要。
# Kimi、DSH 两条命令也可分别追加 --dispatch，改验两轮委派和桌面查看。
python -B test_native_desktop.py --target kimi-desktop --exe 'D:\Code\soft\KimiCode\Desktop\Kimi Code.exe' --go-model kimi-k3
python -B test_native_desktop.py --target dsh-desktop --exe "$env:LOCALAPPDATA\Programs\DeepSeek Harness\DeepSeek Harness.exe" --go-model kimi-k3
python -B test_native_desktop.py --target opencode-desktop --exe "$env:LOCALAPPDATA\Programs\ai.opencode.desktop\OpenCode.exe" --go-model kimi-k3 --dispatch
python -B test_grok_app_replay.py --dispatch --window
python -B test_grok_app_replay.py --via-aider --incremental
python -B test_readonly_replay.py --run-go --go-model kimi-k3
python -B test_zcode_replay.py --run-go --go-model kimi-k3
python -B test_zcode_replay.py --run-go --go-model kimi-k3 --summary-only
python -B test_zcode_replay.py --run-go --go-model kimi-k3 --dispatch
# Windows 中文 ZCode 4.2.0，需 Playwright、pywin32 和已登记的 zcode://。先退出 ZCode。
# 将 MINDSKIFF_ZCODE_ENTRYPOINT 指向测试版本的 resources\glm\zcode.cjs。
python -B test_zcode_replay.py --run-go --go-model kimi-k3 --desktop
python -B test_zcode_replay.py --run-go --go-model kimi-k3 --desktop --summary-only
python -B test_zcode_replay.py --run-go --go-model kimi-k3 --desktop --dispatch
python -B test_workbuddy_replay.py --run-go --go-model kimi-k3
python -B test_workbuddy_replay.py --run-go --go-model kimi-k3 --summary-only
python -B test_workbuddy_replay.py --run-go --go-model kimi-k3 --dispatch
python -B test_void_desktop.py --exe 'D:\Code\ide\VoidEditor\VoidEditor\Void.exe' --go-model kimi-k3
python -B test_void_desktop.py --exe 'D:\Code\ide\VoidEditor\VoidEditor\Void.exe' --go-model kimi-k3 --summary-only
```

**中控台布局依据。** [Figma Dashboard Template](https://www.pinterest.com/pin/866239309606773349/) 和 [Core Dashboard Builder](https://www.pinterest.com/pin/866239309599239847/) 用于安排主操作与记录的层级，让会话交接先于次要统计。[Financial Management Dashboard](https://www.pinterest.com/pin/866239309599504543/) 和 [Free UI Kits](https://www.pinterest.com/pin/866239309608227504/) 用于比较进度和信息密度，额度页将预期与实耗放在同一刻度，窄屏按项排列。

## 需求和用例

| 编号 | 用户要求 | 测试及通过条件 |
| --- | --- | --- |
| M01 | 支持 Codex、Claude Code、OpenCode、DSH、Kimi Code、Antigravity CLI / Desktop、Grok Build CLI、Grok App、Void、ZCode、WorkBuddy、Aider 和 Gemini CLI 的迁入和迁出 | 执行 342 条不同入口的有向迁移和 19 条同入口副本。十四个独立存储有 182 条跨存储方向及 14 条同存储方向。逐条比对消息角色、正文、顺序和压缩点。分别检查迁入、迁入后续聊和回到原来源。 |
| M02 | 同时支持相应的 CLI 和桌面，其他 Agent 都能迁入 Codex | 逐个验证 CLI 与桌面别名作为来源和目标。Codex 原生分页使用小页翻到末尾。共享存储的客户端可复用存储层证据，分别验收打开入口和显示。 |
| M04 | 长会话、压缩前后都能恢复，Kimi 压缩点原生呈现 | 长样本含 7 轮后压缩、压缩后再聊、带摘要及只有边界两类压缩点。查位置、顺序、正文和不存在重复的压缩摘要。Kimi 额外检查原生压缩事件及历史消息，界面中不出现代表压缩点的用户气泡。 |
| M05 | 加密思考、签名及加密压缩的 A → B → 原 A 往返 | 对 Codex 加密思考、Codex 加密压缩、Claude 签名思考分别留存原始记录。迁到 B 时核对原生私有字段没有被写到 B，向 B 追加一轮再返回原 ID，核对原字节仍在并观察 A 的原生续聊请求。变更原记录及起始前缀的负例必须失败。 |
| M06 | 保持源会话、稳定 ID 和原项目 | 测试按 ID 和按文件两种入口、同次迁移重复执行、工作区切换和没有工作区的文件。核对源数据原样保留、原生目标 ID 与回执一致、重复执行没有新增重复会话。 |
| M07 | GUI 里的迁入会话可继续对话 | Codex Desktop、Claude Desktop Code、OpenCode Desktop、DSH Desktop、Kimi Desktop、Void、ZCode、WorkBuddy 和 Antigravity Desktop 分别打开对应迁入 ID，检查最早和最近轮次、压缩点、追加回答后关闭重开。记录界面显示、原生读取和实际推理三项。 |
| M08 | 通过 MCP 调用外部 Agent，重连和唤起原会话 | 对 17 个已注册后台路由枚举真实执行方和调用方用例，其中 16 个可在本机定位。另测失败、取消、失败唤起重试及同任务重复确认。 |
| M09 | 发布 README、Logo、实际验收记录和 session ID | README 可直接上手并描述客户端限制。Logo 可读。验收记录列出运行过的用例、失败或待测及会话 ID。若有无法解决的阻塞，推送私有并在 README 中说明。 |
| M10 | 更新桌面客户端并保持向后兼容 | 记录更新前后桌面和自带运行时版本。用新版读取旧版原生日志和旧迁移回执，确认旧 ID 仍能打开。续聊后再次读取并迁出，核对原历史只出现一次、原文件和私有记录保留、旧回执仍能用于回迁。 |

## 可枚举的方向

[无损迁移与往返测试设计](LOSSLESS-ACCEPTANCE.md)定义全量有向矩阵、每个方向的原生续聊和往返数据断言，以及现有覆盖情况。

正向兼容矩阵包括 Codex、Claude Code、OpenCode、DSH、Kimi Code 和 Antigravity 各自的 CLI 和 Desktop 入口，以及 Grok Build CLI、Grok App、Gemini CLI、Aider、Void、ZCode 和 WorkBuddy，共 19 个入口。另有 Grok Build IDE 的旧格式、Grok Build Agents Window、TRAE IDE 和 Gemini App 的保留来源不变的迁出用例。IDE 完整问答的独立验证见[本机记录](#grok-ide)。

19 × 18 条跨入口迁移加 19 条同入口复制，共 361 条。十四个独立存储形成 196 条原会话往返组合。五组 CLI 和桌面入口共享存储，复用格式层证据。Antigravity CLI 和 Desktop 的库及来源标识分开检查。客户端打开、追加及重新读取见 M01 和 M07。

数据形态按实际契约枚举：

- 普通消息、中文及 Unicode、多段文本、连续同角色内容、带或不带尾部换行。
- 长对话中的单个和多个压缩点、可读摘要、只有压缩边界、压缩后新增轮次、无压缩。
- Codex 的签名或密文、Claude 的签名思考、Claude Code/Desktop 真实存储差异、DSH 的 Zstandard、Kimi 的新旧压缩记录、OpenCode 1.x 导出和 2.x 原生存储。
- 不支持转换成目标正文的工具状态、附件及子会话，检查源快照保留可恢复的原始记录。损坏的输入、错误 ID、会话占用、无源工作目录和目标缺失必要模型都要显示具体错误。
- 原 A 未变、后来追加、前缀冲突、无新增和重复回迁。原生客户端重新打开后确认历史和新消息都在。

## 记录证据

分别记录历史比对、原生客户端打开和模型续聊，附环境版本及可复查的源和目标 ID。桌面界面单独记录打开和重启后的结果。隔离测试使用合成内容。若客户端登录、模型响应或桌面入口不可用，按项记录已经过的检查及具体卡点。

### 运行持续验收矩阵

安装 Python 3.12 及 pytest。快速验收只用合成数据和隔离的任务库。原生存储验收额外需要 Codex CLI、OpenCode 2.x 和 `zstd`。使用 Node.js 并将 `MINDSKIFF_GEMINI_ENTRYPOINT` 设为已安装 Gemini CLI 的 `bundle/gemini.js`，可额外执行 Gemini 回环续聊。定时原生验收会安装并运行固定版本。

通过 Windows 后台任务运行时，可以用 `pythonw.exe` 启动同一入口并重定向标准输出和错误输出。MindCore 以无控制台方式启动自己管理的原生 CLI 子进程。

```powershell
python -m pip install pytest==8.4.2
python acceptance.py --list
python acceptance.py
python acceptance.py --profile native
python acceptance.py --profile native --source codex --target claude-code
python acceptance.py --profile native --require-complete
```

`--list` 生成完整用例清单。`--source` 和 `--target` 筛选方向，保留共享用例。`--output` 指定机器可读的 JSON 路径。默认保存在 `.mindskiff/acceptance/`，包含稳定用例 ID、断言、执行方式、状态、版本与证据位置。报告的 `routes` 列出每条路线的源端格式 `sourceStorage`、目标端格式 `targetStorage`、实际回迁用的 `roundtripAliases`，以及有序步骤 `steps`，每一步包含操作及预期结果。原生断言还记录适用的合成会话 ID 和回执。

| 执行方式 | 当前可自动运行的检查 | 运行时机 |
| --- | --- | --- |
| `quick` | 旧快照兼容、Claude Desktop Code 索引及回迁、原始记录与篡改检查、Kimi/Grok 压缩、MCP stdio 与任务路由、发布文件和矩阵契约 | GitHub Actions 在提交和 PR 运行，也随定时、手动任务运行 |
| `native` | 361 条正向存储投影及重复迁入。196 个原会话往返组合检查无增量、正文与压缩点增量、OpenCode 入队、重复回迁和 B 端原始记录保留 | GitHub Actions 每周或手动触发。也可本地运行 |
| `authenticated`、`desktop` | 用例已定义。需要可登录的账号、本地模型环境或真实桌面，当前 Actions 无执行器 | 按实际客户端和版本执行 |
| `review` | 版本、原生续聊与发布可见性的记录复查 | 客户端验收或发布时 |

运行结果区分 `PASS`、`FAIL`、因功能缺失而 `BLOCKED`、缺样本或断言的 `PENDING`、本次未执行的 `NOT_RUN` 以及 `NOT_APPLICABLE`。普通模式在已运行的断言或套件失败时返回非零。`--require-complete` 还要求所有适用行都有通过证据，当前仍有缺口。CI 上传合成验收结果和运行证据。

原生矩阵的桌面别名使用相应会话存储。回迁检查复用相同存储家族的代表入口，报告显式列出实际测试的别名。真实 GUI 打开、分页、模型续聊及重开在各自的桌面用例中记录。

### 兼容入口

在安装了 Codex CLI、OpenCode 2.x 运行时和 `zstd` 的环境执行：

```powershell
python test_transfer_matrix.py
python -m unittest -v test_grok_session test_kimi_session test_snapshot_compat
python -m pytest -q test_mcp_reconnect.py
```

方向矩阵通过公开命令迁移合成会话，检查目标原生存储中的 ID、正文、角色、顺序和压缩点。每条正例重复执行并核对目标 ID 和历史。另核对源归档和原始记录，包括 Grok 的更新日志、模型历史及压缩检查点。Codex 使用原生 App Server，OpenCode 使用原生导出。可用 `--source` 和 `--target` 选中单个方向。结果、各次操作回执和目标 ID 记录在 `.mindcore/transfer-matrix`。应用界面、同 ID 实际续聊和 MCP 回传按上表验收。

正向样本包含 7+1 轮、中文、Unicode、可读摘要和无摘要压缩点。回迁用例先检查空增量，再在 B 的原生存储加入两轮正文与两类压缩点，并记录 `targetDeltaMethod`。OpenCode 作为 B 时通过原生导入及导出校验合成增量。OpenCode 作为原 A 时，本套件检查原 ID 的持久队列，实际消费另有独立用例。完整无损验收的缺口见 [无损迁移验收](LOSSLESS-ACCEPTANCE.md)。

### 已验证的升级路径

| 客户端或格式 | 结果 |
| --- | --- |
| OpenCode Desktop 2.3.0 → 2.4.1 | 利用隔离的旧数据库，以原 ID 打开并通过本地模拟模型续聊。新一轮持久化，模型收到旧压缩摘要一次，更新后的会话成功迁到 Kimi Code。 |
| DeepSeek Harness Desktop 0.2.1-rc.5 → 0.2.3-alpha.2 | 新版自带 ACP 在旧会话的隔离副本中按原 ID 续聊，本地模拟模型应答持久化，原有的单个无摘要压缩点仍可读取。另用含摘要的样本核对了模型请求、MCP 重连和回迁。 |
| Codex 旧版迁移回执与快照 | 当前版本可验证旧投影，使用旧回执检查原会话增量，并识别混合版本快照间的新增历史。按新规则重新迁入时移除重复压缩摘要，旧 ID 与原始日志保留。 |
| Kimi Code 旧版压缩气泡 | 旧日志和回执仍可读取，重新迁移生成稳定的修复版 ID。修复版写入原生压缩事件，保留压缩前后的历史。原生 CLI 能载入。 |
| Kimi Desktop 1.4.2.0 → 1.4.3.0 | 正式签名的安装包覆盖安装成功。新版桌面打开旧迁入 ID `ses_fb53af650f9d53499717a80ca37fa609`，多轮历史可读。桌面提交新问题后报模型请求失败。该次升级只验证到历史显示。另用隔离配置和 Go 通过[桌面压缩区、续聊与重启复验](#desktop-replay)。 |
| Kimi Code CLI 2.3.1 | 同一迁入会话的隔离副本以原 ID 接回环模型续聊，记录从 18 项增至 20 项，压缩点仍为一个。模型请求含压缩前后的已知事实，原会话日志保持原样。 |
| Codex Desktop 26.1117.4957.0 → 26.1120.5083.0（Windows 包版本） | Windows 已部署新包。旧进程运行期间延迟注册，新版桌面续聊及兼容验收须在重启完成后执行。 |
| Gemini CLI 0.71.1 | 原生 `--list-sessions` 和 `--resume` 打开迁入 ID `ebb15e6b-cc48-5e20-88f1-b58c808b72b5`。本地回环请求携带压缩摘要一次，回答写回同一 ID。随后将 Gemini 实际生成的两条消息回迁到隔离的原 Claude 会话 `3e0d87b5-7a13-5a39-8b0b-1d9dfcf7d4b4`。 |

### MCP 进程重连

自动化用例启动两个独立 stdio 进程并复用 SQLite 状态库，检查任务完成后收件、错误调用方与非终态确认拒绝、重复确认以及收件箱清空。当前路由列表覆盖 17 个入口（含 Gemini CLI 兼容路由）。另用原生 Codex CLI 接回环模型，确认首个 MCP 进程断开后后台任务能继续，结果唤起并追加到调用方原会话，新 MCP 进程仍能读取该任务结果。此次回环验收的后台会话为 `01a20ec1-299f-7182-a0be-09b23a2c298f`，调用方为 `01a209ef-f1bc-73d1-8d62-5c95b9ec9f49`。

原生 Gemini CLI 0.71.1 的回环用例调用 `gemini --acp`。测试通过独立 MCP 进程派发、重连、收件和确认，复用原执行方 ID 续接任务，并按原调用方 ID 收到唤起。CI 使用同一用例。

### 长会话实测

以包含 7 轮对话、一个真实 Codex 压缩点及压缩后一轮对话的长会话为源。迁入 Antigravity CLI 和 Grok Build CLI 后，原生客户端均以迁入 ID 续聊，抽查的三个跨压缩点事实均匹配。旧历史和新增轮次保存后再迁入 Codex，两个目标都按页匹配 19 项记录。相同长会话在 Claude Code、OpenCode、DSH 和 Kimi 的本地副本也都成功再迁入 Codex，副本已有的新增历史一并计入。Kimi 的迁入和原生加载通过，其模型请求返回认证错误，尚无真实回答。
